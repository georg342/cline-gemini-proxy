"""Servidor proxy OpenAI-compatible para a API do Gemini.

Recebe requisições no formato do Cline (OpenAI Compatible), repassa para o
Gemini e, em caso de 429, troca de modelo antes de dormir.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .config import DEFAULT_MODELS, Config

LogCallback = Callable[[str], None]

FINISH_REASONS = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
    "PROHIBITED_CONTENT": "content_filter",
    "OTHER": "stop",
}

TOOL_CHOICES = {"auto": "AUTO", "none": "NONE", "required": "ANY"}

# Orcamento de "thinking" para cada esforco pedido no formato OpenAI. Valores
# conservadores: cabem no limite do 2.5-flash (24576) e do 2.5-pro (32768).
THINKING_BUDGETS = {
    "minimal": 1024,
    "low": 2048,
    "medium": 8192,
    "high": 16384,
    "xhigh": 24576,
}

# Sem nenhum dado do Gemini por esse tempo o stream e dado como morto e o
# cliente recebe um erro, em vez de ficar esperando o timeout global de 900s.
STREAM_READ_TIMEOUT = 180.0

# Teto para a espera entre rodadas. O Google as vezes responde 429 com
# retryDelay de horas (cota diaria esgotada): segurar a requisicao dormindo
# tudo isso e pior do que devolver 429 com o `retry-after` na mao do cliente.
MAX_WAIT = 120.0

# Teto global de espera total acumulada por requisicao.
MAX_TOTAL_WAIT = 180.0



# Bypass oficial do Google quando o cliente nao preservou a thought_signature
# real. Ver https://ai.google.dev/gemini-api/docs/thought-signatures
SKIP_SIG = "skip_thought_signature_validator"


@dataclass
class ThoughtSignatureCache:
    """thoughtSignature por tool_call_id.

    O formato OpenAI nao tem campo para a assinatura de pensamento do Gemini e
    o Cline descarta o que nao conhece quando devolve a mensagem do assistant.
    Guardamos a assinatura aqui, indexada pelo id do tool_call que o proprio
    proxy gerou, e reinjetamos quando a chamada volta no historico.
    """

    limite: int = 512
    _itens: OrderedDict[str, str] = field(default_factory=OrderedDict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def guardar(self, call_id: Any, signature: Any) -> None:
        """Associa a assinatura ao id; ids velhos sao descartados (memoria limitada)."""
        if not call_id or not isinstance(signature, str) or not signature:
            return
        chave = str(call_id)
        with self._lock:
            self._itens[chave] = signature
            self._itens.move_to_end(chave)
            while len(self._itens) > self.limite:
                self._itens.popitem(last=False)

    def obter(self, call_id: Any) -> str | None:
        with self._lock:
            return self._itens.get(str(call_id)) if call_id else None


class LogBus:
    """Buffer de log em memória com assinantes (a TUI escuta aqui)."""

    def __init__(self, limit: int = 1000) -> None:
        self._lines: deque[str] = deque(maxlen=limit)
        self._lock = threading.Lock()
        self._subscribers: list[LogCallback] = []

    def emit(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        with self._lock:
            self._lines.append(line)
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(line)
            except Exception:  # noqa: BLE001 - log nao pode derrubar o proxy
                pass

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def subscribe(self, callback: LogCallback) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: LogCallback) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)


@dataclass
class State:
    """Estado compartilhado entre TUI e proxy."""

    config: Config
    log: LogBus = field(default_factory=LogBus)
    cooldown: dict[str, float] = field(default_factory=dict)
    key_cooldown: dict[tuple[str, str], float] = field(default_factory=dict)
    chaves_invalidas: set[str] = field(default_factory=set)
    signatures: ThoughtSignatureCache = field(default_factory=ThoughtSignatureCache)
    # modelo -> motivo do 404. Retirado continua retirado ate reiniciar o proxy.
    retirados: dict[str, str] = field(default_factory=dict)
    client: httpx.AsyncClient | None = None


def new_state(config: Config | None = None) -> State:
    from .config import load

    return State(config=config if config is not None else load())


# --------------------------------------------------------------------------- #
# Conversao OpenAI -> Gemini
# --------------------------------------------------------------------------- #


# Chaves que o Schema proto do Gemini nao conhece: ele responde 400
# ("Unknown name ... Cannot find field") em vez de ignorar.
GEMINI_UNSUPPORTED_SCHEMA_KEYS = {
    "$schema",
    "$id",
    "$ref",
    "$defs",
    "$comment",
    "$anchor",
    "$dynamicRef",
    "$dynamicAnchor",
    "additionalProperties",
    "strict",
    "title",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "const",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
    "dependencies",
    "dependentRequired",
    "dependentSchemas",
    "propertyNames",
    "patternProperties",
    "unevaluatedProperties",
    "unevaluatedItems",
    "if",
    "then",
    "else",
    "not",
    "contentEncoding",
    "contentMediaType",
    "contentSchema",
    "discriminator",
    "xml",
    "externalDocs",
    "uniqueItems",
}


def _clean_schema(schema: Any) -> Any:
    """Remove chaves que o Gemini recusa no schema de function calling."""
    if isinstance(schema, dict):
        clean = {
            key: _clean_schema(value)
            for key, value in schema.items()
            if key not in GEMINI_UNSUPPORTED_SCHEMA_KEYS
        }
        # `const` nao existe no Gemini; `enum` de um valor diz o mesmo.
        if "const" in schema and "enum" not in clean:
            clean["enum"] = [schema["const"]]
        # Gemini recusa 400 se `required` citar nome fora de `properties`.
        if isinstance(clean.get("required"), list):
            props = clean.get("properties")
            if isinstance(props, dict):
                filtered = [name for name in clean["required"] if name in props]
            else:
                filtered = []
            if filtered:
                clean["required"] = filtered
            else:
                clean.pop("required")
        return clean
    if isinstance(schema, list):
        return [_clean_schema(item) for item in schema]
    return schema


def _content_parts(content: Any) -> list[dict[str, Any]]:
    """Converte content do OpenAI (string ou lista) em parts do Gemini."""
    if isinstance(content, str):
        return [{"text": content}] if content else []
    parts: list[dict[str, Any]] = []
    for item in content or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text" and item.get("text"):
            parts.append({"text": item["text"]})
        elif item.get("type") == "image_url":
            url = str((item.get("image_url") or {}).get("url", ""))
            if url.startswith("data:"):
                header, _, data = url.partition(",")
                mime = header[5:].split(";")[0] or "image/png"
                parts.append({"inlineData": {"mimeType": mime, "data": data}})
    return parts


def _to_gemini_tools(tools: Any) -> list[dict[str, Any]]:
    declarations = []
    for tool in tools or []:
        function = tool.get("function") if tool.get("type") == "function" else tool
        if not isinstance(function, dict) or not function.get("name"):
            continue
        declaration: dict[str, Any] = {"name": function["name"]}
        if function.get("description"):
            declaration["description"] = function["description"]
        if isinstance(function.get("parameters"), dict):
            declaration["parameters"] = _clean_schema(function["parameters"])
        declarations.append(declaration)
    return [{"functionDeclarations": declarations}] if declarations else []


def _to_tool_config(choice: Any) -> dict[str, Any] | None:
    mode: str | None = None
    allowed: list[str] | None = None
    if isinstance(choice, str):
        mode = TOOL_CHOICES.get(choice)
    elif isinstance(choice, dict):
        name = (choice.get("function") or {}).get("name")
        if choice.get("type") == "function" and name:
            mode, allowed = "ANY", [name]
        else:
            mode = TOOL_CHOICES.get(str(choice.get("type")))
    if not mode:
        return None
    function_config: dict[str, Any] = {"mode": mode}
    if allowed:
        function_config["allowedFunctionNames"] = allowed
    return {"functionCallingConfig": function_config}


def _thinking_config(body: dict[str, Any]) -> dict[str, Any] | None:
    """Traduz o esforco de raciocinio do cliente no `thinkingConfig` do Gemini.

    Aceita `reasoning_effort` ("minimal".."xhigh"), `thinking_budget` numerico e
    `reasoning: {"effort": ...}` (formato que o Cline manda). `enabled: false`
    NAO vira `thinkingBudget: 0`: desligar thinking e recusado por alguns
    modelos, e o padrao do Gemini ja e responder sem gastar com isso.
    """
    budget = body.get("thinking_budget")
    if isinstance(budget, (int, float)) and budget >= 0:
        return {"thinkingBudget": int(budget)}
    esforco = body.get("reasoning_effort")
    reasoning = body.get("reasoning")
    if isinstance(reasoning, dict):
        budget = reasoning.get("budget_tokens") or reasoning.get("max_tokens")
        if isinstance(budget, (int, float)) and budget >= 0:
            return {"thinkingBudget": int(budget)}
        if reasoning.get("effort"):
            esforco = reasoning["effort"]
    if isinstance(esforco, str):
        escolhido = THINKING_BUDGETS.get(esforco.strip().lower())
        if escolhido is not None:
            return {"thinkingBudget": escolhido}
    return None


def to_gemini_payload(
    body: dict[str, Any],
    signatures: ThoughtSignatureCache | None = None,
    on_signature: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Converte um request chat.completions do OpenAI no payload do Gemini.

    `signatures` e o cache onde as thought_signature das tool calls ficaram
    guardadas: o formato OpenAI nao carrega esse campo de volta no historico.
    `on_signature` recebe a origem de cada assinatura ("cliente", "cache" ou
    "bypass") para o log e para o header `x-thought-signature`.
    """
    system_chunks: list[str] = []
    tool_names: dict[str, str] = {}
    contents: list[dict[str, Any]] = []

    for message in body.get("messages") or []:
        role = message.get("role")
        content = message.get("content")
        if role in ("system", "developer"):
            if isinstance(content, str):
                system_chunks.append(content)
            else:
                system_chunks.extend(
                    part["text"] for part in _content_parts(content) if "text" in part
                )
            continue
        if role == "tool":
            name = tool_names.get(str(message.get("tool_call_id")), "tool")
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": name,
                                "response": {"content": content or ""},
                            }
                        }
                    ],
                }
            )
            continue
        if role == "assistant":
            parts = _content_parts(content)
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                name = str(function.get("name") or "tool")
                tool_names[str(call.get("id"))] = name
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {"raw": function.get("arguments")}
                # Relê a thought_signature e reinjeta na part: sem ela o Gemini 3
                # devolve 400 "Function call is missing a thought_signature in
                # functionCall parts". Ordem: o que o cliente mandou, o cache
                # pelo tool_call_id e, por fim, o bypass oficial.
                extra = call.get("extra_content") or {}
                google_extra = extra.get("google") or {}
                do_cliente = google_extra.get("thought_signature") or call.get("thoughtSignature")
                do_cache = None
                if not do_cliente and signatures is not None:
                    do_cache = signatures.obter(call.get("id"))
                signature = do_cliente or do_cache or SKIP_SIG
                if on_signature is not None:
                    on_signature("cliente" if do_cliente else ("cache" if do_cache else "bypass"))
                parts.append(
                    {
                        "functionCall": {"name": name, "args": args},
                        "thoughtSignature": signature,
                    }
                )
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue
        parts = _content_parts(content)
        if parts:
            contents.append({"role": "user", "parts": parts})

    payload: dict[str, Any] = {"contents": contents}
    if system_chunks:
        payload["systemInstruction"] = {
            "parts": [{"text": "\n\n".join(chunk for chunk in system_chunks if chunk)}]
        }

    tools = _to_gemini_tools(body.get("tools"))
    if tools:
        payload["tools"] = tools
        tool_config = _to_tool_config(body.get("tool_choice"))
        if tool_config:
            payload["toolConfig"] = tool_config

    generation: dict[str, Any] = {}
    if body.get("temperature") is not None:
        generation["temperature"] = body["temperature"]
    if body.get("top_p") is not None:
        generation["topP"] = body["top_p"]
    max_tokens = body.get("max_tokens") or body.get("max_completion_tokens")
    if max_tokens:
        generation["maxOutputTokens"] = max_tokens
    stop = body.get("stop")
    if stop:
        generation["stopSequences"] = [stop] if isinstance(stop, str) else list(stop)
    thinking = _thinking_config(body)
    if thinking:
        generation["thinkingConfig"] = thinking
    if generation:
        payload["generationConfig"] = generation
    return payload



