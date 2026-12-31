"""Seleção das moedas cuja correlação com o Bitcoin será calculada."""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet

from fabrica_api.coins import Coin

_BITCOIN_ID = "bitcoin"
_SELECTION_SIZE = 10


class StablecoinsUnavailableError(Exception):
    """Sem a lista de stablecoins, não há como filtrar."""


def select_coins(
    coins: Sequence[Coin],
    stablecoin_ids: AbstractSet[str] | None,
    excluded_ids: AbstractSet[str],
) -> list[Coin]:
    """As maiores por valor de mercado, sem BTC, stablecoins e ids excluídos."""
    if not stablecoin_ids:
        raise StablecoinsUnavailableError("Lista de stablecoins indisponível.")

    eligible = [
        coin
        for coin in coins
        if coin.id != _BITCOIN_ID
        and coin.id not in stablecoin_ids
        and coin.id not in excluded_ids
    ]
    eligible.sort(key=lambda coin: coin.market_cap_usd, reverse=True)
    return eligible[:_SELECTION_SIZE]
