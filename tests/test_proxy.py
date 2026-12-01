"""Testes de rotação de modelos, fallback 429 e tradução de respostas."""

from __future__ import annotations

import json
import re
import time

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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return quota_response(segundos)

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"], max_attempts=2, retry_wait=65.0)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    # a espera e o que falta do cooldown pedido pelo upstream (que aqui vem do
    # fallback retry_wait), nao um valor fixo
    assert esperas == [pytest.approx(espera, abs=0.1)]


def test_modelo_unico_repete_com_espera(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return httpx.Response(
            200, content=content.encode(), headers={"content-type": "text/event-stream"}
        )

    return fake_generate


class StreamQueCai:
    """Resposta falsa que entrega algumas linhas e morre no meio."""

    status_code = 200

def test_aviso_de_resposta_vazia_por_max_tokens(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]
        })
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        post(client)
    assert any("resposta vazia" in line for line in state.log.lines())

def test_aviso_de_resposta_vazia_no_stream(monkeypatch):
    sse = (
        'data: {"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]}\n\n'
        "data: [DONE]\n\n"
    )
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse))
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        post(client, stream=True)
    assert any("resposta vazia" in line for line in state.log.lines())

def test_health_mostra_cooldown_restante(monkeypatch):
    cooldowns = {}
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        if model == "m1": return quota_response("50")
        return ok_response(model)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"])
    with TestClient(proxy.create_app(state)) as client:
        post(client)
        resp = client.get("/health")
        data = resp.json()
        # cooldown por modelo (o por (modelo, chave) depende da rotacao multi-chave)
        assert any(k.startswith("m1") for k in data["cooldown"])
        for k, v in data["cooldown"].items():
            if k.startswith("m1"):
                assert v > 0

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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        raise httpx.ConnectError("sem rede")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["m1"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 502
    assert "erro de rede" in resposta.text
    assert "Cota esgotada" not in resposta.text



def test_400_de_um_modelo_rotaciona_para_o_proximo(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        if model == "m1":
            return httpx.Response(
                400,
                json={"error": {"code": 400, "message": "thinking is not supported"}},
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    with TestClient(proxy.create_app(state_with(["m1", "m2"]))) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert resposta.headers["x-model-used"] == "m2"
    assert resposta.json()["choices"][0]["message"]["content"] == "ola de m2"


def test_400_em_todos_os_modelos_devolve_400(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return httpx.Response(
            400,
            json={"error": {"code": 400, "message": "thinking is not supported in this model"}},
        )

    async def fake_wait(seconds):
        raise AssertionError("nao deve esperar no 400")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    monkeypatch.setattr(proxy, "_wait", fake_wait)
    with TestClient(proxy.create_app(state_with(["m1", "m2"], max_attempts=1))) as client:
        resposta = post(client)

    assert resposta.status_code == 400
    assert "thinking is not supported in this model" in resposta.text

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

    async def fake_generate(client, config, model, payload, stream, api_key=None):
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
    async def fake_generate(client, config, model, payload, stream, api_key=None):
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


# --------------------------------------------------------------------------- #
# thoughtSignature: o Gemini 3 exige a assinatura de volta na functionCall
# --------------------------------------------------------------------------- #


def sse_com_tool_call(assinatura: str | None) -> str:
    part: dict = {"functionCall": {"name": "run_command", "args": {"command": "git status"}}}
    if assinatura:
        part["thoughtSignature"] = assinatura
    return (
        linha_sse({"candidates": [{"content": {"parts": [part]}}]})
        + linha_sse({"candidates": [{"content": {"parts": [part]}}]})  # repeticao do Gemini
        + linha_sse({"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]})
    )


def test_stream_guarda_thought_signature_por_tool_call_id(monkeypatch):
    monkeypatch.setattr(proxy, "_generate", fake_stream(sse_com_tool_call("sig-do-stream")))
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client, stream=True)

    calls = tool_calls_de(resposta)
    assert len(calls) == 1
    assert calls[0]["extra_content"]["google"]["thought_signature"] == "sig-do-stream"
    assert state.signatures.obter(calls[0]["id"]) == "sig-do-stream"


def test_assinatura_reinjetada_no_request_seguinte(monkeypatch):
    payloads: list[dict] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        payloads.append(payload)
        if len(payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "run_command",
                                            "args": {"command": "git status"},
                                        },
                                        "thoughtSignature": "sig-real",
                                    }
                                ]
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        primeira = post(client).json()
        chamada = primeira["choices"][0]["message"]["tool_calls"][0]
        # o Cline devolve a tool call sem extra_content, so com o id
        segunda = client.post(
            "/v1/chat/completions",
            json={
                "model": "ignorado",
                "messages": MESSAGES
                + [
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": chamada["id"],
                                "type": "function",
                                "function": chamada["function"],
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": chamada["id"], "content": "On branch main"},
                ],
            },
        )

    assert segunda.status_code == 200
    function_part = payloads[1]["contents"][1]["parts"][0]
    assert function_part["functionCall"]["name"] == "run_command"
    assert function_part["thoughtSignature"] == "sig-real"
    # o header diz de onde veio a assinatura deste request
    assert segunda.headers["x-thought-signature"] == "cache=1"


# --------------------------------------------------------------------------- #
# Correcoes pos-relatorio: retryDelay do 429, modelo retirado, cooldown e log
# --------------------------------------------------------------------------- #


def quota_sem_header(segundos: str) -> httpx.Response:
    """429 sem header Retry-After: o atraso so existe no corpo (caso do stream)."""
    return httpx.Response(
        429,
        json={
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "quota",
                "details": [{"retryDelay": segundos}],
            }
        },
    )


def test_429_em_stream_usa_retry_delay_do_corpo(monkeypatch):
    esperas: list[float] = []

    async def fake_wait(seconds):
        esperas.append(seconds)

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return quota_sem_header("9s")

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"], max_attempts=2, retry_wait=65.0)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client, stream=True)

    assert resposta.status_code == 429
    assert esperas == [pytest.approx(9.0, abs=0.1)]  # e nao os 65 do retry_wait
    assert resposta.headers["retry-after"] == "9"


def test_ultimo_retry_delay_vale_para_o_cliente(monkeypatch):
    atrasos = {"m1": "9s", "m2": "3s"}

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return quota_sem_header(atrasos[model])

    async def fake_wait(seconds):
        return None

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"], max_attempts=1)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    assert resposta.headers["retry-after"] == "3"  # ultimo pedido, nao o maior


def test_modelo_aposentado_sai_da_rotacao(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append(model)
        if model == "morto":
            return httpx.Response(
                404,
                json={"error": {"code": 404, "message": "no longer available to new users"}},
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["morto", "vivo"])
    with TestClient(proxy.create_app(state)) as client:
        primeira = post(client)
        segunda = post(client)
        saude = client.get("/health").json()
        modelos = [item["id"] for item in client.get("/v1/models").json()["data"]]

    assert primeira.status_code == segunda.status_code == 200
    assert chamadas == ["morto", "vivo", "vivo"]  # o morto nao foi tentado de novo
    assert "no longer available" in state.retirados["morto"]
    assert saude["retired"] == {"morto": state.retirados["morto"]}
    assert modelos == ["vivo"]


def test_todos_retirados_responde_404_sem_chamar_o_gemini(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append(model)
        return httpx.Response(404, json={"error": {"code": 404, "message": f"{model} morreu"}})

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"], max_attempts=1)
    with TestClient(proxy.create_app(state)) as client:
        primeira = post(client)
        segunda = post(client)

    assert primeira.status_code == 404
    assert segunda.status_code == 404
    assert chamadas == ["m1", "m2"]  # a segunda ja sabe que nao ha ninguem vivo
    assert "m1 morreu" in segunda.text and "m2 morreu" in segunda.text


def test_modelo_unico_espera_so_o_restante_do_cooldown(monkeypatch):
    esperas: list[float] = []

    async def fake_wait(seconds):
        esperas.append(seconds)

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return ok_response(model)

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["unico"], max_attempts=2, retry_wait=60.0)
    state.cooldown["unico"] = time.monotonic() + 5  # sobrou de um 429 anterior
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert len(esperas) == 1
    assert 0 < esperas[0] <= 5.1  # nao os 60 do retry_wait


def test_cota_diaria_nao_segura_a_requisicao(monkeypatch):
    async def fake_wait(seconds):  # pragma: no cover - nao deve dormir
        raise AssertionError(f"nao podia esperar {seconds}s")

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return quota_sem_header("58578s")  # ~16h: cota diaria esgotada

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"], max_attempts=2, retry_wait=65.0)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    assert resposta.headers["retry-after"] == "58578"
    # o modelo fica marcado ate a cota voltar: requests seguintes nem o tentam
    assert state.cooldown["m1"] > time.monotonic() + 3600


def test_log_leva_id_do_request(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"])
    with TestClient(proxy.create_app(state)) as client:
        post(client)
        post(client)

    ids = {linha.split("]")[0][-8:] for linha in state.log.lines() if "tentativa" in linha}
    assert len(ids) == 2  # um id por request
    assert all(re.match(r"\d\d:\d\d:\d\d \[\w{8}\] ", linha) for linha in state.log.lines())



def test_requests_concorrentes_compartilham_estado(monkeypatch):
    """dois requests simultaneos com asyncio.gather usando httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.create_app(state))) e o lifespan aberto manualmente; fake `_generate` que devolve 429 para 'm1' e ok para 'm2'; no fim: ambos 200, state.cooldown tem 'm1', e o total de chamadas por modelo e coerente (m1 tentado, m2 atendendo os dois)."""
    import asyncio
    import httpx

    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append(model)
        if model == "m1":
            return quota_response()
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1", "m2"])
    app = proxy.create_app(state)

    async def run_test():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async with app.router.lifespan_context(app):
                async def faz_req():
                    return await client.post("/v1/chat/completions", json={"messages": MESSAGES})

                resp1, resp2 = await asyncio.gather(faz_req(), faz_req())
                return resp1, resp2

    resp1, resp2 = asyncio.run(run_test())

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert "m1" in state.cooldown
    assert chamadas.count("m1") >= 1
    assert chamadas.count("m2") >= 1


def test_teto_de_espera_total_por_requisicao(monkeypatch):
    esperas: list[float] = []

    async def fake_wait(seconds):
        esperas.append(seconds)

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return quota_sem_header("90s")

    monkeypatch.setattr(proxy, "_wait", fake_wait)
    monkeypatch.setattr(proxy, "_generate", fake_generate)
    state = state_with(["m1"], max_attempts=4, retry_wait=90.0)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 429
    assert sum(esperas) <= proxy.MAX_TOTAL_WAIT
    assert resposta.headers["retry-after"] == "90"


def test_429_na_chave_1_atende_pela_chave_2(monkeypatch):
    chamadas: list[tuple[str, str | None]] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append((model, api_key))
        if api_key == "chave-1":
            return quota_response()
        return ok_response(model)

    async def fake_wait(seconds):
        raise AssertionError("nao deve esperar se a chave-2 atendeu")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    monkeypatch.setattr(proxy, "_wait", fake_wait)
    config = Config(models=["m1"], api_keys=["chave-1", "chave-2"], api_key="")
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert ("m1", "chave-1") in chamadas
    assert ("m1", "chave-2") in chamadas
    assert resposta.json()["choices"][0]["message"]["content"] == "ola de m1"


def test_todas_as_chaves_401(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append(api_key or "")
        return httpx.Response(401, json={"error": {"code": 401, "message": "invalid api key"}})

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    config = Config(models=["m1"], api_keys=["chave-1", "chave-2"], api_key="")
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 401
    assert "invalid api key" in resposta.text


def test_401_descarta_a_chave_e_usa_a_proxima(monkeypatch):
    chamadas: list[str] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append(api_key or "")
        if api_key == "chave-1":
            return httpx.Response(
                401, json={"error": {"code": 401, "message": "Chave 1 recusada"}}
            )
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    config = Config(models=["m1"], api_keys=["chave-1", "chave-2"], api_key="")
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    assert chamadas == ["chave-1", "chave-2"]
    assert "chave-1" in state.chaves_invalidas
    assert "chave-2" not in state.chaves_invalidas


def test_todas_as_chaves_invalidas_devolve_401(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return httpx.Response(
            403, json={"error": {"code": 403, "message": "chave bloqueada"}}
        )

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    config = Config(models=["m1", "m2"], api_keys=["chave-1", "chave-2"], api_key="")
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 401
    assert "chave bloqueada" in resposta.text
    assert state.chaves_invalidas == {"chave-1", "chave-2"}


def test_cooldown_por_modelo_e_chave(monkeypatch):
    chamadas: list[tuple[str, str]] = []

    async def fake_generate(client, config, model, payload, stream, api_key=None):
        chamadas.append((model, api_key or ""))
        if model == "m1":
            return quota_response("30")
        return ok_response(model)

    async def fake_wait(seconds):  # pragma: no cover - nao deve dormir
        raise AssertionError(f"nao podia esperar {seconds}s")

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    monkeypatch.setattr(proxy, "_wait", fake_wait)
    config = Config(models=["m1", "m2"], api_keys=["chave-1", "chave-2"], api_key="")
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        resposta = post(client)

    assert resposta.status_code == 200
    # (m1, chave-1) em cooldown nao segura (m2, chave-1)
    assert ("m2", "chave-1") in chamadas
    assert ("m1", "chave-1") in state.key_cooldown
    assert ("m2", "chave-1") not in state.key_cooldown


def test_health_mascara_as_chaves(monkeypatch):
    async def fake_generate(client, config, model, payload, stream, api_key=None):
        return ok_response(model)

    monkeypatch.setattr(proxy, "_generate", fake_generate)
    config = Config(
        models=["m1"], api_keys=["chave-secreta-1", "chave-secreta-2"], api_key=""
    )
    state = proxy.new_state(config)
    with TestClient(proxy.create_app(state)) as client:
        data = client.get("/health").json()

    texto = json.dumps(data)
    assert "chave-secreta-1" not in texto
    assert "chave-secreta-2" not in texto
    assert data["keys"] == ["chave-...a-1", "chave-...a-2"]

