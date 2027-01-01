"""Cliente do CoinGecko: top 100, ids das stablecoins e histórico diário."""

from collections.abc import Awaitable, Callable
from datetime import date

import httpx2
from pydantic import SecretStr

from fabrica_api.coins import (
    Coin,
    MarketsFormatError,
    parse_coin_ids,
    parse_daily_closes,
    parse_markets,
)

_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
_MARKETS_PARAMS = {
    "vs_currency": "usd",
    "order": "market_cap_desc",
    "per_page": "100",
    "page": "1",
}
_STABLECOINS_PARAMS = {
    "vs_currency": "usd",
    "category": "stablecoins",
    "order": "market_cap_desc",
    "per_page": "250",
    "page": "1",
}
_CHART_URL = "https://api.coingecko.com/api/v3/coins/{coin_id}/market_chart"
_CHART_PARAMS = {"vs_currency": "usd", "days": "91", "interval": "daily"}
# Espera padrão, em segundos, antes de cada nova tentativa. São no máximo
# 3 tentativas: a primeira mais uma para cada espera.
_RETRY_DELAYS = (2.0, 4.0)
# Um Retry-After acima disto faz desistir sem esperar.
_MAX_RETRY_AFTER = 60.0


class CoinGeckoError(Exception):
    """Falha de rede, tempo ou resposta de erro. A mensagem pode sair em /health."""


class KeyRefusedError(CoinGeckoError):
    """Chave recusada: HTTP 401 ou 403, ou com caractere fora do ASCII."""


class _TransientError(CoinGeckoError):
    """Falha passageira, que vale uma nova tentativa."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


async def fetch_top_markets(
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    sleep: Callable[[float], Awaitable[None]],
) -> list[Coin]:
    """Busca o top 100, repetindo falhas passageiras; o cliente é de quem chama.

    Levanta o erro da última tentativa feita.
    """
    body = await _fetch_with_retry(
        client, api_key, sleep, _MARKETS_URL, _MARKETS_PARAMS, "top 100"
    )
    return parse_markets(body)


async def fetch_stablecoin_ids(
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    sleep: Callable[[float], Awaitable[None]],
) -> set[str]:
    """Busca os ids da categoria stablecoins (uma página), com as mesmas repetições.

    O erro de formato já sai com o prefixo "stablecoins:".
    """
    body = await _fetch_with_retry(
        client, api_key, sleep, _MARKETS_URL, _STABLECOINS_PARAMS, "stablecoins"
    )
    try:
        return parse_coin_ids(body)
    except MarketsFormatError as error:
        raise MarketsFormatError(f"stablecoins: {error}") from None


async def fetch_daily_closes(
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    sleep: Callable[[float], Awaitable[None]],
    coin_id: str,
) -> dict[date, float]:
    """Busca os fechamentos diários de uma moeda, com as mesmas repetições.

    O erro de formato já sai com o prefixo "histórico {id}:".
    """
    label = f"histórico {coin_id}"
    url = _CHART_URL.format(coin_id=coin_id)
    body = await _fetch_with_retry(client, api_key, sleep, url, _CHART_PARAMS, label)
    try:
        return parse_daily_closes(body)
    except MarketsFormatError as error:
        raise MarketsFormatError(f"{label}: {error}") from None


async def _fetch_with_retry(
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    sleep: Callable[[float], Awaitable[None]],
    url: str,
    params: dict[str, str],
    label: str,
) -> bytes:
    """GET com repetição; `label` abre as mensagens de erro."""
    for default_delay in _RETRY_DELAYS:
        try:
            return await _fetch_once(client, api_key, url, params, label)
        except _TransientError as error:
            delay = default_delay if error.retry_after is None else error.retry_after
            if delay > _MAX_RETRY_AFTER:
                raise
        await sleep(delay)
    return await _fetch_once(client, api_key, url, params, label)


async def _fetch_once(
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    url: str,
    params: dict[str, str],
    label: str,
) -> bytes:
    # Conferir sem codificar: o UnicodeEncodeError guardaria a chave inteira.
    if not api_key.get_secret_value().isascii():
        raise KeyRefusedError(f"{label}: chave com caractere fora do ASCII")
    try:
        response = await client.get(
            url,
            params=params,
            headers={"x-cg-demo-api-key": api_key.get_secret_value()},
            # A chave não pode seguir para outro endereço.
            follow_redirects=False,
        )
    # `from None`: o texto da exceção original pode repetir o valor do cabeçalho.
    except httpx2.TimeoutException:
        raise _TransientError(f"{label}: tempo esgotado") from None
    except httpx2.TransportError:
        raise _TransientError(f"{label}: falha de rede") from None
    except httpx2.RequestError:
        raise CoinGeckoError(f"{label}: falha de rede") from None
    status = response.status_code
    if status == 429 or 500 <= status <= 599:
        raise _TransientError(f"{label}: HTTP {status}", _retry_after(response))
    if status in (401, 403):
        raise KeyRefusedError(f"{label}: HTTP {status}")
    if status != 200:
        raise CoinGeckoError(f"{label}: HTTP {status}")
    return response.content


def _retry_after(response: httpx2.Response) -> float | None:
    """Lê Retry-After em segundos inteiros; outro formato é ignorado."""
    value = response.headers.get("Retry-After", "")
    if not (value.isascii() and value.isdigit()):
        return None
    # float, e não int: um número enorme vira infinito em vez de levantar erro.
    return float(value)
