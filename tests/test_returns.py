import math
from datetime import date, timedelta
from typing import Literal

import pytest

from fabrica_api.returns import daily_log_returns

END = date(2026, 12, 30)
INVALID_CLOSES = [0.0, -1.0, math.nan, math.inf, -math.inf]


def days_before(age: int) -> date:
    return END - timedelta(days=age)


def full_series(days: int, last_age: int = 0) -> dict[date, float]:
    """Série sem buracos, com `days` fechamentos até `last_age` dias antes de END."""
    return {days_before(age): 100.0 + age for age in range(last_age, last_age + days)}


def test_returns_aligned_pairs_in_date_order() -> None:
    first = {days_before(0): 99.0, days_before(2): 100.0, days_before(1): 110.0}
    second = {days_before(1): 50.0, days_before(0): 100.0, days_before(2): 50.0}

    pairs = daily_log_returns(first, second, 30)

    assert len(pairs) == 2
    assert pairs[0] == pytest.approx((math.log(1.1), 0.0))
    assert pairs[1] == pytest.approx((math.log(0.9), math.log(2)))


@pytest.mark.parametrize("window", [30, 90])
def test_long_series_yield_exactly_the_window(window: Literal[30, 90]) -> None:
    series = full_series(120)

    assert len(daily_log_returns(series, series, window)) == window


@pytest.mark.parametrize("window", [30, 90])
def test_first_pair_uses_the_day_before_the_window(window: Literal[30, 90]) -> None:
    first = full_series(120)
    second = full_series(120)
    first[days_before(window)] = 10.0
    first[days_before(window - 1)] = 20.0
    second[days_before(window)] = 40.0
    second[days_before(window - 1)] = 10.0

    pairs = daily_log_returns(first, second, window)

    assert pairs[0] == pytest.approx((math.log(2), math.log(0.25)))


def test_missing_day_is_neither_filled_nor_replaced_by_older_returns() -> None:
    first = full_series(120)
    second = full_series(120)
    del second[days_before(15)]

    assert len(daily_log_returns(first, second, 30)) == 28


def test_window_ends_at_the_latest_date_of_either_series() -> None:
    longer = full_series(120)
    shorter = full_series(118, last_age=2)

    assert len(daily_log_returns(longer, shorter, 30)) == 28
    assert len(daily_log_returns(shorter, longer, 30)) == 28


@pytest.mark.parametrize("close", INVALID_CLOSES)
@pytest.mark.parametrize("position", [0, 1])
def test_invalid_close_in_the_window_is_rejected(close: float, position: int) -> None:
    series = [full_series(40), full_series(40)]
    series[position][days_before(10)] = close

    with pytest.raises(ValueError, match=days_before(10).isoformat()):
        daily_log_returns(series[0], series[1], 30)


@pytest.mark.parametrize("position", [0, 1])
def test_invalid_close_on_the_eve_of_the_window_is_rejected(position: int) -> None:
    series = [full_series(40), full_series(40)]
    series[position][days_before(30)] = 0.0

    with pytest.raises(ValueError, match=days_before(30).isoformat()):
        daily_log_returns(series[0], series[1], 30)


@pytest.mark.parametrize("close", INVALID_CLOSES)
def test_invalid_close_outside_every_return_is_ignored(close: float) -> None:
    first = full_series(40)
    second = full_series(40)
    # Anterior à véspera da janela.
    first[days_before(31)] = close
    second[days_before(35)] = close
    # Presente em só uma série.
    del second[days_before(20)]
    first[days_before(20)] = close
    # Sem vizinho em comum: os dois lados faltam na outra série.
    del first[days_before(11)]
    del first[days_before(9)]
    first[days_before(10)] = close
    second[days_before(10)] = close

    # Saem 2 retornos pelo dia 20 e 4 pelos dias 11 e 9.
    assert len(daily_log_returns(first, second, 30)) == 24


def test_invalid_latest_day_still_defines_the_end_of_the_window() -> None:
    first = full_series(40)
    second = full_series(38, last_age=2)
    first[END] = math.nan

    assert len(daily_log_returns(first, second, 30)) == 28


@pytest.mark.parametrize(
    ("first", "second"),
    [({}, {}), (full_series(5), {}), ({}, full_series(5))],
)
def test_empty_series_yield_no_pairs(
    first: dict[date, float], second: dict[date, float]
) -> None:
    assert daily_log_returns(first, second, 30) == []
