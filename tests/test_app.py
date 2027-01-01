"""Ciclo de vida da aplicação: a coleta na subida e o encerramento."""

import asyncio
import json
import threading
from collections.abc import Callable, Coroutine
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from fabrica_api.app import create_app, create_app_from_env
from fabrica_api.config import Settings
from fabrica_api.selection import ExcludedIdsError, load_excluded_ids
from fabrica_api.state import CollectionState

WITH_KEY = Settings(api_key=SecretStr("chave-falsa"))
NOW = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)
WAITING = "Aguardando a primeira coleta do top 100."
# Limite de segurança para um teste quebrado não travar; não é uma espera.
TIMEOUT = 5.0
# Esperas entre as tentativas de uma mesma coleta, iguais nas duas.
RETRY_WAITS = (2, 4)
# Esperas entre as coletas de stablecoins; as demais são do top 100.
STABLECOINS_WAITS = (86400, 3600)
MARKETS, STABLECOINS = "top 100", "stablecoins"
BOTH = (MARKETS, STABLECOINS)
# Os pedidos de histórico são contados à parte das duas coletas.
HISTORIES = "histórico"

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


def coin(rank: int, coin_id: str, market_cap: float) -> dict[str, object]:
    return {
        "market_cap_rank": rank,
        "id": coin_id,
        "symbol": coin_id[:3],
        "name": coin_id,
        "current_price": 1.0,
        "market_cap": market_cap,
        "price_change_percentage_24h": None,
    }


# A excluída e a stablecoin valem mais que o ethereum: se passassem pela seleção,
# seriam pedidas antes dele.
MIXED_BODY = json.dumps(
    [
        coin(1, "bitcoin", 1000.0),
        coin(2, "wrapped-bitcoin", 900.0),
        coin(3, "tether", 800.0),
        coin(4, "ethereum", 700.0),
    ]
)
TODAY_MS = int(datetime(2026, 12, 31, tzinfo=UTC).timestamp()) * 1000
CHART = json.dumps({"prices": [[TODAY_MS, 2.0]]})


def mixed_reply(request: httpx2.Request) -> httpx2.Response:
    name = collection_of(request)
    if name == HISTORIES:
        return httpx2.Response(200, text=CHART)
    if name == STABLECOINS:
        return httpx2.Response(200, text=json.dumps([{"id": "tether"}]))
    return httpx2.Response(200, text=MIXED_BODY)


def collection_of(request: httpx2.Request) -> str:
    if request.url.path.endswith("/market_chart"):
        return HISTORIES
    category = request.url.params.get("category")
    return STABLECOINS if category == "stablecoins" else MARKETS


class WatchedState(CollectionState):
    """Avisa quando cada coleta termina, pela última escrita dela."""

    def __init__(self) -> None:
        super().__init__()
        self.collected = threading.Event()
        self.stablecoins_collected = threading.Event()

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        # Os eventos ainda não existem enquanto o __init__ preenche os campos.
        if "stablecoins_collected" not in self.__dict__:
            return
        if name == "last_error":
            self.collected.set()
        elif name == "stablecoins_error":
            self.stablecoins_collected.set()


class WatchedHistories(dict[str, dict[date, float]]):
    """Avisa quando chegam os históricos esperados."""

    def __init__(self, expected: int) -> None:
        super().__init__()
        self.expected = expected
        self.complete = threading.Event()

    def __setitem__(self, key: str, value: dict[date, float]) -> None:
        super().__setitem__(key, value)
        if len(self) == self.expected:
            self.complete.set()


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
    def all_open(self) -> bool:
        return [client.is_closed for client in self.created] == [False]

    @property
    def all_closed(self) -> bool:
        return [client.is_closed for client in self.created] == [True]


