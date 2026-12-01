"""Teste de fumaça da TUI: montagem, reordenação e persistência."""

from __future__ import annotations

import asyncio

from textual.widgets import SelectionList

from app import config as config_module
from app import tui as tui_module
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


def test_tui_descobrir_com_falha_avisa_sem_quebrar(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")

    async def fake_listar(api_key, upstream, timeout=30.0, client=None):
        raise ValueError("chave invalida ou sem permissao ao listar modelos")

    monkeypatch.setattr(tui_module, "listar_modelos", fake_listar)

    async def cenario() -> None:
        state = new_state(Config(models=["gemini-2.5-flash"], api_key="ruim"))
        app = ProxyTui(state)
        async with app.run_test(size=(40, 45)) as pilot:
            await pilot.pause()
            app._descobrir()
            for _ in range(20):
                await pilot.pause()
                if any("falha ao descobrir" in linha for linha in state.log.lines()):
                    break
            assert app.models == ["gemini-2.5-flash"]
            assert not isinstance(app.screen, tui_module.ModelosScreen)

    asyncio.run(cenario())

    assert not (tmp_path / "config.toml").exists()  # falha nao salva nada


def test_tui_descobre_modelos_e_aplica(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")

    async def fake_listar(api_key, upstream, timeout=30.0, client=None):
        return ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"]

    monkeypatch.setattr(tui_module, "listar_modelos", fake_listar)

    async def cenario() -> None:
        state = new_state(Config(models=["gemini-2.5-flash"], api_key="k"))
        app = ProxyTui(state)
        async with app.run_test(size=(40, 45)) as pilot:
            await pilot.pause()
            app._descobrir()
            for _ in range(20):
                await pilot.pause()
                if isinstance(app.screen, tui_module.ModelosScreen):
                    break
            assert isinstance(app.screen, tui_module.ModelosScreen)
            app.screen.query_one("#opcoes", SelectionList).toggle("gemini-2.0-flash")
            await pilot.pause()
            await pilot.click("#ok")
            await pilot.pause()
            assert app.models == ["gemini-2.5-flash", "gemini-2.0-flash"]

    asyncio.run(cenario())

    salvo = config_module.load(tmp_path / "config.toml")
    assert salvo.models == ["gemini-2.5-flash", "gemini-2.0-flash"]

