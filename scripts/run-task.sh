#!/data/data/com.termux/files/usr/bin/bash
# Roda UM arquivo de prompt pelo cline usando o proxy Gemini e avisa no fim.
#
# Uso: scripts/run-task.sh <arquivo.md> [--cwd DIR] [--rounds N] [--model M] [--port P]
# Aviso: termux-notification (se instalado) > NTIFY_URL (ntfy/webhook) > bell + arquivo DONE.
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO" || exit 1

PROMPT=""; CWD="$PWD"; ROUNDS=1
MODEL=${MODEL:-gemini-flash-lite-latest}
PORT=${PORT:-}
while [ $# -gt 0 ]; do
  case "$1" in
    --cwd) CWD=$2; shift 2 ;;
    --rounds) ROUNDS=$2; shift 2 ;;
    --model) MODEL=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    *) PROMPT=$1; shift ;;
  esac
done
if [ ! -f "$PROMPT" ]; then echo "prompt nao encontrado: $PROMPT" >&2; exit 1; fi
CWD=$(cd "$CWD" && pwd) || exit 1

RUN="$REPO/.runs/$(date +%Y%m%d-%H%M%S)-$(basename "$PROMPT" .md)"
mkdir -p "$RUN"
cp "$PROMPT" "$RUN/prompt.md"

if [ -z "$PORT" ]; then
  PORT=8787
  while curl -s -m 1 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; do PORT=$((PORT + 1)); done
fi
CFG="$RUN/proxy.toml"
python scripts/make-config.py "$CFG" "$PORT" >/dev/null || exit 1

PROXY_PID=""
cleanup() {
  if [ -n "$PROXY_PID" ]; then kill "$PROXY_PID" 2>/dev/null; wait "$PROXY_PID" 2>/dev/null; fi
}
trap cleanup EXIT INT TERM
CLINE_PROXY_CONFIG="$CFG" python -m app --no-tui > "$RUN/proxy.log" 2>&1 &
PROXY_PID=$!
OK=0
for _ in $(seq 1 150); do
  if curl -s -m 1 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then OK=1; break; fi
  sleep 0.2
done
if [ "$OK" != 1 ]; then echo "proxy nao subiu na porta $PORT" >&2; exit 1; fi

cline auth openai-compatible -b "http://127.0.0.1:$PORT/v1" -k proxy -m "$MODEL" > "$RUN/auth.log" 2>&1 || true

INICIO=$(date +%s)
: > "$RUN/summary.txt"
for r in $(seq 1 "$ROUNDS"); do
  echo "== rodada $r ==" >> "$RUN/summary.txt"
  cline -P openai-compatible -k proxy -m "$MODEL" -c "$CWD" --json "$(cat "$PROMPT")" > "$RUN/r$r.log" 2>&1
  ITER=$(grep -o 'iteration":[0-9]*' "$RUN/r$r.log" | tail -1 | cut -d: -f2)
  FINISH=$(grep -o '"finishReason": "[a-z]*"' "$RUN/r$r.log" | tail -1)
  echo "iter=${ITER:-?} ${FINISH}" >> "$RUN/summary.txt"
  if [ -d "$CWD/tests" ]; then
    echo "pytest=$(cd "$CWD" && python -m pytest -q 2>&1 | tail -1)" >> "$RUN/summary.txt"
  fi
  echo "diff=$(cd "$CWD" && git diff --stat 2>/dev/null | tail -1)" >> "$RUN/summary.txt"
  echo "proxy: ok=$(grep -c '] ok ' "$RUN/proxy.log") 429=$(grep -c '429 em' "$RUN/proxy.log") 503=$(grep -c 'erro 503' "$RUN/proxy.log") 404=$(grep -c '404 em' "$RUN/proxy.log") retirados=$(grep -c 'retirado da rotacao' "$RUN/proxy.log") pula=$(grep -c 'pula ' "$RUN/proxy.log")" >> "$RUN/summary.txt"
  ABERTOS=$(grep -m1 '^ABERTOS_ALTA_MEDIA' "$CWD/RELATORIO-LOOP.md" 2>/dev/null | cut -d: -f2- | xargs)
  echo "abertos=${ABERTOS:-n/a}" >> "$RUN/summary.txt"
  case "$ABERTOS" in 0) break ;; esac
done
DUR=$(( $(date +%s) - INICIO ))
echo "DONE dur=${DUR}s run=$RUN" >> "$RUN/summary.txt"
touch "$RUN/DONE"

RESUMO=$(grep -E '^(iter|pytest|abertos|DONE)' "$RUN/summary.txt" | tr '\n' ' ')
TITULO="Cline ok: $(basename "$PROMPT" .md) ${DUR}s"
case "$RESUMO" in *"abertos=0"*) TITULO="Cline PRONTO: $(basename "$PROMPT" .md) ${DUR}s" ;; *abertos=*) TITULO="Cline PENDENTE: $(basename "$PROMPT" .md) ${DUR}s" ;; esac
AVISOU=0
if command -v termux-notification >/dev/null 2>&1; then
  # o comando pendura se o app Termux:API nao estiver instalado: sempre com timeout
  if timeout 5 termux-notification --title "$TITULO" --content "$RESUMO" --priority high >/dev/null 2>&1; then
    AVISOU=1
    timeout 3 termux-vibrate -d 400 >/dev/null 2>&1 || true
  fi
fi
if [ "$AVISOU" = 0 ] && [ -n "${NTIFY_URL:-}" ]; then
  curl -s -m 10 -d "$TITULO | $RESUMO" "$NTIFY_URL" >/dev/null 2>&1 && AVISOU=1
fi
if [ "$AVISOU" = 0 ]; then
  # ultimo recurso: aviso em arquivo (o `tail -f` do outro terminal ve)
  echo "$TITULO | $RESUMO" >> "$RUN/AVISO.txt"
fi
printf '\a'
echo "DONE $TITULO"
echo "$RESUMO"
