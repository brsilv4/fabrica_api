import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import httpx2
import pytest
from pydantic import SecretStr

from fabrica_api.coins import Coin
from fabrica_api.collection import (
    collect_histories,
    collect_stablecoins,
    collect_top_markets,
    daily_retry_wait,
    fetch_and_record_histories,
    fetch_history_round,
    histories_to_fetch,
    refresh_histories,
    refresh_stablecoins,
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

    assert state == CollectionState(key_refused=True, last_error="top 100: HTTP 401")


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
    wake_up: asyncio.Event | None = None,
) -> None:
    wake_up = wake_up or asyncio.Event()
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await refresh_top_markets(
            state, client, KEY, clock, sleep, sleep.interval, wake_up
        )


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
    assert failed == replace(first, key_refused=True, last_error="top 100: HTTP 401")
    assert not recovered.key_refused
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
    assert "em collect_top_markets" in message
    assert record.exc_info is None
    assert "chave-falsa" not in caplog.text
    assert all("chave-falsa" not in repr(vars(r)) for r in caplog.records)
    assert state.last_error == "top 100: erro inesperado"


@pytest.mark.anyio
async def test_the_loop_gives_one_notice_after_each_collection() -> None:
    wake_up = asyncio.Event()
    notices: list[tuple[bool, str | None]] = []
    state = CollectionState()

    def on_interval() -> None:
        notices.append((wake_up.is_set(), state.last_error))
        wake_up.clear()

    calls: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if len(calls) == 3:
            raise RuntimeError("inesperado")
        return httpx2.Response(200 if len(calls) == 1 else 401, text=BODY)

    with pytest.raises(StopLoop):
        await refresh(state, reply, IntervalSleep(600, 3, on_interval), wake_up=wake_up)

    assert notices == [
        (True, None),
        (True, "top 100: HTTP 401"),
        (True, "top 100: erro inesperado"),
    ]


@pytest.mark.anyio
async def test_retries_give_no_notice_before_the_collection_ends() -> None:
    wake_up = asyncio.Event()
    notices: list[tuple[float, bool]] = []

    async def sleep(seconds: float) -> None:
        notices.append((seconds, wake_up.is_set()))
        if seconds == 600:
            raise StopLoop

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(Replies(503, 503, 200))
    ) as client:
        with pytest.raises(StopLoop):
            await refresh_top_markets(
                CollectionState(), client, KEY, lambda: NOW, sleep, 600, wake_up
            )

    assert notices == [(2, False), (4, False), (600, True)]


@pytest.mark.anyio
async def test_cancelling_a_collection_stops_the_loop_without_a_notice() -> None:
    wake_up = asyncio.Event()

    def cancel_request(request: httpx2.Request) -> httpx2.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await refresh(
            CollectionState(),
            cancel_request,
            IntervalSleep(600, 1, lambda: None),
            wake_up=wake_up,
        )

    assert not wake_up.is_set()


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


DAY = date(2026, 12, 30)
DAY_MS = 86_400_000
OLD_CLOSES = {date(2026, 12, 29): 1.0}
THREE = ["bitcoin", "ethereum", "solana"]


def chart(price: float) -> str:
    instant = (DAY - date(1970, 1, 1)).days * DAY_MS
    return json.dumps({"prices": [[instant, price]]})


class Charts:
    """Responde o gráfico de cada moeda; `failures` troca status e corpo."""

    def __init__(self, failures: dict[str, tuple[int, str]] | None = None) -> None:
        self.failures = failures or {}
        self.asked: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        coin_id = request.url.path.split("/")[-2]
        self.asked.append(coin_id)
        status, body = self.failures.get(coin_id, (200, chart(len(coin_id))))
        return httpx2.Response(status, text=body)


def state_with_histories() -> CollectionState:
    return CollectionState(
        histories={"ethereum": OLD_CLOSES, "tether": OLD_CLOSES},
        histories_at=BEFORE,
        history_errors={"tether": "histórico tether: HTTP 503"},
        last_error="top 100: falha de rede",
        stablecoins_error="stablecoins: tempo esgotado",
    )


