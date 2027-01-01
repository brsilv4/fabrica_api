"""Resposta de GET /health."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel

from fabrica_api.config import Settings
from fabrica_api.state import CollectionState


class LastCollections(BaseModel):
    markets: AwareDatetime | None
    stablecoins: AwareDatetime | None
    histories: AwareDatetime | None


class Health(BaseModel):
    status: Literal["ok", "unavailable"]
    # Explica o "unavailable"; None quando o status é "ok".
    reason: str | None
    last_collections: LastCollections
    last_error: str | None


def build_health(settings: Settings, state: CollectionState) -> Health:
    reason = unavailable_reason(settings, state)
    return Health(
        status="ok" if reason is None else "unavailable",
        reason=reason,
        last_collections=LastCollections(
            markets=state.markets_at,
            stablecoins=state.stablecoins_at,
            histories=state.histories_at,
        ),
        last_error=_current_errors(state),
    )


def _current_errors(state: CollectionState) -> str | None:
    """Junta os erros das coletas; None se não há nenhum.

    A ordem é a do top 100, a das stablecoins e a dos históricos, por id.
    """
    errors = (
        state.last_error,
        state.stablecoins_error,
        *(state.history_errors[coin_id] for coin_id in sorted(state.history_errors)),
    )
    return "; ".join(error for error in errors if error is not None) or None


def unavailable_reason(settings: Settings, state: CollectionState) -> str | None:
    """Por que não há dados para servir; None quando há."""
    if settings.api_key is None:
        return "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
    if state.key_refused:
        return (
            "Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY "
            "e reinicie."
        )
    if state.markets_at is None:
        return "Aguardando a primeira coleta do top 100."
    return None