# --------------------------------------------------------------------------- #
# Conversao Gemini -> OpenAI
# --------------------------------------------------------------------------- #


def _usage(data: dict[str, Any]) -> dict[str, int]:
    usage = data.get("usageMetadata") or {}
    return {
        "prompt_tokens": int(usage.get("promptTokenCount") or 0),
        "completion_tokens": int(usage.get("candidatesTokenCount") or 0),
        "total_tokens": int(usage.get("totalTokenCount") or 0),
    }


def _text_of(parts: list[dict[str, Any]]) -> str:
    return "".join(
        str(part.get("text", "")) for part in parts if part.get("text") and not part.get("thought")
    )


@dataclass
class ToolCallIds:
    """Index/id estaveis das tool calls de um mesmo stream.

    O cliente agrupa os deltas de tool call pelo campo `index`. Como o Gemini
    manda a chamada inteira de uma vez, o caso que importa e o mesmo
    `functionCall` aparecer em dois eventos: sem isso o Cline veria duas
    ferramentas (ou, com id e index iguais, juntaria os argumentos e quebraria
    o JSON).
    """

    _vistos: dict[tuple[str, str, int], tuple[int, str]] = field(default_factory=dict)

    def obter(self, name: str, arguments: str, ocorrencia: int = 0) -> tuple[int, str, bool]:
        """Devolve (index, id, e_nova) da chamada; repeticao conta como nao nova."""
        chave = (name, arguments, ocorrencia)
        if chave not in self._vistos:
            self._vistos[chave] = (len(self._vistos), f"call_{uuid.uuid4().hex[:12]}")
            index, call_id = self._vistos[chave]
            return index, call_id, True
        index, call_id = self._vistos[chave]
        return index, call_id, False


