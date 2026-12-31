"""Ciclo de vida da aplicação: a coleta na subida e o encerramento."""

import asyncio
import json
import threading
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from fabrica_api.app import create_app, create_app_from_env
from fabrica_api.config import Settings
from fabrica_api.state import CollectionState

WITH_KEY = Settings(api_key=SecretStr("chave-falsa"))
NOW = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)
WAITING = "Aguardando a primeira coleta do top 100."
# Limite de segurança para um teste quebrado não travar; não é uma espera.
TIMEOUT = 5.0
# Esperas entre as tentativas de uma mesma coleta.
RETRY_WAITS = (2, 4)

BODY = json.dumps(
    [
        {
            "market_cap_rank": 1,
            "id": "bitcoin",
            "symbol": "btc",
            "name": "Bitcoin",
            "current_price": 10.5,
            "market_cap": 1000.0,
            "price_change_percentage_24h": None,
        }
    ]
)

Handler = (
    Callable[[httpx2.Request], httpx2.Response]
    | Callable[[httpx2.Request], Coroutine[Any, Any, httpx2.Response]]
)


class WatchedState(CollectionState):
    """Avisa quando a coleta termina: `last_error` é a última escrita dela."""

    def __init__(self) -> None:
        super().__init__()
        self.collected = threading.Event()

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        # O evento ainda não existe enquanto o __init__ preenche os campos.
        if name == "last_error" and "collected" in self.__dict__:
            self.collected.set()


class Clients:
    """Fábrica de clientes com transporte falso, que guarda o que criou."""

    def __init__(self, handler: Handler) -> None:
        self.transport = httpx2.MockTransport(handler)
        # Guardada agora: um teste substitui httpx2.AsyncClient por esta fábrica.
        self.client_class = httpx2.AsyncClient
        self.created: list[httpx2.AsyncClient] = []

    def __call__(self) -> httpx2.AsyncClient:
        client = self.client_class(transport=self.transport)
        self.created.append(client)
        return client

    @property
    def all_closed(self) -> bool:
        return [client.is_closed for client in self.created] == [True]


class FakeSleep:
    """Repetições retornam na hora; a espera do intervalo bloqueia até o cancelamento.

    As primeiras `released` esperas do intervalo também retornam na hora.
    """

    def __init__(self, released: int = 0) -> None:
        self.released = released
        self.waits: list[float] = []
        self.blocked = threading.Event()
        self.cancelled = threading.Event()

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        if seconds in RETRY_WAITS:
            return
        if self.released:
            self.released -= 1
            return
        self.blocked.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def build_app(
    state: CollectionState,
    clients: Clients,
    settings: Settings = WITH_KEY,
    sleep: FakeSleep | None = None,
) -> FastAPI:
    return create_app(
        settings,
        state,
        client_factory=clients,
        clock=lambda: NOW,
        sleep=sleep or FakeSleep(),
    )


def test_startup_collects_the_top_100_and_shutdown_closes_the_client() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    state, clients = WatchedState(), Clients(reply)

    with TestClient(build_app(state, clients)) as client:
        assert state.collected.wait(TIMEOUT)
        body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["last_collections"]["markets"] == "2026-12-31T12:05:00Z"
    assert [r.url.path for r in requests] == ["/api/v3/coins/markets"]
    assert requests[0].url.params["per_page"] == "100"
    assert requests[0].headers["x-cg-demo-api-key"] == "chave-falsa"
    assert clients.all_closed


def test_startup_does_not_wait_and_shutdown_cancels_the_collection() -> None:
    started, cancelled = threading.Event(), threading.Event()

    async def stuck(request: httpx2.Request) -> httpx2.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise AssertionError("o evento nunca é liberado")

    clients = Clients(stuck)

    with TestClient(build_app(CollectionState(), clients)) as client:
        assert started.wait(TIMEOUT)
        body = client.get("/health").json()
        assert not cancelled.is_set()

    assert body["reason"] == WAITING
    assert cancelled.is_set()
    assert clients.all_closed


def test_without_key_no_client_is_created() -> None:
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    sleep = FakeSleep()
    app = build_app(CollectionState(), clients, Settings(), sleep)

    with TestClient(app) as client:
        body = client.get("/health").json()

    assert body["reason"] == (
        "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
    )
    assert clients.created == []
    assert sleep.waits == []


def test_the_collection_repeats_after_the_configured_interval() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    settings = Settings(api_key=SecretStr("chave-falsa"), refresh_seconds=600)
    sleep = FakeSleep(released=1)
    app = build_app(CollectionState(), Clients(reply), settings, sleep)

    with TestClient(app):
        assert sleep.blocked.wait(TIMEOUT)

    assert sleep.waits == [600, 600]
    assert len(requests) == 2


def test_shutdown_during_the_interval_cancels_the_wait_and_closes_the_client() -> None:
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    sleep = FakeSleep()

    with TestClient(build_app(CollectionState(), clients, sleep=sleep)):
        assert sleep.blocked.wait(TIMEOUT)
        assert not sleep.cancelled.is_set()
        assert not clients.all_closed

    assert sleep.cancelled.is_set()
    assert clients.all_closed


def test_a_transient_failure_is_retried_with_the_injected_sleep() -> None:
    statuses = iter([503, 200])
    clients = Clients(lambda request: httpx2.Response(next(statuses), text=BODY))
    state, sleep = WatchedState(), FakeSleep()

    with TestClient(build_app(state, clients, sleep=sleep)) as client:
        assert sleep.blocked.wait(TIMEOUT)
        body = client.get("/health").json()

    assert sleep.waits == [2, 300]
    assert body["status"] == "ok"
    assert body["last_error"] is None


def test_a_refused_request_shows_in_last_error_and_the_service_stays_up() -> None:
    clients = Clients(lambda request: httpx2.Response(401))
    state = WatchedState()

    with TestClient(build_app(state, clients)) as client:
        assert state.collected.wait(TIMEOUT)
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["last_error"] == "top 100: HTTP 401"


def test_an_unexpected_exception_keeps_the_loop_and_shutdown_is_clean() -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("inesperado")

    clients = Clients(broken)
    sleep = FakeSleep()

    with TestClient(build_app(CollectionState(), clients, sleep=sleep)) as client:
        assert sleep.blocked.wait(TIMEOUT)
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["last_error"] == "top 100: erro inesperado"
    assert sleep.waits == [300]
    assert sleep.cancelled.is_set()
    assert clients.all_closed


def test_app_from_env_collects_with_the_real_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COINGECKO_API_KEY", "chave-falsa")
    monkeypatch.delenv("REFRESH_SECONDS", raising=False)
    state = WatchedState()
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    monkeypatch.setattr("fabrica_api.app.CollectionState", lambda: state)
    monkeypatch.setattr(httpx2, "AsyncClient", clients)
    before = datetime.now(UTC)

    with TestClient(create_app_from_env()) as client:
        assert state.collected.wait(TIMEOUT)
        body = client.get("/health").json()

    assert body["status"] == "ok"
    collected_at = body["last_collections"]["markets"]
    assert collected_at.endswith("Z")
    assert before <= datetime.fromisoformat(collected_at) <= datetime.now(UTC)
    assert clients.all_closed
