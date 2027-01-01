"""Coleta de dados do CoinGecko para o estado em memória."""

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import UTC, date, datetime

import httpx2
from pydantic import SecretStr

from fabrica_api.coingecko import (
    CoinGeckoError,
    KeyRefusedError,
    fetch_daily_closes,
    fetch_stablecoin_ids,
    fetch_top_markets,
)
from fabrica_api.coins import MarketsFormatError
from fabrica_api.selection import BITCOIN_ID, select_coins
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

    A chave recusada (HTTP 401 ou 403, ou com caractere fora do ASCII) também liga
    `key_refused`, que só o sucesso desliga; as demais falhas não mexem nela.
    """
    try:
        markets = await fetch_top_markets(client, api_key, sleep)
    except KeyRefusedError as error:
        state.key_refused = True
        state.last_error = str(error)
    except CoinGeckoError as error:
        state.last_error = str(error)
    except MarketsFormatError as error:
        state.last_error = f"top 100: {error}"
    else:
        # O relógio é lido depois da busca, repetições incluídas.
        state.markets_at = clock()
        state.markets = markets
        state.key_refused = False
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
    wake_up: asyncio.Event,
) -> None:
    """Coleta o top 100 repetidamente, até ser cancelado.

    O intervalo conta do fim de uma coleta. Uma exceção inesperada na coleta mantém
    os dados, vai para `last_error` e para o log, e o laço segue. Ao fim de cada
    coleta, com ou sem falha, aciona `wake_up`, que quem consome limpa.
    """
    while True:
        message = await _run_guarded(
            collect_top_markets(state, client, api_key, clock, sleep), "top 100"
        )
        if message is not None:
            state.last_error = message
        wake_up.set()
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


def histories_to_fetch(
    coin_ids: Sequence[str],
    histories: Mapping[str, Mapping[date, float]],
    last_attempts: Mapping[str, datetime],
    failures: Mapping[str, int],
    now: datetime,
) -> list[str]:
    """Ids que precisam de busca de histórico agora, na ordem recebida, sem repetir.

    Fica de fora quem já tem o fechamento da data de `now` em UTC. Os demais entram
    se nunca foram tentados, se não têm falhas ou se já cumpriram, desde a última
    tentativa, a espera de `daily_retry_wait`. A virada do dia não zera as falhas.

    Quem registra as tentativas deve contar como falha a que terminou sem o
    fechamento do dia; sem isso, o id volta a ser pedido sem espera.
    """
    today = now.astimezone(UTC).date()
    due: list[str] = []
    # dict.fromkeys tira as repetições e mantém a ordem.
    for coin_id in dict.fromkeys(coin_ids):
        if today in histories.get(coin_id, {}):
            continue
        attempt = last_attempts.get(coin_id)
        count = failures.get(coin_id, 0)
        # Sem falhas não há espera: daily_retry_wait(0) é o intervalo de um dia.
        if (
            attempt is None
            or count == 0
            or (now - attempt).total_seconds() >= daily_retry_wait(count)
        ):
            due.append(coin_id)
    return due


async def refresh_stablecoins(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    wake_up: asyncio.Event,
) -> None:
    """Coleta as stablecoins repetidamente, até ser cancelado.

    A espera conta do fim da coleta e segue `daily_retry_wait`. Uma exceção
    inesperada na coleta mantém os dados, vai para `stablecoins_error` e para o
    log, conta como falha, e o laço segue. Ao fim de cada coleta, com ou sem falha,
    aciona `wake_up`, que quem consome limpa.
    """
    failures = 0
    while True:
        message = await _run_guarded(
            collect_stablecoins(state, client, api_key, clock, sleep), "stablecoins"
        )
        if message is not None:
            state.stablecoins_error = message
        failures = 0 if state.stablecoins_error is None else failures + 1
        wake_up.set()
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


async def fetch_and_record_histories(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    coin_ids: Sequence[str],
) -> None:
    """Coleta os históricos e registra cada tentativa, para `histories_to_fetch`.

    Um id por vez, na ordem, sem tirar repetidos. Ao fim de cada busca, grava o
    horário em `history_attempts`; se o histórico do id não tem o fechamento da data
    UTC desse horário, soma uma falha em `history_failures`, senão zera. O
    cancelamento se propaga e a tentativa interrompida não é registrada.
    """
    for coin_id in coin_ids:
        await collect_histories(state, client, api_key, clock, sleep, [coin_id])
        now = clock()
        state.history_attempts[coin_id] = now
        if now.astimezone(UTC).date() in state.histories.get(coin_id, {}):
            state.history_failures.pop(coin_id, None)
        else:
            state.history_failures[coin_id] = state.history_failures.get(coin_id, 0) + 1


async def fetch_history_round(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    excluded_ids: AbstractSet[str],
) -> None:
    """Executa uma rodada de históricos: o do BTC e os das moedas selecionadas.

    Sem o top 100 ou sem a lista de stablecoins, não faz nada. Antes das buscas,
    apaga de `history_errors` os erros de quem não é o BTC nem está na seleção. Só
    busca o que `histories_to_fetch` indica, e o cliente é de quem chama.
    """
    if not state.markets or not state.stablecoin_ids:
        return
    selected = select_coins(state.markets, state.stablecoin_ids, excluded_ids)
    wanted = [BITCOIN_ID, *(coin.id for coin in selected)]
    for coin_id in state.history_errors.keys() - set(wanted):
        del state.history_errors[coin_id]
    coin_ids = histories_to_fetch(
        wanted,
        state.histories,
        state.history_attempts,
        state.history_failures,
        clock(),
    )
    await fetch_and_record_histories(state, client, api_key, clock, sleep, coin_ids)


async def refresh_histories(
    state: CollectionState,
    client: httpx2.AsyncClient,
    api_key: SecretStr,
    clock: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
    excluded_ids: AbstractSet[str],
    wake_up: asyncio.Event,
) -> None:
    """Executa uma rodada de históricos a cada aviso, até ser cancelado.

    Os avisos recebidos durante uma rodada geram só mais uma, logo depois. Uma
    exceção inesperada vai para o log e o laço segue, sem tentar de novo por conta
    própria. O cliente é de quem chama.
    """
    while True:
        await wake_up.wait()
        # Limpar antes da rodada preserva os avisos que chegarem durante ela.
        wake_up.clear()
        # Sem campo no estado para a falha da rodada: a mensagem é descartada.
        await _run_guarded(
            fetch_history_round(state, client, api_key, clock, sleep, excluded_ids),
            "histórico",
        )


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
