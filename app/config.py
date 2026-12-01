"""Carregamento e persistência das configurações em config.toml."""

from __future__ import annotations

import json
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(
    os.environ.get("CLINE_PROXY_CONFIG") or PROJECT_ROOT / "config.toml"
).expanduser()

DEFAULT_MODELS = ["gemini-3.8-flash", "gemini-flash-lite-latest", "gemini-3-flash-preview"]
DEFAULT_PORT = 8787
DEFAULT_RETRY_WAIT = 65.0
DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_UPSTREAM = "https://generativelanguage.googleapis.com/v1beta"


@dataclass
class Config:
    """Configuração do proxy. O primeiro modelo da lista é o preferido."""

    models: list[str] = field(default_factory=lambda: list(DEFAULT_MODELS))
    port: int = DEFAULT_PORT
    retry_wait: float = DEFAULT_RETRY_WAIT
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    api_keys: list[str] = field(default_factory=list)
    api_key: str = ""
    upstream: str = DEFAULT_UPSTREAM

    def resolved_api_keys(self) -> list[str]:
        """Lista limpa de chaves: config.api_keys, senão GEMINI_API_KEYS (vírgula), senão api_key, senão GEMINI_API_KEY."""
        keys: list[str] = []
        for k in self.api_keys:
            if isinstance(k, str):
                cleaned = k.strip()
                if cleaned and cleaned not in keys:
                    keys.append(cleaned)
        env_keys = os.environ.get("GEMINI_API_KEYS", "")
        if env_keys:
            for k in env_keys.split(","):
                cleaned = k.strip()
                if cleaned and cleaned not in keys:
                    keys.append(cleaned)
        if not keys and self.api_key.strip():
            keys.append(self.api_key.strip())
        single_env = os.environ.get("GEMINI_API_KEY", "").strip()
        if not keys and single_env:
            keys.append(single_env)
        return keys

    def resolved_api_key(self) -> str:
        """Primeira chave resolvida ou string vazia."""
        keys = self.resolved_api_keys()
        return keys[0] if keys else ""

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def clean(self) -> "Config":
        """Normaliza modelos vazios/duplicados e limita números inválidos."""
        models: list[str] = []
        for model in self.models:
            name = model.strip()
            if name and name not in models:
                models.append(name)
        self.models = models or [DEFAULT_MODELS[0]]
        self.port = min(max(int(self.port), 1), 65535)
        self.retry_wait = max(float(self.retry_wait), 0.0)
        self.max_attempts = max(int(self.max_attempts), 1)
        self.upstream = (self.upstream or DEFAULT_UPSTREAM).rstrip("/")
        return self


def _warn(message: str) -> None:
    print(f"config: {message}", file=sys.stderr)


def _load_dotenv(path: Path) -> None:
    """Lê .env simples (CHAVE=valor); não sobrescreve variáveis já definidas."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:  # pragma: no cover - leitura rara
        _warn(f"não foi possível ler {path}: {exc}")
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            os.environ.setdefault(key, value)


def load(path: Path | None = None) -> Config:
    """Carrega config.toml; ausente ou inválido cai nos padrões."""
    target = Path(path) if path else CONFIG_PATH
    _load_dotenv(target.parent / ".env")
    config = Config()
    if not target.exists():
        return config.clean()
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        _warn(f"ignorando {target}: {exc}")
        return config.clean()

    models = data.get("models")
    if isinstance(models, list):
        config.models = [str(item) for item in models]
    for attr in ("port", "max_attempts"):
        value = data.get(attr)
        if isinstance(value, (int, float)):
            setattr(config, attr, int(value))
    retry_wait = data.get("retry_wait")
    if isinstance(retry_wait, (int, float)):
        config.retry_wait = float(retry_wait)
    api_keys = data.get("api_keys")
    if isinstance(api_keys, list):
        config.api_keys = [str(item) for item in api_keys]
    for attr in ("api_key", "upstream"):
        value = data.get(attr)
        if isinstance(value, str):
            setattr(config, attr, value)
    return config.clean()


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def save(config: Config, path: Path | None = None) -> Path:
    """Grava config.toml de forma atômica."""
    target = Path(path) if path else CONFIG_PATH
    config = config.clean()
    lines = [
        "# Gerado pela TUI do cline-gemini-proxy",
        f"models = [{', '.join(_toml_str(m) for m in config.models)}]",
        f"port = {config.port}",
        f"retry_wait = {float(config.retry_wait)}",
        f"max_attempts = {config.max_attempts}",
        f"api_keys = [{', '.join(_toml_str(k) for k in config.api_keys)}]",
        f"api_key = {_toml_str(config.api_key)}",
        f"upstream = {_toml_str(config.upstream)}",
        "",
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(target)
    return target
