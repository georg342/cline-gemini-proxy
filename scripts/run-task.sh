#!/data/data/com.termux/files/usr/bin/bash
# Roda UM arquivo de prompt pelo cline usando o proxy Gemini e avisa no fim.
#
# Uso: scripts/run-task.sh <arquivo.md> [--cwd DIR] [--rounds N] [--model M] [--port P] [--validador juiz|agente|off]
# Aviso: termux-notification (se instalado) > NTIFY_URL (ntfy/webhook) > bell + arquivo DONE.
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO" || exit 1
# aviso padrao (ntfy/webhook) em ~/.cline-proxy-notify
[ -f "$HOME/.cline-proxy-notify" ] && . "$HOME/.cline-proxy-notify"

PROMPT=""; CWD="$PWD"; ROUNDS=1
MODEL=${MODEL:-gemini-flash-lite-latest}
PORT=${PORT:-}
VALIDADOR=${VALIDADOR:-juiz}
while [ $# -gt 0 ]; do
  case "$1" in
    --cwd) CWD=$2; shift 2 ;;
    --rounds) ROUNDS=$2; shift 2 ;;
    --model) MODEL=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    --validador) VALIDADOR=$2; shift 2 ;;
    *) PROMPT=$1; shift ;;
  esac
done
if [ ! -f "$PROMPT" ]; then echo "prompt nao encontrado: $PROMPT" >&2; exit 1; fi
CWD=$(cd "$CWD" && pwd) || exit 1

# Dois clines na mesma pasta se atropelam: um desfaz a edicao do outro, os logs
# dos dois se misturam no mesmo arquivo e ambos relatam sucesso. Trava por cwd:
# o segundo run espera o primeiro terminar em vez de rodar junto.
mkdir -p "$REPO/.runs/locks"
HASH_CWD=$(printf '%s' "$CWD" | md5sum | cut -c1-12)
LOCK_CWD="$REPO/.runs/locks/cwd-$HASH_CWD.lock"
exec 8>"$LOCK_CWD"
if ! flock -n 8; then
  echo "[run-task] $CWD ja tem um run ativo; esperando o lock $LOCK_CWD" >&2
  flock 8
fi

RUN="$REPO/.runs/$(date +%Y%m%d-%H%M%S)-$(basename "$PROMPT" .md)"
if ! mkdir "$RUN" 2>/dev/null; then
  RUN="$RUN-$$"  # mesmo segundo, dois runs: nao divide a pasta de log
  mkdir -p "$RUN"
fi
cp "$PROMPT" "$RUN/prompt.md"
# Estado do cline isolado por execucao. Sem --data-dir o run headless grava as
# sessoes no ~/.cline/data compartilhado com o chat interativo, e as duas secoes
# acabam mostrando as mensagens/edicoes uma da outra.
CLINE_DATA="$RUN/cline/data"
mkdir -p "$CLINE_DATA"
printf 'pid=%s\ncwd=%s\nlock=%s\nprompt=%s\n' "$$" "$CWD" "$LOCK_CWD" "$PROMPT" > "$RUN/run.info"

if [ -z "$PORT" ]; then
  PORT=8787
  while curl -s -m 1 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; do PORT=$((PORT + 1)); done
fi

PROXY_PID=""
cleanup() {
  if [ -n "$PROXY_PID" ]; then kill "$PROXY_PID" 2>/dev/null; wait "$PROXY_PID" 2>/dev/null; fi
}
trap cleanup EXIT INT TERM

