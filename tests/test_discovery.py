"""Testes da descoberta de modelos pela chave da API."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.discovery import extrair_modelos, listar_modelos


def test_extrair_modelos_filtra_metodo_e_prefixo():
    dados = {
        "models": [
            {
                "name": "models/gemini-2.5-flash",
                "supportedGenerationMethods": ["generateContent", "countTokens"],
            },
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
            {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "sem_metodos"},
            "lixo",
        ]
    }

    assert extrair_modelos(dados) == ["gemini-2.5-flash", "gemini-2.0-flash"]


def test_extrair_modelos_sem_lista():
    assert extrair_modelos({}) == []


def test_listar_modelos_envia_chave_e_parametros():
    visto: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        visto["url"] = str(request.url)
        visto["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            },
        )

    async def cenario() -> list[str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await listar_modelos("chave-teste", "https://exemplo/v1beta", client=client)

    assert asyncio.run(cenario()) == ["gemini-2.5-pro"]
    assert str(visto["url"]).endswith("/models?pageSize=1000")
    headers = visto["headers"]
    assert isinstance(headers, dict)
    assert headers["x-goog-api-key"] == "chave-teste"


def test_listar_modelos_chave_recusada():
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "API key not valid"}})

    async def cenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await listar_modelos("ruim", "https://exemplo/v1beta", client=client)

    with pytest.raises(ValueError, match="chave invalida"):
        asyncio.run(cenario())


def test_listar_modelos_sem_chave_falha_antes_da_rede():
    with pytest.raises(ValueError, match="informe a API key"):
        asyncio.run(listar_modelos("   ", "https://exemplo/v1beta"))
