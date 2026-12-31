import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic import SecretStr

from fabrica_api.coins import Coin
from fabrica_api.collection import (
    collect_stablecoins,
    collect_top_markets,
    refresh_top_markets,
)
from fabrica_api.state import CollectionState

KEY = SecretStr("chave-falsa")
BEFORE = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)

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
OLD_COIN = Coin.model_validate(market(1, "tether"))


class Replies:
    """Responde um status por requisição; o último se repete."""

    def __init__(self, *statuses: int, body: str = BODY) -> None:
        self.statuses = statuses
        self.body = body
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        status = self.statuses[min(len(self.requests), len(self.statuses) - 1)]
        self.requests.append(request)
        return httpx2.Response(status, text=self.body)


class FakeSleep:
    """Só registra as esperas pedidas; nada dorme."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def state_with_data() -> CollectionState:
    return CollectionState(
        markets=[OLD_COIN], markets_at=BEFORE, last_error="top 100: falha de rede"
    )


async def collect(
    state: CollectionState,
    handler: Handler,
    sleep: FakeSleep | None = None,
    clock: Callable[[], datetime] = lambda: NOW,
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await collect_top_markets(state, client, KEY, clock, sleep or FakeSleep())
        assert not client.is_closed


@pytest.mark.anyio
async def test_success_stores_coins_and_time_and_clears_the_error() -> None:
    state = state_with_data()

    await collect(state, Replies(200))

    assert state.markets is not None
    assert [coin.id for coin in state.markets] == ["ethereum", "bitcoin"]
    assert state.markets_at == NOW
    assert state.last_error is None


@pytest.mark.anyio
async def test_the_request_carries_the_received_key() -> None:
    replies = Replies(200)

    await collect(CollectionState(), replies)

    assert [r.headers["x-cg-demo-api-key"] for r in replies.requests] == ["chave-falsa"]


@pytest.mark.anyio
async def test_the_clock_is_read_only_after_the_retries() -> None:
    replies, sleep = Replies(503, 200), FakeSleep()
    requests_at_reading: list[int] = []

    def clock() -> datetime:
        requests_at_reading.append(len(replies.requests))
        return NOW

    await collect(CollectionState(), replies, sleep, clock)

    assert sleep.waits == [2]
    assert requests_at_reading == [2]


@pytest.mark.anyio
async def test_persistent_failure_keeps_the_previous_data() -> None:
    state, sleep = state_with_data(), FakeSleep()

    await collect(state, Replies(503), sleep)

    assert state == CollectionState(
        markets=[OLD_COIN], markets_at=BEFORE, last_error="top 100: HTTP 503"
    )
    assert sleep.waits == [2, 4]


@pytest.mark.anyio
async def test_body_out_of_format_keeps_the_previous_data() -> None:
    state = state_with_data()

    await collect(state, Replies(200, body='{"error": "x"}'))

    assert state == CollectionState(
        markets=[OLD_COIN],
        markets_at=BEFORE,
        last_error="top 100: resposta fora do formato",
    )


@pytest.mark.anyio
async def test_failure_on_the_first_collection_leaves_no_data() -> None:
    state = CollectionState()

    await collect(state, Replies(401))

    assert state == CollectionState(last_error="top 100: HTTP 401")


@pytest.mark.anyio
async def test_unexpected_exception_propagates_and_changes_nothing() -> None:
    state = state_with_data()

    def broken(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("inesperado")

    with pytest.raises(RuntimeError):
        await collect(state, broken)

    assert state == state_with_data()


class StopLoop(Exception):
    """Encerra o laço de dentro da espera falsa."""


class IntervalSleep:
    """Na última espera do intervalo pedida, levanta StopLoop."""

    def __init__(
        self, interval: float, rounds: int, on_interval: Callable[[], None]
    ) -> None:
        self.interval = interval
        self.rounds = rounds
        self.on_interval = on_interval
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        if seconds != self.interval:
            return
        self.on_interval()
        if self.waits.count(self.interval) == self.rounds:
            raise StopLoop


async def refresh(
    state: CollectionState,
    handler: Handler,
    sleep: IntervalSleep,
    clock: Callable[[], datetime] = lambda: NOW,
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await refresh_top_markets(state, client, KEY, clock, sleep, sleep.interval)


@pytest.mark.anyio
async def test_the_loop_alternates_collection_and_interval_wait() -> None:
    replies = Replies(200)
    requests_at_wait: list[int] = []
    sleep = IntervalSleep(
        600, 3, lambda: requests_at_wait.append(len(replies.requests))
    )

    with pytest.raises(StopLoop):
        await refresh(CollectionState(), replies, sleep)

    assert requests_at_wait == [1, 2, 3]
    assert sleep.waits == [600, 600, 600]


@pytest.mark.anyio
async def test_the_interval_counts_from_the_end_of_the_collection() -> None:
    sleep = IntervalSleep(600, 1, lambda: None)

    with pytest.raises(StopLoop):
        await refresh(CollectionState(), Replies(503, 503, 200), sleep)

    assert sleep.waits == [2, 4, 600]


@pytest.mark.anyio
async def test_the_loop_survives_a_known_failure_and_recovers() -> None:
    state = CollectionState()
    snapshots: list[CollectionState] = []
    times = iter([BEFORE, NOW])
    sleep = IntervalSleep(600, 3, lambda: snapshots.append(replace(state)))

    with pytest.raises(StopLoop):
        await refresh(state, Replies(200, 401, 200), sleep, lambda: next(times))

    first, failed, recovered = snapshots
    assert first.markets is not None
    assert first.markets_at == BEFORE
    assert failed == replace(first, last_error="top 100: HTTP 401")
    assert recovered.markets_at == NOW
    assert recovered.markets is not first.markets
    assert recovered.last_error is None


@pytest.mark.anyio
async def test_the_loop_survives_an_unexpected_exception_and_recovers() -> None:
    state = CollectionState()
    snapshots: list[CollectionState] = []
    times = iter([BEFORE, NOW])
    sleep = IntervalSleep(600, 3, lambda: snapshots.append(replace(state)))
    calls: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if len(calls) == 2:
            raise RuntimeError("inesperado")
        return httpx2.Response(200, text=BODY)

    with pytest.raises(StopLoop):
        await refresh(state, reply, sleep, lambda: next(times))

    first, failed, recovered = snapshots
    assert first.markets is not None
    assert first.markets_at == BEFORE
    assert failed == replace(first, last_error="top 100: erro inesperado")
    assert failed.markets is first.markets
    assert recovered.markets_at == NOW
    assert recovered.markets is not first.markets
    assert recovered.last_error is None
    assert sleep.waits == [600, 600, 600]


@pytest.mark.anyio
async def test_an_unexpected_exception_is_logged_without_its_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state = CollectionState()
    sleep = IntervalSleep(600, 1, lambda: None)

    def raise_with_secret(request: httpx2.Request) -> httpx2.Response:
        cause = ValueError("causa com chave-falsa")
        raise RuntimeError("falha com chave-falsa") from cause

    with pytest.raises(StopLoop):
        await refresh(state, raise_with_secret, sleep)

    (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
    message = record.getMessage()
    assert "RuntimeError" in message
    assert __file__ in message
    assert "em raise_with_secret" in message
    assert "em refresh_top_markets" in message
    assert record.exc_info is None
    assert "chave-falsa" not in caplog.text
    assert all("chave-falsa" not in repr(vars(r)) for r in caplog.records)
    assert state.last_error == "top 100: erro inesperado"


STABLECOINS_BODY = json.dumps([{"id": "tether"}, {"id": "usd-coin"}])


def state_with_stablecoins() -> CollectionState:
    return CollectionState(
        stablecoin_ids={"dai"},
        stablecoins_at=BEFORE,
        last_error="top 100: falha de rede",
        stablecoins_error="stablecoins: tempo esgotado",
    )


async def collect_stable(state: CollectionState, handler: Handler) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await collect_stablecoins(state, client, KEY, lambda: NOW, FakeSleep())
        assert not client.is_closed


@pytest.mark.anyio
async def test_stablecoins_success_stores_ids_and_time_and_clears_the_error() -> None:
    state = state_with_stablecoins()

    await collect_stable(state, Replies(200, body=STABLECOINS_BODY))

    assert state == CollectionState(
        stablecoin_ids={"tether", "usd-coin"},
        stablecoins_at=NOW,
        last_error="top 100: falha de rede",
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (503, STABLECOINS_BODY, "stablecoins: HTTP 503"),
        (401, STABLECOINS_BODY, "stablecoins: HTTP 401"),
        (200, '{"error": "x"}', "stablecoins: resposta fora do formato"),
        (200, "[]", "stablecoins: lista vazia"),
    ],
)
async def test_stablecoins_failure_keeps_the_previous_data(
    status: int, body: str, message: str
) -> None:
    state = state_with_stablecoins()

    await collect_stable(state, Replies(status, body=body))

    assert state == replace(state_with_stablecoins(), stablecoins_error=message)


@pytest.mark.anyio
async def test_an_empty_first_stablecoins_list_leaves_no_data() -> None:
    state = CollectionState()

    await collect_stable(state, Replies(200, body="[]"))

    assert state == CollectionState(stablecoins_error="stablecoins: lista vazia")


@pytest.mark.anyio
async def test_stablecoins_unexpected_exception_propagates_and_changes_nothing() -> (
    None
):
    state = state_with_stablecoins()

    def broken(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("inesperado")

    with pytest.raises(RuntimeError):
        await collect_stable(state, broken)

    assert state == state_with_stablecoins()


@pytest.mark.anyio
async def test_top_markets_success_keeps_the_stablecoins_error() -> None:
    state = state_with_stablecoins()

    await collect(state, Replies(200))

    assert state.last_error is None
    assert state.stablecoins_error == "stablecoins: tempo esgotado"
