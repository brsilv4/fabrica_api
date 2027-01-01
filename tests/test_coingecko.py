import json
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta

import httpx2
import pytest
from pydantic import SecretStr

from fabrica_api.coingecko import (
    CoinGeckoError,
    KeyRefusedError,
    fetch_daily_closes,
    fetch_stablecoin_ids,
    fetch_top_markets,
)
from fabrica_api.coins import Coin, MarketsFormatError

KEY = SecretStr("chave-falsa")

Handler = Callable[[httpx2.Request], httpx2.Response]
Step = httpx2.Response | type[httpx2.RequestError]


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


class FakeSleep:
    """Só registra as esperas pedidas; nada dorme."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


class Script:
    """Responde um passo por requisição; o último se repete."""

    def __init__(self, *steps: Step) -> None:
        self.steps = steps
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        step = self.steps[min(len(self.requests), len(self.steps) - 1)]
        self.requests.append(request)
        if isinstance(step, httpx2.Response):
            return step
        raise step("valor ruim: chave-falsa", request=request)


def ok() -> httpx2.Response:
    return httpx2.Response(200, text=BODY)


def error(status: int, retry_after: str | None = None) -> httpx2.Response:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx2.Response(status, headers=headers)


async def fetch(
    handler: Handler,
    sleep: FakeSleep | None = None,
    *,
    follow_redirects: bool = False,
) -> list[Coin]:
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=follow_redirects
    ) as client:
        return await fetch_top_markets(client, KEY, sleep or FakeSleep())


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
    script, sleep = Script(error_type), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == message
    assert len(script.requests) == 3
    assert sleep.waits == [2, 4]
    assert "chave-falsa" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.anyio
async def test_body_out_of_format_raises_the_format_error() -> None:
    with pytest.raises(MarketsFormatError):
        await fetch(lambda request: httpx2.Response(200, json={"error": "x"}))


@pytest.mark.anyio
async def test_the_injected_client_stays_open() -> None:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, text=BODY))

    async with httpx2.AsyncClient(transport=transport) as client:
        await fetch_top_markets(client, KEY, FakeSleep())

        assert not client.is_closed


@pytest.mark.anyio
async def test_success_on_the_first_attempt_does_not_wait() -> None:
    script, sleep = Script(ok()), FakeSleep()

    await fetch(script, sleep)

    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [error(429), error(503), httpx2.ConnectError, httpx2.ReadTimeout],
)
async def test_transient_failure_followed_by_success_returns_the_coins(
    failure: Step,
) -> None:
    script, sleep = Script(failure, ok()), FakeSleep()

    coins = await fetch(script, sleep)

    assert [coin.id for coin in coins] == ["ethereum", "bitcoin"]
    assert len(script.requests) == 2
    assert sleep.waits == [2]


@pytest.mark.anyio
async def test_persistent_500_gives_up_after_three_attempts() -> None:
    script, sleep = Script(error(500)), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == "top 100: HTTP 500"
    assert len(script.requests) == 3
    assert sleep.waits == [2, 4]


@pytest.mark.anyio
async def test_the_error_of_the_last_attempt_is_raised() -> None:
    script = Script(error(429), error(503), httpx2.ReadTimeout)

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script)

    assert str(caught.value) == "top 100: tempo esgotado"
    assert len(script.requests) == 3


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403, 404, 302])
async def test_permanent_status_is_not_retried(status: int) -> None:
    script, sleep = Script(error(status), ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == f"top 100: HTTP {status}"
    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
async def test_body_out_of_format_is_not_retried() -> None:
    script, sleep = Script(httpx2.Response(200, json={"error": "x"}), ok()), FakeSleep()

    with pytest.raises(MarketsFormatError):
        await fetch(script, sleep)

    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
async def test_decoding_error_is_not_retried() -> None:
    script, sleep = Script(httpx2.DecodingError, ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == "top 100: falha de rede"
    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
async def test_retry_after_replaces_only_that_wait() -> None:
    script, sleep = Script(error(429, "7"), error(503), ok()), FakeSleep()

    await fetch(script, sleep)

    assert sleep.waits == [7, 4]


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("seconds", ["0", "60"])
async def test_retry_after_within_the_limit_is_used(status: int, seconds: str) -> None:
    sleep = FakeSleep()

    await fetch(Script(error(status, seconds), ok()), sleep)

    assert sleep.waits == [int(seconds)]


@pytest.mark.anyio
@pytest.mark.parametrize("seconds", ["61", "9" * 5000])
async def test_retry_after_above_the_limit_gives_up_at_once(seconds: str) -> None:
    script, sleep = Script(error(429, seconds), ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == "top 100: HTTP 429"
    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
async def test_long_retry_after_on_the_second_attempt_raises_its_error() -> None:
    script, sleep = Script(error(429), error(503, "61"), ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch(script, sleep)

    assert str(caught.value) == "top 100: HTTP 503"
    assert len(script.requests) == 2
    assert sleep.waits == [2]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "value", ["Thu, 31 Dec 2026 12:00:00 GMT", "-1", "1.5", "logo", ""]
)
async def test_retry_after_in_another_format_uses_the_default_wait(value: str) -> None:
    sleep = FakeSleep()

    await fetch(Script(error(429, value), ok()), sleep)

    assert sleep.waits == [2]


@pytest.mark.anyio
async def test_every_attempt_sends_the_same_url_and_key() -> None:
    script = Script(error(429), httpx2.ConnectError, ok())

    await fetch(script)

    assert len(script.requests) == 3
    assert len({str(request.url) for request in script.requests}) == 1
    assert [request.headers["x-cg-demo-api-key"] for request in script.requests] == [
        "chave-falsa"
    ] * 3


STABLE_BODY = json.dumps(
    [
        {"id": "tether", "market_cap_rank": None},
        {"id": "usd-coin"},
        {"id": "tether"},
    ]
)
STABLE_IDS = {"tether", "usd-coin"}


def stable_ok() -> httpx2.Response:
    return httpx2.Response(200, text=STABLE_BODY)


async def fetch_stable(
    handler: Handler,
    sleep: FakeSleep | None = None,
    *,
    follow_redirects: bool = False,
) -> set[str]:
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=follow_redirects
    ) as client:
        return await fetch_stablecoin_ids(client, KEY, sleep or FakeSleep())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "ids"), [(STABLE_BODY, STABLE_IDS), ("[]", set[str]())]
)
async def test_stablecoins_returns_the_set_of_ids(body: str, ids: set[str]) -> None:
    assert await fetch_stable(Script(httpx2.Response(200, text=body))) == ids


@pytest.mark.anyio
async def test_stablecoins_makes_one_request_with_the_key_in_the_header() -> None:
    script = Script(stable_ok())

    await fetch_stable(script)

    (request,) = script.requests
    assert request.method == "GET"
    assert str(request.url.copy_with(query=None)) == (
        "https://api.coingecko.com/api/v3/coins/markets"
    )
    assert sorted(request.url.params.multi_items()) == [
        ("category", "stablecoins"),
        ("order", "market_cap_desc"),
        ("page", "1"),
        ("per_page", "250"),
        ("vs_currency", "usd"),
    ]
    assert request.headers["x-cg-demo-api-key"] == "chave-falsa"
    assert "chave-falsa" not in str(request.url)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [error(429), error(503), httpx2.ConnectError, httpx2.ReadTimeout],
)
async def test_stablecoins_transient_failure_is_retried(failure: Step) -> None:
    script, sleep = Script(failure, stable_ok()), FakeSleep()

    assert await fetch_stable(script, sleep) == STABLE_IDS
    assert len(script.requests) == 2
    assert sleep.waits == [2]


@pytest.mark.anyio
async def test_stablecoins_persistent_500_gives_up_after_three_attempts() -> None:
    script, sleep = Script(error(500)), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch_stable(script, sleep)

    assert str(caught.value) == "stablecoins: HTTP 500"
    assert len(script.requests) == 3
    assert sleep.waits == [2, 4]


@pytest.mark.anyio
async def test_stablecoins_uses_a_short_retry_after() -> None:
    sleep = FakeSleep()

    await fetch_stable(Script(error(429, "7"), stable_ok()), sleep)

    assert sleep.waits == [7]


@pytest.mark.anyio
async def test_stablecoins_gives_up_on_a_long_retry_after() -> None:
    script, sleep = Script(error(429, "61"), stable_ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch_stable(script, sleep)

    assert str(caught.value) == "stablecoins: HTTP 429"
    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 302])
async def test_stablecoins_permanent_status_is_not_retried(status: int) -> None:
    reply = httpx2.Response(status, headers={"Location": "https://example.com/"})
    script, sleep = Script(reply, stable_ok()), FakeSleep()

    with pytest.raises(CoinGeckoError) as caught:
        await fetch_stable(script, sleep, follow_redirects=True)

    assert str(caught.value) == f"stablecoins: HTTP {status}"
    assert len(script.requests) == 1
    assert sleep.waits == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        (httpx2.ReadTimeout, "stablecoins: tempo esgotado"),
        (httpx2.ConnectError, "stablecoins: falha de rede"),
        (httpx2.DecodingError, "stablecoins: falha de rede"),
    ],
)
async def test_stablecoins_request_failure_does_not_show_the_key(
    error_type: type[httpx2.RequestError], message: str
) -> None:
    with pytest.raises(CoinGeckoError) as caught:
        await fetch_stable(Script(error_type))

    assert str(caught.value) == message
    assert "chave-falsa" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ('[{"id": "a"}, {"name": "valor-recebido"}]', ": item 1, campo id"),
        ('[{"id": 987654321}]', ": item 0, campo id"),
        ('{"error": "valor-recebido"}', ""),
    ],
)
async def test_stablecoins_body_out_of_format_is_refused_once(
    body: str, detail: str
) -> None:
    script, sleep = Script(httpx2.Response(200, text=body), stable_ok()), FakeSleep()

    with pytest.raises(MarketsFormatError) as caught:
        await fetch_stable(script, sleep)

    assert str(caught.value) == f"stablecoins: resposta fora do formato{detail}"
    assert len(script.requests) == 1
    assert sleep.waits == []
    shown = "".join(traceback.format_exception(caught.value))
    assert "valor-recebido" not in shown
    assert "987654321" not in shown


def millis(moment: datetime) -> int:
    return int(moment.timestamp()) * 1000


LAST_DAY = datetime(2026, 12, 31, tzinfo=UTC)
DAYS = [LAST_DAY - timedelta(days=back) for back in range(90, -1, -1)]
CHART = {
    "prices": [[millis(day), 100.0 + index] for index, day in enumerate(DAYS)]
    + [[millis(LAST_DAY.replace(hour=15, minute=30)), 999.0]],
    "market_caps": [[millis(LAST_DAY), None]],
    "total_volumes": "qualquer",
}


def chart_ok() -> httpx2.Response:
    return httpx2.Response(200, json=CHART)


async def fetch_closes(
    handler: Handler, sleep: FakeSleep | None = None
) -> dict[date, float]:
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=True
    ) as client:
        return await fetch_daily_closes(client, KEY, sleep or FakeSleep(), "bitcoin")


@pytest.mark.anyio
async def test_history_makes_one_request_with_the_key_only_in_the_header() -> None:
    script = Script(chart_ok())

    await fetch_closes(script)

    (request,) = script.requests
    assert request.method == "GET"
    assert str(request.url.copy_with(query=None)) == (
        "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"
    )
    assert sorted(request.url.params.multi_items()) == [
        ("days", "91"),
        ("interval", "daily"),
        ("vs_currency", "usd"),
    ]
    assert request.headers["x-cg-demo-api-key"] == "chave-falsa"
    assert "chave-falsa" not in str(request.url)


@pytest.mark.anyio
async def test_history_keeps_the_midnight_points_including_the_current_day() -> None:
    closes = await fetch_closes(Script(chart_ok()))

    assert list(closes) == [day.date() for day in DAYS]
    assert len(closes) == 91
    assert closes[date(2026, 12, 31)] == 190.0


@pytest.mark.anyio
async def test_history_is_retried_after_a_429() -> None:
    script, sleep = Script(error(429), chart_ok()), FakeSleep()

    assert len(await fetch_closes(script, sleep)) == 91
    assert sleep.waits == [2]


@pytest.mark.anyio
@pytest.mark.parametrize(("status", "attempts"), [(500, 3), (401, 1), (302, 1)])
async def test_history_error_status(status: int, attempts: int) -> None:
    script = Script(error(status))

    with pytest.raises(CoinGeckoError) as caught:
        await fetch_closes(script)

    assert str(caught.value) == f"histórico bitcoin: HTTP {status}"
    assert len(script.requests) == attempts


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        "valor-recebido",
        '["valor-recebido"]',
        '{"error": "valor-recebido"}',
        '{"prices": "valor-recebido"}',
        '{"prices": ["valor-recebido"]}',
        '{"prices": [[987654321]]}',
        '{"prices": [[987654321, 1.0, 2.0]]}',
        '{"prices": [[987654321.5, 1.0]]}',
        '{"prices": [["987654321", 1.0]]}',
        '{"prices": [[null, 987654321]]}',
        '{"prices": [[-987654321, 1.0]]}',
        '{"prices": [[253402300800000, 987654321]]}',
        '{"prices": [[987654321, null]]}',
        '{"prices": [[987654321, "1.0"]]}',
        '{"prices": [[987654321, NaN]]}',
        '{"prices": [[987654321, Infinity]]}',
        '{"prices": [[987654321, 0]]}',
        '{"prices": [[0, 1.0], [987654321, -1.0]]}',
    ],
)
async def test_history_body_out_of_format_is_refused_once(body: str) -> None:
    script, sleep = Script(httpx2.Response(200, text=body), chart_ok()), FakeSleep()

    with pytest.raises(MarketsFormatError) as caught:
        await fetch_closes(script, sleep)

    assert str(caught.value) == "histórico bitcoin: resposta fora do formato"
    assert len(script.requests) == 1
    assert sleep.waits == []
    shown = "".join(traceback.format_exception(caught.value))
    assert "valor-recebido" not in shown
    assert "987654321" not in shown
    assert "253402300800000" not in shown


NON_ASCII_KEY = SecretStr("chave-falsa-é")
Search = Callable[[httpx2.AsyncClient, FakeSleep], Awaitable[object]]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("search", "label"),
    [
        (lambda c, s: fetch_top_markets(c, NON_ASCII_KEY, s), "top 100"),
        (lambda c, s: fetch_stablecoin_ids(c, NON_ASCII_KEY, s), "stablecoins"),
        (
            lambda c, s: fetch_daily_closes(c, NON_ASCII_KEY, s, "bitcoin"),
            "histórico bitcoin",
        ),
    ],
)
async def test_a_non_ascii_key_is_refused_without_request_or_trace_of_it(
    search: Search, label: str
) -> None:
    script, sleep = Script(ok()), FakeSleep()

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(script)) as client:
        with pytest.raises(KeyRefusedError) as caught:
            await search(client, sleep)

    assert str(caught.value) == f"{label}: chave com caractere fora do ASCII"
    assert script.requests == []
    assert sleep.waits == []
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    shown = "".join(traceback.format_exception(caught.value))
    assert "chave-falsa" not in str(caught.value) + repr(caught.value) + shown