def _tool_calls(
    parts: list[dict[str, Any]],
    ids: ToolCallIds | None = None,
    signatures: ThoughtSignatureCache | None = None,
) -> list[dict[str, Any]]:
    """Converte functionCall em tool_calls do OpenAI.

    Com `ids` (streaming) a chamada ganha `index` e id estavel, e uma repeticao
    do mesmo `functionCall` nao e emitida de novo. Sem `ids` (resposta unica)
    o formato e o de `message.tool_calls`, que nao tem `index`.

    `thoughtSignature` vai para `extra_content.google.thought_signature`
    (extensao OpenAI-compativel, igual ao OpenRouter) e para `signatures`,
    indexada pelo id gerado: o cliente nem sempre devolve o campo extra.
    """
    calls: list[dict[str, Any]] = []
    ocorrencias: dict[tuple[str, str], int] = {}
    for part in parts:
        function = part.get("functionCall")
        if not function:
            continue
        name = str(function.get("name") or "tool")
        arguments = json.dumps(function.get("args") or {}, ensure_ascii=False)
        chave = (name, arguments)
        ocorrencia = ocorrencias.get(chave, 0)
        ocorrencias[chave] = ocorrencia + 1
        call: dict[str, Any] = {
            "id": f"call_{uuid.uuid4().hex[:12]}",
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }
        signature = part.get("thoughtSignature")
        if signature:
            call["extra_content"] = {"google": {"thought_signature": signature}}
        if ids is None:
            if signatures is not None:
                signatures.guardar(call["id"], signature)
            calls.append(call)
            continue
        index, call_id, nova = ids.obter(name, arguments, ocorrencia)
        if not nova:
            continue  # o Gemini repetiu a mesma chamada: ja foi enviada
        call["id"] = call_id
        call["index"] = index
        if signatures is not None:
            signatures.guardar(call_id, signature)
        calls.append(call)
    return calls


