"""Estado em memória do processo. Quem coleta escreve; as rotas só leem."""

from dataclasses import dataclass
from datetime import datetime

from fabrica_api.coins import Coin


@dataclass
class CollectionState:
    """Dados coletados e o horário (UTC) da última coleta bem-sucedida de cada tipo."""

    # Top 100 da última coleta bem-sucedida; None se nunca houve uma.
    markets: list[Coin] | None = None
    markets_at: datetime | None = None
    stablecoins_at: datetime | None = None
    histories_at: datetime | None = None
    # Sai em /health como está: nunca pode conter a chave.
    last_error: str | None = None
