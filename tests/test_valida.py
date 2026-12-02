"""Testes do validador de entrega (scripts/valida.sh)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "valida.sh"


class ProxyFalso:
    """Servidor OpenAI-compatible de mentira: devolve o `content` que o teste mandar."""

    def __init__(self) -> None:
        self.conteudo = "VEREDITO: PASS\nFALTANDO: 0\n"
        self.recebido: dict | None = None
        teste = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                tamanho = int(self.headers.get("Content-Length", 0))
                teste.recebido = json.loads(self.rfile.read(tamanho) or b"{}")
                corpo = json.dumps({"choices": [{"message": {"content": teste.conteudo}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, *args) -> None:
                pass

        self.servidor = HTTPServer(("127.0.0.1", 0), Handler)
        self.porta = self.servidor.server_address[1]
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def fecha(self) -> None:
        self.servidor.shutdown()


@pytest.fixture
def proxy():
    servidor = ProxyFalso()
    yield servidor
    servidor.fecha()


def porta_fechada() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def roda(
    tmp_path: Path,
    porta: int,
    modo: str = "juiz",
    prompt: str = "TAREFA: escreva app.py\nminimos: app.py=5\n",
    arquivos: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
):
    cwd = tmp_path / "alvo"
    cwd.mkdir(exist_ok=True)
    (cwd / "RELATORIO-LOOP.md").write_text("ABERTOS_ALTA_MEDIA: 0\n")
    for nome, conteudo in (arquivos or {}).items():
        (cwd / nome).write_text(conteudo)
    objetivo = tmp_path / "objetivo.md"
    objetivo.write_text(prompt)
    run = tmp_path / "run"
    ambiente = dict(os.environ)
    ambiente.update(env or {})
    feito = subprocess.run(
        ["bash", str(SCRIPT), str(objetivo), str(cwd), str(porta), str(run), modo],
        capture_output=True,
        text=True,
        env=ambiente,
    )
    return feito, run, cwd


def test_juiz_pass(tmp_path: Path, proxy: ProxyFalso) -> None:
    feito, run, _ = roda(tmp_path, proxy.porta, arquivos={"app.py": "print(1)\n"})
    assert feito.returncode == 0, feito.stdout + feito.stderr
    assert feito.stdout.strip() == ""
    assert "VEREDITO: PASS" in (run / "validador.md").read_text()


def test_juiz_fail_reprova(tmp_path: Path, proxy: ProxyFalso) -> None:
    proxy.conteudo = "VEREDITO: FAIL\nFALTANDO: 2\nFALTA: app.py nao existe — ls vazio\n"
    feito, _, _ = roda(tmp_path, proxy.porta)
    assert feito.returncode == 1
    assert "validador=FAIL(2)" in feito.stdout


def test_juiz_resposta_sem_veredito_reprova(tmp_path: Path, proxy: ProxyFalso) -> None:
    proxy.conteudo = "achei que esta otimo, parabens"
    feito, _, _ = roda(tmp_path, proxy.porta)
    assert feito.returncode == 1
    assert "validador=sem-veredito" in feito.stdout


def test_juiz_sem_proxy_reprova(tmp_path: Path) -> None:
    feito, _, _ = roda(tmp_path, porta_fechada())
    assert feito.returncode == 1
    assert "validador=sem-resposta" in feito.stdout


def test_dossie_leva_medida_e_relatorio_suspeito(tmp_path: Path, proxy: ProxyFalso) -> None:
    feito, run, _ = roda(
        tmp_path,
        proxy.porta,
        prompt="TAREFA: escreva app.py com uma funcao\nminimos: app.py=5\n",
        arquivos={"app.py": "def a():\n    pass\n"},
    )
    assert feito.returncode == 0, feito.stdout + feito.stderr
    dossie = (run / "dossie.txt").read_text()
    assert "escreva app.py com uma funcao" in dossie
    assert "SUSPEITO" in dossie
    assert "sem_espaco=11" in dossie  # "def a():" + "pass" = 11 bytes sem espaco
    assert proxy.recebido is not None
    assert "chefe validador" in proxy.recebido["messages"][0]["content"]
    assert "escreva app.py" in proxy.recebido["messages"][1]["content"]


def cline_falso(tmp_path: Path, extra: str = "") -> dict[str, str]:
    """cline de mentira no PATH: escreve o veredito (e, se pedido, um intruso)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "cline"
    script.write_text(
        "#!/bin/sh\nsleep 1\n"
        "printf 'VEREDITO: PASS\\nFALTANDO: 0\\n' > VEREDITO.md\n" + extra
    )
    script.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}


def test_agente_pass(tmp_path: Path, proxy: ProxyFalso) -> None:
    feito, run, _ = roda(tmp_path, proxy.porta, modo="agente", env=cline_falso(tmp_path))
    assert feito.returncode == 0, feito.stdout + feito.stderr
    assert feito.stdout.strip() == ""
    assert "VEREDITO: PASS" in (run / "validador.md").read_text()


def test_agente_que_escreve_fora_do_veredito_reprova(tmp_path: Path, proxy: ProxyFalso) -> None:
    env = cline_falso(tmp_path, extra="echo consertei > intruso.txt\n")
    feito, _, _ = roda(tmp_path, proxy.porta, modo="agente", env=env)
    assert feito.returncode == 1
    assert "validador=escreveu(" in feito.stdout
    assert "intruso.txt" in feito.stdout


def test_modo_invalido(tmp_path: Path, proxy: ProxyFalso) -> None:
    feito, _, _ = roda(tmp_path, proxy.porta, modo="chefe")
    assert feito.returncode == 2