def to_openai_response(
    data: dict[str, Any], model: str, signatures: ThoughtSignatureCache | None = None
) -> dict[str, Any]:
    candidate = (data.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    calls = _tool_calls(parts, signatures=signatures)
    text = _text_of(parts)
    message: dict[str, Any] = {
        "role": "assistant",
        "content": text if (text or not calls) else None,
    }
    if calls:
        message["tool_calls"] = calls
    finish = (
        "tool_calls"
        if calls
        else FINISH_REASONS.get(str(candidate.get("finishReason") or "STOP"), "stop")
    )
    return {
        "id": data.get("responseId") or f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": _usage(data),
    }


def _chunk(
    completion_id: str,
    created: int,
    model: str,
    delta: dict[str, Any],
    finish: str | None = None,
) -> str:
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _error_event(message: str, kind: str = "upstream_error", code: int = 502) -> str:
    """Evento `error` no meio do stream; os clientes OpenAI levantam excecao com ele."""
    payload = {"error": {"message": message, "type": kind, "code": code}}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_openai(
    response: httpx.Response,
    model: str,
    log: LogCallback | None = None,
    signatures: ThoughtSignatureCache | None = None,
) -> AsyncIterator[str]:
    """Traduz o SSE do Gemini para chunks no formato OpenAI.

    Nada termina em silencio: erro no corpo do Gemini, prompt bloqueado, queda
    de conexao, tempo esgotado sem resposta ou stream que acaba sem
    `finishReason` viram um evento `error` (e vao para o log) antes do `[DONE]`,
    para o cliente nao confundir falha com resposta vazia ou truncada.
    """
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    finish = "stop"
    concluido = False  # o Gemini confirmou o fim (finishReason) ou mandou [DONE]
    ids = ToolCallIds()
    falha: str | None = None
    houve_conteudo = False

    yield _chunk(completion_id, created, model, {"role": "assistant", "content": ""})
    try:
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw:
                continue
            if raw == "[DONE]":
                concluido = True
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            falha = _body_error(data)
            if falha:
                break
            candidate = (data.get("candidates") or [{}])[0]
            parts = (candidate.get("content") or {}).get("parts") or []
            delta: dict[str, Any] = {}
            text = _text_of(parts)
            if text:
                delta["content"] = text
                houve_conteudo = True
            calls = _tool_calls(parts, ids, signatures)
            if calls:
                delta["tool_calls"] = calls
                finish = "tool_calls"
                houve_conteudo = True
            reason = candidate.get("finishReason")
            if reason:
                concluido = True
                if finish != "tool_calls":
                    finish = FINISH_REASONS.get(str(reason), "stop")
            if delta:
                yield _chunk(completion_id, created, model, delta)
    except (httpx.HTTPError, OSError) as exc:
        falha = f"conexao com o Gemini caiu no meio do stream: {exc!r}"
    except Exception as exc:  # pragma: no cover - defensivo
        falha = f"erro inesperado no meio do stream: {exc!r}"
    finally:
        await response.aclose()

    if falha:
        if log:
            log(f"stream {model} interrompido: {falha}")
        yield _error_event(f"{model}: {falha}")
    elif not concluido:
        motivo = f"{model}: stream acabou sem finishReason (resposta incompleta)"
        if log:
            log(motivo)
        yield _error_event(motivo)
    else:
        if not houve_conteudo and finish == "length" and log:
            log("resposta vazia: maxOutputTokens consumido pelo raciocinio; aumente max_tokens")
        yield _chunk(completion_id, created, model, {}, finish)
    yield "data: [DONE]\n\n"



# --------------------------------------------------------------------------- #
# Chamada ao upstream com rotacao de modelos
# --------------------------------------------------------------------------- #


def _retry_after(response: httpx.Response, data: dict[str, Any] | None) -> float | None:
    """Extrai Retry-After do header ou do RetryInfo do erro do Gemini."""
    header = response.headers.get("retry-after")
    if header:
        try:
            return max(float(header), 0.0)
        except ValueError:
            pass
    details = ((data or {}).get("error") or {}).get("details") or []
    for detail in details:
        delay = detail.get("retryDelay")
        if isinstance(delay, str) and delay.endswith("s"):
            try:
                return max(float(delay[:-1]), 0.0)
            except ValueError:
                continue
    return None


def _endpoint(config: Config, model: str, stream: bool) -> str:
    action = "streamGenerateContent?alt=sse" if stream else "generateContent"
    return f"{config.upstream}/models/{model}:{action}"


async def _generate(
    client: httpx.AsyncClient,
    config: Config,
    model: str,
    payload: dict[str, Any],
    stream: bool,
    api_key: str | None = None,
) -> httpx.Response:
    """Uma chamada ao Gemini. Separada para permitir teste com fake."""
    # Stream usa timeout de leitura curto: conexao morta vira erro em minutos,
    # em vez de 900s de tela parada sem nenhuma explicacao.
    timeout = (
        httpx.Timeout(connect=20.0, read=STREAM_READ_TIMEOUT, write=60.0, pool=None)
        if stream
        else httpx.USE_CLIENT_DEFAULT
    )
    key = api_key if api_key is not None else config.resolved_api_key()
    return await client.post(
        _endpoint(config, model, stream),
        json=payload,
        headers={"x-goog-api-key": key},
        timeout=timeout,
    )


async def _discard(response: httpx.Response) -> None:
    try:
        await response.aread()
    finally:
        await response.aclose()


async def _wait(seconds: float) -> None:
    """Espera entre ciclos; separada para o teste medir sem dormir de verdade."""
    await asyncio.sleep(seconds)


def _tem_cooldown_por_chave(state: "State", model: str) -> bool:
    """True se este modelo ja tem cooldown registrado por chave."""
    return any(m == model for (m, _) in state.key_cooldown)


def _chaves_livres(state: "State", model: str, chaves: list[str], agora: float) -> list[str]:
    """Chaves que podem ser tentadas agora neste modelo.

    Cooldown de modelo (`state.cooldown`) vale para o modelo inteiro quando nao
    ha registro por chave (ex.: estado que veio de um 429 antigo ou de um
    restart). Com cooldown por chave (`state.key_cooldown`), cada chave cai
    sozinha e as outras continuam valendo.
    """
    if state.cooldown.get(model, 0.0) > agora and not _tem_cooldown_por_chave(state, model):
        return []
    return [
        chave
        for chave in chaves
        if chave not in state.chaves_invalidas
        and state.key_cooldown.get((model, chave), 0.0) <= agora
    ]


def _liberacao(state: "State", model: str, chaves: list[str], agora: float) -> float:
    """Instante em que este modelo volta a ter pelo menos uma chave utilizavel."""
    if not _tem_cooldown_por_chave(state, model):
        return max(state.cooldown.get(model, 0.0), agora)
    candidatos = [
        max(state.key_cooldown.get((model, chave), 0.0), agora)
        for chave in chaves
        if chave not in state.chaves_invalidas
    ]
    return min(candidatos) if candidatos else agora


def _rotulos(chaves: list[str]) -> dict[str, str]:
    """Apelido publico de cada chave: posicao na lista, nunca o valor."""
    return {chave: f"#{i}" for i, chave in enumerate(chaves, 1)}


def _json_or_none(response: httpx.Response) -> dict[str, Any] | None:
    try:
        data = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _error_message(data: dict[str, Any] | None) -> str | None:
    if not data:
        return None
    error = data.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("status") or "") or None
    if isinstance(error, str):
        return error
    return None


