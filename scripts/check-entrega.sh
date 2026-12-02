#!/data/data/com.termux/files/usr/bin/bash
# Prova de entrega no disco. submit_and_exit e auto-declaracao do agente, nao prova:
# na v3 o relatorio dizia ABERTOS_ALTA_MEDIA: 0 com index.html de 524 bytes uteis.
# Nada aqui e especifico de HTML: o prompt declara os arquivos e as mesmas travas
# valem para .py, .sql, .js, .md -- qualquer tipo de entrega.
#
# Uso: check-entrega.sh <cwd> <prompt> <run.info> [linha-do-pytest]
# Saida: uma linha com os problemas separados por espaco; linha vazia = entrega provada.
# Exit: 0 sem problema, 1 com problema, 2 uso errado.
#
# Diretivas lidas nas 10 primeiras linhas do prompt (padrao e valor sem espacos):
#   minimos: app.py=800 css/*.css=1500   bytes SEM espaco (padding nao paga a conta)
#   exige:   schema.sql=CREATE_TABLE:5   minimo de ocorrencias do padrao no arquivo
# Todo arquivo declarado tambem passa por checagem de sintaxe, pela extensao:
#   .py .js .json .sh .toml   (extensao desconhecida e ignorada)
set -u
if [ $# -lt 3 ]; then
  echo "uso: check-entrega.sh <cwd> <prompt> <run.info> [linha-do-pytest]" >&2
  exit 2
fi
REPO=$(cd "$(dirname "$0")/.." && pwd)
CWD=$1
PROMPT=$2
RUNINFO=$3
PYTEST=${4:-}
PROBLEMAS=""

# bytes que nao sao espaco: enchente de espaco/tab/quebra de linha deixa de contar
sem_espaco() { tr -d '[:space:]' < "$1" 2>/dev/null | wc -c | tr -d ' '; }

confere_sintaxe() {
  local f=$1
  case $f in
    *.py) python -c 'import sys; compile(open(sys.argv[1]).read(), sys.argv[1], "exec")' "$f" >/dev/null 2>&1 ;;
    *.json) python -m json.tool "$f" >/dev/null 2>&1 ;;
    *.toml) python -c 'import sys, tomllib; tomllib.load(open(sys.argv[1], "rb"))' "$f" >/dev/null 2>&1 ;;
    *.js|*.mjs|*.cjs)
      command -v node >/dev/null 2>&1 || return 0
      node --check "$f" >/dev/null 2>&1 ;;
    *.sh) bash -n "$f" >/dev/null 2>&1 ;;
    *) return 0 ;;
  esac
}

# 1. Escrita: nenhum arquivo mais novo que o run.info = o agente escreveu nada,
#    mesmo que o relatorio dele diga o contrario.
if [ -f "$RUNINFO" ]; then
  escritos=$(find "$CWD" -newer "$RUNINFO" -type f \
    ! -path '*/.git/*' ! -path '*/__pycache__/*' ! -path '*/.pytest_cache/*' 2>/dev/null | wc -l | tr -d ' ')
  [ "${escritos:-0}" -gt 0 ] || PROBLEMAS="$PROBLEMAS nao-escreveu"
else
  PROBLEMAS="$PROBLEMAS sem-run-info"
fi

MINIMOS=$(head -10 "$PROMPT" | grep -m1 '^minimos:' | cut -d: -f2-)
EXIGE=$(head -10 "$PROMPT" | grep -m1 '^exige:' | cut -d: -f2-)

# 2. Volume: bytes sem espaco contra o minimo declarado no prompt.
for item in ${MINIMOS:-}; do
  padrao=${item%%=*}
  minimo=${item##*=}
  alvos=$(cd "$CWD" && ls -d $padrao 2>/dev/null)
  if [ -z "$alvos" ]; then
    PROBLEMAS="$PROBLEMAS ausente=$padrao"
    continue
  fi
  for arq in $alvos; do
    [ -f "$CWD/$arq" ] || continue
    bytes=$(sem_espaco "$CWD/$arq")
    if [ "${bytes:-0}" -lt "${minimo:-0}" ]; then
      PROBLEMAS="$PROBLEMAS minimo=$arq(${bytes}<$minimo)"
    fi
  done
done

# 3. Conteudo: o que o prompt exige que exista no arquivo, contado de verdade.
#    Pega padding feito de texto repetido, que passa no teste de volume.
for item in ${EXIGE:-}; do
  alvo=${item%%=*}
  resto=${item#*=}
  padrao=${resto%:*}
  minimo=${resto##*:}
  alvos=$(cd "$CWD" && ls -d $alvo 2>/dev/null)
  if [ -z "$alvos" ]; then
    PROBLEMAS="$PROBLEMAS ausente=$alvo"
    continue
  fi
  for arq in $alvos; do
    [ -f "$CWD/$arq" ] || continue
    achados=$(grep -c -- "$padrao" "$CWD/$arq" 2>/dev/null)
    [ -n "${achados:-}" ] || achados=0
    if [ "${achados:-0}" -lt "${minimo:-1}" ]; then
      PROBLEMAS="$PROBLEMAS exige=$arq(${achados}<${minimo:-1} $padrao)"
    fi
  done
done

# 4. Sintaxe: arquivo declarado que nao compila nao e entrega.
padroes=$(printf '%s\n%s\n' "${MINIMOS:-}" "${EXIGE:-}" | tr ' ' '\n' | cut -d= -f1 | grep -v '^$' | sort -u)
for padrao in $padroes; do
  for arq in $(cd "$CWD" && ls -d $padrao 2>/dev/null); do
    [ -f "$CWD/$arq" ] || continue
    confere_sintaxe "$CWD/$arq" || PROBLEMAS="$PROBLEMAS sintaxe=$arq"
  done
done

# 4b. Browser de verdade, so quando a entrega tem index.html: um script roda o
#     Chromium do Alpine (proot) e devolve o que ele ve -- titulo, h1, CSS
#     linkado, referencia morta, erro de console. Sem chamada de modelo no meio.
#     browser nao subir tambem reprova: silencio nao passa por entrega.
if [ -f "$CWD/index.html" ] && [ "${SEM_BROWSER:-0}" != 1 ]; then
  NAVEGADOR=$("$REPO/scripts/browser-check.sh" "$CWD" 2>/dev/null)
  NCHECK=$?
  [ "$NCHECK" -gt 1 ] && NAVEGADOR="browser=erro($NCHECK)"
  [ -n "$NAVEGADOR" ] && PROBLEMAS="$PROBLEMAS $NAVEGADOR"
fi

# 5. Testes existentes no cwd: entrega com suite quebrada nao conta.
case "${PYTEST:-}" in
  *failed*|*error*|*Error*) PROBLEMAS="$PROBLEMAS pytest=falhou" ;;
esac

PROBLEMAS=$(printf '%s' "$PROBLEMAS" | sed 's/^ *//')
printf '%s\n' "$PROBLEMAS"
[ -z "$PROBLEMAS" ] || exit 1
