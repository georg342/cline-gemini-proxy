"""Descoberta automática dos modelos que a chave da API do Gemini pode usar."""

from __future__ import annotations

from typing import Any

import httpx

METODO_MINIMO = "generateContent"


def extrair_modelos(data: dict[str, Any]) -> list[str]:
    """Nomes (sem o prefixo 'models/') que suportam generateContent, na ordem da API."""
    modelos: list[str] = []
    for item in data.get("models") or []:
        if not isinstance(item, dict):
            continue
        metodos = item.get("supportedGenerationMethods") or []
        if METODO_MINIMO not in metodos:
            continue
        nome = str(item.get("name") or "")
        if nome.startswith("models/"):
            nome = nome[len("models/") :]
        if nome and nome not in modelos:
            modelos.append(nome)
    return modelos


async def _pedir(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> list[str]:
    # shortcut: uma pagina de 1000 modelos; paginar (nextPageToken) se a conta tiver mais
    resposta = await client.get(url, params={"pageSize": 1000}, headers=headers)
    if resposta.status_code >= 400:
        motivo = (
            "chave invalida ou sem permissao"
            if resposta.status_code in (400, 403)
            else f"HTTP {resposta.status_code}"
        )
        raise ValueError(f"{motivo} ao listar modelos")
    dados = resposta.json()
    if not isinstance(dados, dict):
        raise ValueError("resposta inesperada da API")
    return extrair_modelos(dados)


async def listar_modelos(
    api_key: str,
    upstream: str,
    timeout: float = 30.0,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Pergunta para a API quais modelos a chave enxerga.

    Levanta ValueError (chave vazia, chave recusada, resposta estranha) ou
    httpx.HTTPError (rede). `client` existe para teste com MockTransport.
    """
    chave = api_key.strip()
    if not chave:
        raise ValueError("informe a API key do Gemini")
    url = f"{upstream.rstrip('/')}/models"
    headers = {"x-goog-api-key": chave}
    if client is not None:
        return await _pedir(client, url, headers)
    async with httpx.AsyncClient(timeout=timeout) as proprio:
        return await _pedir(proprio, url, headers)