async def collect_history(
    state: CollectionState,
    handler: Handler,
    coin_ids: list[str],
    clock: Callable[[], datetime] = lambda: NOW,
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await collect_histories(state, client, KEY, clock, FakeSleep(), coin_ids)
        assert not client.is_closed


@pytest.mark.anyio
async def test_histories_are_fetched_in_order_and_timed_after_each_success() -> None:
    state, charts = CollectionState(), Charts()
    times = [datetime(2026, 12, 31, 12, minute, tzinfo=UTC) for minute in (1, 2, 3)]
    readings = iter(times)
    requests_at_reading: list[int] = []

    def clock() -> datetime:
        requests_at_reading.append(len(charts.asked))
        return next(readings)

    await collect_history(state, charts, THREE, clock)

    assert charts.asked == THREE
    assert requests_at_reading == [1, 2, 3]
    assert state == CollectionState(
        histories={
            "bitcoin": {DAY: 7.0},
            "ethereum": {DAY: 8.0},
            "solana": {DAY: 6.0},
        },
        histories_at=times[-1],
    )


@pytest.mark.anyio
async def test_a_single_history_leaves_the_other_coins_untouched() -> None:
    state, charts = state_with_histories(), Charts()

    await collect_history(state, charts, ["solana"])

    expected = state_with_histories()
    expected.histories["solana"] = {DAY: 6.0}
    expected.histories_at = NOW
    assert charts.asked == ["solana"]
    assert state == expected


@pytest.mark.anyio
async def test_a_new_history_replaces_the_previous_one_of_the_coin() -> None:
    state = state_with_histories()

    await collect_history(state, Charts(), ["ethereum"])

    # O dicionário inteiro: uma fusão manteria a data antiga.
    assert state.histories["ethereum"] == {DAY: 8.0}
    assert state.histories["tether"] == {date(2026, 12, 29): 1.0}


@pytest.mark.anyio
async def test_no_coins_means_no_request_and_no_change() -> None:
    state, charts = state_with_histories(), Charts()

    await collect_history(state, charts, [])

    assert charts.asked == []
    assert state == state_with_histories()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (503, "", "histórico ethereum: HTTP 503"),
        (200, '{"error": "x"}', "histórico ethereum: resposta fora do formato"),
        (200, '{"prices": []}', "histórico ethereum: sem fechamentos"),
    ],
)
async def test_a_failed_history_keeps_the_previous_one_and_the_others_go_on(
    status: int, body: str, message: str
) -> None:
    state = state_with_histories()

    await collect_history(state, Charts({"ethereum": (status, body)}), THREE)

    assert state.histories == {
        "bitcoin": {DAY: 7.0},
        "ethereum": OLD_CLOSES,
        "solana": {DAY: 6.0},
        "tether": OLD_CLOSES,
    }
    assert state.history_errors == {
        "ethereum": message,
        "tether": "histórico tether: HTTP 503",
    }


@pytest.mark.anyio
async def test_a_successful_history_clears_the_error_of_the_coin() -> None:
    state = state_with_histories()

    await collect_history(state, Charts(), ["tether"])

    assert state.history_errors == {}


@pytest.mark.anyio
async def test_when_every_history_fails_data_and_time_stay() -> None:
    state = state_with_histories()

    await collect_history(state, Replies(401), THREE)

    assert state.histories == state_with_histories().histories
    assert state.histories_at == BEFORE
    assert set(state.history_errors) == {*THREE, "tether"}


