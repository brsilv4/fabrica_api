"""Resposta de GET /coins."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel

from fabrica_api.coins import Coin
from fabrica_api.config import Settings
from fabrica_api.state import CollectionState

# Intervalos de coleta que os dados podem ter antes de contar como velhos.
STALE_AFTER_INTERVALS = 3


class CoinsResponse(BaseModel):
    coins: list[Coin]
    updated_at: AwareDatetime
    stale: bool
    attribution: Literal["Powered by CoinGecko"] = "Powered by CoinGecko"


def build_coins(
    settings: Settings, state: CollectionState, now: datetime
) -> CoinsResponse:
    """Monta a resposta; só vale depois da primeira coleta do top 100."""
    if state.markets is None or state.markets_at is None:
        raise RuntimeError("não há coleta do top 100 para responder")
    limit = timedelta(seconds=STALE_AFTER_INTERVALS * settings.refresh_seconds)
    return CoinsResponse(
        coins=state.markets,
        updated_at=state.markets_at.astimezone(UTC),
        stale=now - state.markets_at > limit,
    )
