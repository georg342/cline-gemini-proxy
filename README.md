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
app/proxy.py        servidor FastAPI/Uvicorn + rotação e retry
app/config.py       leitura/gravação do config.toml
config.example.toml exemplo de configuração
run.sh              atalho: ./run.sh
tests/              pytest: rotação, fallback 429, stream, TUI
```

## Instalação no Termux

```bash
pkg install python git -y
git clone https://github.com/georg342/cline-gemini-proxy.git
cd cline-gemini-proxy
pip install -r requirements.txt
```

Dependências: `fastapi`, `uvicorn`, `httpx`, `textual`.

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

## Rotação de modelos

`config.toml` (gerado pela TUI; veja `config.example.toml`):

```toml
models = ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"]
port = 8787
retry_wait = 65.0
max_attempts = 2
api_key = ""
upstream = "https://generativelanguage.googleapis.com/v1beta"
```

- **Ordem importa**: o primeiro é o preferido. Lista vazia cai em `gemini-2.5-flash`.
- **`retry_wait`**: espera em segundos quando *todos* os modelos retornaram 429.
- **`max_attempts`**: quantas rodadas completas pela lista (2 = cada modelo é tentado
  até 2 vezes por requisição).
- **Um modelo só?** O comportamento volta a ser o sleep simples de 65 s com retry.
- **`api_key`** vazio usa `GEMINI_API_KEY` (do shell ou do `.env`).

### Como o proxy decide (por requisição)

1. Tenta o modelo 1. **200** → devolve ao Cline, fim.
2. **429** → não dorme. Marca o modelo em cooldown (pelo `Retry-After`, se houver) e
   tenta o modelo 2, depois o 3.
3. Todas as tentativas da rodada terminaram em 429 → aí sim espera
   `Retry-After` (quando o Gemini informa) ou `retry_wait` e reinicia a rodada.
4. Rodadas esgotadas → só então o proxy devolve **429** ao Cline, com `Retry-After`.

Modelos em cooldown são pulados nas requisições seguintes, então o Cline não queima
uma chamada por requisição em modelo sabidamente esgotado. Erros que não são 429
(400, 403, 404) são devolvidos na hora, com a mensagem original do Gemini.

### Cline configuração global (uma vez, vale para qualquer pasta)

No Cline (VS Code: engrenagem → **API Configuration**):

| Campo | Valor |
|-------|-------|
| API Provider | `OpenAI Compatible` |
| Base URL | `http://127.0.0.1:8787/v1` (ou a porta que você configurou) |
| API Key | qualquer coisa, ex.: `proxy` (a chave real fica no proxy) |
| Model ID | `gemini-2.5-flash` (o proxy ignora e usa a lista dele) |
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
`tool_calls`, persistência do `config.toml` e montagem da TUI.


## Limites conhecidos

- Function calls em streaming saem em **um chunk por chamada** (argumentos completos
  de uma vez), não incremental: o Cline monta a chamada normalmente, só perde o
  "digitando" dos argumentos.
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
| `TUI indisponivel` | `pip install textual` (ou rode `python -m app --no-tui`) |
| Log cortado no celular | vire o aparelho na horizontal; a TUI se adapta |

## Licença

MIT.
