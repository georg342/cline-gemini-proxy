#!/data/data/com.termux/files/usr/bin/bash
# Segundo juizo sobre a entrega: OBJETIVO x ENTREGA, depois das travas mecanicas.
# Existe porque grep mede volume e sintaxe, mas nao responde "o pedido foi feito":
# 9 <section> vazias passam em exige:, e endpoint inventado passa em minimos:.
# O veredito SO REPROVA: nunca aprova nada que as travas tenham reprovado.
#
# Uso: valida.sh <prompt-objetivo> <cwd> <porta-do-proxy> <run-dir> [juiz|agente]
#   juiz   (padrao) uma requisicao no proxy com um dossie medido agora no disco.
#   agente          segundo cline, somente leitura, mesma persona, no cwd auditado.
# Saida: uma linha com os problemas separados por espaco; vazio = PASS.
# Exit: 0 PASS, 1 FAIL ou erro, 2 uso errado.
# Env: VALIDADOR_TIMEOUT (padrao 600), VALIDADOR_MODELO (padrao gemini-3.8-flash)
set -u
if [ $# -lt 4 ]; then
  echo "uso: valida.sh <prompt> <cwd> <porta> <run-dir> [juiz|agente]" >&2
  exit 2
fi
REPO=$(cd "$(dirname "$0")/.." && pwd)
PROMPT=$1
CWD=$2
PORT=$3
RUN=$4
MODO=${5:-juiz}
TIMEOUT=${VALIDADOR_TIMEOUT:-600}
DOSSIER="$RUN/dossie.txt"
VEREDITO_ARQ="$RUN/validador.md"
mkdir -p "$RUN"

# O dossie e o unico material do juiz no modo juiz: objetivo, medida no disco e o
# relatorio do autor marcado como suspeito (ele ja inventou numeros neste projeto).
medidas() {
  local f
  for f in $(find . -type f ! -path './.git/*' ! -path '*__pycache__*' ! -path '*/.pytest_cache/*' 2>/dev/null | sort | head -40); do
    printf '  %s bytes=%s sem_espaco=%s\n' "$f" "$(wc -c < "$f" 2>/dev/null | tr -d ' ')" "$(tr -d '[:space:]' < "$f" 2>/dev/null | wc -c | tr -d ' ')"
  done
}

{
  echo "== OBJETIVO (pedido original do usuario) =="
  head -c 9000 "$PROMPT"
  echo
  echo "== MEDICOES DO RUNNER (feitas no disco agora) =="
  echo "data: $(date -u +%FT%TZ)"
  echo "cwd: $CWD"
  echo "arquivos:"
  ( cd "$CWD" && medidas )
  echo "minimos declarados no prompt:"
  head -10 "$PROMPT" | grep '^minimos:' || echo "  (nenhum)"
  echo "exige declarados no prompt:"
  head -10 "$PROMPT" | grep '^exige:' || echo "  (nenhum)"
  echo "== RELATORIO DO AUTOR (SUSPEITO) =="
  head -c 4000 "$CWD/RELATORIO-LOOP.md" 2>/dev/null || echo "(sem relatorio)"
} > "$DOSSIER" 2>/dev/null

problemas_do_veredito() {
  local arquivo=$1 veredito faltando
  veredito=$(grep -m1 -i '^VEREDITO:' "$arquivo" 2>/dev/null | cut -d: -f2- | tr -d ' \r\t' | tr '[:lower:]' '[:upper:]')
  faltando=$(grep -m1 -i '^FALTANDO:' "$arquivo" 2>/dev/null | cut -d: -f2- | tr -dc '0-9')
  case "$veredito" in
    PASS) ;;
    FAIL) printf 'validador=FAIL(%s)\n' "${faltando:-?}" ;;
    *) printf 'validador=sem-veredito\n' ;;
  esac
}

fecha() {
  local problema
  problema=$(problemas_do_veredito "$VEREDITO_ARQ")
  printf '%s' "$problema"
  [ -z "$problema" ] || exit 1
}

case "$MODO" in
  juiz)
    # Uma chamada so: o modelo julga o dossie, nao roda comando. Sem iteracao, sem cota gasta.
    resposta=$(python - "$PORT" "$DOSSIER" "$REPO/scripts/prompt-validador.txt" "$TIMEOUT" <<'PY'
import json, sys, urllib.request

porta, dossier, persona, limite = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
corpo = {
    "messages": [
        {"role": "system", "content": open(persona, encoding="utf-8").read()},
        {"role": "user", "content": open(dossier, encoding="utf-8").read()},
    ],
    "temperature": 0,
    "max_tokens": 700,
}
pedido = urllib.request.Request(
    f"http://127.0.0.1:{porta}/v1/chat/completions",
    data=json.dumps(corpo).encode(),
    headers={"Content-Type": "application/json", "Authorization": "Bearer proxy"},
)
try:
    with urllib.request.urlopen(pedido, timeout=limite) as resposta:
        dados = json.load(resposta)
    print(dados["choices"][0]["message"]["content"])
except Exception as erro:  # qualquer falha vira problema do runner, nunca PASS silencioso
    print(f"ERRO: {erro}")
PY
)
    case "$resposta" in
      ERRO:*|"")
        printf '%s\n' "$resposta" > "$VEREDITO_ARQ"
        printf 'validador=sem-resposta\n'
        exit 1 ;;
    esac
    printf '%s\n' "$resposta" > "$VEREDITO_ARQ"
    fecha
    ;;

  agente)
    # Segundo cline. So leitura: arquivo que ele criar ou editar fora do VEREDITO.md reprova.
    BASE="$RUN/valida"
    mkdir -p "$BASE/data"
    touch "$BASE/marca"
    {
      cat "$REPO/scripts/style-adhd.txt" "$REPO/scripts/prompt-validador.txt"
      printf '\n== OBJETIVO (pedido original) ==\n'
      cat "$PROMPT"
      printf '\n== DOSSIER MEDIDO PELO RUNNER ==\n'
      cat "$DOSSIER"
    } > "$BASE/prompt.md"
    ( cd "$CWD" && timeout "$TIMEOUT" cline -P openai-compatible -k proxy \
        -m "${VALIDADOR_MODELO:-gemini-3.8-flash}" -c "$CWD" --data-dir "$BASE/data" \
        --json "$(cat "$BASE/prompt.md")" > "$BASE/log" 2>&1 ) || true
    mexidos=$(cd "$CWD" && find . -newer "$BASE/marca" -type f ! -path './.git/*' \
      ! -name 'VEREDITO.md' ! -path '*__pycache__*' 2>/dev/null | head -5)
    if [ -n "$mexidos" ]; then
      printf 'validador=escreveu(%s)\n' "$(printf '%s' "$mexidos" | tr '\n' ',')"
      exit 1
    fi
    [ -f "$CWD/VEREDITO.md" ] || { printf 'validador=sem-veredito\n'; exit 1; }
    cp "$CWD/VEREDITO.md" "$VEREDITO_ARQ" 2>/dev/null
    fecha
    ;;

  *)
    echo "modo invalido: $MODO (use juiz ou agente)" >&2
    exit 2 ;;
esac
