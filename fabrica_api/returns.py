"""Retornos logarítmicos diários de duas séries de fechamentos, alinhados por data."""

import math
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Literal

_ONE_DAY = timedelta(days=1)


def daily_log_returns(
    first: Mapping[date, float],
    second: Mapping[date, float],
    window: Literal[30, 90],
) -> list[tuple[float, float]]:
    """Pares (retorno de `first`, retorno de `second`) da janela, em ordem de data.

    A janela são os `window` dias corridos que terminam na data mais recente de
    qualquer das séries. Um dia só entra se ele e a véspera existem nas duas; não há
    preenchimento. Fechamento inválido usado em um retorno levanta `ValueError`.
    """
    end = max((*first, *second), default=None)
    if end is None:
        return []

    pairs: list[tuple[float, float]] = []
    for age in reversed(range(window)):
        day = end - timedelta(days=age)
        eve = day - _ONE_DAY
        if all(day in series and eve in series for series in (first, second)):
            pairs.append((_log_return(first, eve, day), _log_return(second, eve, day)))
    return pairs


def _log_return(series: Mapping[date, float], eve: date, day: date) -> float:
    # A diferença de logaritmos não estoura como a divisão com valores extremos.
    return _log_close(series, day) - _log_close(series, eve)


def _log_close(series: Mapping[date, float], day: date) -> float:
    close = series[day]
    if not math.isfinite(close) or close <= 0:
        raise ValueError(f"Fechamento inválido em {day.isoformat()}: {close}")
    return math.log(close)
