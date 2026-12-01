#!/data/data/com.termux/files/usr/bin/bash
# Avisa que uma tarefa terminou. Cadeia: termux-notification > ntfy/webhook > arquivo.
# Uso: scripts/notify.sh <titulo> <corpo> [pasta-do-run]
set -u
[ -f "$HOME/.cline-proxy-notify" ] && . "$HOME/.cline-proxy-notify"
TITULO=${1:-Cline}
CORPO=${2:-terminou}
RUN=${3:-}
AVISOU=0
if command -v termux-notification >/dev/null 2>&1; then
  if timeout 5 termux-notification --title "$TITULO" --content "$CORPO" --priority high >/dev/null 2>&1; then
    AVISOU=1
    timeout 3 termux-vibrate -d 400 >/dev/null 2>&1 || true
  fi
fi
if [ "$AVISOU" = 0 ] && [ -n "${NTIFY_URL:-}" ]; then
  if curl -s -m 15 -H "Title: $TITULO" -H "Priority: ${NTIFY_PRIORITY:-default}" \
       -H "Tags: robot" -d "$CORPO" "$NTIFY_URL" >/dev/null 2>&1; then
    AVISOU=1
  fi
fi
if [ "$AVISOU" = 0 ] && [ -n "$RUN" ]; then
  echo "$TITULO | $CORPO" >> "$RUN/AVISO.txt"
fi
printf '\a'
[ "$AVISOU" = 1 ] && echo "aviso enviado: $TITULO" || echo "aviso apenas local (sem app Termux:API e sem NTIFY_URL)"
exit 0
