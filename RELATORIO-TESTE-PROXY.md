# Relatório — teste end-to-end do cline-gemini-proxy (site gerado pelo Cline CLI)

**Data:** 01/12/2026 · **Ambiente:** Termux/Android · Python 3.14.8 · cline 3.0.75
**Objetivo:** usar o proxy como provider real do Cline CLI para construir um site
estático do zero, observando o comportamento do proxy sob carga real (cota
estourada, modelos aposentados, function calling e streaming).
**Artefato entregue:** `../cline-proxy-site/` (11 arquivos, 939 linhas, zero dependências).

---

## 1. Veredito

O proxy fez o que promete: **47 requisições atendidas** com o provedor devolvendo
**12×429, 9×503 e 3×404** no caminho, sem uma única resposta perdida para o
cliente. As três decisões de projeto que mais pesaram na prática foram a rotação
com cooldown, o tratamento de 404 como "modelo morto" e o stream sempre terminar
com `finishReason` ou com evento de erro — nenhuma sessão do agente ficou
pendurada esperando resposta.

O que **não** funcionou como poderia: o proxy nunca leu o `retryDelay` que o
Gemini manda no corpo do 429 quando a requisição é streaming (ou seja, sempre),
o que faz toda espera cair no `retry_wait` fixo da config — 65 s na rodada A — em
vez do valor que o upstream pediu. Em contrapartida, a rotação mascarou o
problema: quando a lista tem um modelo com folga, ninguém espera.

---

## 2. Como o teste rodou

| Hora | Evento |
|---|---|
| 12:00 | proxy #1 no ar (4 modelos), config temporário fora do `config.toml`, chave real |
| 12:00–12:11 | **Rodada A** — cline headless em modo yolo, `--json`, `-P openai-compatible` |
| 12:05:05 | `index.html` parcial gravado (18 iterações) |
| 12:10:59 | Rodada A **abortada**: meu `pkill -f 'python -m app --no-tui'` casou com o argv do cline (o prompt continha essa string) |
| 12:11:18 | proxy #2 no ar, lista ampliada (6 modelos, incl. `gemini-flash-lite-latest`), `retry_wait=20` |
| 12:12:24 | tentativa de retomar com `--id` + `--json` → erro do CLI (não aceita prompt nesse modo) |
| 12:12:40 | tentativa de retomar com `--id` sem `--json` → erro (exige TTY) |
| 12:13:47 | **Rodada B** — sessão nova, prompt com "o diretório já tem X, corrija a estrutura e termine" |
| 12:17:13 | Rodada B conclui: 14 iterações, `submit_and_exit` |
| 12:17:54 | **Rodada C** — passe de polimento (README, 320px, skip link, remover inline styles) |
| 12:20:57 | Rodada C conclui: 33 iterações, 183 s, `finishReason: completed` |

Total: ~65 iterações de agente, ~70 chamadas `chat/completions` (streaming),
todas passando pelo proxy em `127.0.0.1:8787`.

Comando usado (o mesmo das três rodadas, variando o prompt):

```bash
cline -P openai-compatible -k proxy -m gemini-3-flash-preview \
      -c /data/data/com.termux/files/home/www/cline-proxy-site \
      --json "$(cat prompt.txt)"
```

---

## 3. Comportamento observado, por mecanismo

### 3.1 Rotação e cooldown — funcionou, e foi o que salvou a rodada

Contagem do log do proxy #2 (12:11–12:21):

