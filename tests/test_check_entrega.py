"""Testes das travas de entrega do runner (scripts/check-entrega.sh)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-entrega.sh"


def roda(
    tmp_path: Path,
    prompt: str,
    arquivos: dict[str, str] | None = None,
    pytest_linha: str = "",
    info_futuro: bool = False,
) -> subprocess.CompletedProcess:
    """Roda o checker num cwd isolado. O prompt fica fora do cwd de proposito:
    dentro, ele mesmo seria um arquivo mais novo que o run.info."""
    cwd = tmp_path / "alvo"
    cwd.mkdir(exist_ok=True)
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text(prompt)
    info = tmp_path / "run.info"
    info.write_text("pid=1\n")
    # epoch = arquivo antigo, entao tudo que o agente escrever e mais novo que ele;
    # 10 min no futuro = nada foi escrito nesta execucao
    os.utime(info, (time.time() + 600, time.time() + 600) if info_futuro else (0, 0))
    for nome, conteudo in (arquivos or {}).items():
        alvo = cwd / nome
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(conteudo)
    ambiente = dict(os.environ)
    ambiente["SEM_BROWSER"] = "1"  # browser de verdade tem teste proprio (test_browser_check)
    return subprocess.run(
        ["bash", str(SCRIPT), str(cwd), str(prompt_file), str(info), pytest_linha],
        capture_output=True,
        text=True,
        env=ambiente,
    )


def test_padding_de_espaco_nao_paga_a_conta(tmp_path: Path) -> None:
    feito = roda(
        tmp_path,
        "minimos: index.html=14000\n",
        {"index.html": "<section>x</section>" + " " * 20000},
    )
    assert feito.returncode == 1
    assert "minimo=index.html" in feito.stdout


def test_entrega_honesta_passa(tmp_path: Path) -> None:
    feito = roda(
        tmp_path,
        "minimos: app.py=20\nexige: app.py=def:2\n",
        {"app.py": "def a():\n    return 1\n\n\ndef b():\n    return 2\n"},
        pytest_linha="5 passed in 0.2s",
    )
    assert feito.returncode == 0, feito.stdout
    assert feito.stdout.strip() == ""


def test_exige_conta_ocorrencias(tmp_path: Path) -> None:
    feito = roda(
        tmp_path,
        "exige: schema.sql=CREATE_TABLE:2\n",
        {"schema.sql": "CREATE_TABLE a (id int);\n"},
    )
    assert feito.returncode == 1
    assert "exige=schema.sql(1<2" in feito.stdout


def test_exige_com_zero_ocorrencias_reprova(tmp_path: Path) -> None:
    """grep -c imprime 0 e sai com 1: o 0 tem que ser lido como 0, nao como erro."""
    feito = roda(
        tmp_path,
        "exige: index.html=stylesheet:1\n",
        {"index.html": "<section>x</section>\n"},
    )
    assert feito.returncode == 1
    assert "exige=index.html(0<1" in feito.stdout
    assert feito.stderr == ""


def test_sintaxe_quebrada_reprova(tmp_path: Path) -> None:
    feito = roda(tmp_path, "minimos: app.py=5\n", {"app.py": "def a(:\n"})
    assert feito.returncode == 1
    assert "sintaxe=app.py" in feito.stdout


def test_sem_arquivo_escrito_reprova(tmp_path: Path) -> None:
    feito = roda(
        tmp_path,
        "minimos: relatorio.md=1\n",
        {"relatorio.md": "ABERTOS_ALTA_MEDIA: 0\n"},
        info_futuro=True,
    )
    assert feito.returncode == 1
    assert "nao-escreveu" in feito.stdout


def test_pytest_vermelho_reprova(tmp_path: Path) -> None:
    feito = roda(
        tmp_path,
        "minimos: a.md=1\n",
        {"a.md": "ok\n"},
        pytest_linha="2 failed, 3 passed in 1.0s",
    )
    assert feito.returncode == 1
    assert "pytest=falhou" in feito.stdout


def test_arquivo_declarado_ausente_reprova(tmp_path: Path) -> None:
    feito = roda(tmp_path, "minimos: css/*.css=100\n", {"index.html": "x"})
    assert feito.returncode == 1
    assert "ausente=css/*.css" in feito.stdout
