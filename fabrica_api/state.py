"""Estado em memória do processo. Quem coleta escreve; as rotas só leem."""

from dataclasses import dataclass, field
from datetime import date, datetime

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
    # Fechamentos diários por id, da última busca bem-sucedida de cada moeda.
    histories: dict[str, dict[date, float]] = field(default_factory=dict)
    # Horário da última busca de histórico bem-sucedida, de qualquer moeda.
    histories_at: datetime | None = None
    # Erro atual do histórico por id. Saem em /health como estão: nunca podem
    # conter a chave.
    history_errors: dict[str, str] = field(default_factory=dict)
    # Fim da última tentativa de histórico por id, com ou sem sucesso.
    history_attempts: dict[str, datetime] = field(default_factory=dict)
    # Tentativas seguidas que terminaram sem o fechamento do dia; ausente é zero.
    history_failures: dict[str, int] = field(default_factory=dict)
    # O CoinGecko recusou a chave na última coleta do top 100 com resposta
    # conclusiva (sucesso ou 401/403). Só essa coleta escreve aqui.
    key_refused: bool = False
    # Erros atuais do top 100 e das stablecoins. Saem em /health como estão:
    # nunca podem conter a chave.
    last_error: str | None = None
    stablecoins_error: str | None = None
