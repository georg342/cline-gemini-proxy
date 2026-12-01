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
from collections import deque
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

# Sem nenhum dado do Gemini por esse tempo o stream e dado como morto e o
# cliente recebe um erro, em vez de ficar esperando o timeout global de 900s.
STREAM_READ_TIMEOUT = 180.0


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
    client: httpx.AsyncClient | None = None


def new_state(config: Config | None = None) -> State:
    from .config import load

    return State(config=config if config is not None else load())


# --------------------------------------------------------------------------- #
# Conversao OpenAI -> Gemini
# --------------------------------------------------------------------------- #


def _clean_schema(schema: Any) -> Any:
    """Remove chaves que o Gemini recusa no schema de function calling."""
    if isinstance(schema, dict):
        return {
            key: _clean_schema(value)
            for key, value in schema.items()
            if key not in {"$schema", "additionalProperties", "strict", "$id", "title"}
        }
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


def to_gemini_payload(body: dict[str, Any]) -> dict[str, Any]:
    """Converte um request chat.completions do OpenAI no payload do Gemini."""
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
                parts.append({"functionCall": {"name": name, "args": args}})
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
    parts: list[dict[str, Any]], ids: ToolCallIds | None = None
) -> list[dict[str, Any]]:
    """Converte functionCall em tool_calls do OpenAI.

    Com `ids` (streaming) a chamada ganha `index` e id estavel, e uma repeticao
    do mesmo `functionCall` nao e emitida de novo. Sem `ids` (resposta unica)
    o formato e o de `message.tool_calls`, que nao tem `index`.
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
        if ids is None:
            calls.append(call)
            continue
        index, call_id, nova = ids.obter(name, arguments, ocorrencia)
        if not nova:
            continue  # o Gemini repetiu a mesma chamada: ja foi enviada
        call["id"] = call_id
        call["index"] = index
        calls.append(call)
    return calls


def to_openai_response(data: dict[str, Any], model: str) -> dict[str, Any]:
    candidate = (data.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    calls = _tool_calls(parts)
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
    response: httpx.Response, model: str, log: LogCallback | None = None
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
            calls = _tool_calls(parts, ids)
            if calls:
                delta["tool_calls"] = calls
                finish = "tool_calls"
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
) -> httpx.Response:
    """Uma chamada ao Gemini. Separada para permitir teste com fake."""
    # Stream usa timeout de leitura curto: conexao morta vira erro em minutos,
    # em vez de 900s de tela parada sem nenhuma explicacao.
    timeout = (
        httpx.Timeout(connect=20.0, read=STREAM_READ_TIMEOUT, write=60.0, pool=None)
        if stream
        else httpx.USE_CLIENT_DEFAULT
    )
    return await client.post(
        _endpoint(config, model, stream),
        json=payload,
        headers={"x-goog-api-key": config.resolved_api_key()},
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


async def call_gemini(state: State, body: dict[str, Any], stream: bool) -> Upstream:
    """Percorre os modelos na ordem configurada e troca de modelo a cada 429."""
    config = state.config
    models = [model.strip() for model in config.models if model.strip()] or [DEFAULT_MODELS[0]]
    payload = to_gemini_payload(body)
    client = state.client
    if client is None:  # pragma: no cover - so acontece sem lifespan
        return Upstream(error=_error_response(500, "cliente HTTP nao inicializado"))
    if not config.resolved_api_key():
        return Upstream(
            error=_error_response(
                401, "Defina GEMINI_API_KEY ou informe a chave na TUI", "invalid_api_key"
            )
        )

    attempts = max(config.max_attempts, 1)
    rotation = len(models) > 1
    fallback_wait = max(config.retry_wait, 0.0)
    retry_after: float | None = None
    last_error = "cota esgotada"
    indisponiveis: dict[str, str] = {}  # modelo -> motivo do 404 (aposentado/fora da conta)
    falha_upstream: tuple[int, str] | None = None  # (status, mensagem) de 5xx ou rede

    for attempt in range(1, attempts + 1):
        cota_esgotada = False
        for model in models:
            if model in indisponiveis:
                continue
            now = time.monotonic()
            ready_at = state.cooldown.get(model, 0.0)
            if rotation and ready_at > now:
                state.log.emit(f"pula {model}: cota esgotada por mais {ready_at - now:.0f}s")
                continue
            state.log.emit(f"tentativa {attempt}/{attempts} modelo {model}")
            try:
                response = await _generate(client, config, model, payload, stream)
            except httpx.HTTPError as exc:
                state.log.emit(f"erro de rede em {model}: {exc}")
                last_error = f"erro de rede em {model}: {exc}"
                falha_upstream = (502, last_error)
                continue

            if response.status_code == 429:
                cota_esgotada = True
                data = None if stream else _json_or_none(response)
                delay = _retry_after(response, data)
                await _discard(response)
                retry_after = max(retry_after or 0.0, delay or 0.0) or None
                if rotation:
                    state.cooldown[model] = time.monotonic() + (delay or fallback_wait)
                state.log.emit(
                    f"429 em {model}"
                    + (f" (retry-after {delay:.0f}s)" if delay else "")
                    + (" -> proximo modelo" if rotation else "")
                )
                last_error = f"429 em {model}"
                continue

            if response.status_code == 404:
                # modelo aposentado ou fora da conta: repetir nao ajuda, tenta o proximo
                message = _error_message(_json_or_none(response)) or f"HTTP 404 de {model}"
                await _discard(response)
                indisponiveis[model] = message
                last_error = f"404 em {model}: {message}"
                state.log.emit(f"404 em {model}: {message} -> proximo modelo")
                continue

            if response.status_code >= 500:
                # erro transitorio do Gemini (503 high demand, 500): proximo modelo
                message = _error_message(_json_or_none(response)) or f"HTTP {response.status_code}"
                await _discard(response)
                last_error = f"{response.status_code} em {model}: {message}"
                falha_upstream = (response.status_code, f"{model}: {message}")
                state.log.emit(
                    f"erro {response.status_code} em {model}: {message}"
                    + (" -> proximo modelo" if rotation else "")
                )
                continue

            if response.status_code >= 400:
                message = (
                    _error_message(_json_or_none(response))
                    or f"HTTP {response.status_code} de {model}"
                )
                state.log.emit(f"erro {response.status_code} em {model}: {message}")
                await _discard(response)
                return Upstream(error=_error_response(response.status_code, message))

            state.log.emit(f"ok {model}")
            return Upstream(model=model, response=response)

        if attempt >= attempts or len(indisponiveis) == len(models) or not cota_esgotada:
            break
        wait = retry_after or fallback_wait
        state.log.emit(f"todos os modelos esgotados ({', '.join(models)}); aguardando {wait:.0f}s")
        await _wait(wait)
        for model in models:  # libera o cooldown depois da espera
            state.cooldown.pop(model, None)
        retry_after = None

    if len(indisponiveis) == len(models):
        detalhes = "; ".join(f"{nome}: {motivo}" for nome, motivo in indisponiveis.items())
        state.log.emit(f"nenhum modelo da lista esta disponivel: {detalhes}")
        return Upstream(
            error=_error_response(
                404,
                f"nenhum modelo da lista existe para esta chave ({detalhes}). "
                "Atualize a lista com 'descobrir modelos pela chave'.",
                "model_not_found",
            )
        )

    if falha_upstream is not None and retry_after is None:
        # sem 429 no caminho: o problema foi do upstream (rede/5xx), nao cota
        status, message = falha_upstream
        state.log.emit(f"falhou apos {attempts} tentativa(s): {message}")
        return Upstream(error=_error_response(status, message))

    state.log.emit(f"falhou apos {attempts} tentativa(s): {last_error}")
    hint = f" Aguarde {retry_after:.0f}s." if retry_after else ""
    error = _error_response(429, f"Cota esgotada em todos os modelos.{hint}", "rate_limit")
    if retry_after:
        error.headers["retry-after"] = str(int(retry_after))
    return Upstream(error=error)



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
        return {"status": "ok", "models": state.config.models, "port": state.config.port}

    @app.get("/v1/models")
    async def list_models() -> dict[str, Any]:
        created = int(time.time())
        return {
            "object": "list",
            "data": [
                {"id": model, "object": "model", "created": created, "owned_by": "google"}
                for model in state.config.models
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

        stream = bool(body.get("stream"))
        upstream = await call_gemini(state, body, stream)
        if upstream.error is not None:
            return upstream.error
        response = upstream.response
        if response is None:  # pragma: no cover - defensivo
            return _error_response(502, "resposta vazia do upstream")

        if stream:
            return StreamingResponse(
                stream_openai(response, upstream.model, state.log.emit),
                media_type="text/event-stream",
                headers={"cache-control": "no-cache", "x-model-used": upstream.model},
            )

        data = _json_or_none(response)
        await _discard(response)
        if data is None:
            return _error_response(502, "resposta invalida do Gemini")
        falha = _body_error(data)
        if falha:
            state.log.emit(f"erro no corpo de {upstream.model}: {falha}")
            return _error_response(502, f"{upstream.model}: {falha}")
        if not data.get("candidates"):
            state.log.emit(f"{upstream.model} respondeu sem candidates")
            return _error_response(502, f"{upstream.model}: resposta sem candidates")
        return JSONResponse(
            to_openai_response(data, upstream.model), headers={"x-model-used": upstream.model}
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

