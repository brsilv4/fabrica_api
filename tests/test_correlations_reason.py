from datetime import UTC, date, datetime

import pytest
from pydantic import SecretStr

from fabrica_api.config import Settings
from fabrica_api.correlations_reason import correlations_unavailable_reason
from fabrica_api.state import CollectionState

WITH_KEY = Settings(api_key=SecretStr("chave-falsa"))
MARKETS_AT = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)
HISTORY = {date(2026, 12, 30): 100.0}
NO_KEY = "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
NO_MARKETS = "Aguardando a primeira coleta do top 100."
NO_STABLECOINS = "Aguardando a primeira coleta da lista de stablecoins."
NO_BTC_HISTORY = "Aguardando a primeira coleta do histórico do BTC."


def complete_state() -> CollectionState:
    return CollectionState(
        markets_at=MARKETS_AT,
        stablecoin_ids={"tether"},
        histories={"bitcoin": dict(HISTORY)},
    )


@pytest.mark.parametrize("state", [CollectionState(), complete_state()])
def test_without_key_explains_the_missing_key(state: CollectionState) -> None:
    assert correlations_unavailable_reason(Settings(), state) == NO_KEY


def test_without_markets_waits_for_the_top_100_first() -> None:
    state = CollectionState()

    assert correlations_unavailable_reason(WITH_KEY, state) == NO_MARKETS


@pytest.mark.parametrize("stablecoin_ids", [None, set[str]()])
def test_without_stablecoins_waits_for_the_list(
    stablecoin_ids: set[str] | None,
) -> None:
    state = CollectionState(markets_at=MARKETS_AT, stablecoin_ids=stablecoin_ids)

    assert correlations_unavailable_reason(WITH_KEY, state) == NO_STABLECOINS


@pytest.mark.parametrize(
    "histories",
    [{}, {"ethereum": dict(HISTORY)}, {"bitcoin": {}}],
)
def test_without_btc_history_waits_for_it(
    histories: dict[str, dict[date, float]],
) -> None:
    state = complete_state()
    state.histories = histories

    assert correlations_unavailable_reason(WITH_KEY, state) == NO_BTC_HISTORY


def test_with_all_the_data_there_is_no_reason() -> None:
    assert correlations_unavailable_reason(WITH_KEY, complete_state()) is None


def test_later_collection_errors_keep_the_data_available() -> None:
    state = complete_state()
    state.last_error = "top 100: HTTP 503"
    state.stablecoins_error = "stablecoins: HTTP 429"
    state.history_errors["bitcoin"] = "histórico: HTTP 500"

    assert correlations_unavailable_reason(WITH_KEY, state) is None
