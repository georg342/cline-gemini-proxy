"""Teste de fumaça da TUI: montagem, reordenação e persistência."""

from __future__ import annotations

import asyncio

from app import config as config_module
from app.config import Config
from app.proxy import new_state
from app.tui import ProxyTui


def test_tui_edita_modelos_e_salva(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")

    async def cenario() -> None:
        state = new_state(Config(models=["a", "b"], api_key="k"))
        app = ProxyTui(state)
        async with app.run_test(size=(40, 40)) as pilot:
            await pilot.pause()
            assert app.models == ["a", "b"]
            await pilot.click("#down")
            assert app.models == ["b", "a"]
            app.query_one("#novo").value = "c"
            app._adicionar_modelo()
            await pilot.pause()
            assert app.models == ["b", "a", "c"]

    asyncio.run(cenario())

    salvo = config_module.load(tmp_path / "config.toml")
    assert salvo.models == ["b", "a", "c"]
    assert salvo.api_key == "k"
