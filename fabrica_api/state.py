"""Estado em memória do processo. Quem coleta escreve; as rotas só leem."""

from dataclasses import dataclass
from datetime import datetime


@dataclass
class CollectionState:
    """Horário (com fuso, em UTC) da última coleta bem-sucedida de cada tipo."""

    markets_at: datetime | None = None
    stablecoins_at: datetime | None = None
    histories_at: datetime | None = None
    # Sai em /health como está: nunca pode conter a chave.
    last_error: str | None = None
