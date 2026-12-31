"""Cliente do CoinGecko: busca o top 100 por valor de mercado."""

from collections.abc import Awaitable, Callable

import httpx2
from pydantic import SecretStr

from fabrica_api.coins import Coin, parse_markets

_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
_MARKETS_PARAMS = {
    "vs_currency": "usd",
    "order": "market_cap_desc",
    "per_page": "100",
    "page": "1",
}
# Espera padrão, em segundos, antes de cada nova tentativa. São no máximo
# 3 tentativas: a primeira mais uma para cada espera.
_RETRY_DELAYS = (2.0, 4.0)
# Um Retry-After acima disto faz desistir sem esperar.
_MAX_RETRY_AFTER = 60.0


class CoinGeckoError(Exception):
    """Falha de rede, tempo ou resposta de erro. A mensagem pode sair em /health."""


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
    """Busca /coins/markets, repetindo falhas passageiras; o cliente é de quem chama.

    Levanta o erro da última tentativa feita.
    """
    for default_delay in _RETRY_DELAYS:
        try:
            return await _fetch_once(client, api_key)
        except _TransientError as error:
            delay = default_delay if error.retry_after is None else error.retry_after
            if delay > _MAX_RETRY_AFTER:
                raise
        await sleep(delay)
    return await _fetch_once(client, api_key)


async def _fetch_once(client: httpx2.AsyncClient, api_key: SecretStr) -> list[Coin]:
    try:
        response = await client.get(
            _MARKETS_URL,
            params=_MARKETS_PARAMS,
            headers={"x-cg-demo-api-key": api_key.get_secret_value()},
            # A chave não pode seguir para outro endereço.
            follow_redirects=False,
        )
    # `from None`: o texto da exceção original pode repetir o valor do cabeçalho.
    except httpx2.TimeoutException:
        raise _TransientError("top 100: tempo esgotado") from None
    except httpx2.TransportError:
        raise _TransientError("top 100: falha de rede") from None
    except httpx2.RequestError:
        raise CoinGeckoError("top 100: falha de rede") from None
    status = response.status_code
    if status == 429 or 500 <= status <= 599:
        raise _TransientError(f"top 100: HTTP {status}", _retry_after(response))
    if status != 200:
        raise CoinGeckoError(f"top 100: HTTP {status}")
    return parse_markets(response.content)


def _retry_after(response: httpx2.Response) -> float | None:
    """Lê Retry-After em segundos inteiros; outro formato é ignorado."""
    value = response.headers.get("Retry-After", "")
    if not (value.isascii() and value.isdigit()):
        return None
    # float, e não int: um número enorme vira infinito em vez de levantar erro.
    return float(value)
