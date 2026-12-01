#!/data/data/com.termux/files/usr/bin/bash
# Avisa que uma tarefa terminou. Cadeia: termux-notification > ntfy/webhook > arquivo.
# Uso: scripts/notify.sh <titulo> <corpo> [pasta-do-run]
set -u
[ -f "$HOME/.cline-proxy-notify" ] && . "$HOME/.cline-proxy-notify"
TITULO=${1:-Cline}
CORPO=${2:-terminou}
RUN=${3:-}
# ntfy/webhook primeiro: e o caminho que responde rapido (o termux-api pendura
# quando o app Termux:API nao esta instalado)
if [ -n "${NTIFY_URL:-}" ]; then
  if curl -s -m 15 -H "Title: $TITULO" -H "Priority: ${NTIFY_PRIORITY:-default}" \
       -H "Tags: robot" -d "$CORPO" "$NTIFY_URL" >/dev/null 2>&1; then
    echo "$TITULO | $CORPO" >> "$HOME/.cline-notify.log"
    echo "aviso enviado (ntfy)"
    printf '\a'
    exit 0
  fi
fi
if command -v termux-notification >/dev/null 2>&1; then
  if timeout 2 termux-notification --title "$TITULO" --content "$CORPO" --priority high >/dev/null 2>&1; then
    timeout 2 termux-vibrate -d 400 >/dev/null 2>&1 || true
    echo "aviso enviado (android)"
    printf '\a'
    exit 0
  fi
fi
echo "$TITULO | $CORPO" >> "$HOME/.cline-notify.log"
if [ -n "$RUN" ]; then echo "$TITULO | $CORPO" >> "$RUN/AVISO.txt"; fi
echo "aviso apenas local (sem NTIFY_URL e sem app Termux:API)"
printf '\a'
[ "$AVISOU" = 1 ] && echo "aviso enviado: $TITULO" || echo "aviso apenas local (sem app Termux:API e sem NTIFY_URL)"
exit 0
