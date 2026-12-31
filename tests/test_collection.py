import asyncio
import json
from collections.abc import Callable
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
    histories_to_fetch,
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
    assert "em collect_top_markets" in message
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
    state: CollectionState, handler: Handler, sleep: CountedSleep
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        await refresh_stablecoins(state, client, KEY, lambda: NOW, sleep)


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
async def test_cancellation_stops_the_stablecoins_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, sleep = state_with_stablecoins(), CountedSleep(1)

    def cancel(request: httpx2.Request) -> httpx2.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await refresh_stable(state, cancel, sleep)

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
