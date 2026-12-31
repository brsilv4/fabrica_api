"""Montagem da aplicação FastAPI."""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from collections.abc import Set as AbstractSet
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx2
from fastapi import FastAPI, HTTPException
from pydantic import BeforeValidator

from fabrica_api.coins_response import CoinsResponse, build_coins
from fabrica_api.collection import (
    refresh_histories,
    refresh_stablecoins,
    refresh_top_markets,
)
from fabrica_api.config import Settings
from fabrica_api.correlations_reason import correlations_unavailable_reason
from fabrica_api.correlations_response import (
    CorrelationsResponse,
    build_correlations_response,
)
from fabrica_api.health import Health, build_health, unavailable_reason
from fabrica_api.selection import load_excluded_ids
from fabrica_api.state import CollectionState


def _parse_window(text: str) -> object:
    """A query chega como texto; só "30" e "90" viram inteiro, o resto é recusado."""
    return {"30": 30, "90": 90}.get(text, text)


def create_app(
    settings: Settings,
    state: CollectionState,
    *,
    client_factory: Callable[[], httpx2.AsyncClient],
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    excluded_ids: AbstractSet[str],
) -> FastAPI:
    """Monta a aplicação; o cliente criado pela fábrica é fechado no encerramento."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        api_key = settings.api_key
        if api_key is None:
            yield
            return
        async with client_factory() as client:
            # As duas coletas avisam ao terminar; a dos históricos espera o aviso.
            wake_up = asyncio.Event()
            # Em tarefas de fundo: a subida não espera as coletas. Sem TaskGroup,
            # que cancelaria uma quando a outra falhasse.
            tasks = [
                asyncio.create_task(
                    refresh_top_markets(
                        state,
                        client,
                        api_key,
                        clock,
                        sleep,
                        settings.refresh_seconds,
                        wake_up,
                    )
                ),
                asyncio.create_task(
                    refresh_stablecoins(state, client, api_key, clock, sleep, wake_up)
                ),
                asyncio.create_task(
                    refresh_histories(
                        state, client, api_key, clock, sleep, excluded_ids, wake_up
                    )
                ),
            ]
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                # wait não levanta o CancelledError das tarefas canceladas aqui.
                await asyncio.wait(tasks)
                # O que escapou de um laço reaparece agora; o do top 100 primeiro.
                for task in tasks:
                    if not task.cancelled():
                        task.result()

    app = FastAPI(title="fabrica_api", lifespan=lifespan)

    @app.get("/health")
    async def health() -> Health:
        return build_health(settings, state)

    @app.get("/coins")
    async def coins() -> CoinsResponse:
        reason = unavailable_reason(settings, state)
        if reason is not None:
            raise HTTPException(status_code=503, detail=reason)
        return build_coins(settings, state, clock())

    @app.get("/correlations")
    async def correlations(
        window: Annotated[Literal[30, 90], BeforeValidator(_parse_window)] = 30,
    ) -> CorrelationsResponse:
        reason = correlations_unavailable_reason(settings, state)
        if reason is not None:
            raise HTTPException(status_code=503, detail=reason)
        return build_correlations_response(
            settings, state, excluded_ids, window, clock()
        )

    return app


def create_app_from_env() -> FastAPI:
    """Ponto de entrada do uvicorn; o único lugar que lê os.environ."""
    return create_app(
        Settings.from_env(os.environ),
        CollectionState(),
        client_factory=httpx2.AsyncClient,
        clock=lambda: datetime.now(UTC),
        sleep=asyncio.sleep,
        excluded_ids=load_excluded_ids(),
    )
