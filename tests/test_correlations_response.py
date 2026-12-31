"""`build_correlations` e a resposta, com o estado montado à mão."""

import math
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Literal

import pytest

from fabrica_api.coins import Coin
from fabrica_api.config import Settings
from fabrica_api.correlations_response import (
    CoinCorrelation,
    CorrelationsResponse,
    build_correlations,
    build_correlations_response,
)
from fabrica_api.selection import StablecoinsUnavailableError
from fabrica_api.state import CollectionState

LAST_DAY = date(2026, 12, 31)
# Retornos do BTC, em ordem de data.
BTC_RETURNS = [0.01, -0.02] * 45
# Acompanha o BTC nos últimos 30 dias e faz o contrário antes deles.
MIXED_RETURNS = [-value for value in BTC_RETURNS[:60]] + BTC_RETURNS[60:]


def make_coin(coin_id: str, rank: int) -> Coin:
    return Coin.model_validate(
        {
            "market_cap_rank": rank,
            "id": coin_id,
            "symbol": f"s-{coin_id}",
            "name": f"Nome {coin_id}",
            "current_price": 1.5,
            "market_cap": 1000.0 - rank,
            "price_change_percentage_24h": None,
        }
    )


def closes(returns: list[float]) -> dict[date, float]:
    """Fechamentos que terminam em LAST_DAY e produzem esses retornos."""
    first_day = LAST_DAY - timedelta(days=len(returns))
    price = 100.0
    series = {first_day: price}
    for offset, value in enumerate(returns, start=1):
        price *= math.exp(value)
        series[first_day + timedelta(days=offset)] = price
    return series


def make_state(histories: dict[str, dict[date, float]]) -> CollectionState:
    coin_ids = [coin_id for coin_id in histories if coin_id != "bitcoin"]
    return CollectionState(
        markets=[make_coin(coin_id, rank) for rank, coin_id in enumerate(coin_ids, 2)],
        stablecoin_ids={"tether"},
        histories=histories,
    )


def only(state: CollectionState, window: Literal[30, 90] = 30) -> CoinCorrelation:
    (item,) = build_correlations(state, set(), window)
    return item


def test_follows_the_selection_order_without_btc_stablecoins_and_excluded() -> None:
    state = CollectionState(
        markets=[
            make_coin("solana", 6),
            make_coin("tether", 3),
            make_coin("bitcoin", 1),
            make_coin("ethereum", 2),
            make_coin("wrapped", 4),
            make_coin("ripple", 5),
        ],
        stablecoin_ids={"tether"},
    )

    items = build_correlations(state, {"wrapped"}, 30)

    assert [(item.rank, item.id, item.symbol, item.name) for item in items] == [
        (2, "ethereum", "s-ethereum", "Nome ethereum"),
        (5, "ripple", "s-ripple", "Nome ripple"),
        (6, "solana", "s-solana", "Nome solana"),
    ]


@pytest.mark.parametrize(("window", "mixed"), [(30, 1.0), (90, -3 / math.sqrt(89))])
def test_correlates_each_coin_with_bitcoin_in_the_window(
    window: Literal[30, 90], mixed: float
) -> None:
    state = make_state(
        {
            "bitcoin": closes(BTC_RETURNS),
            "igual": closes(BTC_RETURNS),
            "mista": closes(MIXED_RETURNS),
        }
    )

    items = build_correlations(state, set(), window)

    assert [item.correlation for item in items] == pytest.approx([1.0, mixed])
    assert [item.returns_used for item in items] == [window, window]
    assert [item.reason for item in items] == [None, None]


@pytest.mark.parametrize(
    ("returns", "reason", "used"),
    [
        (BTC_RETURNS[:10], "insufficient_data", 10),
        ([0.0] * 30, "zero_variance", 30),
    ],
)
def test_keeps_the_reason_and_count_of_correlate(
    returns: list[float], reason: str, used: int
) -> None:
    state = make_state({"bitcoin": closes(BTC_RETURNS), "moeda": closes(returns)})

    item = only(state)

    assert (item.correlation, item.returns_used, item.reason) == (None, used, reason)


@pytest.mark.parametrize("empty", [True, False])
def test_coin_without_history_says_so(empty: bool) -> None:
    state = make_state({"bitcoin": closes(BTC_RETURNS), "moeda": {}})
    if not empty:
        del state.histories["moeda"]

    item = only(state)

    assert (item.correlation, item.returns_used, item.reason) == (None, 0, "no_history")