def _block_message(data: dict[str, Any] | None) -> str | None:
    """Motivo de bloqueio que o Gemini devolve no promptFeedback (sem candidates)."""
    feedback = (data or {}).get("promptFeedback")
    if isinstance(feedback, dict):
        reason = feedback.get("blockReason")
        if reason:
            return f"prompt bloqueado pelo Gemini ({reason})"
    return None


def _body_error(data: dict[str, Any] | None) -> str | None:
    """Erro no corpo: o Gemini pode responder HTTP 200 com {"error": ...} ou bloquear."""
    return _error_message(data) or _block_message(data)


def _error_response(status: int, message: str, kind: str = "upstream_error") -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": kind, "code": status}},
    )



@dataclass
class Upstream:
    """Resultado da rotacao: resposta do Gemini ou erro ja formatado."""

    model: str = ""
    response: httpx.Response | None = None
    error: JSONResponse | None = None
    # origem -> quantidade de thought_signature usadas ("cliente"/"cache"/"bypass")
    signatures: dict[str, int] = field(default_factory=dict)


def _signature_headers(signatures: dict[str, int]) -> dict[str, str]:
    """Header que diz de onde veio cada thoughtSignature deste request."""
    if not signatures:
        return {}
    partes = ";".join(f"{origem}={qtd}" for origem, qtd in sorted(signatures.items()))
    return {"x-thought-signature": partes}