| Resultado | Ocorrências | Tratamento |
|---|---|---|
| `ok` (200 servido) | **47** | — |
| `429 em <modelo>` | 12 | cooldown = `retry_wait` (20 s no proxy #2; o `delay` do upstream nunca foi lido) + próximo modelo |
| `erro 503 em <modelo>` | 9 | próximo modelo, sem espera |
| `404 em <modelo>` | 3 | marcado indisponível, nunca mais tentado naquele request |

Trecho real (log do proxy):

```
12:13:51 ok gemini-flash-lite-latest
12:13:51 pula gemini-3-flash-preview: cota esgotada por mais 19s
12:13:52 ok gemini-flash-lite-latest
12:14:01 pula gemini-3-flash-preview: cota esgotada por mais 9s
12:14:01 ok gemini-flash-lite-latest
```

Ponto que merece destaque: **a taxa de sucesso por iteração do agente subiu de
~1 a cada 2 min (rodada A, lista de 4 modelos) para ~1 a cada 3 s (rodadas B/C,
lista de 6 com um modelo de folga)**. Não foi o proxy que mudou — foi a lista.
Isso confirma que `models` é o parâmetro de desempenho mais importante do
`config.toml`, mais até que `retry_wait`.

### 3.2 404 = "modelo morto" — cache certo, escopo errado

`gemini-2.5-flash` foi o caso real:

```
404 em gemini-2.5-flash: This model models/gemini-2.5-flash is no longer
available to new users. Please update your code to use models/gemini-3.8-flash
```

O proxy marcou como indisponível e pulou — correto. Mas `indisponiveis` é
**local de `call_gemini`** (`app/proxy.py:721`), então morre com o request: o
próximo request tenta o modelo aposentado de novo, recebe 404 de novo e paga a
latência de novo. Só apareceram 3 ocorrências porque `gemini-2.5-flash` era o
último da lista; com modelos mortos no começo, seria um 404 por request, sempre.

### 3.3 A espera fixa e o `retryDelay` perdido (achado principal)

O proxy **nunca usou o atraso sugerido pelo upstream**: todo 429 caiu no
`retry_wait` da config — 65 s no proxy #1 (rodada A, literal no log:
`aguardando 65s`, quatro vezes) e 20 s no proxy #2 (rodadas B/C, visível como
`cota esgotada por mais 19s / 16s / 9s`). A evidência direta está na própria
anotação do log: o proxy imprime `(retry-after Ns)` quando consegue interpretar
um atraso, e **nenhuma** das 12 linhas de 429 das rodadas observadas trouxe essa
anotação. Ou seja: `delay` foi `None` em 100% dos casos.

A causa está em `app/proxy.py:745`:

```python
data = None if stream else _json_or_none(response)
delay = _retry_after(response, data)
```

`_retry_after()` lê o `Retry-After` do header **e** o `retryDelay` do corpo do
erro. Mas quando a requisição é streaming (`stream=True`, ou seja, *sempre* no
Cline), `data` vai `None` e o corpo é jogado fora sem ser lido — se o header não
vier (foi o caso em todos os 429 observados), sobra `fallback_wait = retry_wait`.

Um 429 não é um stream: o corpo é um JSON finito. A correção é segura e barata
(não aplicada; é sugestão):

```python
if response.status_code == 429:
    cota_esgotada = True
    await _discard(response)          # le o corpo inteiro (antes era descartado sem ler)
    data = _json_or_none(response)    # json() depois de aread()/close usa o cache
    delay = _retry_after(response, data)
```

Efeito esperado: a espera passa a acompanhar o pedido do upstream em vez de ser
sempre o fallback fixo — e o `retry_wait` deixa de ser o único controle real.

**Depois da correção (§9)** o primeiro log ao vivo mostrou
`429 em gemini-3-flash-preview (retry-after 58578s)`: o atraso real era ~16 h. O
fallback de 65 s não era só lento — ele escondia o fato de que aquele modelo estava
fora pelo resto do dia.

### 3.4 `max_attempts` é uma passada inteira pela lista

`attempts = max(config.max_attempts, 1)` (`:716`) — cada tentativa percorre
**todos** os modelos. Com 6 modelos e `max_attempts=2`, um único request do
cliente pode gerar até **12 chamadas upstream**. Observado na rodada A:
`tentativa 1/2` → 4 modelos → espera 65 s → `tentativa 2/2` → 4 modelos → 429
final ao cliente. Como o cline tem `--retries 3` (erros consecutivos antes de
desistir), um ciclo de ~2 min consome 1 das 3 vidas do agente.

---


### 3.5 thoughtSignature — o cache segurou a construção inteira

Nenhum `400 Function call is missing a thought_signature` nas rodadas B e C,
apesar de function calling intensivo (`read_files`, `editor`, `run_commands`,
`submit_and_exit`) e dezenas de replays de histórico — exatamente o caminho que
falhava antes do fix.

Detalhe que só um teste desses revela: **as rodadas trocaram de modelo no meio da
conversa** (o `gemini-3-flash-preview` entrava em cooldown e o
`gemini-flash-lite-latest` assumia). Ou seja, houve replay de assinatura emitida
por um modelo sendo enviada a outro, e o Google aceitou. É evidência anedótica
(não há instrumentação ligando assinatura ↔ modelo de origem), mas é o primeiro
sinal real de que o cache por `tool_call_id` sobrevive à rotação — o cenário que
o `extra_content` sozinho não cobria.

