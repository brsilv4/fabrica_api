"""Resposta de GET /coins."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from fabrica_api.coins import Coin
from fabrica_api.config import Settings
from fabrica_api.state import CollectionState

# Intervalos de coleta que os dados podem ter antes de contar como velhos.
STALE_AFTER_INTERVALS = 3
_NO_STABLECOINS = "Lista de stablecoins ainda não obtida."


class ListedCoin(BaseModel):
    """Uma moeda como sai em /coins."""

    rank: int
    id: str
    symbol: str
    name: str
    price_usd: float
    market_cap_usd: float
    change_24h_percent: float | None
    # None enquanto a lista de stablecoins não tiver sido obtida.
    is_stablecoin: bool | None


class CoinsResponse(BaseModel):
    coins: list[ListedCoin]
    updated_at: AwareDatetime
    stale: bool
    attribution: Literal["Powered by CoinGecko"] = "Powered by CoinGecko"
    # Motivo de `is_stablecoin` nulo; o mesmo para todas as moedas.
    stablecoin_reason: str | None


def build_coins(
    settings: Settings, state: CollectionState, now: datetime
) -> CoinsResponse:
    """Monta a resposta; só vale depois da primeira coleta do top 100."""
    if state.markets is None or state.markets_at is None:
        raise RuntimeError("não há coleta do top 100 para responder")
    limit = timedelta(seconds=STALE_AFTER_INTERVALS * settings.refresh_seconds)
    stablecoin_ids = state.stablecoin_ids
    return CoinsResponse(
        coins=[_listed(coin, stablecoin_ids) for coin in state.markets],
        updated_at=state.markets_at.astimezone(UTC),
        stale=now - state.markets_at > limit,
        stablecoin_reason=_NO_STABLECOINS if stablecoin_ids is None else None,
    )


def _listed(coin: Coin, stablecoin_ids: set[str] | None) -> ListedCoin:
    # `model_dump` usa os nomes dos campos, não os apelidos do CoinGecko.
    return ListedCoin(
        **coin.model_dump(),
        is_stablecoin=None if stablecoin_ids is None else coin.id in stablecoin_ids,
    )
