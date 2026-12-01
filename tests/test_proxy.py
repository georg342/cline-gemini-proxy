"""Testes de rotação de modelos, fallback 429 e tradução de respostas."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import proxy
from app.config import Config

MESSAGES = [{"role": "user", "content": "oi"}]


def state_with(models: list[str], max_attempts: int = 2, retry_wait: float = 0.0):
    config = Config(models=models, max_attempts=max_attempts, retry_wait=retry_wait, api_key="test")
    return proxy.new_state(config)


def ok_response(model: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"parts": [{"text": f"ola de {model}"}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": 3,
                "candidatesTokenCount": 5,
                "totalTokenCount": 8,
            },
        },
    )


def quota_response(segundos: str = "0") -> httpx.Response:
    details = [{"retryDelay": f"{segundos}s"}] if segundos else []
    headers = {"retry-after": segundos} if segundos else {}
    return httpx.Response(
        429,
        headers=headers,
        json={
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "quota",
                "details": details,
            }
        },
    )


def post(client: TestClient, **extra):
    body = {"model": "ignorado", "messages": MESSAGES, **extra}
    return client.post("/v1/chat/completions", json=body)


def test_troca_de_modelo_no_429(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream):
        chamadas.append(model)
        return quota_response() if model == "m1" else ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"])
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert chamadas == ["m1", "m2"]
    assert resposta.headers["x-model-used"] == "m2"
    assert resposta.json()["choices"][0]["message"]["content"] == "ola de m2"


def test_todos_os_modelos_esgotados_devolve_429(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream):
        chamadas.append(model)
        return quota_response()

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"], max_attempts=2)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    assert chamadas == ["m1", "m2", "m1", "m2"]
    assert "retry-after" not in resposta.headers


@pytest.mark.parametrize(("segundos", "espera"), [("7", 7.0), ("", 65.0)])
def test_espera_usada_so_no_fallback_final(monkeypatch, segundos, espera):
    esperas: list[float] = []

    async def fake_wait(seconds):
        esperas.append(seconds)

    async def fake_generate(client, config, model, payload, stream):
        return quota_response(segundos)

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"], max_attempts=2, retry_wait=65.0)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    assert esperas == [espera]


def test_modelo_unico_repete_com_espera(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream):
        chamadas.append(model)
        return quota_response() if len(chamadas) == 1 else ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["unico"], max_attempts=2)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert chamadas == ["unico", "unico"]


def test_stream_traduzido_para_openai(monkeypatch):
    sse = (
        'data: {"candidates": [{"content": {"parts": [{"text": "oi"}]},'
        ' "finishReason": "STOP"}]}\n\n'
        "data: [DONE]\n\n"
    )

    async def fake_generate(client, config, model, payload, stream):
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client, stream=True)

    assert resposta.status_code == 200
    assert "data: [DONE]" in resposta.text
    chunks = [line for line in resposta.text.splitlines() if line.startswith("data: {")]
    primeiro = json.loads(chunks[0][6:])
    assert primeiro["choices"][0]["delta"]["role"] == "assistant"
    ultimo = json.loads(chunks[-1][6:])
    assert ultimo["choices"][0]["finish_reason"] == "stop"


def test_sem_api_key_responde_401(monkeypatch):
    async def fake_generate(*args, **kwargs):  # pragma: no cover - nao deve ser chamado
        raise AssertionError("nao deveria chamar o Gemini sem chave")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    state = state_with(["m1"])
    state.config.api_key = ""
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 401
    assert resposta.json()["error"]["code"] == 401