async def call_gemini(
    state: State, body: dict[str, Any], stream: bool, log: LogCallback | None = None
) -> Upstream:
    """Percorre os modelos na ordem configurada e troca de modelo a cada 429.

    `log` recebe as linhas ja prefixadas com o id do request; sem ele, cai no
    LogBus do state.
    """
    emit = log or state.log.emit
    config = state.config
    models = [model.strip() for model in config.models if model.strip()] or [DEFAULT_MODELS[0]]
    assinaturas: dict[str, int] = {}

    def _conta(origem: str) -> None:
        assinaturas[origem] = assinaturas.get(origem, 0) + 1

    payload = to_gemini_payload(body, state.signatures, _conta)
    chaves = config.resolved_api_keys()
    client = state.client
    if client is None:  # pragma: no cover - so acontece sem lifespan
        return Upstream(error=_error_response(500, "cliente HTTP nao inicializado"))
    if not chaves:
        return Upstream(
            error=_error_response(
                401, "Defina GEMINI_API_KEY ou informe a chave na TUI", "invalid_api_key"
            )
        )

    if assinaturas:
        emit(
            "thoughtSignature: "
            + ", ".join(f"{origem}={qtd}" for origem, qtd in sorted(assinaturas.items()))
        )

    rotulos = _rotulos(chaves)
    if all(chave in state.chaves_invalidas for chave in chaves):
        return Upstream(
            error=_error_response(
                401,
                "Todas as chaves configuradas foram recusadas pelo Gemini",
                "invalid_api_key",
            ),
            signatures=assinaturas,
        )

    attempts = max(config.max_attempts, 1)
    rotation = len(models) > 1
    fallback_wait = max(config.retry_wait, 0.0)
    retry_after: float | None = None
    retry_after_final: float | None = None
    last_error = "cota esgotada"
    indisponiveis: dict[str, str] = {}  # modelo -> motivo do 404 visto nesta chamada
    falha_upstream: tuple[int, str] | None = None  # (status, mensagem) de 5xx ou rede
    falha_cliente: tuple[int, str] | None = None  # (status, mensagem) de 400 (nao 401/403/404)
    total_wait = 0.0

    for attempt in range(1, attempts + 1):
        cota_esgotada = False
        for model in models:
            if model in state.retirados or model in indisponiveis:
                # ja foi dado como aposentado: nao volta para a rotacao
                continue
            agora = time.monotonic()
            livres = _chaves_livres(state, model, chaves, agora)
            if not livres:
                # Nenhuma chave deste modelo serve agora: o modelo inteiro esta
                # sem cota, ou todas as chaves dele estao em cooldown. Outro
                # modelo da lista pode atender; se nenhum atender, a espera no
                # fim da rodada resolve.
                cota_esgotada = True
                falta = _liberacao(state, model, chaves, agora) - agora
                emit(f"pula {model}: sem chave livre por mais {falta:.0f}s")
                continue
            for chave in livres:
                emit(f"tentativa {attempt}/{attempts} modelo {model} chave {rotulos[chave]}")
                try:
                    response = await _generate(client, config, model, payload, stream, api_key=chave)
                except httpx.HTTPError as exc:
                    emit(f"erro de rede em {model} com chave {rotulos[chave]}: {exc}")
                    last_error = f"erro de rede em {model}: {exc}"
                    falha_upstream = (502, last_error)
                    continue

                if response.status_code == 429:
                    cota_esgotada = True
                    await _discard(response)
                    delay = _retry_after(response, _json_or_none(response))
                    if delay is not None:
                        retry_after = delay
                    vencimento = time.monotonic() + (delay or fallback_wait)
                    state.key_cooldown[(model, chave)] = vencimento
                    # cooldown de modelo continua existindo para /health e para
                    # quem vem de estado antigo; com registro por chave, quem
                    # manda e o cooldown da chave.
                    state.cooldown[model] = vencimento
                    emit(
                        f"429 em {model} com chave {rotulos[chave]}"
                        + (f" (retry-after {delay:.0f}s)" if delay else "")
                        + (" -> proxima chave/modelo" if (len(chaves) > 1 or rotation) else "")
                    )
                    last_error = f"429 em {model}"
                    continue

                if response.status_code in (401, 403):
                    message = _error_message(_json_or_none(response)) or f"HTTP {response.status_code}"
                    await _discard(response)
                    state.chaves_invalidas.add(chave)
                    emit(f"{response.status_code} na chave {rotulos[chave]} -> chave marcada como invalida")
                    if all(c in state.chaves_invalidas for c in chaves):
                        return Upstream(error=_error_response(401, message, "invalid_api_key"), signatures=assinaturas)
                    last_error = f"chave invalida: {message}"
                    continue

                if response.status_code == 404:
                    message = _error_message(_json_or_none(response)) or f"HTTP 404 de {model}"
                    await _discard(response)
                    indisponiveis[model] = message
                    state.retirados[model] = message
                    last_error = f"404 em {model}: {message}"
                    emit(f"404 em {model}: {message} -> retirado da rotacao")
                    break  # sai do laco de chaves para este modelo

                if response.status_code >= 500:
                    message = _error_message(_json_or_none(response)) or f"HTTP {response.status_code}"
                    await _discard(response)
                    last_error = f"{response.status_code} em {model}: {message}"
                    falha_upstream = (response.status_code, f"{model}: {message}")
                    emit(
                        f"erro {response.status_code} em {model}: {message}"
                        + (" -> proximo" if (len(chaves) > 1 or rotation) else "")
                    )
                    continue

                if response.status_code == 400:
                    message = (
                        _error_message(_json_or_none(response))
                        or f"HTTP 400 de {model}"
                    )
                    emit(f"400 em {model}: {message}" + (" -> proximo" if (len(chaves) > 1 or rotation) else ""))
                    await _discard(response)
                    last_error = f"400 em {model}: {message}"
                    falha_cliente = (400, message)
                    continue

                if response.status_code >= 400:
                    message = (
                        _error_message(_json_or_none(response))
                        or f"HTTP {response.status_code} de {model}"
                    )
                    emit(f"erro {response.status_code} em {model}: {message}")
                    await _discard(response)
                    return Upstream(
                        error=_error_response(response.status_code, message), signatures=assinaturas
                    )

                emit(f"ok {model} com chave {rotulos[chave]}")
                return Upstream(model=model, response=response, signatures=assinaturas)

        vivos = [m for m in models if m not in state.retirados and m not in indisponiveis]
        if attempt >= attempts or not cota_esgotada or not vivos:
            break
        now = time.monotonic()
        countdown = min(_liberacao(state, m, chaves, now) - now for m in vivos)
        restante = max(countdown, 0.0)
        wait = retry_after if retry_after is not None else (restante or fallback_wait)
        if wait > MAX_WAIT or (total_wait + wait) > MAX_TOTAL_WAIT:
            # cota diaria (retryDelay de horas) ou teto total ultrapassado
            emit(f"espera de {wait:.0f}s (total acumulado {total_wait:.0f}s) passa do limite -> 429 ao cliente")
            break
        emit(f"todos os modelos esgotados ({', '.join(vivos)}); aguardando {wait:.0f}s")
        await _wait(wait)
        total_wait += wait
        retry_after_final = retry_after
        for model in vivos:  # libera o cooldown depois da espera
            state.cooldown.pop(model, None)
            for chave in chaves:
                state.key_cooldown.pop((model, chave), None)
        retry_after = None

    mortos = {m: indisponiveis.get(m) or state.retirados.get(m) for m in models}
    if not [m for m in models if not mortos[m]]:
        detalhes = "; ".join(f"{nome}: {motivo}" for nome, motivo in mortos.items())
        emit(f"nenhum modelo da lista existe para esta chave: {detalhes}")
        return Upstream(
            error=_error_response(
                404,
                f"nenhum modelo da lista existe para esta chave ({detalhes}). "
                "Atualize a lista com 'descobrir modelos pela chave'.",
                "model_not_found",
            ),
            signatures=assinaturas,
        )

    if falha_upstream is not None and retry_after is None:
        # sem 429 no caminho: o problema foi do upstream (rede/5xx), nao cota
        status, message = falha_upstream
        emit(f"falhou apos {attempts} tentativa(s): {message}")
        return Upstream(error=_error_response(status, message), signatures=assinaturas)

    if falha_cliente is not None:
        # Se todos os modelos derem 400, devolve 400 com a mensagem do ultimo
        status, message = falha_cliente
        emit(f"falhou apos {attempts} tentativa(s) com 400: {message}")
        return Upstream(error=_error_response(status, message, "invalid_request_error"), signatures=assinaturas)

    emit(f"falhou apos {attempts} tentativa(s): {last_error}")
    final_retry = retry_after if retry_after is not None else retry_after_final
    hint = f" Aguarde {final_retry:.0f}s." if final_retry else ""
    error = _error_response(429, f"Cota esgotada em todos os modelos.{hint}", "rate_limit")
    if final_retry:
        error.headers["retry-after"] = str(int(final_retry))
    return Upstream(error=error, signatures=assinaturas)



