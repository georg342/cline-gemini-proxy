"""Testes do browser-check (scripts/browser-check.sh) com JSON injetado, sem Chromium."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "browser-check.sh"


def roda(dados: list[dict]) -> subprocess.CompletedProcess:
    ambiente = dict(os.environ)
    ambiente["AUDITA_JSON"] = json.dumps(dados)
    return subprocess.run(
        ["bash", str(SCRIPT), "/data/data/com.termux/files/home/www/qualquer"],
        capture_output=True,
        text=True,
        env=ambiente,
    )


def pagina(**extra) -> dict:
    base = {
        "url": "file:///data/data/com.termux/files/home/www/cline-proxy-site-v4/index.html",
        "ok": True,
        "titulo": "Cline Gemini Proxy v4",
        "h1": 1,
        "css": ["css/tokens.css"],
        "css_faltando": [],
        "js_faltando": [],
        "erros_js": [],
    }
    base.update(extra)
    return base


def test_pagina_saudavel_passa() -> None:
    feito = roda([pagina()])
    assert feito.returncode == 0, feito.stdout
    assert feito.stdout.strip() == ""


def test_sem_css_reprova() -> None:
    feito = roda([pagina(css=[])])
    assert feito.returncode == 1
    assert "browser=sem-css(cline-proxy-site-v4)" in feito.stdout


def test_referencia_morta_reprova() -> None:
    feito = roda([pagina(css=["css/tokens.css"], css_faltando=["css/tokens.css"])])
    assert feito.returncode == 1
    assert "browser=ref-morto(css/tokens.css)" in feito.stdout


def test_titulo_e_h1_e_erro_de_console_reprovam() -> None:
    feito = roda([pagina(titulo="  ", h1=3, erros_js=["TypeError: x is undefined"])])
    assert feito.returncode == 1
    assert "browser=sem-titulo(" in feito.stdout
    assert "browser=h1=3(" in feito.stdout
    assert "browser=erro-js(1:" in feito.stdout


def test_pagina_que_nao_abriu_reprova() -> None:
    feito = roda([{"url": "file:///x/y/index.html", "ok": False, "erro": "net::ERR_FILE_NOT_FOUND"}])
    assert feito.returncode == 1
    assert "browser=erro(y:net::ERR_FILE_NOT_FOUND)" in feito.stdout