# Procurar porta livre e depois dar bind nao e atomico: outro run pode pegar a
# mesma porta no meio. Se o NOSSO proxy morrer, sobe na proxima porta em vez de
# seguir falando com o proxy de outra pessoa (que responderia /health feliz).
CFG="$RUN/proxy.toml"
OK=0
for tentativa in 1 2 3 4 5; do
  python scripts/make-config.py "$CFG" "$PORT" >/dev/null || exit 1
  CLINE_PROXY_CONFIG="$CFG" python -m app --no-tui > "$RUN/proxy.log" 2>&1 8>&- &
  PROXY_PID=$!
  for _ in $(seq 1 150); do
    if curl -s -m 1 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && kill -0 "$PROXY_PID" 2>/dev/null; then
      OK=1
      break
    fi
    kill -0 "$PROXY_PID" 2>/dev/null || break
    sleep 0.2
  done
  [ "$OK" = 1 ] && break
  echo "[run-task] porta $PORT indisponivel (tentativa $tentativa); tentando $((PORT + 1))" >&2
  kill "$PROXY_PID" 2>/dev/null
  wait "$PROXY_PID" 2>/dev/null
  PROXY_PID=""
  PORT=$((PORT + 1))
done
if [ "$OK" != 1 ]; then echo "proxy nao subiu em nenhuma porta a partir de $PORT" >&2; exit 1; fi
printf 'porta=%s\n' "$PORT" >> "$RUN/run.info"

# Pool seco nao e detalhe operacional: em 01/12 sete de oito modelos estavam em
# cooldown de 7h45 e a tarefa saiu no modelo mais raso -- a entrega virou padding.
# Melhor abortar agora do que queimar as iteracoes no pior modelo da lista.
livres=$(python -c 'import json, sys, urllib.request as u
h = json.load(u.urlopen("http://127.0.0.1:%s/health" % sys.argv[1], timeout=5))
mortos = set(h.get("retired") or {}) | {k.split(" ")[0] for k in (h.get("keys_in_cooldown") or {})}
print(len(set(h.get("models") or []) - mortos))' "$PORT" 2>/dev/null || echo 0)
if [ "${livres:-0}" -lt 1 ]; then
  echo "[run-task] pool sem chave livre (/health: todos os modelos em cooldown ou retirados); abortando sem rodar" >&2
  exit 1
fi

cline auth openai-compatible -b "http://127.0.0.1:$PORT/v1" -k proxy -m "$MODEL" --data-dir "$CLINE_DATA" > "$RUN/auth.log" 2>&1 || true

INICIO=$(date +%s)
PYTEST_LINHA=""
: > "$RUN/summary.txt"

# Relatorio velho nao vale: um RELATORIO-LOOP.md de run anterior (stub inclusive)
# fazia o proximo run nascer "abertos=0" e parecer pronto sem ter escrito nada.
relatorio_desta_execucao() {
  local arq="$1" inicio="$2" mtime
  [ -f "$arq" ] || return 1
  mtime=$(stat -c %Y "$arq" 2>/dev/null || echo 0)
  [ "$mtime" -ge "$inicio" ]
}

for r in $(seq 1 "$ROUNDS"); do
  echo "== rodada $r ==" >> "$RUN/summary.txt"
  cline -P openai-compatible -k proxy -m "$MODEL" -c "$CWD" --data-dir "$CLINE_DATA" --json "$(cat scripts/style-adhd.txt "$PROMPT")" > "$RUN/r$r.log" 2>&1
  ITER=$(grep -o 'iteration":[0-9]*' "$RUN/r$r.log" | tail -1 | cut -d: -f2)
  FINISH=$(grep -o '"finishReason": "[a-z]*"' "$RUN/r$r.log" | tail -1)
  echo "iter=${ITER:-?} ${FINISH}" >> "$RUN/summary.txt"
  if [ -d "$CWD/tests" ]; then
    PYTEST_LINHA=$(cd "$CWD" && python -m pytest -q 2>&1 | tail -1)
    echo "pytest=$PYTEST_LINHA" >> "$RUN/summary.txt"
  fi
  echo "diff=$(cd "$CWD" && git diff --stat 2>/dev/null | tail -1)" >> "$RUN/summary.txt"
  echo "proxy: ok=$(grep -c '] ok ' "$RUN/proxy.log") 429=$(grep -c '429 em' "$RUN/proxy.log") 503=$(grep -c 'erro 503' "$RUN/proxy.log") 404=$(grep -c '404 em' "$RUN/proxy.log") retirados=$(grep -c 'retirado da rotacao' "$RUN/proxy.log") pula=$(grep -c 'pula ' "$RUN/proxy.log")" >> "$RUN/summary.txt"
  if relatorio_desta_execucao "$CWD/RELATORIO-LOOP.md" "$INICIO"; then
    ABERTOS=$(grep -m1 '^ABERTOS_ALTA_MEDIA' "$CWD/RELATORIO-LOOP.md" | cut -d: -f2- | xargs)
  else
    ABERTOS=""
  fi
  echo "abertos=${ABERTOS:-nao-escrito}" >> "$RUN/summary.txt"
  case "$ABERTOS" in 0) break ;; esac
