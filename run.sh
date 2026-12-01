#!/data/data/com.termux/files/usr/bin/bash
# Abre a TUI do cline-gemini-proxy. Funciona de qualquer pasta.
set -euo pipefail
cd "$(dirname "$0")"
exec python -m app "$@"
