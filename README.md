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

## Rotação de modelos

`config.toml` (gerado pela TUI; veja `config.example.toml`):

```toml
models = ["gemini-3.8-flash", "gemini-flash-lite-latest", "gemini-3-flash-preview"]
port = 8787
retry_wait = 65.0
max_attempts = 2
api_key = ""
upstream = "https://generativelanguage.googleapis.com/v1beta"
```

- **Ordem importa**: o primeiro é o preferido. Lista vazia cai no `gemini-3.8-flash`.
- **Nomes envelhecem**: o Gemini aposenta modelos (`gemini-2.5-flash`, por exemplo,
  já responde `404 no longer available`). Use **descobrir modelos pela chave** na TUI
  quando aparecer 404.
- **`retry_wait`**: espera em segundos quando *todos* os modelos retornaram 429.
- **`max_attempts`**: quantas rodadas completas pela lista (2 = cada modelo é tentado
  até 2 vezes por requisição).
- **Um modelo só?** O comportamento volta a ser o sleep simples de 65 s com retry.
- **`api_key`** vazio usa `GEMINI_API_KEY` (do shell ou do `.env`).

### Como o proxy decide (por requisição)

1. Tenta o modelo 1. **200** → devolve ao Cline, fim.
2. **429** → não dorme. Marca o modelo em cooldown (pelo `Retry-After`, se houver) e
   tenta o modelo 2, depois o 3.
3. **404** (modelo aposentado ou fora da conta) → não insiste nesse nome: pula para o
   próximo modelo da lista, imediatamente.
4. **5xx** (`503 high demand`, `500`) → erro transitório do Gemini: pula para o próximo
   modelo, sem esperar. Se todos derem 5xx, devolve o status original com a mensagem.
5. Todas as tentativas da rodada terminaram em 429 → aí sim espera
   `Retry-After` (quando o Gemini informa) ou `retry_wait` e reinicia a rodada.
6. Rodadas esgotadas → só então o proxy devolve **429** ao Cline, com `Retry-After`.
7. Se **todos** os nomes da lista deram 404, devolve **404** com o motivo de cada um
   (não adianta esperar: é só atualizar a lista).

Modelos em cooldown são pulados nas requisições seguintes, então o Cline não queima
uma chamada por requisição em modelo sabidamente esgotado. Outros erros (400, 403)
são devolvidos na hora, com a mensagem original do Gemini.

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
conferir a rotação. Para streaming use `"stream": true`.

## Testes

```bash
python -m pytest -q
```

Cobrem: troca de modelo no 429, 429 final apenas quando tudo esgotou, modelo único
com espera, uso de `Retry-After` só no fallback, tradução de SSE, conversão de
`tool_calls`, persistência do `config.toml` e montagem da TUI. Também cobrem as
falhas do stream (erro no corpo, prompt bloqueado, queda de conexão, stream
truncado), o `index`/id estáveis das tool calls, a rotação por 404/5xx e erro de
rede devolvendo 502 (sem espera).


## Limites conhecidos

- Function calls em streaming saem em **um chunk por chamada** (argumentos completos
  de uma vez), não incremental: o Cline monta a chamada normalmente e executa a
  ferramenta igual; só perde o "digitando" dos argumentos. Cada chamada leva
  `index` e id fixo, e o mesmo `functionCall` repetido no stream sai uma vez só.
- Imagens só como `data:` URI; `image_url` com `http(s)` é ignorada na conversão.
- Parts de "pensamento" (`thought: true`) do Gemini 2.5 são descartados.
- Cooldown de modelo vive só na memória: reiniciar o proxy zera.
- Só `POST /v1/chat/completions` e `GET /v1/models` (sem embeddings/completions).
- Proxy escuta em `127.0.0.1` (loopback); não use `0.0.0.0` sem rede confiável.

## Problemas comuns

| Sintoma | Causa / saída |
|---------|----------------|
| `ERRO: nao subiu na porta 8787 (porta ocupada?)` | outro processo usa a porta: `pkill -f "python -m app"` ou troque a porta na TUI |
| `401 ... Defina GEMINI_API_KEY` | chave ausente: exporte a variável ou preencha na TUI |
| Cline recebe 429 | todos os modelos e tentativas esgotaram — veja o log; aumente `retry_wait`/lista |
| `404 ... no longer available to new users` | modelo aposentado pelo Google: o proxy já pula para o próximo da lista; se todos caírem, use **descobrir modelos pela chave** |
| Cline mostra erro no meio da resposta | é o proxy avisando: veja o log (queda de conexão, prompt bloqueado, timeout de 180 s ou resposta incompleta) |
| `TUI indisponivel` | `pip install textual` ou use o menu de fallback: `python -m app --tui rich` |
| Log cortado no celular | vire o aparelho na horizontal; a TUI se adapta |

## Licença

MIT.
