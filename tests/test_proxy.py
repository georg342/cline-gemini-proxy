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


# --------------------------------------------------------------------------- #
# Falhas no meio do stream: nunca podem passar em silencio
# --------------------------------------------------------------------------- #


def linha_sse(payload: dict) -> str:
    """Uma linha `data: {...}` no formato que o Gemini manda no SSE."""
    return f"data: {json.dumps(payload)}\n\n"


def fake_stream(content: str):
    """_generate falso que devolve um SSE pronto."""

    async def fake_generate(client, config, model, payload, stream):
        return httpx.Response(
            200, content=content.encode(), headers={"content-type": "text/event-stream"}
        )

    return fake_generate


class StreamQueCai:
    """Resposta falsa que entrega algumas linhas e morre no meio."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, linhas: list[str]) -> None:
        self.linhas = linhas

    async def aiter_lines(self):
        for linha in self.linhas:
            yield linha
        raise httpx.ReadTimeout("upstream parou de responder")

    async def aclose(self) -> None:
        return None


def chunks_de(resposta) -> list[dict]:
    return [
        json.loads(linha[6:])
        for linha in resposta.text.splitlines()
        if linha.startswith("data: {")
    ]


def tool_calls_de(resposta) -> list[dict]:
    return [
        call
        for chunk in chunks_de(resposta)
        for call in chunk["choices"][0]["delta"].get("tool_calls") or []
    ]


def test_modelo_aposentado_404_rotaciona_para_o_proximo(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        if model == "morto":
            return httpx.Response(
                404,
                json={"error": {"code": 404, "message": "no longer available to new users"}},
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["morto", "vivo"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert resposta.headers["x-model-used"] == "vivo"
    assert resposta.json()["choices"][0]["message"]["content"] == "ola de vivo"


def test_todos_os_modelos_indisponiveis_devolve_404(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        return httpx.Response(
            404, json={"error": {"code": 404, "message": "no longer available to new users"}}
        )

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["morto1", "morto2"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 404
    assert "nenhum modelo da lista existe" in resposta.text
    assert "morto1" in resposta.text and "morto2" in resposta.text
    assert "no longer available" in resposta.text


def test_erro_503_transitorio_rotaciona_para_o_proximo(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        if model == "ocupado":
            return httpx.Response(
                503,
                json={"error": {"code": 503, "message": "This model is experiencing high demand"}},
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["ocupado", "livre"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert resposta.headers["x-model-used"] == "livre"


def test_todos_503_devolve_o_erro_sem_esperar(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        return httpx.Response(503, json={"error": {"code": 503, "message": "high demand"}})

    async def fake_wait(seconds):  # pragma: no cover - nao deve ser chamado
        raise AssertionError("nao espera quando o erro nao e cota")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    monkeypatch.setattr(proxy, "_wait", fake_wait)
    with TestClient(proxy.create_app(state_with(["m1", "m2"], max_attempts=2))) as client:
        resposta = post(client)

    assert resposta.status_code == 503
    assert "high demand" in resposta.text


def test_erro_de_rede_nao_vira_429(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        raise httpx.ConnectError("sem rede")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 502
    assert "erro de rede" in resposta.text
    assert "Cota esgotada" not in resposta.text


def test_stream_com_erro_no_corpo_avisa_o_cliente(monkeypatch):
    # HTTP 200 com erro dentro do SSE: antes o cliente recebia resposta vazia e "stop".
    erro = {"error": {"code": 500, "message": "backend explodiu", "status": "INTERNAL"}}
    monkeypatch.setattr(proxy, "_generate", fake_stream(linha_sse(erro)))
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    assert "backend explodiu" in resposta.text
    assert "data: [DONE]" in resposta.text
    assert '"finish_reason": "stop"' not in resposta.text


def test_prompt_bloqueado_no_stream_avisa(monkeypatch):
    sse = linha_sse({"promptFeedback": {"blockReason": "SAFETY"}})
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse))
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    assert "prompt bloqueado" in resposta.text
    assert "SAFETY" in resposta.text
    assert '"finish_reason": "stop"' not in resposta.text


def test_stream_que_cai_no_meio_avisa_o_cliente(monkeypatch):
    linhas = [linha_sse({"candidates": [{"content": {"parts": [{"text": "meio"}]}}]}).strip()]

    async def fake_generate(client, config, model, payload, stream):
        return StreamQueCai(linhas)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    assert "meio" in resposta.text
    assert "caiu no meio do stream" in resposta.text
    assert '"finish_reason": "stop"' not in resposta.text


def test_stream_truncado_nao_finge_que_terminou(monkeypatch):
    sse = linha_sse({"candidates": [{"content": {"parts": [{"text": "cortado"}]}}]})
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse))
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    assert "cortado" in resposta.text
    assert "sem finishReason" in resposta.text
    assert '"finish_reason": "stop"' not in resposta.text


def test_resposta_sem_candidates_vira_erro(monkeypatch):
    async def fake_generate(client, config, model, payload, stream):
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 502
    assert "SAFETY" in resposta.text


def test_tool_call_repetida_nao_vira_duas_ferramentas(monkeypatch):
    chamada = {
        "candidates": [
            {
                "content": {
                    "parts": [{"functionCall": {"name": "read_file", "args": {"path": "."}}}]
                }
            }
        ]
    }
    fim = {"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}
    sse = linha_sse(chamada) + linha_sse(chamada) + linha_sse(fim)
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse))
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    calls = tool_calls_de(resposta)
    assert len(calls) == 1
    assert calls[0]["index"] == 0
    assert calls[0]["function"]["arguments"] == '{"path": "."}'
    assert '"finish_reason": "tool_calls"' in resposta.text


def test_tool_calls_diferentes_ganham_index_crescente(monkeypatch):
    def evento(nome: str, destino: str) -> str:
        return linha_sse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"functionCall": {"name": nome, "args": {"path": destino}}}]
                        }
                    }
                ]
            }
        )

    sse = evento("read_file", ".") + evento("list_files", "app")
    sse += linha_sse({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]})
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse))
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client, stream=True)

    calls = tool_calls_de(resposta)
    assert [call["index"] for call in calls] == [0, 1]
    assert len({call["id"] for call in calls}) == 2