O que **não** foi exercitado ao vivo: cache frio (proxy reiniciado no meio de uma
sessão → `skip_thought_signature_validator`). Reiniciei o proxy às 12:11, mas
junto com o aborto da rodada A, então não sobrou replay órfão. Esse caminho está
coberto só por teste unitário
(`test_assinatura_desconhecida_cai_no_bypass_oficial`).

Depois da instrumentação (§9) a dúvida sobre o replay entre modelos foi resolvida
ao vivo: o request saiu com `x-thought-signature: cache=1` e foi atendido por
`gemini-flash-lite-latest` usando a assinatura que veio do
`gemini-3-flash-preview` — HTTP 200, sem 400.

### 3.6 Streaming SSE e estabilidade de `index`/`id`

O Cline usa `stream: true` em 100% das chamadas. Nenhum
`stream acabou sem finishReason`, nenhuma tool call duplicada, nenhum JSON de
argumentos corrompido em ~65 iterações — o `ToolCallIds` (chave
`(name, arguments, ocorrência)` → `index`/`id` estáveis) segurou o caso do Gemini
repetir o mesmo `functionCall` em dois eventos. A limitação documentada
(argumentos completos em um chunk, sem "digitando") não atrapalhou o agente.

### 3.7 Tradução de tools e schema

`read_files`, `editor`, `run_commands` e `submit_and_exit` foram declarados pelo
Cline com JSON Schema "estilo Zod" — cheio de `$schema`, `additionalProperties`,
`strict`, `title`, `const`. O `GEMINI_UNSUPPORTED_SCHEMA_KEYS` + `_clean_schema`
filtrou tudo: **nenhum `400 Unknown name ... Cannot find field`** em ~70
requests. O agente executou comandos reais e editou arquivos, então
`functionDeclarations` → `toolConfig` → `functionResponse` → `tool_names` fechou
o ciclo corretamente.

### 3.8 Efeito de borda do `x-model-used`: qualidade oscilante

Como a rotação decide **por request**, a mesma sessão de agente foi atendida por
modelos diferentes em iterações consecutivas. Consequência prática: a qualidade
oscilou dentro da mesma tarefa (o `index.html` da rodada A tinha as seções dentro
do `<header>`, sem fechar; o da rodada B/C veio correto). Quem depende de
consistência deve fixar um modelo com lista de 1 item, ou aceitar o trade-off de
disponibilidade.

---

## 4. Problemas encontrados

| # | Severidade | Problema | Evidência | Sugestão |
|---|---|---|---|---|
| P1 | alta (desempenho) | `retryDelay` do corpo do 429 nunca é lido em streaming → espera presa ao `retry_wait` | nenhuma das 12 linhas de 429 trouxe a anotação `(retry-after Ns)`; `app/proxy.py:745` | ler o corpo do 429 com `aread()` antes de descartar (patch na §3.3) |
| P2 | média | `indisponiveis` (404) é por request → re-sonda modelo morto sempre | 3× `404 em gemini-2.5-flash`; `:721` | mover para `State` com timestamp/TTL, como o `cooldown` |
| P3 | média | `cooldown` só é gravado `if rotation` → com 1 modelo nunca há cooldown, só sleep total | `:749` | gravar cooldown sempre; só usar o sleep quando a lista inteira estiver em cooldown |
| P4 | baixa (funcional) | `reasoning_effort` / `thinking` do cliente não é mapeado para `thinkingConfig`; é ignorado em silêncio | `:346-355` só trata temperature/topP/maxOutputTokens/stop | mapear para `generationConfig.thinkingConfig.thinkingBudget` |
| P5 | baixa (observabilidade) | log não tem id de request → impossível correlacionar linhas de requests concorrentes | log mostra `tentativa`, `ok`, `pula` sem contexto | prefixar com `chatcmpl-…` curto |
| P6 | baixa | não há rastro de qual caminho a assinatura usou (`cliente`/`cache`/`bypass`) | §3.5 sem instrumentação | logar `sig=cache`/`sig=bypass` em debug, ou header `x-thought-signature` |
| P7 | baixa | `retry-after` final usa `max()` de todos os 429 do ciclo → pode exagerar a espera pedida ao cliente | `:748` | usar o último valor, não o máximo |
| P8 | informativo | reiniciar o proxy derruba streams em andamento (cliente recebe erro) e zera o cache de assinaturas | reinício das 12:11 abortou a rodada A | documentar como "não reinicie no meio de uma tarefa longa" (já está no README em parte) |

