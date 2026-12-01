"""Testes do fallback rich + prompt_toolkit (sem terminal real)."""

from __future__ import annotations

from io import StringIO

from rich.console import Console

from app import config as config_module
from app import fallback_tui as fallback_module
from app.config import Config
from app.fallback_tui import FallbackTui, aplicar_comando_modelos, aplicar_selecao, mascarar
from app.proxy import new_state


def test_comandos_de_modelos():
    modelos = ["a", "b", "c"]

    assert aplicar_comando_modelos(modelos, "a d")[0] == ["a", "b", "c", "d"]
    assert aplicar_comando_modelos(modelos, "a a")[1] == "a ja esta na lista"
    assert aplicar_comando_modelos(modelos, "a")[1] == "uso: a <modelo>"
    assert aplicar_comando_modelos(modelos, "r 1")[0] == ["b", "c"]
    assert aplicar_comando_modelos(modelos, "u 2")[0] == ["b", "a", "c"]
    assert aplicar_comando_modelos(modelos, "d 1")[0] == ["b", "a", "c"]
    assert aplicar_comando_modelos(modelos, "u 1")[1] == "posicao fora da lista"
    assert aplicar_comando_modelos(modelos, "r 9")[1] == "uso: r <numero da lista>"
    assert aplicar_comando_modelos(modelos, "x")[1].startswith("comando desconhecido")
    assert aplicar_comando_modelos(["unico"], "r 1")[0] == ["unico"]
    assert modelos == ["a", "b", "c"]  # a lista de entrada nao e mutada


def test_mascara_a_chave():
    assert mascarar("") == "vazio (usa GEMINI_API_KEY)"
    assert mascarar("AIza-secreta") == "****"


def _script(respostas: list[str]):
    fila = iter(respostas)
    return lambda _texto: next(fila)


def test_fluxo_do_menu_adiciona_modelo_e_salva(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")
    saida = StringIO()
    app = FallbackTui(
        state=new_state(Config(models=["gemini-2.5-flash"], api_key="k")),
        console=Console(file=saida, width=80, force_terminal=False),
        entrada=_script(["4", "a gemini-2.0-flash", "", "3", "0"]),
    )

    assert app.run() == 0

    salvo = config_module.load(tmp_path / "config.toml")
    assert salvo.models == ["gemini-2.5-flash", "gemini-2.0-flash"]
    texto = saida.getvalue()
    assert "parado" in texto
    assert "1" in texto


def test_opcao_invalida_nao_derruba_o_menu(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")
    saida = StringIO()
    app = FallbackTui(
        state=new_state(Config(models=["m1"], api_key="k")),
        console=Console(file=saida, width=80),
        entrada=_script(["9", "0"]),
    )

    assert app.run() == 0
    assert "opcao invalida" in saida.getvalue()


def test_configurar_valida_numeros(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")
    saida = StringIO()
    app = FallbackTui(
        state=new_state(Config(models=["m1"], port=8787, api_key="k")),
        console=Console(file=saida, width=80),
        entrada=_script(["5", "abc", "5", "3", "", "0"]),
    )

    assert app.run() == 0
    salvo = config_module.load(tmp_path / "config.toml")
    assert salvo.port == 8787  # 'abc' manteve o valor anterior
    assert (salvo.retry_wait, salvo.max_attempts) == (5.0, 3)


def test_aplicar_selecao_do_checklist():
    disponiveis = ["a", "b", "c"]

    assert aplicar_selecao(disponiveis, "1,3") == ["a", "c"]
    assert aplicar_selecao(disponiveis, "3 1") == ["a", "c"]
    assert aplicar_selecao(disponiveis, "todos") == disponiveis
    assert aplicar_selecao(disponiveis, "") is None
    assert aplicar_selecao(disponiveis, "x") == []
    assert aplicar_selecao(disponiveis, "9") == []


def test_descobrir_pela_chave_salva_rotacao(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.toml")

    async def fake_listar(api_key, upstream, timeout=30.0, client=None):
        return ["a", "b", "c"]

    monkeypatch.setattr(fallback_module, "listar_modelos", fake_listar)
    saida = StringIO()
    app = FallbackTui(
        state=new_state(Config(models=["a"], api_key="")),
        console=Console(file=saida, width=80),
        entrada=_script(["8", "chave-nova", "2,3", "0"]),
    )

    assert app.run() == 0

    salvo = config_module.load(tmp_path / "config.toml")
    assert salvo.models == ["b", "c"]
    assert salvo.api_key == "chave-nova"

