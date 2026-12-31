import json
import traceback
from collections.abc import Callable

import httpx2
import pytest
from pydantic import SecretStr

from fabrica_api.coingecko import CoinGeckoError, fetch_top_markets
from fabrica_api.coins import Coin, MarketsFormatError

KEY = SecretStr("chave-falsa")

Handler = Callable[[httpx2.Request], httpx2.Response]


def market(rank: int, coin_id: str) -> dict[str, object]:
    return {
        "market_cap_rank": rank,
        "id": coin_id,
        "symbol": coin_id[:3],
        "name": coin_id.title(),
        "current_price": 10.5,
        "market_cap": 1000.0,
        "price_change_percentage_24h": None,
    }


BODY = json.dumps([market(2, "ethereum"), market(1, "bitcoin")])


async def fetch(handler: Handler, *, follow_redirects: bool = False) -> list[Coin]:
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=follow_redirects
    ) as client:
        return await fetch_top_markets(client, KEY)


@pytest.mark.anyio
async def test_returns_the_coins_in_the_received_order() -> None:
    coins = await fetch(lambda request: httpx2.Response(200, text=BODY))

    assert all(isinstance(coin, Coin) for coin in coins)
    assert [coin.id for coin in coins] == ["ethereum", "bitcoin"]


@pytest.mark.anyio
async def test_makes_one_request_with_the_key_only_in_the_header() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    await fetch(reply)

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url.copy_with(query=None)) == (
        "https://api.coingecko.com/api/v3/coins/markets"
    )
    assert sorted(request.url.params.multi_items()) == [
        ("order", "market_cap_desc"),
        ("page", "1"),
        ("per_page", "100"),
        ("vs_currency", "usd"),
    ]
    assert request.headers["x-cg-demo-api-key"] == "chave-falsa"
    assert "chave-falsa" not in str(request.url)


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 429, 503])
async def test_error_status_is_reported_without_the_body(status: int) -> None:
    with pytest.raises(CoinGeckoError) as caught:
        await fetch(lambda request: httpx2.Response(status, text="corpo do erro"))

    assert str(caught.value) == f"top 100: HTTP {status}"


@pytest.mark.anyio
async def test_redirect_is_not_followed_even_if_the_client_would() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(302, headers={"Location": "https://example.com/"})

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(reply, follow_redirects=True)

    assert str(caught.value) == "top 100: HTTP 302"
    assert len(requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        (httpx2.ReadTimeout, "top 100: tempo esgotado"),
        (httpx2.ConnectTimeout, "top 100: tempo esgotado"),
        (httpx2.ConnectError, "top 100: falha de rede"),
        (httpx2.LocalProtocolError, "top 100: falha de rede"),
    ],
)
async def test_request_failure_has_a_fixed_message_without_the_key(
    error_type: type[httpx2.RequestError], message: str
) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise error_type("valor ruim: chave-falsa", request=request)

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(fail)

    assert str(caught.value) == message
    assert "chave-falsa" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.anyio
async def test_body_out_of_format_raises_the_format_error() -> None:
    with pytest.raises(MarketsFormatError):
        await fetch(lambda request: httpx2.Response(200, json={"error": "x"}))


@pytest.mark.anyio
async def test_the_injected_client_stays_open() -> None:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, text=BODY))

    async with httpx2.AsyncClient(transport=transport) as client:
        await fetch_top_markets(client, KEY)

        assert not client.is_closed
