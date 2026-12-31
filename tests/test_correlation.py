import math
import statistics
from collections.abc import Sequence
from datetime import date, timedelta
from itertools import accumulate
from typing import Literal

import pytest

from fabrica_api.correlation import Correlation, correlate

END = date(2026, 12, 30)
FIRST_BLOCK = [0.01, 0.02, 0.03, 0.04]
SECOND_BLOCK = [0.01, 0.03, 0.02, 0.04]


def closes(returns: Sequence[float]) -> dict[date, float]:
    """Fechamentos até END cujos retornos logarítmicos são `returns`."""
    logs = list(accumulate(returns, initial=0.0))
    start = END - timedelta(days=len(returns))
    return {start + timedelta(days=i): math.exp(log) for i, log in enumerate(logs)}


def constant(returns: int) -> dict[date, float]:
    return closes([0.0] * returns)


def varied(returns: int) -> dict[date, float]:
    return closes((FIRST_BLOCK * returns)[:returns])


@pytest.mark.parametrize(("window", "count"), [(30, 24), (90, 72)])
@pytest.mark.parametrize("sign", [1, -1])
def test_known_returns_give_the_expected_correlation(
    window: Literal[30, 90], count: int, sign: int
) -> None:
    first = closes(FIRST_BLOCK * (count // 4))
    second = closes([sign * value for value in SECOND_BLOCK] * (count // 4))

    result = correlate(first, second, window)

    assert result.correlation == pytest.approx(sign * 0.8)
    assert result.reason is None
    assert result.returns_used == count


def test_identical_series_correlate_to_one_without_exceeding_it() -> None:
    series = closes([0.013, -0.027, 0.041, 0.002, -0.008, 0.019] * 5)

    result = correlate(series, series, 30)

    assert result.correlation is not None
    assert result.correlation == pytest.approx(1.0)
    assert result.correlation <= 1.0


@pytest.mark.parametrize(
    ("raw", "limit"), [(1.0000000000000002, 1.0), (-1.0000000000000002, -1.0)]
)
def test_rounding_excess_is_clamped(
    monkeypatch: pytest.MonkeyPatch, raw: float, limit: float
) -> None:
    def fake(first: Sequence[float], second: Sequence[float]) -> float:
        return raw

    monkeypatch.setattr(statistics, "correlation", fake)

    assert correlate(varied(30), varied(30), 30).correlation == limit


@pytest.mark.parametrize(("window", "count"), [(30, 23), (90, 71)])
def test_below_the_minimum_is_insufficient_data(
    window: Literal[30, 90], count: int
) -> None:
    result = correlate(varied(count), varied(count), window)

    assert result == Correlation(
        correlation=None, returns_used=count, reason="insufficient_data"
    )


@pytest.mark.parametrize("window", [30, 90])
def test_empty_series_are_insufficient_data(window: Literal[30, 90]) -> None:
    assert correlate({}, {}, window) == Correlation(
        correlation=None, returns_used=0, reason="insufficient_data"
    )


@pytest.mark.parametrize(("window", "count"), [(30, 24), (90, 72)])
@pytest.mark.parametrize("constant_first", [True, False])
def test_constant_price_is_zero_variance(
    window: Literal[30, 90], count: int, constant_first: bool
) -> None:
    pair = (constant(count), varied(count))
    first, second = pair if constant_first else pair[::-1]

    assert correlate(first, second, window) == Correlation(
        correlation=None, returns_used=count, reason="zero_variance"
    )


@pytest.mark.parametrize(("window", "count"), [(30, 23), (90, 71)])
def test_too_few_returns_take_precedence_over_zero_variance(
    window: Literal[30, 90], count: int
) -> None:
    result = correlate(constant(count), varied(count), window)

    assert result.reason == "insufficient_data"


@pytest.mark.parametrize("position", [0, 1])
def test_invalid_close_used_in_a_return_is_rejected(position: int) -> None:
    series = [varied(30), varied(30)]
    series[position][END - timedelta(days=10)] = 0.0

    with pytest.raises(ValueError, match="Fechamento inválido"):
        correlate(series[0], series[1], 30)