@pytest.mark.anyio
async def test_an_unexpected_history_exception_is_recorded_and_logged_safely(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, charts = CollectionState(), Charts()

    def reply(request: httpx2.Request) -> httpx2.Response:
        if "/ethereum/" in request.url.path:
            raise RuntimeError("falha com chave-falsa")
        return charts(request)

    await collect_history(state, reply, THREE)

    assert list(state.histories) == ["bitcoin", "solana"]
    assert state.history_errors == {"ethereum": "histórico ethereum: erro inesperado"}
    (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
    assert "RuntimeError" in record.getMessage()
    assert "histórico ethereum" in record.getMessage()
    assert record.exc_info is None
    assert "chave-falsa" not in caplog.text
    assert all("chave-falsa" not in repr(vars(r)) for r in caplog.records)


@pytest.mark.anyio
async def test_cancellation_stops_the_history_collection() -> None:
    state = CollectionState()
    asked: list[httpx2.Request] = []

    def cancel(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await collect_history(state, cancel, THREE)

    assert len(asked) == 1
    assert state == CollectionState()


class CountedSleep:
    """Registra as esperas e levanta StopLoop na de número `calls`."""

    def __init__(self, calls: int) -> None:
        self.calls = calls
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        if len(self.waits) == self.calls:
            raise StopLoop


async def refresh_stable(
    state: CollectionState,
    handler: Handler,
    sleep: Callable[[float], Awaitable[None]],
    wake_up: asyncio.Event | None = None,
) -> None:
    wake_up = wake_up or asyncio.Event()
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await refresh_stablecoins(state, client, KEY, lambda: NOW, sleep, wake_up)


def hours(*values: int) -> list[float]:
    return [value * 3600 for value in values]


def test_the_daily_retry_wait_doubles_up_to_one_day() -> None:
    waits = [daily_retry_wait(failures) for failures in range(8)]

    assert waits == hours(24, 1, 2, 4, 8, 16, 24, 24)
    assert daily_retry_wait(10_000) == 24 * 3600


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("statuses", "waits"),
    [
        ((401,), hours(1, 2, 4, 8, 16, 24, 24)),
        ((200,), hours(24, 24)),
        ((401, 401, 200, 401), hours(1, 2, 24, 1)),
    ],
)
async def test_the_stablecoins_loop_waits_according_to_the_failures(
    statuses: tuple[int, ...], waits: list[float]
) -> None:
    sleep = CountedSleep(len(waits))

    with pytest.raises(StopLoop):
        await refresh_stable(
            CollectionState(), Replies(*statuses, body=STABLECOINS_BODY), sleep
        )

    assert sleep.waits == waits


@pytest.mark.anyio
async def test_an_empty_stablecoins_list_counts_as_a_failure() -> None:
    sleep = CountedSleep(2)

    with pytest.raises(StopLoop):
        await refresh_stable(CollectionState(), Replies(200, body="[]"), sleep)

    assert sleep.waits == hours(1, 2)


@pytest.mark.anyio
async def test_the_stablecoins_loop_survives_an_unexpected_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, sleep = state_with_stablecoins(), CountedSleep(2)

    def broken(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("falha com chave-falsa")

    with pytest.raises(StopLoop):
        await refresh_stable(state, broken, sleep)

    assert sleep.waits == hours(1, 2)
    assert state == replace(
        state_with_stablecoins(), stablecoins_error="stablecoins: erro inesperado"
    )
    records = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(records) == 2
    for record in records:
        assert "stablecoins" in record.getMessage()
        assert "RuntimeError" in record.getMessage()
        assert record.exc_info is None
    assert "chave-falsa" not in caplog.text
    assert "falha com" not in caplog.text
    assert all("chave-falsa" not in repr(vars(r)) for r in caplog.records)


@pytest.mark.anyio
async def test_the_stablecoins_loop_gives_one_notice_after_each_collection() -> None:
    wake_up = asyncio.Event()
    notices: list[tuple[bool, str | None]] = []
    state = CollectionState()
    replies = iter([(200, STABLECOINS_BODY), (401, ""), (200, "[]")])

    def reply(request: httpx2.Request) -> httpx2.Response:
        next_reply = next(replies, None)
        if next_reply is None:
            raise RuntimeError("inesperado")
        status, body = next_reply
        return httpx2.Response(status, text=body)

    async def sleep(seconds: float) -> None:
        notices.append((wake_up.is_set(), state.stablecoins_error))
        wake_up.clear()
        if len(notices) == 4:
            raise StopLoop

    with pytest.raises(StopLoop):
        await refresh_stable(state, reply, sleep, wake_up)

    assert notices == [
        (True, None),
        (True, "stablecoins: HTTP 401"),
        (True, "stablecoins: lista vazia"),
        (True, "stablecoins: erro inesperado"),
    ]


@pytest.mark.anyio
async def test_cancellation_stops_the_stablecoins_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, sleep = state_with_stablecoins(), CountedSleep(1)
    wake_up = asyncio.Event()

    def cancel(request: httpx2.Request) -> httpx2.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await refresh_stable(state, cancel, sleep, wake_up)

    assert not wake_up.is_set()
    assert sleep.waits == []
    assert state == state_with_stablecoins()
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


TODAY_CLOSES = {NOW.date(): 1.0}


def test_a_coin_with_todays_close_is_not_fetched() -> None:
    histories = {"bitcoin": TODAY_CLOSES}

    assert histories_to_fetch(["bitcoin"], histories, {}, {}, NOW) == []


@pytest.mark.parametrize("histories", [{}, {"bitcoin": {}}, {"bitcoin": OLD_CLOSES}])
def test_a_coin_never_tried_and_without_todays_close_is_fetched(
    histories: dict[str, dict[date, float]],
) -> None:
    assert histories_to_fetch(["bitcoin"], histories, {}, {}, NOW) == ["bitcoin"]


@pytest.mark.parametrize(
    ("failures", "wait_hours"),
    [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 24)],
)
def test_after_failures_the_coin_is_fetched_only_when_the_wait_ends(
    failures: int, wait_hours: int
) -> None:
    end = NOW + timedelta(hours=wait_hours)

    def due(now: datetime) -> list[str]:
        return histories_to_fetch(
            ["bitcoin"], {}, {"bitcoin": NOW}, {"bitcoin": failures}, now
        )

    assert due(end - timedelta(seconds=1)) == []
    assert due(end) == ["bitcoin"]


LAST_NIGHT = datetime(2026, 12, 30, 23, 0, tzinfo=UTC)
AFTER_MIDNIGHT = datetime(2026, 12, 31, 0, 5, tzinfo=UTC)


def test_without_failures_the_day_change_fetches_the_coin_at_once() -> None:
    due = histories_to_fetch(
        ["bitcoin"],
        {"bitcoin": {LAST_NIGHT.date(): 1.0}},
        {"bitcoin": LAST_NIGHT},
        {},
        AFTER_MIDNIGHT,
    )

    assert due == ["bitcoin"]


def test_the_day_change_does_not_cancel_a_pending_wait() -> None:
    due = histories_to_fetch(
        ["bitcoin"],
        {},
        {"bitcoin": LAST_NIGHT},
        {"bitcoin": 3},
        AFTER_MIDNIGHT,
    )

    assert due == []


@pytest.mark.parametrize("offset_hours", [-3, 3])
def test_todays_date_is_the_utc_one(offset_hours: int) -> None:
    zone = timezone(timedelta(hours=offset_hours))
    hour = 1 if offset_hours < 0 else 23
    utc_now = datetime(2026, 12, 31, hour, 0, tzinfo=UTC)
    now = utc_now.astimezone(zone)
    assert now.date() != utc_now.date()

    with_utc_date = {"bitcoin": {utc_now.date(): 1.0}}
    with_local_date = {"bitcoin": {now.date(): 1.0}}

    assert histories_to_fetch(["bitcoin"], with_utc_date, {}, {}, now) == []
    assert histories_to_fetch(["bitcoin"], with_local_date, {}, {}, now) == ["bitcoin"]


def test_the_output_keeps_the_order_and_drops_repeated_ids() -> None:
    coin_ids = ["solana", "bitcoin", "tether", "solana", "ethereum", "ethereum"]

    due = histories_to_fetch(
        coin_ids,
        {"bitcoin": TODAY_CLOSES},
        {"tether": NOW, "ethereum": LAST_NIGHT},
        {"tether": 1, "ethereum": 1},
        NOW,
    )

    assert due == ["solana", "ethereum"]


def chart_of(*days: date) -> str:
    epoch = date(1970, 1, 1)
    return json.dumps({"prices": [[(d - epoch).days * DAY_MS, 2.0] for d in days]})


TODAY_CHART = chart_of(DAY, NOW.date())


class TodayCharts(Charts):
    """Como Charts, mas o gráfico traz o fechamento de hoje."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        response = super().__call__(request)
        if self.asked[-1] in self.failures:
            return response
        return httpx2.Response(200, text=TODAY_CHART)


async def record(
    state: CollectionState,
    handler: Handler,
    coin_ids: list[str],
    clock: Callable[[], datetime] = lambda: NOW,
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await fetch_and_record_histories(
            state, client, KEY, clock, FakeSleep(), coin_ids
        )
        assert not client.is_closed


def test_a_new_state_has_no_history_attempts_nor_failures() -> None:
    state = CollectionState()

    assert state.history_attempts == {}
    assert state.history_failures == {}


@pytest.mark.anyio
async def test_todays_close_records_the_attempt_and_clears_the_failures() -> None:
    state = CollectionState(history_failures={"bitcoin": 3})
    charts = TodayCharts()
    readings: list[tuple[int, datetime]] = []

    def clock() -> datetime:
        readings.append((len(charts.asked), NOW + timedelta(seconds=len(readings))))
        return readings[-1][1]

    await record(state, charts, ["bitcoin"], clock)

    assert state.histories == {"bitcoin": {DAY: 2.0, NOW.date(): 2.0}}
    requests_before, last_reading = readings[-1]
    assert requests_before == 1
    assert state.history_attempts == {"bitcoin": last_reading}
    assert state.history_failures == {}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "body", "requests"),
    [
        (503, "", 3),
        (200, '{"error": "x"}', 1),
        (200, '{"prices": []}', 1),
        (200, chart_of(DAY), 1),
    ],
)
async def test_an_attempt_without_todays_close_counts_one_failure(
    status: int, body: str, requests: int
) -> None:
    state = CollectionState()
    charts = TodayCharts({"ethereum": (status, body)})

    await record(state, charts, THREE)

    assert charts.asked.count("ethereum") == requests
    assert charts.asked[-1] == "solana"
    assert state.history_failures == {"ethereum": 1}
    assert state.history_attempts == dict.fromkeys(THREE, NOW)


@pytest.mark.anyio
async def test_an_unexpected_exception_counts_one_failure() -> None:
    state, charts = CollectionState(), TodayCharts()

    def reply(request: httpx2.Request) -> httpx2.Response:
        if "/ethereum/" in request.url.path:
            raise RuntimeError("inesperada")
        return charts(request)

    await record(state, reply, THREE)

    assert list(state.histories) == ["bitcoin", "solana"]
    assert state.history_failures == {"ethereum": 1}
    assert state.history_attempts == dict.fromkeys(THREE, NOW)


@pytest.mark.anyio
async def test_consecutive_failures_add_up_and_other_records_stay() -> None:
    state = CollectionState(
        history_attempts={"tether": BEFORE}, history_failures={"tether": 5}
    )
    later = NOW + timedelta(hours=1)

    await record(state, Replies(401), ["bitcoin"])
    await record(state, Replies(401), ["bitcoin"], lambda: later)

    assert state.history_attempts == {"tether": BEFORE, "bitcoin": later}
    assert state.history_failures == {"tether": 5, "bitcoin": 2}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("instant", "offset_hours"),
    [
        (datetime(2026, 12, 31, 1, tzinfo=UTC), -3),
        (datetime(2026, 12, 30, 23, tzinfo=UTC), 3),
    ],
)
@pytest.mark.parametrize("has_utc_date", [True, False])
async def test_the_success_of_an_attempt_is_decided_by_the_utc_date(
    instant: datetime, offset_hours: int, has_utc_date: bool
) -> None:
    now = instant.astimezone(timezone(timedelta(hours=offset_hours)))
    assert now.date() != instant.date()
    day = instant.date() if has_utc_date else now.date()
    state = CollectionState()

    await record(state, Replies(200, body=chart_of(day)), ["bitcoin"], lambda: now)

    assert state.history_failures == ({} if has_utc_date else {"bitcoin": 1})


@pytest.mark.anyio
async def test_a_failed_fetch_with_todays_close_already_stored_counts_as_success() -> (
    None
):
    state = CollectionState(
        histories={"bitcoin": TODAY_CLOSES}, history_failures={"bitcoin": 3}
    )

    await record(state, Replies(401), ["bitcoin"])

    assert state.history_errors["bitcoin"] == "histórico bitcoin: HTTP 401"
    assert state.histories == {"bitcoin": TODAY_CLOSES}
    assert state.history_attempts == {"bitcoin": NOW}
    assert state.history_failures == {}


@pytest.mark.anyio
async def test_a_fetch_that_crosses_the_utc_midnight_is_judged_by_the_new_day() -> None:
    before_midnight = datetime(2026, 12, 30, 23, 59, tzinfo=UTC)
    after_midnight = datetime(2026, 12, 31, 0, 1, tzinfo=UTC)
    state = CollectionState()
    replies = Replies(200, body=chart_of(DAY))

    def clock() -> datetime:
        return after_midnight if replies.requests else before_midnight

    await record(state, replies, ["bitcoin"], clock)

    assert state.histories == {"bitcoin": {DAY: 2.0}}
    assert state.history_attempts == {"bitcoin": after_midnight}
    assert state.history_failures == {"bitcoin": 1}


@pytest.mark.anyio
async def test_cancellation_keeps_only_the_records_of_the_finished_coins() -> None:
    state, charts = CollectionState(), TodayCharts()
    asked: list[str] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path.split("/")[-2])
        if asked[-1] == "ethereum":
            raise asyncio.CancelledError
        return charts(request)

    with pytest.raises(asyncio.CancelledError):
        await record(state, reply, THREE)

    assert asked == ["bitcoin", "ethereum"]
    assert state.history_attempts == {"bitcoin": NOW}
    assert state.history_failures == {}


@pytest.mark.anyio
async def test_after_a_recorded_failure_the_coin_waits_one_hour() -> None:
    state = CollectionState()
    await record(state, Replies(401), ["bitcoin"])

    def due(elapsed: timedelta) -> list[str]:
        return histories_to_fetch(
            ["bitcoin"],
            state.histories,
            state.history_attempts,
            state.history_failures,
            NOW + elapsed,
        )

    assert due(timedelta(hours=1, seconds=-1)) == []
    assert due(timedelta(hours=1)) == ["bitcoin"]


@pytest.mark.anyio
async def test_recording_no_coins_means_no_request_and_no_change() -> None:
    state, charts = state_with_histories(), Charts()

    await record(state, charts, [])

    assert charts.asked == []
    assert state == state_with_histories()


def ranked(coin_id: str, market_cap: float) -> Coin:
    return Coin.model_validate({**market(1, coin_id), "market_cap": market_cap})


# Doze elegíveis, da maior para a menor.
ELIGIBLE = [f"coin-{number:02}" for number in range(12)]


def state_for_round(coin_ids: list[str]) -> CollectionState:
    return CollectionState(
        markets=[ranked(coin_id, 100.0) for coin_id in coin_ids],
        stablecoin_ids={"tether"},
    )


async def run_round(
    state: CollectionState,
    handler: Handler,
    sleep: FakeSleep | None = None,
    excluded_ids: frozenset[str] = frozenset(),
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await fetch_history_round(
            state, client, KEY, lambda: NOW, sleep or FakeSleep(), excluded_ids
        )
        assert not client.is_closed


@pytest.mark.anyio
async def test_the_round_fetches_bitcoin_and_then_the_ten_largest_eligible() -> None:
    caps = {coin_id: 1000.0 - number for number, coin_id in enumerate(ELIGIBLE)}
    caps |= {"bitcoin": 5000.0, "tether": 4000.0, "wrapped": 3000.0}
    # Ordem alfabética invertida: diferente da ordem por valor de mercado.
    markets = [ranked(coin_id, caps[coin_id]) for coin_id in sorted(caps)[::-1]]
    state = CollectionState(markets=markets, stablecoin_ids={"tether"})
    charts = TodayCharts()

    await run_round(state, charts, excluded_ids=frozenset({"wrapped"}))

    assert charts.asked == ["bitcoin", *ELIGIBLE[:10]]


@pytest.mark.anyio
async def test_the_round_fetches_bitcoin_even_outside_the_top_markets() -> None:
    charts = TodayCharts()

    await run_round(state_for_round(["ethereum"]), charts)

    assert charts.asked == ["bitcoin", "ethereum"]


@pytest.mark.anyio
async def test_the_round_skips_up_to_date_and_waiting_coins() -> None:
    state = state_for_round(["ethereum", "solana", "cardano", "ripple"])
    state.histories = {"bitcoin": TODAY_CLOSES, "ethereum": TODAY_CLOSES}
    state.history_attempts = {
        "solana": NOW - timedelta(minutes=59),
        "cardano": NOW - timedelta(hours=1),
    }
    state.history_failures = {"solana": 1, "cardano": 1}
    charts = TodayCharts()

    await run_round(state, charts)

    assert charts.asked == ["cardano", "ripple"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("markets", "stablecoin_ids"),
    [
        (None, {"tether"}),
        ([], {"tether"}),
        ([OLD_COIN], None),
        ([OLD_COIN], set()),
    ],
)
async def test_the_round_does_nothing_without_markets_or_stablecoins(
    markets: list[Coin] | None, stablecoin_ids: set[str] | None
) -> None:
    def build() -> CollectionState:
        return replace(
            state_with_histories(),
            markets=None if markets is None else list(markets),
            stablecoin_ids=None if stablecoin_ids is None else set(stablecoin_ids),
        )

    state, charts = build(), TodayCharts()

    await run_round(state, charts)

    assert charts.asked == []
    assert state == build()


@pytest.mark.anyio
async def test_a_failed_coin_does_not_stop_the_round() -> None:
    state = state_for_round(["ethereum", "solana"])
    charts, sleep = TodayCharts({"ethereum": (503, "")}), FakeSleep()

    await run_round(state, charts, sleep)

    assert list(dict.fromkeys(charts.asked)) == THREE
    assert list(state.histories) == ["bitcoin", "solana"]
    assert state.history_attempts == dict.fromkeys(THREE, NOW)
    assert state.history_failures == {"ethereum": 1}
    assert sleep.waits == [2, 4]


@pytest.mark.anyio
async def test_a_second_round_at_the_same_time_makes_no_request() -> None:
    state = state_for_round(["ethereum", "solana"])
    await run_round(state, TodayCharts({"ethereum": (503, "")}))
    charts = TodayCharts()

    await run_round(state, charts)

    assert charts.asked == []


@pytest.mark.anyio
async def test_the_round_drops_the_errors_of_coins_out_of_the_selection() -> None:
    caps = {coin_id: 1000.0 - number for number, coin_id in enumerate(ELIGIBLE)}
    caps |= {"tether": 4000.0, "wrapped": 3000.0}
    state = CollectionState(
        markets=[ranked(coin_id, cap) for coin_id, cap in caps.items()],
        stablecoin_ids={"tether"},
        # Todas em dia: não há nada a buscar, e a limpeza acontece mesmo assim.
        histories=dict.fromkeys(["bitcoin", *ELIGIBLE], TODAY_CLOSES),
        history_errors={
            coin_id: f"histórico {coin_id}: HTTP 503"
            for coin_id in ("tether", "wrapped", ELIGIBLE[10], "gone", ELIGIBLE[9])
        },
    )
    charts = TodayCharts()

    await run_round(state, charts, excluded_ids=frozenset({"wrapped"}))

    assert charts.asked == []
    assert list(state.history_errors) == [ELIGIBLE[9]]


@pytest.mark.anyio
async def test_the_round_keeps_the_errors_of_waiting_coins_and_of_bitcoin() -> None:
    errors = {
        "bitcoin": "histórico bitcoin: HTTP 500",
        "solana": "histórico solana: sem fechamentos",
    }
    state = state_for_round(["solana", "ethereum"])
    state.history_errors = dict(errors)
    state.history_attempts = dict.fromkeys(errors, NOW - timedelta(minutes=59))
    state.history_failures = dict.fromkeys(errors, 1)
    charts = TodayCharts()

    await run_round(state, charts)

    assert charts.asked == ["ethereum"]
    assert state.history_errors == errors


async def settle() -> None:
    """Cede o controle até as tarefas prontas avançarem; não espera tempo."""
    for _ in range(100):
        await asyncio.sleep(0)


async def cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def start_histories(
    client: httpx2.AsyncClient,
    wake_up: asyncio.Event,
    state: CollectionState,
    excluded_ids: frozenset[str] = frozenset(),
) -> asyncio.Task[None]:
    return asyncio.create_task(
        refresh_histories(
            state,
            client,
            KEY,
            lambda: NOW,
            FakeSleep(),
            excluded_ids,
            wake_up,
        )
    )


class FakeRound:
    """No lugar da rodada: cada uma só termina quando o teste libera."""

    def __init__(self, first_error: Exception | None = None) -> None:
        self.first_error = first_error
        self.started = 0
        self.running = 0
        self.most_running = 0
        self.release = asyncio.Semaphore(0)

    async def __call__(self, *args: object) -> None:
        self.started += 1
        if self.started == 1 and self.first_error is not None:
            raise self.first_error
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await self.release.acquire()
        finally:
            self.running -= 1


def fake_round(
    monkeypatch: pytest.MonkeyPatch, first_error: Exception | None = None
) -> FakeRound:
    fake = FakeRound(first_error)
    monkeypatch.setattr("fabrica_api.collection.fetch_history_round", fake)
    return fake


@pytest.mark.anyio
async def test_without_a_notice_the_histories_loop_stays_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    charts = TodayCharts()
    state = state_for_round(["ethereum"])
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(charts)) as client:
        task = start_histories(client, asyncio.Event(), state)
        await settle()

        assert charts.asked == []
        assert not task.done()
        await cancel(task)

    rounds = fake_round(monkeypatch)
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(charts)) as client:
        task = start_histories(client, asyncio.Event(), state)
        await settle()

        assert rounds.started == 0
        await cancel(task)


@pytest.mark.anyio
async def test_a_notice_already_given_fetches_the_histories() -> None:
    state = state_for_round(["ethereum", "wrapped", "solana"])
    charts, wake_up = TodayCharts(), asyncio.Event()
    wake_up.set()

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(charts)) as client:
        task = start_histories(client, wake_up, state, frozenset({"wrapped"}))
        await settle()

        assert charts.asked == THREE
        assert list(state.histories) == THREE
        assert not wake_up.is_set()
        await cancel(task)
        assert not client.is_closed


@pytest.mark.anyio
async def test_notices_during_a_round_cause_exactly_one_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rounds, wake_up = fake_round(monkeypatch), asyncio.Event()
    wake_up.set()

    async with httpx2.AsyncClient() as client:
        task = start_histories(client, wake_up, CollectionState())
        await settle()
        for _ in range(3):
            wake_up.set()
            await settle()

        assert rounds.started == 1

        rounds.release.release()
        await settle()
        assert rounds.started == 2

        rounds.release.release()
        await settle()
        assert rounds.started == 2
        assert rounds.most_running == 1

        # Com o laço parado, um aviso novo provoca outra rodada.
        wake_up.set()
        await settle()
        assert rounds.started == 3
        await cancel(task)


@pytest.mark.anyio
async def test_a_failed_round_is_logged_safely_and_the_loop_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    error = RuntimeError(f"detalhe {KEY.get_secret_value()}")
    rounds, wake_up = fake_round(monkeypatch, error), asyncio.Event()
    wake_up.set()
    state = CollectionState()

    async with httpx2.AsyncClient() as client:
        task = start_histories(client, wake_up, state)
        await settle()

        # A falha sozinha não provoca nova tentativa.
        assert rounds.started == 1
        assert state == CollectionState()
        [record_] = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert "histórico" in record_.getMessage()
        assert "RuntimeError" in record_.getMessage()
        assert "detalhe" not in caplog.text
        assert KEY.get_secret_value() not in caplog.text

        wake_up.set()
        await settle()
        assert rounds.started == 2
        await cancel(task)


@pytest.mark.anyio
async def test_cancelling_the_idle_histories_loop_logs_no_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with httpx2.AsyncClient() as client:
        task = start_histories(client, asyncio.Event(), CollectionState())
        await settle()

        await cancel(task)

    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.anyio
async def test_cancelling_a_round_stops_the_histories_loop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rounds, wake_up = fake_round(monkeypatch), asyncio.Event()
    wake_up.set()

    async with httpx2.AsyncClient() as client:
        task = start_histories(client, wake_up, CollectionState())
        await settle()
        assert rounds.running == 1
        wake_up.set()

        await cancel(task)

    assert rounds.started == 1
    assert rounds.running == 0
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def raise_connect_error(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("sem rede")


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_key_is_marked_and_keeps_the_previous_data(
    status: int,
) -> None:
    state = state_with_data()

    await collect(state, Replies(503, status))

    assert state == CollectionState(
        markets=[OLD_COIN],
        markets_at=BEFORE,
        key_refused=True,
        last_error=f"top 100: HTTP {status}",
    )


@pytest.mark.anyio
async def test_a_successful_collection_clears_the_refused_key_mark() -> None:
    state = state_with_data()
    state.key_refused = True

    await collect(state, Replies(200))

    assert state.key_refused is False
    assert state.last_error is None


@pytest.mark.anyio
@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize(
    "handler",
    [
        raise_connect_error,
        Replies(429),
        Replies(503),
        Replies(200, body="[{}]"),
    ],
    ids=["rede", "429", "503", "formato"],
)
async def test_other_failures_do_not_change_the_refused_key_mark(
    handler: Handler, marked: bool
) -> None:
    state = state_with_data()
    state.key_refused = marked

    await collect(state, handler)

    assert state.key_refused is marked
    assert state.last_error is not None
    assert state.last_error.startswith("top 100: ")


@pytest.mark.anyio
@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("status", [200, 401, 403])
async def test_stablecoins_never_change_the_refused_key_mark(
    status: int, marked: bool
) -> None:
    state = CollectionState(key_refused=marked)

    await collect_stable(state, Replies(status, body=STABLECOINS_BODY))

    assert state.key_refused is marked
    assert (state.stablecoins_error is None) == (status == 200)


@pytest.mark.anyio
@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("status", [200, 401, 403])
async def test_histories_never_change_the_refused_key_mark(
    status: int, marked: bool
) -> None:
    state = CollectionState(key_refused=marked)

    await collect_history(state, Replies(status, body=chart(1.0)), ["bitcoin"])

    assert state.key_refused is marked
    assert ("bitcoin" in state.history_errors) == (status != 200)