Nenhum desses quebra o uso normal: todos os P1–P8 são degradação de desempenho ou
de diagnóstico, não perda de requisição.


---

## 5. Armadilhas que não são da proxy (mas custaram tempo)

1. **`pkill -f` por padrão de texto mata o agente.** Meu
   `pkill -f 'python -m app --no-tui'` casou com o argv do `cline`, porque o
   prompt (passado como argumento) continha essa string. Resultado: rodada A
   abortada com o site pela metade. Regra prática: matar por PID salvo na hora do
   launch, nunca por substring quando há prompts/flags parecidos no processo.
2. **`cline --id <sessão>` não retoma em modo headless nesta versão (3.0.75).**
   Com `--json` responde `JSON output mode requires a prompt argument or piped
   stdin`; sem `--json` responde `interactive mode requires a TTY`. Retomar
   exige TUI, ou seja: para headless, o caminho é sessão nova + um prompt que
   descreva o estado atual do diretório. Foi o que fez a rodada B fechar em 14
   iterações em vez de refazer tudo.
3. **O agente deixa processos em background.** Ao final de uma rodada, o
   `python3 -m http.server 8099` que o próprio cline subiu para validar ficou
   vivo. Depois disso a porta estava ocupada e meus curls passaram a dar `000` —
   o site estava certo, o bind é que falhava.
4. **`-k proxy` grava configuração persistente** em
   `~/.cline/data/settings/providers.json`: `apiKey: "proxy"`, `baseUrl:
   http://127.0.0.1:8787/v1`, `model: gemini-3-flash-preview` e
   **`lastUsedProvider: openai-compatible`**. Ou seja, o CLI passa a abrir
   apontado para o proxy (era `deepseek`). Efeito colateral a revisar se você não
   quiser isso como padrão.

---

## 6. O que este teste não cobriu

- **Cache frio de assinatura ao vivo** (proxy reiniciado no meio da sessão). Só
  teste unitário.
- **Concorrência real**: as rodadas foram sequenciais (um agente). O `State` é
  compartilhado e o `ThoughtSignatureCache` tem lock, mas não houve duas sessões
  simultâneas disputando rotação/cooldown.
- **Imagens** (`image_url` como `data:` URI): o Cline nunca enviou uma.
- **`max_tokens` baixo**: com `maxOutputTokens` pequeno, o "thinking" do Gemini 3
  consome o orçamento e pode truncar a resposta (`finishReason: MAX_TOKENS` → o
  proxy devolve `length`). Não exercitado.
- **Verificação visual do site**: não há browser nem `node` no Termux, então
  `impeccable shot` não roda. A checagem foi estrutural (HTML válido por parser,
  11 assets em 200, zero token CSS indefinido, zero âncora quebrada).

---

## 7. Recomendações, em ordem de retorno

1. **Ler o corpo do 429 em streaming** (P1). Ataca a causa raiz das esperas
   presas ao fallback, em ~5 linhas. Ganho potencial proporcional à distância
   entre o `retryDelay` do upstream e o seu `retry_wait` (na rodada A o fallback
   era 65 s e travava uma iteração inteira a cada ciclo).
2. **Persistir `indisponiveis` no `State`** (P2), com TTL (ex.: 10 min). Elimina
   sonda repetida a modelo aposentado, que é o erro mais comum com chave antiga.
3. **Cooldown sempre, rotação opcional** (P3): gravar cooldown mesmo com lista de
   1 modelo e só dormir quando *todos* estiverem em cooldown.
4. **Operação**: manter ≥3 modelos vivos na lista, com o mais "folgado" em
   segundo lugar (o primeiro apanha o 429 e o segundo atende na hora). Foi a
   diferença entre 2 min e 3 s por iteração. `retry_wait` pode cair para 15–20 s
   depois do P1.
5. **Diagnóstico**: request id no log + `sig=cache|bypass` (P5/P6). Sem isso,
   investigar thoughtSignature em produção é adivinhação.
6. **`thinkingConfig`** (P4) se você usa `--thinking` no CLI: hoje o esforço de
   raciocínio pedido é silenciosamente descartado.

---

## 8. Anexos

### Configuração usada no teste (temporária, fora do `config.toml`)

```toml
models = ["gemini-3-flash-preview", "gemini-flash-lite-latest", "gemini-3.8-flash",
          "gemini-3.5-flash", "gemini-flash-latest", "gemini-2.5-pro"]
port = 8787
retry_wait = 20.0
max_attempts = 2
```

