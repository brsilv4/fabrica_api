"""Seleção das moedas para a correlação, testada pela função pública."""

from pathlib import Path

import pytest

from fabrica_api.coins import Coin
from fabrica_api.selection import (
    ExcludedIdsError,
    StablecoinsUnavailableError,
    load_excluded_ids,
    select_coins,
)

STABLECOINS = {"tether"}


def make_coin(coin_id: str, market_cap: float, symbol: str = "x") -> Coin:
    return Coin.model_validate(
        {
            "market_cap_rank": 1,
            "id": coin_id,
            "symbol": symbol,
            "name": coin_id,
            "current_price": 1.0,
            "market_cap": market_cap,
            "price_change_percentage_24h": None,
        }
    )


def numbered_coins(count: int) -> list[Coin]:
    """`moeda-1` é a maior; o `rank` é sempre 1 e não acompanha o valor."""
    return [make_coin(f"moeda-{n}", 1000.0 - n) for n in range(1, count + 1)]


def ids(coins: list[Coin]) -> list[str]:
    return [coin.id for coin in coins]


def expected_ids(*numbers: int) -> list[str]:
    return [f"moeda-{n}" for n in numbers]


def test_returns_the_10_largest_by_market_cap_from_shuffled_input() -> None:
    coins = numbered_coins(15)
    shuffled = coins[7:] + coins[:7][::-1]

    selected = select_coins(shuffled, STABLECOINS, set())

    assert ids(selected) == expected_ids(*range(1, 11))
    assert all(coin.rank == 1 for coin in selected)


def test_bitcoin_is_recognized_by_id_and_not_by_symbol() -> None:
    coins = [
        make_coin("bitcoin", 3000.0, symbol="btc"),
        make_coin("outra-moeda", 2000.0, symbol="btc"),
    ]

    assert ids(select_coins(coins, STABLECOINS, set())) == ["outra-moeda"]


def test_removed_coins_give_their_places_to_the_next_ones() -> None:
    selected = select_coins(numbered_coins(15), {"moeda-1"}, {"moeda-3"})

    assert ids(selected) == expected_ids(2, *range(4, 13))


def test_empty_excluded_ids_is_accepted() -> None:
    selected = select_coins(numbered_coins(2), STABLECOINS, set())

    assert ids(selected) == expected_ids(1, 2)


def test_with_fewer_than_10_eligible_returns_only_those() -> None:
    selected = select_coins(numbered_coins(4), {"moeda-2"}, set())

    assert ids(selected) == expected_ids(1, 3, 4)


def test_with_no_eligible_coin_returns_an_empty_list() -> None:
    coins = [make_coin("bitcoin", 2.0), make_coin("tether", 1.0)]

    assert select_coins(coins, STABLECOINS, set()) == []


@pytest.mark.parametrize("stablecoin_ids", [None, set[str]()])
@pytest.mark.parametrize("count", [0, 3])
def test_without_stablecoin_list_raises_instead_of_skipping_the_filter(
    stablecoin_ids: set[str] | None, count: int
) -> None:
    with pytest.raises(StablecoinsUnavailableError, match="stablecoins"):
        select_coins(numbered_coins(count), stablecoin_ids, set())


def test_input_keeps_the_same_order_and_items() -> None:
    coins = numbered_coins(12)[::-1]
    original = list(coins)

    select_coins(coins, {"moeda-1"}, set())

    assert len(coins) == len(original)
    assert all(a is b for a, b in zip(coins, original, strict=True))


SPEC_EXCLUDED_IDS = frozenset(
    {
        "staked-ether",
        "wrapped-steth",
        "wrapped-beacon-eth",
        "wrapped-bitcoin",
        "coinbase-wrapped-btc",
        "wrapped-eeth",
        "weth",
        "wbnb",
        "jito-staked-sol",
        "binance-staked-sol",
        "rocket-pool-eth",
        "kelp-dao-restaked-eth",
        "mantle-staked-ether",
        "coinbase-wrapped-staked-eth",
        "solv-btc",
        "lombard-staked-btc",
        "msol",
        "ether-fi-staked-eth",
        "renzo-restaked-eth",
        "binance-bitcoin",
        "figure-heloc",
        "tether-gold",
        "blackrock-usd-institutional-digital-liquidity-fund",
        "hashnote-usyc",
        "spiko-amundi-overnight-swap-fund-eur",
        "ondo-us-dollar-yield",
        "pax-gold",
        "superstate-short-duration-us-government-securities-fund-ustb",
        "janus-henderson-anemoy-aaa-clo-fund",
        "eutbl",
    }
)


def write_ids(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "ids.json"
    path.write_bytes(content)
    return path


def test_default_excluded_ids_do_not_depend_on_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    loaded = load_excluded_ids()

    assert isinstance(loaded, frozenset)
    assert loaded == SPEC_EXCLUDED_IDS


def test_excluded_ids_are_returned_without_normalization(tmp_path: Path) -> None:
    path = write_ids(tmp_path, b'["WETH", "weth"]')

    assert load_excluded_ids(path) == frozenset({"WETH", "weth"})


@pytest.mark.parametrize("name", ["nao-existe.json", "."])
def test_missing_or_unreadable_excluded_ids_file_raises(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ExcludedIdsError, match="arquivo ausente ou ilegível"):
        load_excluded_ids(tmp_path / name)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'["weth",',
        b'["\xff"]',
        b'{"id": "weth"}',
        b'"weth"',
        b'["weth", 1]',
        b'["weth", null]',
    ],
)
def test_excluded_ids_that_are_not_a_list_of_texts_raise(
    tmp_path: Path, content: bytes
) -> None:
    with pytest.raises(ExcludedIdsError, match="não é uma lista JSON de textos"):
        load_excluded_ids(write_ids(tmp_path, content))


def test_empty_excluded_ids_list_raises(tmp_path: Path) -> None:
    with pytest.raises(ExcludedIdsError, match="lista vazia"):
        load_excluded_ids(write_ids(tmp_path, b"[]"))


@pytest.mark.parametrize("item", ["", "   ", " weth", "weth "])
def test_blank_or_padded_excluded_id_raises(tmp_path: Path, item: str) -> None:
    path = write_ids(tmp_path, f'["wbnb", "{item}"]'.encode())

    with pytest.raises(ExcludedIdsError, match="item vazio ou com espaços nas pontas"):
        load_excluded_ids(path)


def test_repeated_excluded_id_raises(tmp_path: Path) -> None:
    with pytest.raises(ExcludedIdsError, match="id repetido"):
        load_excluded_ids(write_ids(tmp_path, b'["weth", "wbnb", "weth"]'))
