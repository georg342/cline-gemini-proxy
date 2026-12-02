#!/data/data/com.termux/files/usr/bin/bash
# Fila de prompts: executa tasks/*.md em ordem alfabetica, um por vez, e avisa no fim de cada um.
# Diretivas opcionais nas 5 primeiras linhas do arquivo de prompt:
#   cwd: /caminho/do/projeto
#   rounds: 3
#   model: gemini-3.8-flash
#
# Duas travas contra execucao dupla (ja aconteceu: dois agentes na mesma pasta,
# um desfazendo a edicao do outro):
#   1. uma fila por maquina: lock .runs/.queue.lock (flock solta sozinho se morrer);
#   2. reserva atomica do prompt: o .md sai de tasks/ para tasks/running/ antes
#      de rodar, entao queue.sh + run-task.sh manual nunca pegam o mesmo arquivo.
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
TASKS="$REPO/tasks"
mkdir -p "$TASKS/done" "$TASKS/failed" "$TASKS/running" "$REPO/.runs"
exec 9>"$REPO/.runs/.queue.lock"
if ! flock -n 9; then
  echo "[fila] ja existe um queue.sh rodando (lock .runs/.queue.lock); saindo sem fazer nada" >&2
  exit 75
fi
echo "[fila] vigiando $TASKS (Ctrl+C para sair)"
while true; do
  for f in "$TASKS"/*.md; do
    [ -e "$f" ] || continue
    NOME=$(basename "$f")
    RESERVADO="$TASKS/running/$NOME"
    if [ -e "$RESERVADO" ]; then
      echo "[fila] $NOME reservado por outro processo; mandando para failed/" >&2
      mv "$f" "$TASKS/failed/$NOME" 2>/dev/null
      continue
    fi
    # mv no mesmo sistema de arquivos e atomico: quem chegar depois nao ve o arquivo.
    mv "$f" "$RESERVADO" 2>/dev/null || continue
    DIRETIVAS=$(head -5 "$RESERVADO")
    CWD=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^cwd:' | cut -d: -f2- | xargs)
    ROUNDS=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^rounds:' | cut -d: -f2- | xargs)
    MODELO=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^model:' | cut -d: -f2- | xargs)
    args=(--rounds "${ROUNDS:-1}")
    [ -n "${CWD:-}" ] && args+=(--cwd "$CWD")
    [ -n "${MODELO:-}" ] && args+=(--model "$MODELO")
    echo "[fila] $(date +%H:%M:%S) executando $NOME"
    if "$REPO/scripts/run-task.sh" "$RESERVADO" "${args[@]}" 9>&-; then
      mv "$RESERVADO" "$TASKS/done/$NOME"
    else
      mv "$RESERVADO" "$TASKS/failed/$NOME"
    fi
  done
  sleep "${QUEUE_SLEEP:-5}"
done