class FakeSleep:
    """Repetições retornam na hora; a espera do intervalo bloqueia até o cancelamento.

    As primeiras `released` esperas do top 100 também retornam na hora, e a da
    coleta `failing` levanta RuntimeError. Com `gate`, a primeira espera de cada
    coleta retorna quando ele for acionado.
    """

    def __init__(
        self,
        released: int = 0,
        failing: str | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.gate = gate
        self.released = released
        self.failing = failing
        self.clients: Clients | None = None
        self.retries: list[float] = []
        self.waits: dict[str, list[float]] = {name: [] for name in BOTH}
        self.blocked = {name: threading.Event() for name in BOTH}
        self.failed = threading.Event()
        # Por coleta cancelada: o cliente ainda estava aberto?
        self.cancelled: dict[str, bool] = {}

    def record_cancel(self, name: str) -> None:
        self.cancelled[name] = self.clients is not None and self.clients.all_open

    async def __call__(self, seconds: float) -> None:
        if seconds in RETRY_WAITS:
            self.retries.append(seconds)
            return
        name = STABLECOINS if seconds in STABLECOINS_WAITS else MARKETS
        self.waits[name].append(seconds)
        if name == self.failing:
            self.failed.set()
            raise RuntimeError(f"espera quebrada: {name}")
        if name == MARKETS and self.released:
            self.released -= 1
            return
        if self.gate is not None and len(self.waits[name]) == 1:
            await self.gate.wait()
            return
        self.blocked[name].set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.record_cancel(name)
            raise


def build_app(
    state: CollectionState,
    clients: Clients,
    settings: Settings = WITH_KEY,
    sleep: FakeSleep | None = None,
    excluded_ids: frozenset[str] = frozenset(),
) -> FastAPI:
    sleep = sleep or FakeSleep()
    sleep.clients = clients
    return create_app(
        settings,
        state,
        client_factory=clients,
        clock=lambda: NOW,
        sleep=sleep,
        excluded_ids=excluded_ids,
    )


def test_startup_collects_both_and_shutdown_closes_the_client() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    state, clients = WatchedState(), Clients(reply)

    with TestClient(build_app(state, clients)) as client:
        assert state.collected.wait(TIMEOUT)
        assert state.stablecoins_collected.wait(TIMEOUT)
        body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["last_collections"]["markets"] == "2026-12-31T12:05:00Z"
    assert body["last_collections"]["stablecoins"] == "2026-12-31T12:05:00Z"
    collections = [r for r in requests if collection_of(r) != HISTORIES]
    assert [r.url.path for r in collections] == ["/api/v3/coins/markets"] * 2
    markets, stablecoins = sorted(collections, key=collection_of, reverse=True)
    assert "category" not in markets.url.params
    assert markets.url.params["per_page"] == "100"
    assert stablecoins.url.params["category"] == "stablecoins"
    assert {r.headers["x-cg-demo-api-key"] for r in requests} == {"chave-falsa"}
    assert clients.all_closed


@pytest.mark.parametrize("stuck", [(), (MARKETS,), (STABLECOINS,), BOTH])
def test_a_stuck_collection_does_not_hold_the_other_and_shutdown_cancels_both(
    stuck: tuple[str, ...],
) -> None:
    started = {name: threading.Event() for name in BOTH}
    sleep = FakeSleep()

    async def reply(request: httpx2.Request) -> httpx2.Response:
        name = collection_of(request)
        if name not in stuck:
            return httpx2.Response(200, text=BODY)
        started[name].set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            sleep.record_cancel(name)
            raise
        raise AssertionError("o evento nunca é liberado")

    clients = Clients(reply)

    with TestClient(build_app(CollectionState(), clients, sleep=sleep)) as client:
        for name in BOTH:
            event = started[name] if name in stuck else sleep.blocked[name]
            assert event.wait(TIMEOUT)
        body = client.get("/health").json()
        assert sleep.cancelled == {}
        assert clients.all_open

    collected = body["last_collections"]
    assert (collected["markets"] is None) == (MARKETS in stuck)
    assert (collected["stablecoins"] is None) == (STABLECOINS in stuck)
    assert (body["reason"] == WAITING) == (MARKETS in stuck)
    assert sleep.cancelled == {MARKETS: True, STABLECOINS: True}
    assert clients.all_closed


def test_the_three_tasks_receive_the_same_notice_event_and_the_excluded_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: dict[str, tuple[object, ...]] = {}
    names = (*BOTH, HISTORIES)
    started = {name: threading.Event() for name in names}
    excluded_ids = frozenset({"wrapped-bitcoin"})

    def fake(name: str) -> Callable[..., Coroutine[Any, Any, None]]:
        async def refresh(*args: object) -> None:
            received[name] = args
            started[name].set()

        return refresh

    monkeypatch.setattr("fabrica_api.app.refresh_top_markets", fake(MARKETS))
    monkeypatch.setattr("fabrica_api.app.refresh_stablecoins", fake(STABLECOINS))
    monkeypatch.setattr("fabrica_api.app.refresh_histories", fake(HISTORIES))
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    app = build_app(CollectionState(), clients, excluded_ids=excluded_ids)

    with TestClient(app):
        for name in names:
            assert started[name].wait(TIMEOUT)

    wake_up = received[HISTORIES][-1]
    assert isinstance(wake_up, asyncio.Event)
    assert received[MARKETS][-1] is wake_up
    assert received[STABLECOINS][-1] is wake_up
    assert received[HISTORIES][-2] is excluded_ids


def test_without_key_no_client_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    async def refresh(*args: object) -> None:
        calls.append(args)

    monkeypatch.setattr("fabrica_api.app.refresh_histories", refresh)
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    sleep = FakeSleep()
    app = build_app(CollectionState(), clients, Settings(), sleep)

    with TestClient(app) as client:
        body = client.get("/health").json()

    assert body["reason"] == (
        "Chave ausente: defina a variável COINGECKO_API_KEY e reinicie."
    )
    assert clients.created == []
    assert calls == []
    assert sleep.waits == {MARKETS: [], STABLECOINS: []}
    assert sleep.retries == []


def test_only_bitcoin_and_the_selected_coins_have_their_histories_fetched() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return mixed_reply(request)

    state = CollectionState()
    histories = state.histories = WatchedHistories(expected=2)
    app = build_app(state, Clients(reply), excluded_ids=frozenset({"wrapped-bitcoin"}))

    with TestClient(app):
        assert histories.complete.wait(TIMEOUT)

    charts = [r for r in requests if collection_of(r) == HISTORIES]
    assert [r.url.path for r in charts] == [
        "/api/v3/coins/bitcoin/market_chart",
        "/api/v3/coins/ethereum/market_chart",
    ]
    assert {r.headers["x-cg-demo-api-key"] for r in charts} == {"chave-falsa"}
    closes = {NOW.date(): 2.0}
    assert state.histories == {"bitcoin": closes, "ethereum": closes}


def test_a_stuck_history_does_not_hold_the_collections() -> None:
    requests: list[str] = []
    gate = asyncio.Event()
    sleep = FakeSleep(gate=gate)

    async def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(collection_of(request))
        if collection_of(request) == HISTORIES:
            # Só agora, com o histórico preso, as duas coletas são liberadas.
            gate.set()
            await asyncio.Event().wait()
        return mixed_reply(request)

    app = build_app(CollectionState(), Clients(reply), sleep=sleep)

    with TestClient(app):
        # Cada coleta só chega à segunda espera depois de terminar de novo.
        for name in BOTH:
            assert sleep.blocked[name].wait(TIMEOUT)

    assert requests.count(MARKETS) == 2
    assert requests.count(STABLECOINS) == 2
    assert requests.count(HISTORIES) == 1


def test_shutdown_cancels_a_stuck_history_before_closing_the_client() -> None:
    started = threading.Event()
    sleep = FakeSleep()

    async def reply(request: httpx2.Request) -> httpx2.Response:
        if collection_of(request) != HISTORIES:
            return mixed_reply(request)
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            sleep.record_cancel(HISTORIES)
            raise
        raise AssertionError("o evento nunca é liberado")

    clients = Clients(reply)

    with TestClient(build_app(CollectionState(), clients, sleep=sleep)):
        assert started.wait(TIMEOUT)
        assert HISTORIES not in sleep.cancelled
        assert clients.all_open

    assert sleep.cancelled[HISTORIES] is True
    assert clients.all_closed


def test_the_collection_repeats_after_the_configured_interval() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    settings = Settings(api_key=SecretStr("chave-falsa"), refresh_seconds=600)
    sleep = FakeSleep(released=1)
    app = build_app(CollectionState(), Clients(reply), settings, sleep)

    with TestClient(app):
        assert sleep.blocked[MARKETS].wait(TIMEOUT)

    assert sleep.waits[MARKETS] == [600, 600]
    assert [collection_of(r) for r in requests].count(MARKETS) == 2


def test_a_transient_failure_is_retried_with_the_injected_sleep() -> None:
    statuses = iter([503, 200])

    def reply(request: httpx2.Request) -> httpx2.Response:
        if collection_of(request) == HISTORIES:
            return httpx2.Response(200, text=CHART)
        status = next(statuses) if collection_of(request) == MARKETS else 200
        return httpx2.Response(status, text=BODY)

    clients, state, sleep = Clients(reply), WatchedState(), FakeSleep()

    with TestClient(build_app(state, clients, sleep=sleep)) as client:
        assert sleep.blocked[MARKETS].wait(TIMEOUT)
        body = client.get("/health").json()

    assert sleep.retries == [2]
    assert sleep.waits[MARKETS] == [300]
    assert body["status"] == "ok"
    assert body["last_error"] is None


@pytest.mark.parametrize(
    ("refused", "status"), [(STABLECOINS, "ok"), (MARKETS, "unavailable")]
)
def test_a_refused_collection_shows_in_last_error_and_the_other_is_collected(
    refused: str, status: str
) -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        code = 401 if collection_of(request) == refused else 200
        return httpx2.Response(code, text=BODY)

    state, clients = WatchedState(), Clients(reply)

    with TestClient(build_app(state, clients)) as client:
        assert state.collected.wait(TIMEOUT)
        assert state.stablecoins_collected.wait(TIMEOUT)
        response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == status
    assert body["last_error"] == f"{refused}: HTTP 401"
    collected = body["last_collections"]
    assert (collected["markets"] is None) == (refused == MARKETS)
    assert (collected["stablecoins"] is None) == (refused == STABLECOINS)


@pytest.mark.parametrize(("failing", "other"), [BOTH, BOTH[::-1]])
def test_a_dead_collection_leaves_the_other_running_until_shutdown(
    failing: str, other: str
) -> None:
    sleep = FakeSleep(failing=failing)
    clients = Clients(lambda request: httpx2.Response(200, text=BODY))
    app = build_app(CollectionState(), clients, sleep=sleep)

    # As conferências ficam fora: o erro do encerramento esconderia uma falha.
    with (
        pytest.raises(RuntimeError, match=f"espera quebrada: {failing}"),
        TestClient(app) as client,
    ):
        ready = sleep.failed.wait(TIMEOUT) and sleep.blocked[other].wait(TIMEOUT)
        client.get("/health")
        before = (dict(sleep.cancelled), clients.all_open)

    assert ready
    assert before == ({}, True)
    assert sleep.cancelled == {other: True}
    assert clients.all_closed


def test_an_unexpected_exception_keeps_the_loop_and_shutdown_is_clean() -> None:
    def broken(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("inesperado")

    clients = Clients(broken)
    sleep = FakeSleep()

    with TestClient(build_app(CollectionState(), clients, sleep=sleep)) as client:
        for name in BOTH:
            assert sleep.blocked[name].wait(TIMEOUT)
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["last_error"] == (
        "top 100: erro inesperado; stablecoins: erro inesperado"
    )
    assert sleep.waits == {MARKETS: [300], STABLECOINS: [3600]}
    assert sleep.cancelled == {MARKETS: True, STABLECOINS: True}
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


def test_app_from_env_hands_the_excluded_ids_file_to_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: dict[str, object] = {}

    def fake(*args: object, **kwargs: object) -> FastAPI:
        received.update(kwargs)
        return FastAPI()

    monkeypatch.delenv("REFRESH_SECONDS", raising=False)
    monkeypatch.setattr("fabrica_api.app.create_app", fake)

    create_app_from_env()

    assert received["excluded_ids"] == load_excluded_ids()


def test_the_excluded_ids_are_loaded_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def counting(*args: object, **kwargs: object) -> frozenset[str]:
        calls.append((args, kwargs))
        return frozenset({"wrapped-bitcoin"})

    monkeypatch.delenv("COINGECKO_API_KEY", raising=False)
    monkeypatch.delenv("REFRESH_SECONDS", raising=False)
    monkeypatch.setattr("fabrica_api.app.load_excluded_ids", counting)

    with TestClient(create_app_from_env()) as client:
        client.get("/health")

    assert calls == [((), {})]


@pytest.mark.parametrize("api_key", [None, "chave-falsa"])
@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "ids excluídos: arquivo ausente ou ilegível"),
        ("[]", "ids excluídos: lista vazia"),
    ],
)
def test_a_bad_excluded_ids_file_stops_the_startup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    api_key: str | None,
    content: str | None,
    message: str,
) -> None:
    path = tmp_path / "excluded_ids.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    if api_key is None:
        monkeypatch.delenv("COINGECKO_API_KEY", raising=False)
    else:
        monkeypatch.setenv("COINGECKO_API_KEY", api_key)
    monkeypatch.delenv("REFRESH_SECONDS", raising=False)
    monkeypatch.setattr(
        "fabrica_api.app.load_excluded_ids", lambda: load_excluded_ids(path)
    )

    with pytest.raises(ExcludedIdsError, match=message):
        create_app_from_env()


