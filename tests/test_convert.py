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


def test_schema_remove_chaves_recusadas_pelo_gemini():
    body = {
        "messages": [{"role": "user", "content": "oi"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "le",
                    "parameters": {
                        "$schema": "http://json-schema.org/draft-07/schema#",
                        "type": "object",
                        "properties": {
                            "start_line": {
                                "type": "integer",
                                "exclusiveMinimum": 0,
                                "default": 1,
                            },
                            "mode": {"const": "fast"},
                            "limit": {"type": "integer", "exclusiveMaximum": 500},
                        },
                        "required": ["start_line"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
    }

    params = proxy.to_gemini_payload(body)["tools"][0]["functionDeclarations"][0][
        "parameters"
    ]

    assert "$schema" not in params
    assert "additionalProperties" not in params
    assert params["properties"]["start_line"] == {"type": "integer", "default": 1}
    assert params["properties"]["limit"] == {"type": "integer"}
    # `const` virou `enum`, que o Gemini aceita
    assert params["properties"]["mode"] == {"enum": ["fast"]}
    assert params["required"] == ["start_line"]


def test_schema_required_so_com_propriedades_definidas():
    body = {
        "messages": [{"role": "user", "content": "oi"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "edit",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path", "$ref-sumiu"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "sem_props",
                    "parameters": {"type": "object", "required": ["x"]},
                },
            },
        ],
    }

    decls = proxy.to_gemini_payload(body)["tools"][0]["functionDeclarations"]

    assert decls[0]["parameters"]["required"] == ["path"]
    assert "required" not in decls[1]["parameters"]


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


def test_thought_signature_volta_ao_gemini_pelo_tool_call_id():
    assinatura = "CgsIBRgBKiQKInNpZy1vcGFjYS1kby1nZW1pbmk"
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "functionCall": {"name": "list_files", "args": {"path": "."}},
                            "thoughtSignature": assinatura,
                        }
                    ]
                },
                "finishReason": "STOP",
            }
        ]
    }
    cache = proxy.ThoughtSignatureCache()

    converted = proxy.to_openai_response(data, "gemini-3-flash-preview", cache)
    chamada = converted["choices"][0]["message"]["tool_calls"][0]

    assert chamada["extra_content"]["google"]["thought_signature"] == assinatura
    assert cache.obter(chamada["id"]) == assinatura

    # O Cline devolve a chamada sem o campo extra: so o id sobrevive.
    body = {
        "messages": [
            {"role": "user", "content": "lista arquivos"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": chamada["id"],
                        "type": "function",
                        "function": {"name": "list_files", "arguments": '{"path": "."}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": chamada["id"], "content": "README.md"},
        ]
    }

    part = proxy.to_gemini_payload(body, cache)["contents"][1]["parts"][0]

    assert part["thoughtSignature"] == assinatura



def test_cache_frio_usa_bypass_oficial():
    """Cache ThoughtSignatureCache vazio (simula proxy reiniciado) + historico com assistant/tool_calls => a part functionCall sai com thoughtSignature == proxy.SKIP_SIG e a part functionResponse tem o nome certo."""
    body = {
        "messages": [
            {"role": "user", "content": "lista arquivos"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_frio_1",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": '{"path": "."}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_frio_1", "content": "README.md"},
        ]
    }
    cache = proxy.ThoughtSignatureCache()
    payload = proxy.to_gemini_payload(body, signatures=cache)

    model_content = payload["contents"][1]
    assert model_content["role"] == "model"
    assert model_content["parts"][0]["functionCall"]["name"] == "list_files"
    assert model_content["parts"][0]["thoughtSignature"] == proxy.SKIP_SIG

    tool_content = payload["contents"][2]
    assert tool_content["role"] == "user"
    assert tool_content["parts"][0]["functionResponse"]["name"] == "list_files"
    assert tool_content["parts"][0]["functionResponse"]["response"] == {"content": "README.md"}


def test_imagem_data_uri_vira_inline_data():
    """content com image_url 'data:image/png;base64,AAA' => part {'inlineData': {'mimeType': 'image/png', 'data': 'AAA'}}."""
    body = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "veja"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                ],
            }
        ]
    }
    payload = proxy.to_gemini_payload(body)
    parts = payload["contents"][0]["parts"]
    assert parts[0] == {"text": "veja"}
    assert parts[1] == {"inlineData": {"mimeType": "image/png", "data": "AAA"}}


