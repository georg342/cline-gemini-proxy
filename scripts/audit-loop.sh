#!/data/data/com.termux/files/usr/bin/bash
# Roda o ciclo de auditoria pelo proxy, sem polling manual no chat.
# Uso: scripts/audit-loop.sh <rodadas> [arquivo-do-delta-do-prompt]
# Requer o proxy no ar em 127.0.0.1:8787.
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO" || exit 1
RODADAS=${1:-3}
DELTA=${2:-}
OUT=${AUDIT_OUT:-$HOME/.audit}
mkdir -p "$OUT"
: > "$OUT/summary.txt"

for i in $(seq 1 "$RODADAS"); do
  echo "== rodada $i ==" >> "$OUT/summary.txt"
  cat scripts/prompt-base.txt > "$OUT/prompt.txt"
  [ -n "$DELTA" ] && cat "$DELTA" >> "$OUT/prompt.txt"
  timeout 2400 cline -P openai-compatible -k proxy -m gemini-flash-lite-latest -c "$REPO" --json "$(cat "$OUT/prompt.txt")" > "$OUT/r$i.log" 2>&1
  ITER=$(grep -o 'iteration":[0-9]*' "$OUT/r$i.log" | tail -1 | cut -d: -f2)
  FINISH=$(grep -o '"finishReason": "[a-z]*"' "$OUT/r$i.log" | tail -1)
  echo "iter=${ITER:-?} ${FINISH}" >> "$OUT/summary.txt"
  echo "pytest=$(python -m pytest -q 2>&1 | tail -1)" >> "$OUT/summary.txt"
  echo "diff=$(git diff --stat | tail -1)" >> "$OUT/summary.txt"
  if [ -n "${PROXY_LOG:-}" ] && [ -f "$PROXY_LOG" ]; then
    echo "proxy: ok=$(grep -c '] ok ' "$PROXY_LOG") 429=$(grep -c '429 em' "$PROXY_LOG") 503=$(grep -c 'erro 503' "$PROXY_LOG") 404=$(grep -c '404 em' "$PROXY_LOG") retirados=$(grep -c 'retirado da rotacao' "$PROXY_LOG") pula=$(grep -c 'pula ' "$PROXY_LOG")" >> "$OUT/summary.txt"
  fi
  ABERTOS=$(grep -m1 '^ABERTOS_ALTA_MEDIA' RELATORIO-LOOP.md 2>/dev/null | cut -d: -f2- | xargs)
  echo "abertos=${ABERTOS:-SEM_RELATORIO}" >> "$OUT/summary.txt"
  case "$ABERTOS" in 0) break ;; esac
done
echo FIM >> "$OUT/summary.txt"
