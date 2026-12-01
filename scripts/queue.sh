#!/data/data/com.termux/files/usr/bin/bash
# Fila de prompts: executa tasks/*.md em ordem alfabetica, um por vez, e avisa no fim de cada um.
# Diretivas opcionais nas 5 primeiras linhas do arquivo de prompt:
#   cwd: /caminho/do/projeto
#   rounds: 3
#   model: gemini-3.8-flash
set -u
REPO=$(cd "$(dirname "$0")/.." && pwd)
TASKS="$REPO/tasks"
mkdir -p "$TASKS/done" "$TASKS/failed"
echo "[fila] vigiando $TASKS (Ctrl+C para sair)"
while true; do
  for f in "$TASKS"/*.md; do
    [ -e "$f" ] || continue
    DIRETIVAS=$(head -5 "$f")
    CWD=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^cwd:' | cut -d: -f2- | xargs)
    ROUNDS=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^rounds:' | cut -d: -f2- | xargs)
    MODELO=$(printf '%s\n' "$DIRETIVAS" | grep -m1 '^model:' | cut -d: -f2- | xargs)
    args=(--rounds "${ROUNDS:-1}")
    [ -n "${CWD:-}" ] && args+=(--cwd "$CWD")
    [ -n "${MODELO:-}" ] && args+=(--model "$MODELO")
    echo "[fila] $(date +%H:%M:%S) executando $(basename "$f")"
    if "$REPO/scripts/run-task.sh" "$f" "${args[@]}"; then
      mv "$f" "$TASKS/done/"
    else
      mv "$f" "$TASKS/failed/"
    fi
  done
  sleep "${QUEUE_SLEEP:-5}"
done
