"""Configuração lida das variáveis de ambiente."""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import SecretStr

DEFAULT_REFRESH_SECONDS = 300


class ConfigError(ValueError):
    """Variável de ambiente com valor inválido: o serviço não deve subir."""


@dataclass(frozen=True)
class Settings:
    # None quando a chave falta: o serviço sobe mesmo assim e /health explica.
    api_key: SecretStr | None = None
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        api_key = env.get("COINGECKO_API_KEY", "").strip()
        return cls(
            api_key=SecretStr(api_key) if api_key else None,
            refresh_seconds=_parse_refresh_seconds(env.get("REFRESH_SECONDS", "")),
        )


def _parse_refresh_seconds(raw: str) -> int:
    if not raw.strip():
        return DEFAULT_REFRESH_SECONDS
    try:
        seconds = int(raw)
    except ValueError:
        seconds = 0
    if seconds < 1:
        raise ConfigError(
            f"REFRESH_SECONDS deve ser um inteiro maior que zero, recebido: {raw!r}"
        )
    return seconds
