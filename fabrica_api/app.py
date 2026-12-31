"""Montagem da aplicação FastAPI."""

import os

from fastapi import FastAPI

from fabrica_api.config import Settings
from fabrica_api.health import Health, build_health
from fabrica_api.state import CollectionState


def create_app(settings: Settings, state: CollectionState) -> FastAPI:
    app = FastAPI(title="fabrica_api")

    @app.get("/health")
    async def health() -> Health:
        return build_health(settings, state)

    return app


def create_app_from_env() -> FastAPI:
    """Ponto de entrada do uvicorn; o único lugar que lê os.environ."""
    return create_app(Settings.from_env(os.environ), CollectionState())
