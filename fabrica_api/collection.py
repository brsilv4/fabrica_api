"""Coleta de dados do CoinGecko para o estado em memória."""

import logging
import traceback
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

import httpx2
from pydantic import SecretStr

from fabrica_api.coingecko import (
    CoinGeckoError,
    fetch_daily_closes,
    fetch_stablecoin_ids,
    fetch_top_markets,
)
from fabrica_api.coins import MarketsFormatError
from fabrica_api.state import CollectionState

logger = logging.getLogger(__name__)

_HOUR_SECONDS = 3600
_DAY_SECONDS = 24 * _HOUR_SECONDS


async def collect_top_markets(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Coleta o top 100 para o estado; o cliente é de quem chama.

    Numa falha de busca ou de formato, mantém os dados anteriores e só preenche
    `last_error`. Qualquer outra exceção se propaga sem alterar o estado.
    """
    try:
        markets = await fetch_top_markets(client, api_key, sleep)
    except CoinGeckoError as error:
        state.last_error = str(error)
    except MarketsFormatError as error:
        state.last_error = f"top 100: {error}"
    else:
        # O relógio é lido depois da busca, repetições incluídas.
        state.markets_at = clock()
        state.markets = markets
        state.last_error = None


async def collect_stablecoins(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Coleta os ids das stablecoins para o estado; o cliente é de quem chama.

    Numa falha de busca ou de formato, ou com a lista vazia, mantém os dados
    anteriores e só preenche `stablecoins_error`. Qualquer outra exceção se propaga
    sem alterar o estado.
    """
    try:
        ids = await fetch_stablecoin_ids(client, api_key, sleep)
    # As duas mensagens já vêm com o prefixo "stablecoins:".
    except (CoinGeckoError, MarketsFormatError) as error:
        state.stablecoins_error = str(error)
    else:
        if not ids:
            state.stablecoins_error = "stablecoins: lista vazia"
            return
        # O relógio é lido depois da busca, repetições incluídas.
        state.stablecoins_at = clock()
        state.stablecoin_ids = ids
        state.stablecoins_error = None


async def refresh_top_markets(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    refresh_seconds: float,
) -> None:
    """Coleta o top 100 repetidamente, até ser cancelado.

    O intervalo conta do fim de uma coleta. Uma exceção inesperada na coleta mantém
    os dados, vai para `last_error` e para o log, e o laço segue.
    """
    while True:
        message = await _run_guarded(
            collect_top_markets(state, client, api_key, clock, sleep), "top 100"
        )
        if message is not None:
            state.last_error = message
        await sleep(refresh_seconds)


def daily_retry_wait(failures: int) -> float:
    """Segundos até a próxima rodada de uma coleta diária.

    Sem falhas, um dia. Depois de falhas seguidas, a espera começa em uma hora e
    dobra a cada falha, até o limite de um dia.
    """
    if failures == 0:
        return _DAY_SECONDS
    # Com seis falhas a potência já passa de um dia; o teto evita que ela cresça.
    return min(_HOUR_SECONDS * 2 ** min(failures - 1, 5), _DAY_SECONDS)


async def refresh_stablecoins(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Coleta as stablecoins repetidamente, até ser cancelado.

    A espera conta do fim da coleta e segue `daily_retry_wait`. Uma exceção
    inesperada na coleta mantém os dados, vai para `stablecoins_error` e para o
    log, conta como falha, e o laço segue.
    """
    failures = 0
    while True:
        message = await _run_guarded(
            collect_stablecoins(state, client, api_key, clock, sleep), "stablecoins"
        )
        if message is not None:
            state.stablecoins_error = message
        failures = 0 if state.stablecoins_error is None else failures + 1
        await sleep(daily_retry_wait(failures))


async def collect_histories(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    coin_ids: Sequence[str],
) -> None:
    """Coleta o histórico diário das moedas recebidas, uma por vez, na ordem.

    O cliente é de quem chama. A falha de uma moeda, inclusive uma resposta sem
    fechamentos ou uma exceção inesperada, mantém o histórico anterior dela, vai
    para `history_errors` e não impede as seguintes. O cancelamento se propaga.
    """
    for coin_id in coin_ids:
        label = f"histórico {coin_id}"
        try:
            closes = await fetch_daily_closes(client, api_key, sleep, coin_id)
            if not closes:
                state.history_errors[coin_id] = f"{label}: sem fechamentos"
                continue
            # O relógio é lido depois da busca, repetições incluídas.
            state.histories_at = clock()
            state.histories[coin_id] = closes
            state.history_errors.pop(coin_id, None)
        # As duas mensagens já vêm com o prefixo "histórico {id}:".
        except (CoinGeckoError, MarketsFormatError) as error:
            state.history_errors[coin_id] = str(error)
        except Exception as error:
            state.history_errors[coin_id] = f"{label}: erro inesperado"
            _log_unexpected(label, error)


async def _run_guarded(collection: Awaitable[None], label: str) -> str | None:
    """Aguarda a coleta; se escapar uma exceção, registra e devolve a mensagem.

    O cancelamento não é `Exception` e se propaga.
    """
    try:
        await collection
    except Exception as error:
        _log_unexpected(label, error)
        return f"{label}: erro inesperado"
    return None


def _log_unexpected(label: str, error: Exception) -> None:
    """Registra o tipo e a pilha, sem a mensagem, que pode conter a chave."""
    # walk_tb não lê o código-fonte; só entram arquivo, linha e função.
    stack = "\n".join(
        f"  {frame.f_code.co_filename}:{line} em {frame.f_code.co_name}"
        for frame, line in traceback.walk_tb(error.__traceback__)
    )
    logger.error(
        "Erro inesperado na coleta do %s: %s\n%s", label, type(error).__name__, stack
    )