def test_imagem_http_e_ignorada():
    """image_url 'https://x/y.png' nao gera part nenhum (o content ja com um texto continua so com o texto)."""
    body = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "veja"},
                    {"type": "image_url", "image_url": {"url": "https://x/y.png"}},
                ],
            }
        ]
    }
    payload = proxy.to_gemini_payload(body)
    parts = payload["contents"][0]["parts"]
    assert parts == [{"text": "veja"}]


def test_thinking_com_max_tokens_pequeno_mantem_os_dois_campos():
    """documenta o comportamento atual: reasoning_effort 'low' + max_tokens 20 => generationConfig tem thinkingConfig.thinkingBudget 2048 E maxOutputTokens 20 (o thinking come o orcamento; ver README)."""
    body = {
        "messages": [{"role": "user", "content": "oi"}],
        "reasoning_effort": "low",
        "max_tokens": 20,
    }
    payload = proxy.to_gemini_payload(body)
    config = payload["generationConfig"]
    assert config["maxOutputTokens"] == 20
    assert config["thinkingConfig"] == {"thinkingBudget": 2048}

def test_assinatura_desconhecida_cai_no_bypass_oficial():
    body = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_de_outro_processo",
                        "type": "function",
                        "function": {"name": "list_files", "arguments": "{}"},
                    }
                ],
            }
        ]
    }

    part = proxy.to_gemini_payload(body, proxy.ThoughtSignatureCache())["contents"][0]["parts"][0]

    # Cache vazio (proxy reiniciado) nao pode virar 400: usa o bypass do Google.
    assert part["thoughtSignature"] == proxy.SKIP_SIG == "skip_thought_signature_validator"


def test_cache_descarta_assinaturas_antigas():
    cache = proxy.ThoughtSignatureCache(limite=2)

    for indice in range(3):
        cache.guardar(f"call_{indice}", f"sig_{indice}")

    assert cache.obter("call_0") is None
    assert cache.obter("call_1") == "sig_1"
    assert cache.obter("call_2") == "sig_2"
    assert cache.obter(None) is None


def test_esforco_de_raciocinio_vira_thinking_config():
    body = {"messages": [{"role": "user", "content": "oi"}], "reasoning_effort": "high"}

    generation = proxy.to_gemini_payload(body)["generationConfig"]

    assert generation["thinkingConfig"] == {"thinkingBudget": proxy.THINKING_BUDGETS["high"]}


def test_reasoning_do_cline_vira_thinking_config():
    body = {
        "messages": [{"role": "user", "content": "oi"}],
        "reasoning": {"enabled": True, "effort": "low"},
    }

    generation = proxy.to_gemini_payload(body)["generationConfig"]

    assert generation["thinkingConfig"] == {"thinkingBudget": 2048}


def test_reasoning_desligado_nao_manda_thinking_config():
    # desligar thinking pode ser recusado por modelo: e melhor nao mandar nada
    body = {
        "messages": [{"role": "user", "content": "oi"}],
        "reasoning": {"enabled": False},
    }

    payload = proxy.to_gemini_payload(body)

    assert "thinkingConfig" not in payload.get("generationConfig", {})


def test_origem_da_assinatura_e_reportada():
    cache = proxy.ThoughtSignatureCache()
    cache.guardar("call_conhecido", "sig-do-cache")
    origens: list[str] = []

    def chamada(call_id: str, extra: dict | None = None) -> dict:
        call = {
            "id": call_id,
            "type": "function",
            "function": {"name": "list_files", "arguments": "{}"},
        }
        if extra:
            call["extra_content"] = extra
        return call

    body = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    chamada("call_conhecido"),
                    chamada("call_sumiu"),
                    chamada("call_x", {"google": {"thought_signature": "sig-do-cliente"}}),
                ],
            }
        ]
    }

    parts = proxy.to_gemini_payload(body, cache, origens.append)["contents"][0]["parts"]

    assert origens == ["cache", "bypass", "cliente"]
    assert [part["thoughtSignature"] for part in parts] == [
        "sig-do-cache",
        proxy.SKIP_SIG,
        "sig-do-cliente",
    ]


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
