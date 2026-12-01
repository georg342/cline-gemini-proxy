"""Testes de conversão de payload e da persistência de config.toml."""

from __future__ import annotations

from app import config as config_module
from app import proxy
from app.config import Config


def test_payload_converte_tool_calls():
    body = {
        "messages": [
            {"role": "system", "content": "seja util"},
            {"role": "user", "content": "lista arquivos"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": '{"path": "."}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "README.md"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "list_files",
                    "description": "lista",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "additionalProperties": False,
                    },
                },
            }
        ],
        "max_tokens": 100,
    }

    payload = proxy.to_gemini_payload(body)

    assert payload["systemInstruction"]["parts"][0]["text"] == "seja util"
    assert payload["contents"][1]["parts"][0]["functionCall"] == {
        "name": "list_files",
        "args": {"path": "."},
    }
    assert payload["contents"][2]["parts"][0]["functionResponse"]["name"] == "list_files"
    tools = payload["tools"][0]["functionDeclarations"]
    assert "additionalProperties" not in tools[0]["parameters"]
    assert payload["generationConfig"]["maxOutputTokens"] == 100


def test_resposta_converte_function_call():
    data = {
        "responseId": "abc",
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "vou listar", "thought": False},
                        {"text": "pensando", "thought": True},
                        {"functionCall": {"name": "list_files", "args": {"path": "."}}},
                    ]
                },
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2, "totalTokenCount": 3},
    }

    converted = proxy.to_openai_response(data, "gemini-2.5-flash")

    escolha = converted["choices"][0]
    assert escolha["finish_reason"] == "tool_calls"
    assert escolha["message"]["content"] == "vou listar"
    chamada = escolha["message"]["tool_calls"][0]
    assert chamada["function"]["name"] == "list_files"
    assert chamada["function"]["arguments"] == '{"path": "."}'
    assert "index" not in chamada  # `index` so existe no delta de streaming
    assert converted["usage"]["total_tokens"] == 3


def test_config_roundtrip(tmp_path):
    caminho = tmp_path / "config.toml"
    salvo = config_module.save(
        Config(models=["a", "b"], port=9999, retry_wait=5, max_attempts=3, api_key="k"), caminho
    )
    lido = config_module.load(salvo)

    assert lido.models == ["a", "b"]
    assert (lido.port, lido.retry_wait, lido.max_attempts) == (9999, 5.0, 3)
    assert lido.api_key == "k"


def test_config_limpa_valores_invalidos():
    cfg = Config(models=["a", "a", " ", "b"], port=0, max_attempts=0).clean()

    assert cfg.models == ["a", "b"]
    assert cfg.port == 1
    assert cfg.max_attempts == 1


def test_api_key_prefere_config_e_cai_no_env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "do-ambiente")

    assert Config().resolved_api_key() == "do-ambiente"
    assert Config(api_key="da-tui").resolved_api_key() == "da-tui"
