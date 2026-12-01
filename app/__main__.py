"""Ponto de entrada: `python -m app` abre a TUI."""

from __future__ import annotations

import argparse
import signal
import sys
import time

from .proxy import ProxyServer, State, new_state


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


def _abrir_fallback(state: State) -> int:
    try:
        from .fallback_tui import FallbackTui
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        print(f"TUI de fallback indisponivel ({exc}).", file=sys.stderr)
        print("Instale com: pip install rich prompt_toolkit", file=sys.stderr)
        print("Ou rode sem TUI: python -m app --no-tui", file=sys.stderr)
        return 1
    return FallbackTui(state).run()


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
    parser.add_argument(
        "--tui",
        choices=("textual", "rich"),
        default="textual",
        help="textual (padrao) ou rich (fallback sem Textual, menu numerado)",
    )
    args = parser.parse_args(argv)

    if args.no_tui:
        return _headless(args.port)

    state = new_state()
    if args.port:
        state.config.port = args.port
    if args.tui == "rich":
        return _abrir_fallback(state)
    try:
        from .tui import ProxyTui
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        print(f"Textual indisponivel ({exc}); abrindo TUI de fallback.", file=sys.stderr)
        return _abrir_fallback(state)
    ProxyTui(state).run()
    return 0



if __name__ == "__main__":
    raise SystemExit(main())
