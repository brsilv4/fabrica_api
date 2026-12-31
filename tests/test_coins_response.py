"""GET /coins, testado pela rota com o estado montado à mão."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from fabrica_api.app import create_app
from fabrica_api.coins import Coin
from fabrica_api.config import Settings
from fabrica_api.state import CollectionState

WITH_KEY = Settings(api_key=SecretStr("chave-falsa"))
COLLECTED_AT = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)
NO_KEY = "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
WAITING = "Aguardando a primeira coleta do top 100."
NO_STABLECOINS = "Lista de stablecoins ainda não obtida."


def make_coin(rank: int) -> Coin:
    return Coin.model_validate(
        {
            "market_cap_rank": rank,
            "id": f"moeda-{rank}",
            "symbol": f"m{rank}",
            "name": f"Moeda {rank}",
            "current_price": rank + 0.5,
            "market_cap": 1000.25 - rank,
            "price_change_percentage_24h": None if rank == 1 else -1.5,
        }
    )


def collected_state() -> CollectionState:
    return CollectionState(
        markets=[make_coin(rank) for rank in range(1, 101)],
        markets_at=COLLECTED_AT,
    )


def forbidden_client() -> httpx2.AsyncClient:
    raise AssertionError("/coins não pode chamar o CoinGecko")


def build_client(
    state: CollectionState,
    settings: Settings = WITH_KEY,
    now: datetime = COLLECTED_AT,
) -> TestClient:
    # Sem `with`, o TestClient não executa o lifespan e a coleta não roda.
    app = create_app(
        settings,
        state,
        client_factory=forbidden_client,
        clock=lambda: now,
        sleep=asyncio.sleep,
        excluded_ids=frozenset(),
    )
    return TestClient(app)


def test_returns_the_100_coins_in_the_stored_order() -> None:
    state = collected_state()
    assert state.markets is not None
    # Ordem diferente da do ranking: a rota não pode reordenar.
    state.markets.reverse()

    response = build_client(state).get("/coins")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "coins",
        "updated_at",
        "stale",
        "attribution",
        "stablecoin_reason",
    }
    assert [coin["rank"] for coin in body["coins"]] == list(range(100, 0, -1))
    assert body["updated_at"] == "2026-12-31T12:05:00Z"
    assert body["stale"] is False
    assert body["attribution"] == "Powered by CoinGecko"


def test_each_coin_has_exactly_the_spec_fields_and_keeps_null() -> None:
    body = build_client(collected_state()).get("/coins").json()

    assert body["coins"][0] == {
        "rank": 1,
        "id": "moeda-1",
        "symbol": "m1",
        "name": "Moeda 1",
        "price_usd": 1.5,
        "market_cap_usd": 999.25,
        "change_24h_percent": None,
        "is_stablecoin": None,
    }
    fields = set(body["coins"][0])
    assert all(set(coin) == fields for coin in body["coins"])


@pytest.mark.parametrize(("age", "stale"), [(1800, False), (1801, True)])
def test_data_is_stale_only_after_three_intervals(age: int, stale: bool) -> None:
    settings = Settings(api_key=SecretStr("chave-falsa"), refresh_seconds=600)
    now = COLLECTED_AT + timedelta(seconds=age)

    body = build_client(collected_state(), settings, now).get("/coins").json()

    assert body["stale"] is stale


def test_a_later_failure_still_serves_the_last_good_data() -> None:
    state = collected_state()
    state.last_error = "top 100: HTTP 503"

    response = build_client(state).get("/coins")

    assert response.status_code == 200
    assert len(response.json()["coins"]) == 100
    assert response.json()["updated_at"] == "2026-12-31T12:05:00Z"
    assert "last_error" not in response.json()


def test_without_key_answers_503_even_with_data() -> None:
    response = build_client(collected_state(), Settings()).get("/coins")

    assert response.status_code == 503
    assert response.json() == {"detail": NO_KEY}


def test_answers_503_until_the_first_collection_fills_the_state() -> None:
    state = CollectionState()
    client = build_client(state)

    response = client.get("/coins")

    assert response.status_code == 503
    assert response.json() == {"detail": WAITING}

    state.markets = [make_coin(1)]
    state.markets_at = COLLECTED_AT

    assert client.get("/coins").status_code == 200


def stablecoin_flags(body: dict[str, Any]) -> dict[str, bool | None]:
    return {coin["id"]: coin["is_stablecoin"] for coin in body["coins"]}


def test_without_stablecoin_list_every_coin_is_null_with_a_reason() -> None:
    response = build_client(collected_state()).get("/coins")

    assert response.status_code == 200
    body = response.json()
    assert len(body["coins"]) == 100
    assert all("is_stablecoin" in coin for coin in body["coins"])
    assert set(stablecoin_flags(body).values()) == {None}
    assert body["stablecoin_reason"] == NO_STABLECOINS


def test_stablecoins_are_matched_by_id_and_not_by_symbol() -> None:
    state = collected_state()
    state.stablecoin_ids = {"moeda-2", "m3"}

    body = build_client(state).get("/coins").json()

    flags = stablecoin_flags(body)
    assert len(flags) == 100
    assert flags.pop("moeda-2") is True
    assert all(flag is False for flag in flags.values())
    assert body["stablecoin_reason"] is None


def test_an_empty_stablecoin_list_counts_as_obtained() -> None:
    state = collected_state()
    state.stablecoin_ids = set()

    body = build_client(state).get("/coins").json()

    assert all(coin["is_stablecoin"] is False for coin in body["coins"])
    assert body["stablecoin_reason"] is None


def test_a_list_obtained_later_shows_up_in_the_next_request() -> None:
    state = collected_state()
    client = build_client(state)

    before = client.get("/coins").json()
    state.stablecoin_ids = {"moeda-2"}
    after = client.get("/coins").json()

    assert stablecoin_flags(before)["moeda-2"] is None
    assert before["stablecoin_reason"] == NO_STABLECOINS
    assert stablecoin_flags(after)["moeda-2"] is True
    assert stablecoin_flags(after)["moeda-1"] is False
    assert after["stablecoin_reason"] is None


def test_a_later_stablecoin_failure_keeps_the_previous_list() -> None:
    state = collected_state()
    state.stablecoin_ids = {"moeda-2"}
    state.stablecoins_error = "stablecoins: HTTP 503"

    body = build_client(state).get("/coins").json()

    assert stablecoin_flags(body)["moeda-2"] is True
    assert stablecoin_flags(body)["moeda-1"] is False
    assert body["stablecoin_reason"] is None
