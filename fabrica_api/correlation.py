"""Correlação de Pearson entre os retornos diários de duas séries de fechamentos."""

import statistics
from collections.abc import Mapping
from datetime import date
from typing import Literal

from pydantic import BaseModel

from fabrica_api.returns import daily_log_returns

_MIN_RETURNS: dict[Literal[30, 90], int] = {30: 24, 90: 72}


class Correlation(BaseModel):
    """Resultado da correlação; `reason` diz por que `correlation` é `None`."""

    correlation: float | None
    returns_used: int
    reason: Literal["insufficient_data", "zero_variance"] | None


def correlate(
    first: Mapping[date, float],
    second: Mapping[date, float],
    window: Literal[30, 90],
) -> Correlation:
    """Pearson dos retornos da janela, em [-1, 1].

    Poucos retornos têm precedência sobre variância zero. Fechamento inválido usado
    em um retorno levanta `ValueError`.
    """
    pairs = daily_log_returns(first, second, window)
    used = len(pairs)
    if used < _MIN_RETURNS[window]:
        return Correlation(
            correlation=None, returns_used=used, reason="insufficient_data"
        )

    first_returns = [pair[0] for pair in pairs]
    second_returns = [pair[1] for pair in pairs]
    # Comparação exata: o arredondamento da média pode esconder uma série constante.
    if len(set(first_returns)) == 1 or len(set(second_returns)) == 1:
        return Correlation(correlation=None, returns_used=used, reason="zero_variance")

    value = statistics.correlation(first_returns, second_returns)
    return Correlation(
        correlation=max(-1.0, min(1.0, value)), returns_used=used, reason=None
    )
