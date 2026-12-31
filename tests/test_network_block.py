"""Garante que a trava de rede do conftest.py da raiz está ativa."""

import httpx2
import pytest


def test_sync_client_cannot_reach_the_network() -> None:
    with pytest.raises(pytest.fail.Exception, match="acessar a rede"):
        httpx2.get("http://127.0.0.1:9/")


@pytest.mark.anyio
async def test_async_client_cannot_reach_the_network() -> None:
    async with httpx2.AsyncClient() as client:
        with pytest.raises(pytest.fail.Exception, match="acessar a rede"):
            await client.get("http://api.coingecko.com/")
