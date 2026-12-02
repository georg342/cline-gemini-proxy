# cline-gemini-proxy

Proxy local (OpenAI-compatible) entre o **Cline** e a **API do Gemini**, com TUI no
terminal. Resolve dois problemas práticos no Termux:

1. **Erro 429 (cota do modelo)** — em vez de dormir 65 s no primeiro 429, o proxy
   troca para o próximo modelo da sua lista e só espera quando **todos** estouraram.
2. **Ociosidade** — um modelo esgotado não trava o trabalho: a rotação mantém a
   requisição andando enquanto houver modelo ou tentativa disponível.

O Cline fala com `http://127.0.0.1:8787/v1`; o proxy fala com o Gemini usando a sua
chave real, que nunca sai da máquina.

## Estrutura

```
app/__main__.py     abre a TUI (python -m app)
app/tui.py          interface Textual (layout vertical, tela de celular)
app/fallback_tui.py TUI de fallback: rich + prompt_toolkit (menu numerado)
app/discovery.py    descobre os modelos que a chave enxerga (modo automatico)
app/proxy.py        servidor FastAPI/Uvicorn + rotação e retry
app/config.py       leitura/gravação do config.toml
config.example.toml exemplo de configuração
run.sh              atalho: ./run.sh
tests/              pytest: rotação, fallback 429, stream, TUIs
```

## Instalação no Termux

```bash
pkg install python git -y
git clone https://github.com/georg342/cline-gemini-proxy.git
cd cline-gemini-proxy
pip install -r requirements.txt
```

Dependências: `fastapi`, `uvicorn`, `httpx`, `textual` (TUI principal), `rich` e
`prompt_toolkit` (TUI de fallback).

Chave da API (escolha **uma** opção):

```bash
cp .env.example .env      # e edite o .env
# ou
export GEMINI_API_KEY="sua-chave"
# ou informe a chave direto na TUI (fica no config.toml)
```

## Rodar a TUI

```bash
cd cline-gemini-proxy
python -m app        # ou ./run.sh
```

A TUI abre com quatro blocos, de cima para baixo (pensada para tela estreita):

| Bloco | O que faz |
|-------|-----------|
| Status | `LIGADO`/`parado`, porta, quantidade de modelos |
| Iniciar / Parar | sobe ou derruba o uvicorn (thread separada, a TUI continua viva) |
| Modelos | campo + `+` adiciona, lista, `Subir`/`Descer`/`Remover` |
| Ajustes | porta, espera final (s), tentativas por modelo, API key |
| Log | requisições, 429, trocas de modelo e esperas em tempo real |

Atalhos: `i` iniciar, `p` parar, `s` salvar, `q` sair (o proxy é derrubado ao sair).
`Enter` no campo de modelo também adiciona. Cada mudança de modelo grava o
`config.toml` na hora; um 429 aparece no log como
`429 em gemini-2.5-flash -> proximo modelo`.

### TUI de fallback (rich + prompt_toolkit)

Se o Textual não roda no seu terminal (ou se você quiser algo mais leve), use o
menu numerado:

```bash
python -m app --tui rich
```

Ele usa os mesmos `config.toml` e o mesmo proxy; só muda a cara. Se o Textual
estiver ausente, o `python -m app` cai nesse menu automaticamente.

```
1 iniciar  2 parar  3 status
4 modelos  5 config  6 log  7 salvar  0 sair
```

No menu **4 modelos** os comandos são:

| Comando | Efeito |
|---------|--------|
| `a gemini-2.0-flash` | adiciona no fim da lista |
| `r 2` | remove o modelo da posição 2 |
| `u 2` | sobe o modelo da posição 2 |
| `d 1` | desce o modelo da posição 1 |
| `Enter` (vazio) | volta ao menu |

O `prompt_toolkit` completa os nomes de modelo conhecidos com `Tab`, e o log do
proxy continua aparecendo na tela enquanto ele roda.

