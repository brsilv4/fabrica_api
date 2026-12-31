"""Cliente do CoinGecko: busca o top 100 por valor de mercado."""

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


class CoinGeckoError(Exception):
    """Falha de rede, tempo ou resposta de erro. A mensagem pode sair em /health."""


async def fetch_top_markets(
    client: httpx2.AsyncClient, api_key: SecretStr
) -> list[Coin]:
    """Faz uma única chamada a /coins/markets; o cliente é de quem chama."""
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
        raise CoinGeckoError("top 100: tempo esgotado") from None
    except httpx2.RequestError:
        raise CoinGeckoError("top 100: falha de rede") from None
    if response.status_code != 200:
        raise CoinGeckoError(f"top 100: HTTP {response.status_code}")
    return parse_markets(response.content)