done
DUR=$(( $(date +%s) - INICIO ))

# Entrega so conta se o disco provar, e a prova nao depende da linguagem da tarefa:
# scripts/check-entrega.sh le minimos:/exige: do prompt, confere sintaxe por
# extensao, exige arquivo escrito nesta execucao e pytest verde quando existe
# tests/. Aqui fica so a prova que precisa do relogio deste run.
# 1) RELATORIO-LOOP.md escrito nesta execucao (agente as vezes relata o que nao
#    escreveu: aconteceu na v2 e na v3);
# 2) o resto em scripts/check-entrega.sh.
PROBLEMAS=""
if ! relatorio_desta_execucao "$CWD/RELATORIO-LOOP.md" "$INICIO"; then
  PROBLEMAS="relatorio=nao-escrito"
fi
ENTREGA=$("$REPO/scripts/check-entrega.sh" "$CWD" "$PROMPT" "$RUN/run.info" "$PYTEST_LINHA")
CHECK=$?
[ "$CHECK" -gt 1 ] && PROBLEMAS="$PROBLEMAS check-entrega=erro($CHECK)"
[ -n "$ENTREGA" ] && PROBLEMAS="$PROBLEMAS $ENTREGA"
PROBLEMAS=${PROBLEMAS# }

# Juiz LLM por ultimo, e so quando as travas mecanicas passaram: ele responde o que
# bytes e sintaxe nao respondem ("o objetivo foi cumprido?"). O veredito SO reprova.
# modo juiz = uma requisicao no proxy; modo agente = um cline inteiro, somente leitura.
if [ -z "$PROBLEMAS" ] && [ "${VALIDADOR:-juiz}" != off ]; then
  JULGAMENTO=$("$REPO/scripts/valida.sh" "$PROMPT" "$CWD" "$PORT" "$RUN" "$VALIDADOR")
  VCHECK=$?
  [ "$VCHECK" -gt 1 ] && PROBLEMAS="validador=erro($VCHECK)"
  [ -n "$JULGAMENTO" ] && PROBLEMAS="$PROBLEMAS $JULGAMENTO"
  PROBLEMAS=${PROBLEMAS# }
  echo "validador=${JULGAMENTO:-PASS}" >> "$RUN/summary.txt"
fi
if [ -n "$PROBLEMAS" ]; then echo "falta=${PROBLEMAS# }" >> "$RUN/summary.txt"; fi
echo "DONE dur=${DUR}s run=$RUN" >> "$RUN/summary.txt"
touch "$RUN/DONE"

RESUMO=$(grep -E '^(iter|pytest|abertos|validador|falta|DONE)' "$RUN/summary.txt" | tr '\n' ' ')
TITULO="Cline ok: $(basename "$PROMPT" .md) ${DUR}s"
case "$RESUMO" in
  *falta=*) TITULO="Cline SEM ENTREGA: $(basename "$PROMPT" .md) ${DUR}s" ;;
  *validador=FAIL*) TITULO="Cline REPROVADO PELO VALIDADOR: $(basename "$PROMPT" .md) ${DUR}s" ;;
  *"abertos=0"*) TITULO="Cline PRONTO: $(basename "$PROMPT" .md) ${DUR}s" ;;
  *abertos=*) TITULO="Cline PENDENTE: $(basename "$PROMPT" .md) ${DUR}s" ;;
esac
"$REPO/scripts/notify.sh" "$TITULO" "$RESUMO" "$RUN"
printf '\a'
echo "DONE $TITULO"
echo "$RESUMO"
[ -z "$PROBLEMAS" ] || exit 1