# --------------------------------------------------------------------------- #
# API HTTP compativel com OpenAI (o Cline usa /v1/chat/completions)
# --------------------------------------------------------------------------- #


def create_app(state: State) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        state.client = httpx.AsyncClient(timeout=httpx.Timeout(900.0, connect=20.0))
        try:
            yield
        finally:
            await state.client.aclose()
            state.client = None

    app = FastAPI(title="cline-gemini-proxy", version="1.0.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        agora = time.monotonic()
        cooldown = {m: int(t - agora) for m, t in state.cooldown.items() if t > agora}
        keys_in_cooldown = {
            f"{m} (chave {k[:6]}...{k[-3:]})": int(t - agora)
            for (m, k), t in state.key_cooldown.items()
            if t > agora
        }
        return {
            "status": "ok",
            "models": state.config.models,
            "keys": [
                f"{k[:6]}...{k[-3:]}" if len(k) > 9 else "***"
                for k in state.config.resolved_api_keys()
            ],
            "retired": dict(state.retirados),
            "port": state.config.port,
            "cooldown": cooldown,
            "keys_in_cooldown": keys_in_cooldown,
        }

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        created = int(time.time())
        # modelo retirado (404) sai da lista: ele tambem saiu da rotacao
        ativos = [model for model in state.config.models if model not in state.retirados]
        return {
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": created, "owned_by": "google"}
                for model in ativos
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Response:
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return _error_response(400, "JSON invalido", "invalid_request_error")
        if not isinstance(body, dict) or not body.get("messages"):
            return _error_response(400, "campo messages obrigatorio", "invalid_request_error")

        # id curto por request: correlaciona as linhas do log (rotacao, retirada,
        # 429) que antes ficavam soltas e indistinguiveis entre requests.
        rid = uuid.uuid4().hex[:8]

        def log(message: str) -> None:
            state.log.emit(f"[{rid}] {message}")

        stream = bool(body.get("stream"))
        upstream = await call_gemini(state, body, stream, log)
        if upstream.error is not None:
            upstream.error.headers.update(_signature_headers(upstream.signatures))
            return upstream.error
        response = upstream.response
        if response is None:  # pragma: no cover - defensivo
            return _error_response(502, "resposta vazia do upstream")

        if stream:
            return StreamingResponse(
                stream_openai(response, upstream.model, log, signatures=state.signatures),
                media_type="text/event-stream",
                headers={
                    "cache-control": "no-cache",
                    "x-model-used": upstream.model,
                    **_signature_headers(upstream.signatures),
                },
            )

        data = _json_or_none(response)
        await _discard(response)
        if data is None:
            return _error_response(502, "resposta invalida do Gemini")
        falha = _body_error(data)
        if falha:
            log(f"erro no corpo de {upstream.model}: {falha}")
            return _error_response(502, f"{upstream.model}: {falha}")
        if not data.get("candidates"):
            log(f"{upstream.model} respondeu sem candidates")
            return _error_response(502, f"{upstream.model}: resposta sem candidates")
        converted = to_openai_response(data, upstream.model, state.signatures)
        escolha = converted["choices"][0]
        msg = escolha["message"]
        if not msg.get("content") and not msg.get("tool_calls") and escolha["finish_reason"] == "length":
            log("resposta vazia: maxOutputTokens consumido pelo raciocinio; aumente max_tokens")
        return JSONResponse(
            converted,
            headers={
                "x-model-used": upstream.model,
                **_signature_headers(upstream.signatures),
            },
        )

    return app


class ProxyServer:
    """Roda o uvicorn numa thread separada da TUI."""

    def __init__(self, state: State) -> None:
        self.state = state
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(
            self._server
            and self._server.started
            and self._thread
            and self._thread.is_alive()
        )

    def start(self) -> bool:
        if self.running:
            self.state.log.emit("proxy ja esta rodando")
            return True
        config = self.state.config
        if not config.resolved_api_key():
            self.state.log.emit("ERRO: informe a API key na TUI ou exporte GEMINI_API_KEY")
            return False

        server = uvicorn.Server(
            uvicorn.Config(
                create_app(self.state),
                host="127.0.0.1",
                port=config.port,
                log_level="warning",
                access_log=False,
                lifespan="on",
            )
        )
        thread = threading.Thread(target=self._serve, args=(server,), name="gemini-proxy", daemon=True)
        self._server, self._thread = server, thread
        thread.start()
        for _ in range(100):
            if self.running:
                self.state.log.emit(f"proxy ouvindo em {config.base_url()}")
                return True
            if not thread.is_alive():
                break
            time.sleep(0.05)
        self.state.log.emit(f"ERRO: nao subiu na porta {config.port} (porta ocupada?)")
        self._server, self._thread = None, None
        return False

    def _serve(self, server: uvicorn.Server) -> None:
        try:
            server.run()
        except Exception as exc:  # noqa: BLE001 - reporta na TUI
            self.state.log.emit(f"ERRO no servidor: {exc}")

    def stop(self, timeout: float = 5.0) -> None:
        server, thread = self._server, self._thread
        self._server, self._thread = None, None
        if server is None:
            self.state.log.emit("proxy nao esta rodando")
            return
        server.should_exit = True
        if thread is not None:
            thread.join(timeout)
        self.state.log.emit("proxy parado")