#!/data/data/com.termux/files/usr/bin/bash
# Checagem de browser de verdade (Chromium do Alpine) para entrega com index.html.
# Code mode: um script roda todas as paginas e devolve JSON; nao ha chamada de modelo
# no meio. Usa /root/puppeteer-mcp/scripts/audita.mjs via proot-distro.
#
# Uso: browser-check.sh <cwd>
# Saida: tokens de problema separados por espaco (vazio = ok). Exit 0/1/2.
# Env: AUDITA_JSON=<json> usa o JSON dado em vez de abrir o browser (teste).
set -u
CWD=$1
CONTAINER_ROOT=/data/data/com.termux/files/usr/var/lib/proot-distro/containers/alpine/rootfs
AUDITA="$CONTAINER_ROOT/root/puppeteer-mcp/scripts/audita.mjs"
JSON=${AUDITA_JSON:-}

if [ -z "$JSON" ]; then
  if [ ! -f "$AUDITA" ]; then
    echo "browser=indisponivel(sem-audita.mjs)"
    exit 1
  fi
  case $CWD in
    /data/data/com.termux/*) ;;
    *) echo "browser=indisponivel(cwd-fora-do-bind:$CWD)"; exit 1 ;;
  esac
  JSON=$(timeout 120 proot-distro login alpine -- /usr/bin/node /root/puppeteer-mcp/scripts/audita.mjs \
    "{\"urls\":[\"file://$CWD/index.html\"]}" 2>/dev/null)
  case "${JSON:-}" in
    \[*) ;;
    *) echo "browser=indisponivel(sem-json)"; exit 1 ;;
  esac
fi

python - "$JSON" <<'PY'
import json, sys

dados = json.loads(sys.argv[1])
problemas = []
for r in dados:
    nome = (r.get("url") or "?").rstrip("/").split("/")[-2]
    if not r.get("ok"):
        problemas.append(f"browser=erro({nome}:{str(r.get('erro'))[:80]})")
        continue
    if not (r.get("titulo") or "").strip():
        problemas.append(f"browser=sem-titulo({nome})")
    if r.get("h1") != 1:
        problemas.append(f"browser=h1={r.get('h1')}({nome})")
    if not r.get("css"):
        problemas.append(f"browser=sem-css({nome})")
    for arquivo in (r.get("css_faltando") or []) + (r.get("js_faltando") or []):
        problemas.append(f"browser=ref-morto({arquivo})")
    if r.get("erros_js"):
        problemas.append(f"browser=erro-js({len(r['erros_js'])}:{nome})")
print(" ".join(problemas))
sys.exit(1 if problemas else 0)
PY
