"""Seleção das moedas cuja correlação com o Bitcoin será calculada."""

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path

from pydantic import ConfigDict, TypeAdapter, ValidationError

from fabrica_api.coins import Coin

_BITCOIN_ID = "bitcoin"
_SELECTION_SIZE = 10
_EXCLUDED_IDS_PATH = Path(__file__).with_name("excluded_ids.json")
_EXCLUDED_IDS = TypeAdapter(list[str], config=ConfigDict(strict=True))


class StablecoinsUnavailableError(Exception):
    """Sem a lista de stablecoins, não há como filtrar."""


class ExcludedIdsError(Exception):
    """Arquivo de ids excluídos ausente ou inválido."""


def load_excluded_ids(path: Path = _EXCLUDED_IDS_PATH) -> frozenset[str]:
    """Lê os ids de moedas embrulhadas ou em staking, exatamente como estão."""
    try:
        body = path.read_bytes()
    except OSError:
        raise ExcludedIdsError("ids excluídos: arquivo ausente ou ilegível") from None
    try:
        ids = _EXCLUDED_IDS.validate_json(body)
    except ValidationError:
        # `from None`: o texto do ValidationError repete o conteúdo do arquivo.
        raise ExcludedIdsError(
            "ids excluídos: conteúdo não é uma lista JSON de textos"
        ) from None
    if not ids:
        raise ExcludedIdsError("ids excluídos: lista vazia")
    if any(not item or item != item.strip() for item in ids):
        raise ExcludedIdsError("ids excluídos: item vazio ou com espaços nas pontas")
    unique = frozenset(ids)
    if len(unique) != len(ids):
        raise ExcludedIdsError("ids excluídos: id repetido")
    return unique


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