`CLINE_PROXY_CONFIG` apontava para esse arquivo; a chave veio do `config.toml`
real por leitura, não foi impressa em nenhum momento. O diretório temporário
(que continha a cópia da chave e os logs brutos citados aqui) foi removido ao
final — portanto as contagens deste relatório vêm das amostras coletadas durante
o teste, não de um arquivo preservado.

### Verificação final do artefato

```
index.html 17817B (328 linhas, 253 tags, 0 erro de fechamento)
css 4 arquivos 9324B | js 3 arquivos 1764B | docs 3 arquivos 4729B
11/11 assets HTTP 200 · 0 token CSS indefinido · 0 âncora quebrada · 0 id duplicado
```

### Estado do repositório ao final

`app/proxy.py`, `tests/*`, `README.md` modificados (fix do thoughtSignature, não
commitado) + este relatório como arquivo novo. Nada do teste ficou rodando:
proxy parado, porta 8099 livre.


---

## 9. Correções aplicadas depois deste relatório

Todos os P1–P8 foram corrigidos em `app/proxy.py` (mais README e 11 testes novos:
**57 passing**). O comportamento pedido no P2 foi implementado como "marcou, saiu
da rotação".

| # | Correção | Como ficou |
|---|---|---|
| P1 | corpo do 429 é lido antes de descartar | `await _discard(response)` + `_retry_after(response, _json_or_none(response))`; o `retryDelay` do Google passa a valer |
| P2 | modelo 404 sai da rotação | `State.retirados[modelo] = motivo`; o laço nunca mais o tenta, `/health` mostra em `retired` e `/v1/models` deixa de listá-lo |
| P3 | cooldown sempre + espera proporcional | cooldown é gravado mesmo com 1 modelo; a espera entre rodadas é o que falta para o primeiro liberar (não o `retry_wait` inteiro) |
| P4 | esforço de raciocínio mapeado | `reasoning_effort` / `reasoning.effort` → `generationConfig.thinkingConfig.thinkingBudget` (1024/2048/8192/16384/24576) |
| P5 | log com id do request | toda linha vira `12:34:56 [8 hex] mensagem` |
| P6 | origem da assinatura visível | header `x-thought-signature` (`cache=1;bypass=0;cliente=2`) + linha `thoughtSignature: ...` no log |
| P7 | `retry-after` final é o último pedido | `retry_after = delay` (antes era `max()` da rodada) |
| P8 | reinício no meio de tarefa | documentado no README (cooldown/retirados/cache são de memória) |

### Um problema novo que a correção do P1 revelou

Honrar o `retryDelay` ao pé da letra abriu um caso ruim: o Google devolve
`58578s` (~16 h) quando a cota **diária** acaba. Dormir 16 h com a requisição
aberta é pior que devolver o erro. Por isso entrou o `MAX_WAIT = 120 s`: acima
disso o proxy **não espera**, devolve 429 com o `retry-after` real e deixa o
modelo em cooldown pelo tempo informado (que é o certo: ele só volta no reset).

Também apareceu, ao vivo, que `max_tokens` pequeno + raciocínio ligado devolve
**conteúdo vazio** (o orçamento é consumido pensando) — está documentado nos
limites conhecidos.

### Verificação ao vivo das correções

Config de teste: `["gemini-3-flash-preview", "modelo-que-nao-existe",
"gemini-flash-lite-latest"]`.

```
health: {"models": [...], "retired": {}, "port": 8787}

[1] reasoning_effort=low -> HTTP 200 (gemini-flash-lite-latest)  resposta "ok"
[2] tool call -> 200, assinatura de 396 chars
    replay sem extra_content -> 200, x-thought-signature: cache=1
[3] logo depois:
health.retired = {"modelo-que-nao-existe": "models/modelo-que-nao-existe is not
                  found for API version v1beta ..."}
/v1/models     = só os dois modelos vivos
```

Log do proxy (repare no id por request, no 404 que aparece **uma única vez** e no
`retryDelay` de verdade sendo aplicado):

```
12:45:42 [8b8d82de] 404 em modelo-que-nao-existe: ... -> retirado da rotacao
12:45:42 [8b8d82de] ok gemini-flash-lite-latest
12:45:43 [f81af630] pula gemini-3-flash-preview: cota esgotada por mais 58456s
12:45:44 [818071b7] thoughtSignature: cache=1
```

Nenhuma requisição seguinte gastou uma chamada no modelo inexistente, e nenhuma
dormiu esperando a cota diária voltar.

