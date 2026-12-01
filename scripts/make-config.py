"""Gera a config temporaria do proxy para uma execucao (nao toca no config.toml)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Config, load, save  # noqa: E402

MODELOS = [
    "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-flash-lite-latest",
    "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite",
    "gemini-3.1-pro-preview", "gemini-3.1-flash-lite", "gemini-4-hydrogen", "gemini-4-carbon",
    "gemini-4-neon", "gemini-4-argon", "gemini-flash-latest", "gemini-pro-latest",
    "gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite",
]


def main() -> int:
    if len(sys.argv) < 3:
        print("uso: make-config.py <destino.toml> <porta>", file=sys.stderr)
        return 2
    destino, porta = Path(sys.argv[1]), int(sys.argv[2])
    atual = load()
    save(
        Config(
            models=MODELOS,
            port=porta,
            retry_wait=20.0,
            max_attempts=2,
            api_key=atual.api_key,
            upstream=atual.upstream,
        ),
        destino,
    )
    print(destino)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
