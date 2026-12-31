"""Coleta de dados do CoinGecko para o estado em memória."""

from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx2
from pydantic import SecretStr

from fabrica_api.coingecko import CoinGeckoError, fetch_top_markets
from fabrica_api.coins import MarketsFormatError
from fabrica_api.state import CollectionState


async def collect_top_markets(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Coleta o top 100 para o estado; o cliente é de quem chama.

    Numa falha de busca ou de formato, mantém os dados anteriores e só preenche
    `last_error`. Qualquer outra exceção se propaga sem alterar o estado.
    """
    try:
        markets = await fetch_top_markets(client, api_key, sleep)
    except CoinGeckoError as error:
        state.last_error = str(error)
    except MarketsFormatError as error:
        state.last_error = f"top 100: {error}"
    else:
        # O relógio é lido depois da busca, repetições incluídas.
        state.markets_at = clock()
        state.markets = markets
        state.last_error = None


async def refresh_top_markets(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    refresh_seconds: float,
) -> None:
    """Coleta o top 100 repetidamente, até ser cancelado.

    O intervalo conta do fim de uma coleta. Uma exceção inesperada encerra o laço.
    """
    while True:
        await collect_top_markets(state, client, api_key, clock, sleep)
        await sleep(refresh_seconds)
