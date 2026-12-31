"""Correlação de cada moeda da seleção com o Bitcoin."""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from datetime import date
from typing import Literal

from pydantic import BaseModel

from fabrica_api.coins import Coin
from fabrica_api.correlation import correlate
from fabrica_api.selection import BITCOIN_ID, select_coins
from fabrica_api.state import CollectionState


class CoinCorrelation(BaseModel):
    """Uma moeda da seleção; `reason` diz por que `correlation` é `None`."""

    # Posição no CoinGecko, como em /coins, não a posição na seleção.
    rank: int
    id: str
    symbol: str
    name: str
    correlation: float | None
    returns_used: int
    reason: (
        Literal["insufficient_data", "zero_variance", "no_history", "invalid_history"]
        | None
    )


def build_correlations(
    state: CollectionState,
    excluded_ids: AbstractSet[str],
    window: Literal[30, 90],
) -> list[CoinCorrelation]:
    """Na ordem da seleção; só vale depois da primeira coleta do top 100."""
    if state.markets is None:
        raise RuntimeError("não há coleta do top 100 para responder")
    coins = select_coins(state.markets, state.stablecoin_ids, excluded_ids)
    # Sem histórico do BTC, `correlate` responde `insufficient_data`.
    bitcoin = state.histories.get(BITCOIN_ID, {})
    return [
        _correlated(coin, state.histories.get(coin.id), bitcoin, window)
        for coin in coins
    ]


def _correlated(
    coin: Coin,
    history: Mapping[date, float] | None,
    bitcoin: Mapping[date, float],
    window: Literal[30, 90],
) -> CoinCorrelation:
    identity = coin.model_dump(include={"rank", "id", "symbol", "name"})
    if not history:
        return CoinCorrelation(
            **identity, correlation=None, returns_used=0, reason="no_history"
        )
    try:
        result = correlate(history, bitcoin, window)
    except ValueError:
        return CoinCorrelation(
            **identity, correlation=None, returns_used=0, reason="invalid_history"
        )
    return CoinCorrelation(**identity, **result.model_dump())
