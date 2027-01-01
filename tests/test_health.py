import asyncio
from datetime import UTC, datetime

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from fabrica_api.app import create_app, create_app_from_env
from fabrica_api.config import Settings
from fabrica_api.state import CollectionState

WITH_KEY = Settings(api_key=SecretStr("chave-falsa"))


def build_app(settings: Settings, state: CollectionState) -> FastAPI:
    # Sem `with`, o TestClient não executa o lifespan: nada disto é chamado.
    return create_app(
        settings,
        state,
        client_factory=httpx2.AsyncClient,
        clock=lambda: datetime(2026, 12, 31, tzinfo=UTC),
        sleep=asyncio.sleep,
        excluded_ids=frozenset(),
    )


def test_without_key_the_service_is_up_and_explains() -> None:
    client = TestClient(build_app(Settings(), CollectionState()))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "unavailable",
        "reason": "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie.",
        "last_collections": {"markets": None, "stablecoins": None, "histories": None},
        "last_error": None,
    }


def test_with_key_waits_for_the_first_collection() -> None:
    client = TestClient(build_app(WITH_KEY, CollectionState()))

    body = client.get("/health").json()

    assert body["status"] == "unavailable"
    assert body["reason"] == "Aguardando a primeira coleta do top 100."


def test_reports_collections_and_last_error() -> None:
    # O estado muda depois de a aplicação existir, como fará a coleta periódica.
    state = CollectionState()
    client = TestClient(build_app(WITH_KEY, state))
    state.markets_at = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)
    state.stablecoins_at = datetime(2026, 12, 31, 0, 1, tzinfo=UTC)
    state.last_error = "históricos: HTTP 503"

    assert client.get("/health").json() == {
        "status": "ok",
        "reason": None,
        "last_collections": {
            "markets": "2026-12-31T12:05:00Z",
            "stablecoins": "2026-12-31T00:01:00Z",
            "histories": None,
        },
        "last_error": "históricos: HTTP 503",
    }


def test_app_from_env_uses_the_key_without_exposing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COINGECKO_API_KEY", "chave-falsa")
    monkeypatch.delenv("REFRESH_SECONDS", raising=False)
    client = TestClient(create_app_from_env())

    response = client.get("/health")

    assert response.json()["reason"] == "Aguardando a primeira coleta do top 100."
    assert "chave-falsa" not in response.text


@pytest.mark.parametrize(
    ("markets_error", "stablecoins_error", "expected"),
    [
        (None, None, None),
        ("top 100: HTTP 503", None, "top 100: HTTP 503"),
        (None, "stablecoins: HTTP 429", "stablecoins: HTTP 429"),
        (
            "top 100: HTTP 503",
            "stablecoins: HTTP 429",
            "top 100: HTTP 503; stablecoins: HTTP 429",
        ),
    ],
)
def test_last_error_joins_the_current_errors(
    markets_error: str | None, stablecoins_error: str | None, expected: str | None
) -> None:
    state = CollectionState(
        last_error=markets_error, stablecoins_error=stablecoins_error
    )
    client = TestClient(build_app(WITH_KEY, state))

    assert client.get("/health").json()["last_error"] == expected


def test_a_stablecoins_error_does_not_make_the_service_unavailable() -> None:
    state = CollectionState(
        markets_at=datetime(2026, 12, 31, 12, 5, tzinfo=UTC),
        stablecoins_error="stablecoins: HTTP 429",
    )
    client = TestClient(build_app(WITH_KEY, state))

    body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["reason"] is None


@pytest.mark.parametrize(
    ("history_errors", "expected"),
    [
        ({}, None),
        (
            {
                "solana": "histórico solana: sem fechamentos",
                "bitcoin": "histórico bitcoin: HTTP 500",
            },
            "histórico bitcoin: HTTP 500; histórico solana: sem fechamentos",
        ),
    ],
)
def test_last_error_with_only_history_errors(
    history_errors: dict[str, str], expected: str | None
) -> None:
    state = CollectionState(history_errors=history_errors)
    client = TestClient(build_app(WITH_KEY, state))

    assert client.get("/health").json()["last_error"] == expected


def test_last_error_lists_history_errors_last_and_in_id_order() -> None:
    state = CollectionState(
        history_errors={
            "solana": "histórico solana: sem fechamentos",
            "bitcoin": "histórico bitcoin: HTTP 500",
        },
        stablecoins_error="stablecoins: HTTP 429",
        last_error="top 100: HTTP 503",
    )
    client = TestClient(build_app(WITH_KEY, state))

    assert client.get("/health").json()["last_error"] == (
        "top 100: HTTP 503; stablecoins: HTTP 429; "
        "histórico bitcoin: HTTP 500; histórico solana: sem fechamentos"
    )


def test_a_history_error_does_not_make_the_service_unavailable() -> None:
    state = CollectionState(
        markets_at=datetime(2026, 12, 31, 12, 5, tzinfo=UTC),
        history_errors={"bitcoin": "histórico bitcoin: HTTP 500"},
    )
    client = TestClient(build_app(WITH_KEY, state))

    body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["reason"] is None


KEY_REFUSED = (
    "Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY e reinicie."
)


@pytest.mark.parametrize("markets_at", [None, datetime(2026, 12, 31, tzinfo=UTC)])
def test_a_refused_key_makes_the_service_unavailable(
    markets_at: datetime | None,
) -> None:
    state = CollectionState(
        markets_at=markets_at, key_refused=True, last_error="top 100: HTTP 401"
    )
    client = TestClient(build_app(WITH_KEY, state))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"
    assert response.json()["reason"] == KEY_REFUSED
    assert response.json()["last_error"] == "top 100: HTTP 401"


def test_a_missing_key_prevails_over_a_refused_one() -> None:
    client = TestClient(build_app(Settings(), CollectionState(key_refused=True)))

    assert client.get("/health").json()["reason"] == (
        "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
    )