## Modo automático (descobrir modelos pela chave)

Só tem a chave do Gemini? O app lista sozinho o que ela pode usar e você marca o
que quer — não precisa digitar nome de modelo.

**TUI Textual**

1. Cole a chave no campo **API key**.
2. Toque em **Descobrir modelos pela chave** (ou tecle `d`).
3. Abre um checklist com **todos** os modelos que a chave enxerga (só os que
   suportam `generateContent`). Já vem marcado o que está na sua rotação atual.
4. `Espaço` marca/desmarca, `Enter`/**Aplicar** confirma, `Esc`/**Cancelar** descarta.
5. A lista marcada vira a ordem de rotação e é salva no `config.toml` na hora.

**TUI de fallback (rich)**

Menu **8 descobrir modelos pela chave** → informe a chave (Enter usa a atual) →
a tabela numerada aparece → digite `1,3,5`, ou `todos`, ou Enter para cancelar.

Detalhes:

- A ordem vem da API; use `Subir`/`Descer` (ou `u`/`d` no fallback) para deixar o
  modelo mais rápido primeiro.
- Descobrir com uma chave nova **salva a chave** se ainda não havia uma configurada.
- Chave recusada mostra `chave invalida ou sem permissao ao listar modelos` e não
  muda nada.
- A chamada é `GET {upstream}/models?pageSize=1000` com header `x-goog-api-key`.


## Rodando o cline headless (armadilhas)

Ao usar o `cline` CLI em modo `--json` ou automação via Termux, atente-se a:

- **pkill e falsos positivos**: O `pkill -f` por padrão busca o texto no comando inteiro. Se o seu prompt contiver a string de um processo (ex: "corrija o script run.sh"), o `pkill` pode matar o próprio agente Cline. Use IDs de processo ou filtros mais específicos.
- **Retomada de sessão (`--id`)**: O Cline CLI não retoma sessões (`--id <session>`) sem um TTY (terminal interativo) nesta versão. Em scripts puramente headless, você deve iniciar uma sessão nova ou garantir que o ambiente emule um terminal.
- **Processos órfãos**: O agente pode deixar processos em background se for interrompido abruptamente (ex: `SIGKILL`). Verifique o `ps` periodicamente.
- **Persistência de chave (`-k`)**: Usar `-k <chave>` no CLI grava o `lastUsedProvider` no `providers.json` do Cline, o que pode sobrescrever configurações globais indesejadamente.
- **Estado compartilhado (`--data-dir`)**: sem `--data-dir`, toda sessão headless grava em `~/.cline/data/sessions`, o mesmo diretório do chat interativo — e as seções passam a mostrar as mensagens, pensamentos e edições umas das outras. `scripts/run-task.sh` isola cada execução em `.runs/<run>/cline/data`.
- **Dois agentes na mesma pasta**: dois `cline` rodando no mesmo `cwd` desfazem a edição um do outro, misturam os logs no mesmo arquivo e os dois relatam sucesso. `scripts/run-task.sh` trava por `cwd` (`.runs/locks/cwd-<hash>.lock`, `flock`); `scripts/queue.sh` só aceita uma instância (`.runs/.queue.lock`) e reserva o prompt em `tasks/running/` antes de rodar.
- **Prova de entrega, não resumo**: o agente relata arquivo que não escreveu (aconteceu na v2 e na v3) e `submit_and_exit` é auto-declaração, não verificação. `scripts/run-task.sh` só marca `PRONTO` quando `scripts/check-entrega.sh` prova no disco — e a prova vale para qualquer tipo de arquivo (.py, .sql, .css, .md):
  - `minimos: app.py=800 css/*.css=1500` — bytes **sem espaço**; enchente de espaço/tab não paga a conta (a v3 passou com 14567 bytes e 524 úteis);
  - `exige: schema.sql=CREATE_TABLE:5` — mínimo de ocorrências de um padrão no arquivo (pega padding feito de texto repetido);
  - sintaxe de todo arquivo declarado, pela extensão: `.py` (`compile()`), `.js` (`node --check`), `.json` (`json.tool`), `.sh` (`bash -n`), `.toml` (`tomllib`);
  - algum arquivo do `cwd` mais novo que o `run.info` — quem só escreveu o relatório não entregou;
  - `pytest` verde quando existe `tests/` no `cwd`;
  - `RELATORIO-LOOP.md` escrito **nesta** execução.
  Fora disso a notificação vem como `Cline SEM ENTREGA` e a tarefa cai em `tasks/failed/`. O checker roda sozinho: `scripts/check-entrega.sh <cwd> <prompt> <run.info> [linha-do-pytest]`.
- **Pool seco**: antes de rodar, `run-task.sh` lê `/health` e aborta se todos os modelos estão em cooldown ou retirados. Rodar no modelo mais raso da lista foi o que produziu o padding da v3 (7 de 8 modelos em cooldown de 7h45).
- **Juiz validador (ligado por padrão)**: trava mecânica mede volume, sintaxe e escrita — não responde "o pedido foi feito". Depois das travas, `scripts/valida.sh` monta um dossiê (objetivo original + medidas no disco + `RELATORIO-LOOP.md` do autor marcado **SUSPEITO**) e exige um veredito `VEREDITO: PASS|FAIL` com `FALTANDO: n`:
  - `--validador juiz` (padrão) — **uma** requisição no proxy, sem iteração, ~10 s;
  - `--validador agente` — um segundo `cline` somente leitura (`--data-dir` isolado); reprova se ele escrever ou editar qualquer arquivo fora do `VEREDITO.md`;
  - `--validador off` — desliga.
  O veredito **só reprova**: nunca aprova o que as travas mecânicas reprovaram, e falha do validador (`sem-resposta`, `sem-veredito`) também reprova. Título da notificação vira `Cline REPROVADO PELO VALIDADOR` e a tarefa cai em `tasks/failed/`. Custo: no modo juiz, uma chamada; no modo agente, um run inteiro.
- **Escrita por shell**: o prompt leva `scripts/style-adhd.txt`, que proíbe heredoc/`cat >`/`touch` e manda usar a ferramenta `editor` (read-before-write). Foi assim que a v3 criou 7 arquivos vazios sem nenhum erro visível.
- **Browser de verdade na entrega**: entrega com `index.html` também passa pelo Chromium (Alpine + proot-distro), porque grepar HTML não prova que a página abre. `scripts/browser-check.sh <cwd>` roda `audita.mjs` dentro do container, abre `file://<cwd>/index.html` e reprova com `browser=sem-css`, `browser=sem-titulo`, `browser=h1=`, `browser=ref-morto(...)`, `browser=erro-js(...)` ou `browser=indisponivel` quando o browser não sobe. É code mode: um script, N páginas, zero chamada de modelo. Desligar numa emergência: `SEM_BROWSER=1`.

## Rotação de modelos

`config.toml` (gerado pela TUI; veja `config.example.toml`):

```toml
models = ["gemini-3.8-flash", "gemini-flash-lite-latest", "gemini-3-flash-preview"]
port = 8787
retry_wait = 65.0
max_attempts = 2
api_key = ""
api_keys = []
upstream = "https://generativelanguage.googleapis.com/v1beta"
```

- **Ordem importa**: o primeiro é o preferido. Lista vazia cai no `gemini-3.8-flash`.
- **Nomes envelhecem**: o Gemini aposenta modelos (`gemini-2.5-flash`, por exemplo,
  já responde `404 no longer available`). Um 404 **retira o modelo da rotação** até o
  proxy reiniciar: ele aparece em `retired` no `/health` e sai do `/v1/models`.
  Use **descobrir modelos pela chave** na TUI quando aparecer 404.
- **`retry_wait`**: espera em segundos quando *todos* os modelos retornaram 429 sem
  informar `retryDelay`. É o piso, não a regra: o atraso pedido pelo Google manda.
- **`max_attempts`**: quantas rodadas completas pela lista (2 = cada modelo é tentado
  até 2 vezes por requisição).
- **Um modelo só?** Funciona igual: o modelo entra em cooldown e a próxima requisição
  espera apenas o que falta para ele liberar (não um `retry_wait` inteiro).
- **`api_key`** vazio usa `GEMINI_API_KEY` (do shell ou do `.env`).

### Várias chaves (multi-chave)

Para rodar com mais de uma chave do Gemini, liste todas em `api_keys`:

```toml
api_keys = ["chave-da-conta-1", "chave-da-conta-2"]
```

Ou no shell, separadas por vírgula: `GEMINI_API_KEYS="chave-1,chave-2"`.

Ordem de leitura: `api_keys` do `config.toml`, depois `GEMINI_API_KEYS`, depois
`api_key`, depois `GEMINI_API_KEY`. Duplicadas são descartadas.

Como o proxy usa:

1. **429 em uma chave** → aquela chave sai por `retryDelay` segundos para aquele modelo
   e a **próxima chave** é tentada na mesma requisição, sem dormir.
2. **401/403 em uma chave** → a chave é marcada como inválida até o proxy reiniciar.
   Se todas as chaves forem recusadas, o cliente recebe **401** com a mensagem do Gemini.
3. **404 / 400 / 5xx** → mesmo comportamento de antes, independente da chave.
4. O log identifica a chave por **posição** (`chave #1`, `chave #2`), nunca pelo valor.
5. `/health` mostra `keys_cooldown` com a chave mascarada e `keys` só com prefixo/sufixo.

### Como o proxy decide (por requisição)

1. Tenta o modelo 1. **200** → devolve ao Cline, fim.
2. **429** → não dorme. Lê o `retryDelay` do corpo (é o único lugar onde ele aparece
   em streaming; o header `Retry-After` quase nunca vem), marca o modelo em cooldown
   por esse tempo e tenta o modelo 2, depois o 3.
3. **404** (modelo aposentado ou fora da conta) → retira o modelo da rotação e pula
   para o próximo, imediatamente. Nenhuma requisição seguinte tenta o nome morto.
4. **5xx** (`503 high demand`, `500`) → erro transitório do Gemini: pula para o próximo
   modelo, sem esperar. Se todos derem 5xx, devolve o status original com a mensagem.
5. Todos os modelos da rodada ficaram em 429/cooldown → espera o que falta para o
   primeiro liberar (limitado a 120 s) e reinicia a rodada.
6. Rodadas esgotadas → só então o proxy devolve **429** ao Cline, com `retry-after`
   do **último** pedido do Google (o valor mais recente, não o maior da rodada).
7. Se **todos** os nomes da lista deram 404, devolve **404** com o motivo de cada um
   (não adianta esperar: é só atualizar a lista).

Modelos em cooldown são pulados nas requisições seguintes, então o Cline não queima
uma chamada por requisição em modelo sabidamente esgotado. Outros erros (400, 403)
são devolvidos na hora, com a mensagem original do Gemini.

**Cota diária**: quando o `retryDelay` passa de 120 s (`MAX_WAIT`), o proxy não segura
a requisição dormindo — devolve 429 com o `retry-after` real e deixa o modelo em
cooldown pelo tempo informado. Na prática é o caso de "cota do dia acabou": o log
mostra algo como `429 em gemini-3-flash-preview (retry-after 58578s)`.

A espera de `retry_wait` só acontece quando houve **429**; erro de rede (sem conexão)
devolve **502** com a mensagem — nunca um 429 falso de "cota esgotada".

### Quando algo dá errado (nada fica em silêncio)

O proxy nunca fecha um stream fingindo que deu tudo certo. Se algo falhar, o
cliente recebe um evento de erro e o log da TUI mostra o motivo:

```
data: {"error": {"message": "gemini-3.8-flash: ...", "type": "upstream_error", "code": 502}}
data: [DONE]
```

| Situação | O que o cliente recebe |
|----------|------------------------|
| Gemini responde HTTP 200 com `{"error": ...}` dentro do SSE | evento de erro com a mensagem original |
| prompt bloqueado (`promptFeedback.blockReason`, ex.: `SAFETY`) | evento de erro com o motivo |
| conexão cai no meio do stream | evento de erro `conexao com o Gemini caiu no meio do stream` |
| 180 s sem nenhum dado do Gemini (conexão morta) | evento de erro por timeout de leitura |
| stream acaba sem `finishReason` | evento de erro `resposta incompleta` — nunca um `stop` falso |
| resposta normal sem `candidates` (sem stream) | HTTP 502 com o motivo |
| modelo com `503 high demand` / `500` | pula para o próximo da lista; se todos falharem, o status original |
| sem conexão com o Gemini | HTTP 502 `erro de rede em <modelo>: ...` (sem esperar `retry_wait`) |

O timeout de leitura do stream é próprio (`STREAM_READ_TIMEOUT = 180` s em
`app/proxy.py`); chamadas sem stream seguem com os 900 s do cliente HTTP.

### Configurar e testar os modelos do Gemini

**1. Descobrir quais modelos a sua chave enxerga** (direto no Gemini, sem proxy):

```bash
export GEMINI_API_KEY="sua-chave"
curl -s "https://generativelanguage.googleapis.com/v1beta/models" \
  -H "x-goog-api-key: $GEMINI_API_KEY" \
  | grep -o '"name": "models/[^"]*"'
```

Copie os nomes sem o prefixo `models/` (ex.: `gemini-3.8-flash`). É esse nome que
vai na lista de rotação.

**2. Testar um modelo isolado** antes de colocar na lista:

```bash
curl -s "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent" \
  -H "x-goog-api-key: $GEMINI_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"contents":[{"role":"user","parts":[{"text":"responda apenas: ok"}]}]}' \
  | python -m json.tool | head -20
```

`200` com texto = modelo ok. `429` = cota estourada (veja o campo `retryDelay`).
`404` = nome errado, modelo **aposentado** (a mensagem diz qual usar) ou fora da
sua conta/região.

**3. Configurar a rotação** (TUI ou `config.toml`):

- TUI: menu **4 modelos** → `a gemini-3.8-flash`, `a gemini-flash-lite-latest`,
  `a gemini-3-flash-preview`; use `u`/`d` para ordenar (o primeiro é o preferido).
- Ou edite `config.toml`:

```toml
models = ["gemini-3.8-flash", "gemini-flash-lite-latest", "gemini-3-flash-preview"]
```

**4. Testar pelo proxy** (o caminho que o Cline usa):

```bash
curl -s -i http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"diga oi em uma palavra"}]}' \
  | grep -i 'x-model-used\|content'
```

- `x-model-used` mostra qual modelo atendeu de fato.
- Rotação: esgote a cota do primeiro modelo (chamadas repetidas) e olhe o log:
  `429 em gemini-3.8-flash -> proximo modelo` seguido de `ok gemini-flash-lite-latest`.
- Modelo aposentado: ponha um nome morto (`gemini-2.0-flash`) como primeiro e use um
  nome válido depois — o log mostra `404 em gemini-2.0-flash: ... -> proximo modelo`
  e a resposta chega com `x-model-used` do modelo válido.
- Fallback final: com `max_attempts = 1` e `retry_wait = 5` o log mostra
  `todos os modelos esgotados (...); aguardando 5s`, e o Cline só recebe `429` no fim.

**5. Testar streaming** (como o Cline usa):

```bash
curl -sN http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"stream":true,"messages":[{"role":"user","content":"conte ate 3"}]}'
```

Sai uma sequência `data: {..."delta"...}` e termina em `data: [DONE]`.

**6. Cotas**: cada modelo tem cota própria por minuto/dia. Por isso a lista precisa
de modelos **diferentes** (o `clean()` remove duplicados). Se a cota diária de todos
acabou, só resta esperar o reset — aí sim o proxy devolve 429 com `Retry-After`.

### Cline configuração global (uma vez, vale para qualquer pasta)

No Cline (VS Code: engrenagem → **API Configuration**):

| Campo | Valor |
|-------|-------|
| API Provider | `OpenAI Compatible` |
| Base URL | `http://127.0.0.1:8787/v1` (ou a porta que você configurou) |
| API Key | qualquer coisa, ex.: `proxy` (a chave real fica no proxy) |
| Model ID | `gemini-3.8-flash` (o proxy ignora e usa a lista dele) |
| Supports Images | marque se quiser enviar imagens |

Essa configuração é **global** do Cline (fica no armazenamento global da extensão;
no Cline CLI, em `~/.cline/`). Ou seja: **você não precisa abrir o Cline dentro da
pasta do proxy**. O proxy só precisa estar rodando em `127.0.0.1` — pode estar
ligado em outro terminal Termux, em outra pasta, ou headless.

### Cline CLI (`cline`) no Termux

O CLI guarda o provider em `~/.cline/data/settings/providers.json`
(`lastUsedProvider`), **não** por pasta. Se o `cline` continuar abrindo com outro
provider (deepseek, gemini direto etc.), é esse arquivo: o último `auth` ganhou.
Aponte o CLI para o proxy uma vez:

```bash
cline auth openai-compatible \
  -b http://127.0.0.1:8787/v1 \
  -k proxy \
  -m gemini-3.8-flash
```

Saída esperada: `Provider configured: openai-compatible (gemini-3.8-flash)`.
Trocar de provider de novo (ex.: voltar para `gemini`) é só `cline auth -p gemini`.
O `-P/--provider` numa execução isolada também funciona sem gravar nada:
`cline -P openai-compatible -m gemini-3.8-flash "tarefa"`.

O proxy escuta só em loopback (`127.0.0.1`), então nada fica exposto na rede.

## Sem TUI (headless)

```bash
python -m app --no-tui          # usa o config.toml
python -m app --no-tui --port 9000
# em background:
nohup python -m app --no-tui > proxy.log 2>&1 &
```

Útil para deixar o proxy de pé e abrir a TUI só quando quiser mexer na config.

## Testar sem o Cline

```bash
curl -s http://127.0.0.1:8787/health
curl -s http://127.0.0.1:8787/v1/models
curl -s http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"x","messages":[{"role":"user","content":"diga oi"}]}'
```

Resposta inclui o header `x-model-used` mostrando qual modelo atendeu — ótimo para
conferir a rotação. Para streaming use `"stream": true`. Já `x-thought-signature`
(`cache=1`, `bypass=1`, `cliente=1`) diz de onde veio a assinatura de pensamento de
cada tool call reenviada no histórico. `/health` lista os modelos e mostra em
`retired` os que responderam 404 (e que saíram da rotação).

## Testes

```bash
python -m pytest -q
```

Cobrem: troca de modelo no 429, 429 final apenas quando tudo esgotou, modelo único
com espera, uso de `Retry-After` só no fallback, tradução de SSE, conversão de
`tool_calls`, persistência do `config.toml` e montagem da TUI. Também cobrem as
falhas do stream (erro no corpo, prompt bloqueado, queda de conexão, stream
truncado), o `index`/id estáveis das tool calls, a rotação por 404/5xx e erro de
rede devolvendo 502 (sem espera), e a preservação da `thoughtSignature` (cache por
`tool_call_id`, reinjeção no request seguinte e bypass oficial quando o id sumiu).


## Limites conhecidos

- Function calls em streaming saem em **um chunk por chamada** (argumentos completos
  de uma vez), não incremental: o Cline monta a chamada normalmente e executa a
  ferramenta igual; só perde o "digitando" dos argumentos. Cada chamada leva
  `index` e id fixo, e o mesmo `functionCall` repetido no stream sai uma vez só.
- Imagens só como `data:` URI; `image_url` com `http(s)` é ignorada na conversão.
- `reasoning_effort` / `reasoning.effort` viram `generationConfig.thinkingConfig`
  (`minimal`=1024, `low`=2048, `medium`=8192, `high`=16384, `xhigh`=24576 tokens).
  `enabled: false` **não** manda orçamento zero: desligar raciocínio é recusado por
  alguns modelos, então o proxy simplesmente não manda nada.
- Com raciocínio ligado, o `max_tokens` inclui os tokens de pensamento: um
  `max_tokens` pequeno volta **vazio** (o modelo gastou tudo pensando). Se precisar
  de respostas curtas e determinísticas, não mande esforço de raciocínio.
- Parts de "pensamento" (`thought: true`) do Gemini 2.5 são descartados do texto.
  A `thoughtSignature` das function calls **é preservada**: o proxy guarda a
  assinatura em memória, indexada pelo `tool_call_id` que ele mesmo gera, e
  reinjeta na `functionCall` quando a chamada volta no histórico — o formato
  OpenAI não tem esse campo, então sem isso o Gemini 3 responderia
  `400 Function call is missing a thought_signature in functionCall parts`.
  Se o id não estiver no cache (proxy reiniciado, outro processo), a chamada sai
  com `skip_thought_signature_validator`, o bypass oficial do Google.
  O header `x-thought-signature` (ex.: `cache=1;bypass=0`) mostra de onde veio cada
  assinatura no request, e o log repete isso na linha `thoughtSignature: ...`.
- Cooldown, modelos retirados (404) e cache de assinaturas vivem só na memória:
  reiniciar o proxy zera os três (o cooldown volta cheio; o modelo morto é sondado
  de novo; as assinaturas caem no bypass).
- Cada linha do log começa com `[id]` do request (8 hex), para correlacionar
  `tentativa`/`429`/`404`/`ok` de requisições concorrentes.
- Só `POST /v1/chat/completions`, `GET /v1/models` e `GET /health`
  (sem embeddings/completions).
- Proxy escuta em `127.0.0.1` (loopback); não use `0.0.0.0` sem rede confiável.

## Problemas comuns

| Sintoma | Causa / saída |
|---------|----------------|
| `ERRO: nao subiu na porta 8787 (porta ocupada?)` | outro processo usa a porta: `pkill -f "python -m app"` ou troque a porta na TUI |
| `401 ... Defina GEMINI_API_KEY` | chave ausente: exporte a variável ou preencha na TUI |
| Cline recebe 429 | todos os modelos e tentativas esgotaram — veja o log; aumente `retry_wait`/lista |
| `429 ... (retry-after 58578s)` no log | cota **diária** estourada naquele modelo: ele fica fora até o reset; ponha outro modelo na lista |
| `404 ... no longer available to new users` | modelo aposentado: sai da rotação na hora e aparece em `retired` no `/health`; se sobrar nenhum vivo, use **descobrir modelos pela chave** |
| resposta vazia com `finish_reason: length` | `max_tokens` pequeno consumido pelo raciocínio: aumente `max_tokens` ou não peça esforço |
| Cline mostra erro no meio da resposta | é o proxy avisando: veja o log (queda de conexão, prompt bloqueado, timeout de 180 s ou resposta incompleta) |
| `400 Function call is missing a thought_signature` | o cliente inventou o `tool_call_id` ou o proxy reiniciou no meio da conversa: o cache em memória perdeu a assinatura e o bypass não cobriu a chamada — reinicie a tarefa no Cline |
| `TUI indisponivel` | `pip install textual` ou use o menu de fallback: `python -m app --tui rich` |
| Log cortado no celular | vire o aparelho na horizontal; a TUI se adapta |

## Licença

MIT.