def test_a_refused_key_answers_503_without_exposing_the_key() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        code = 401 if collection_of(request) == MARKETS else 200
        return httpx2.Response(code, text=BODY)

    state = WatchedState()

    with TestClient(build_app(state, Clients(reply))) as client:
        assert state.collected.wait(TIMEOUT)
        coins = client.get("/coins")
        health = client.get("/health")

    reason = (
        "Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY "
        "e reinicie."
    )
    assert coins.status_code == 503
    assert coins.json() == {"detail": reason}
    assert health.json()["reason"] == reason
    assert "chave-falsa" not in coins.text + health.text


def test_a_non_ascii_key_answers_503_without_any_request() -> None:
    requests: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, text=BODY)

    settings = Settings(api_key=SecretStr("chave-falsa-é"))
    state = WatchedState()

    with TestClient(build_app(state, Clients(reply), settings)) as client:
        assert state.collected.wait(TIMEOUT)
        assert state.stablecoins_collected.wait(TIMEOUT)
        health = client.get("/health")
        coins = client.get("/coins")
        correlations = client.get("/correlations")

    reason = (
        "Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY "
        "e reinicie."
    )
    assert health.status_code == 200
    assert health.json()["status"] == "unavailable"
    assert health.json()["reason"] == reason
    assert "top 100: chave com caractere fora do ASCII" in health.json()["last_error"]
    for response in (coins, correlations):
        assert response.status_code == 503
        assert response.json() == {"detail": reason}
    for response in (health, coins, correlations):
        assert "chave-falsa" not in response.text
    assert requests == []
