"""Por que GET /correlations não tem dados para servir."""

from fabrica_api.config import Settings
from fabrica_api.health import unavailable_reason
from fabrica_api.state import CollectionState

_BITCOIN_ID = "bitcoin"


def correlations_unavailable_reason(
    settings: Settings, state: CollectionState
) -> str | None:
    """O primeiro motivo que impede calcular as correlações; None se não há nenhum.

    Com dados já coletados, um erro posterior de coleta não conta: vale o último
    dado bom.
    """
    reason = unavailable_reason(settings, state)
    if reason is not None:
        return reason
    if not state.stablecoin_ids:
        return "Aguardando a primeira coleta da lista de stablecoins."
    if not state.histories.get(_BITCOIN_ID):
        return "Aguardando a primeira coleta do histórico do BTC."
    return None
