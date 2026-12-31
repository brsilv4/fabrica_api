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
    # Ids da última coleta bem-sucedida de stablecoins; None se nunca houve uma.
    stablecoin_ids: set[str] | None = None
    stablecoins_at: datetime | None = None
    histories_at: datetime | None = None
    # Erros atuais do top 100 e das stablecoins. Saem em /health como estão:
    # nunca podem conter a chave.
    last_error: str | None = None
    stablecoins_error: str | None = None
