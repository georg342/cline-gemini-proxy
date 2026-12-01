"""Ponto de entrada: `python -m app` abre a TUI."""

from __future__ import annotations

import argparse
import signal
import sys
import time

from .proxy import ProxyServer, new_state


def _headless(port: int | None) -> int:
    """Roda só o proxy (sem TUI), util para deixar em background."""
    state = new_state()
    if port:
        state.config.port = port
    estado = {"parar": False}

    def _parar(*_: object) -> None:
        estado["parar"] = True

    signal.signal(signal.SIGINT, _parar)
    signal.signal(signal.SIGTERM, _parar)

    server = ProxyServer(state)
    state.log.subscribe(lambda linha: print(linha, flush=True))
    if not server.start():
        return 1
    print(f"Proxy ouvindo em {state.config.base_url()} (Ctrl+C para sair)", flush=True)
    try:
        while not estado["parar"] and server.running:
            time.sleep(0.3)
    finally:
        server.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app",
        description="Proxy local Gemini com rotacao de modelos para o Cline.",
    )
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="roda o proxy sem interface (headless)",
    )
    parser.add_argument("--port", type=int, default=None, help="sobrescreve a porta do config.toml")
    args = parser.parse_args(argv)

    if args.no_tui:
        return _headless(args.port)

    state = new_state()
    if args.port:
        state.config.port = args.port
    try:
        from .tui import ProxyTui
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        print(f"TUI indisponivel ({exc}).", file=sys.stderr)
        print("Instale com: pip install textual", file=sys.stderr)
        print("Ou rode sem TUI: python -m app --no-tui", file=sys.stderr)
        return 1
    ProxyTui(state).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
