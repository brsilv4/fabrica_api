"""GET /correlations: a ligação da rota; os cálculos têm testes próprios."""

import asyncio
import math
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
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def make_coin(coin_id: str, rank: int) -> Coin:
    return Coin.model_validate(
        {
            "market_cap_rank": rank,
            "id": coin_id,
            "symbol": coin_id[:3],
            "name": coin_id,
            "current_price": 1.0,
            "market_cap": 1000.0 - rank,
            "price_change_percentage_24h": None,
        }
    )


def make_state() -> CollectionState:
    """Estado completo, com 91 fechamentos (90 retornos) por moeda."""
    history = {
        NOW.date() - timedelta(days=age): 100.0 + 10.0 * math.sin(age)
        for age in range(91)
    }
    coin_ids = ("bitcoin", "ethereum", "wrapped-bitcoin")
    return CollectionState(
        markets=[make_coin(coin_id, rank) for rank, coin_id in enumerate(coin_ids, 1)],
        markets_at=NOW,
        stablecoin_ids={"tether"},
        histories={coin_id: dict(history) for coin_id in coin_ids},
        histories_at=NOW,
    )


def forbidden_client() -> httpx2.AsyncClient:
    raise AssertionError("a rota não pode criar cliente HTTP")


def make_client(
    state: CollectionState,
    settings: Settings = WITH_KEY,
    excluded_ids: frozenset[str] = frozenset(),
    now: datetime = NOW,
) -> TestClient:
    return TestClient(
        create_app(
            settings,
            state,
            client_factory=forbidden_client,
            clock=lambda: now,
            sleep=asyncio.sleep,
            excluded_ids=excluded_ids,
        )
    )


def test_without_parameter_the_window_is_30() -> None:
    response = make_client(make_state()).get("/correlations")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"window", "coins", "updated_at", "stale", "attribution"}
    assert body["window"] == 30
    assert body["stale"] is False
    assert [coin["returns_used"] for coin in body["coins"]] == [30, 30]


@pytest.mark.parametrize("window", [30, 90])
def test_the_window_parameter_is_honored(window: int) -> None:
    response = make_client(make_state()).get(f"/correlations?window={window}")

    assert response.status_code == 200
    body = response.json()
    assert body["window"] == window
    assert [coin["returns_used"] for coin in body["coins"]] == [window, window]


@pytest.mark.parametrize("window", ["60", "abc", "", "030"])
@pytest.mark.parametrize("state", [make_state(), CollectionState()])
def test_an_invalid_window_is_422_with_or_without_data(
    window: str, state: CollectionState
) -> None:
    response = make_client(state).get("/correlations", params={"window": window})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "window"]


@pytest.mark.parametrize(
    ("settings", "missing", "reason"),
    [
        (
            Settings(),
            None,
            "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie.",
        ),
        (WITH_KEY, "markets_at", "Aguardando a primeira coleta do top 100."),
        (
            WITH_KEY,
            "stablecoin_ids",
            "Aguardando a primeira coleta da lista de stablecoins.",
        ),
        (WITH_KEY, "histories", "Aguardando a primeira coleta do histórico do BTC."),
    ],
)
def test_without_data_it_is_503_with_the_reason(
    settings: Settings, missing: str | None, reason: str
) -> None:
    state = make_state()
    if missing == "histories":
        del state.histories["bitcoin"]
    elif missing is not None:
        setattr(state, missing, None)

    response = make_client(state, settings).get("/correlations")

    assert response.status_code == 503
    assert response.json() == {"detail": reason}


def test_excluded_ids_are_left_out() -> None:
    client = make_client(make_state(), excluded_ids=frozenset({"wrapped-bitcoin"}))

    body = client.get("/correlations").json()

    assert [coin["id"] for coin in body["coins"]] == ["ethereum"]


def test_old_histories_by_the_injected_clock_are_stale() -> None:
    now = NOW + timedelta(days=3, seconds=1)
    state = make_state()
    # O top 100 recente garante que o atraso é só o dos históricos.
    state.markets_at = now

    body = make_client(state, now=now).get("/correlations").json()

    assert body["stale"] is True


def test_a_refused_key_answers_503_in_every_data_route_until_cleared() -> None:
    state = make_state()
    state.key_refused = True
    client = make_client(state)
    reason = (
        "Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY "
        "e reinicie."
    )

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "unavailable"
    assert health.json()["reason"] == reason
    for path in ("/coins", "/correlations"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.json() == {"detail": reason}

    state.key_refused = False

    assert client.get("/coins").status_code == 200
    assert client.get("/correlations").status_code == 200