def test_an_invalid_close_affects_only_its_coin() -> None:
    broken = closes(BTC_RETURNS)
    broken[LAST_DAY - timedelta(days=3)] = 0.0
    state = make_state(
        {
            "bitcoin": closes(BTC_RETURNS),
            "quebrada": broken,
            "boa": closes(BTC_RETURNS),
        }
    )

    bad, good = build_correlations(state, set(), 30)

    assert (bad.correlation, bad.returns_used, bad.reason) == (
        None,
        0,
        "invalid_history",
    )
    assert good.correlation == pytest.approx(1.0)
    assert (good.returns_used, good.reason) == (30, None)


def test_without_bitcoin_history_the_data_is_insufficient() -> None:
    state = make_state({"moeda": closes(BTC_RETURNS)})

    item = only(state)

    assert (item.correlation, item.returns_used, item.reason) == (
        None,
        0,
        "insufficient_data",
    )


def test_without_markets_it_is_a_runtime_error() -> None:
    with pytest.raises(RuntimeError):
        build_correlations(CollectionState(stablecoin_ids={"tether"}), set(), 30)


def test_without_stablecoin_list_the_selection_error_propagates() -> None:
    with pytest.raises(StablecoinsUnavailableError):
        build_correlations(CollectionState(markets=[]), set(), 30)


NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
SETTINGS = Settings.from_env({"REFRESH_SECONDS": "600"})


def make_collected_state(
    markets_age: timedelta = timedelta(0), histories_age: timedelta = timedelta(0)
) -> CollectionState:
    state = make_state(
        {
            "bitcoin": closes(BTC_RETURNS),
            "mista": closes(MIXED_RETURNS),
            "excluida": closes(BTC_RETURNS),
        }
    )
    state.markets_at = NOW - markets_age
    state.histories_at = NOW - histories_age
    return state


def respond(
    state: CollectionState, window: Literal[30, 90] = 30
) -> CorrelationsResponse:
    return build_correlations_response(SETTINGS, state, {"excluida"}, window, NOW)


@pytest.mark.parametrize("window", [30, 90])
def test_response_has_exactly_the_specified_fields(window: Literal[30, 90]) -> None:
    body = respond(make_collected_state(), window).model_dump()

    assert set(body) == {"window", "coins", "updated_at", "stale", "attribution"}
    assert body["window"] == window
    assert body["attribution"] == "Powered by CoinGecko"


@pytest.mark.parametrize("window", [30, 90])
def test_response_coins_are_the_built_correlations(window: Literal[30, 90]) -> None:
    state = make_collected_state()

    coins = respond(state, window).coins

    assert coins == build_correlations(state, {"excluida"}, window)
    assert [coin.id for coin in coins] == ["mista"]


def test_updated_at_is_the_histories_time_in_utc() -> None:
    state = make_collected_state()
    histories_at = datetime(2026, 12, 31, 6, 30, tzinfo=timezone(timedelta(hours=-3)))
    state.histories_at = histories_at

    updated_at = respond(state).updated_at

    assert updated_at == histories_at
    assert updated_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(("seconds", "stale"), [(1800, False), (1801, True)])
def test_old_markets_make_the_response_stale(seconds: int, stale: bool) -> None:
    state = make_collected_state(markets_age=timedelta(seconds=seconds))

    assert respond(state).stale is stale


@pytest.mark.parametrize(("extra", "stale"), [(0, False), (1, True)])
def test_old_histories_make_the_response_stale(extra: int, stale: bool) -> None:
    age = timedelta(days=3, seconds=extra)

    assert respond(make_collected_state(histories_age=age)).stale is stale


@pytest.mark.parametrize("missing", ["markets", "markets_at", "histories_at"])
def test_response_without_collected_data_is_a_runtime_error(missing: str) -> None:
    state = make_collected_state()
    setattr(state, missing, None)

    with pytest.raises(RuntimeError):
        respond(state)


def test_response_without_stablecoin_list_propagates_the_error() -> None:
    state = make_collected_state()
    state.stablecoin_ids = None

    with pytest.raises(StablecoinsUnavailableError):
        respond(state)
