"""Trava de rede: vale para todos os testes, sem precisar pedir."""

import socket
from typing import NoReturn

import pytest


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> NoReturn:
        # pytest.fail não herda de Exception: um "except Exception" não o engole.
        pytest.fail("Teste tentou acessar a rede; use uma resposta gravada.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
