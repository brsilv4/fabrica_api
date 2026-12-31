"""GET /coins, testado pela rota com o estado montado à mão."""

import asyncio
from datetime import UTC, datetime, timedelta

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
    assert set(body) == {"coins", "updated_at", "stale", "attribution"}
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
