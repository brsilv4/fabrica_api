"""`build_correlations`, com o estado montado à mão."""

import math
from datetime import date, timedelta
from typing import Literal

import pytest

from fabrica_api.coins import Coin
from fabrica_api.correlations_response import CoinCorrelation, build_correlations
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
