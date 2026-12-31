import json
from datetime import date

import pytest

from fabrica_api.coins import (
    Coin,
    MarketsFormatError,
    parse_daily_closes,
    parse_markets,
)

FIELDS = (
    "market_cap_rank",
    "id",
    "symbol",
    "name",
    "current_price",
    "market_cap",
    "price_change_percentage_24h",
)
NUMERIC_FIELDS = (
    "market_cap_rank",
    "current_price",
    "market_cap",
    "price_change_percentage_24h",
)


def item(**changes: object) -> dict[str, object]:
    coin: dict[str, object] = {
        "market_cap_rank": 1,
        "id": "bitcoin",
        "symbol": "btc",
        "name": "Bitcoin",
        "current_price": 65000.5,
        "market_cap": 1280000000000.25,
        "price_change_percentage_24h": -1.25,
    }
    return coin | changes


def assert_refused(body: str | bytes) -> str:
    with pytest.raises(MarketsFormatError) as caught:
        parse_markets(body)
    return str(caught.value)


def test_returns_coins_in_order_ignoring_extra_fields() -> None:
    first = item(image="https://example.invalid/btc.png", price_change_24h=-800.0)
    second = item(
        market_cap_rank=2,
        id="ethereum",
        symbol="eth",
        name="Ethereum",
        current_price=3200.75,
        market_cap=385000000000.5,
        price_change_percentage_24h=2.5,
        roi={"times": 40.0},
    )

    coins = parse_markets(json.dumps([first, second]).encode())

    assert all(isinstance(coin, Coin) for coin in coins)
    assert [coin.model_dump() for coin in coins] == [
        {
            "rank": 1,
            "id": "bitcoin",
            "symbol": "btc",
            "name": "Bitcoin",
            "price_usd": 65000.5,
            "market_cap_usd": 1280000000000.25,
            "change_24h_percent": -1.25,
        },
        {
            "rank": 2,
            "id": "ethereum",
            "symbol": "eth",
            "name": "Ethereum",
            "price_usd": 3200.75,
            "market_cap_usd": 385000000000.5,
            "change_24h_percent": 2.5,
        },
    ]


def test_null_change_stays_none() -> None:
    (coin,) = parse_markets(json.dumps([item(price_change_percentage_24h=None)]))

    assert coin.change_24h_percent is None


def test_integer_price_and_market_cap_are_accepted() -> None:
    (coin,) = parse_markets(
        json.dumps([item(current_price=65000, market_cap=1280000000000)])
    )

    assert coin.price_usd == 65000
    assert coin.market_cap_usd == 1280000000000


def test_empty_list_returns_empty_list() -> None:
    assert parse_markets("[]") == []


@pytest.mark.parametrize(
    "body",
    [
        "<html>erro</html>",
        "",
        b"\xff",
        '{"error": "x"}',
        "null",
        "[1]",
        '["x"]',
        "[null]",
        "[[]]",
    ],
)
def test_refuses_invalid_json_and_wrong_shapes(body: str | bytes) -> None:
    assert assert_refused(body).startswith("resposta fora do formato")


@pytest.mark.parametrize("field", FIELDS)
def test_refuses_missing_field_and_names_it(field: str) -> None:
    coin = item()
    del coin[field]

    assert assert_refused(json.dumps([coin])) == (
        f"resposta fora do formato: item 0, campo {field}"
    )


@pytest.mark.parametrize(
    "field", [field for field in FIELDS if field != "price_change_percentage_24h"]
)
def test_refuses_null_outside_the_change(field: str) -> None:
    assert field in assert_refused(json.dumps([item(**{field: None})]))


@pytest.mark.parametrize("field", NUMERIC_FIELDS)
@pytest.mark.parametrize(
    "value", ["1", True, float("nan"), float("inf"), float("-inf")]
)
def test_refuses_non_numbers_and_non_finite_numbers(field: str, value: object) -> None:
    # json.dumps escreve NaN e Infinity como o texto que o teste quer enviar.
    assert field in assert_refused(json.dumps([item(**{field: value})]))


def test_message_points_to_the_first_problem_without_repeating_the_value() -> None:
    received = "valor-secreto-" * 50
    body = json.dumps([item(), item(current_price=received), item(name=None)])

    message = assert_refused(body)

    assert message == "resposta fora do formato: item 1, campo current_price"
    assert "valor-secreto" not in message
    assert len(message) <= 120


def test_daily_closes_accepts_integer_price_and_the_limits_of_the_instant() -> None:
    body = '{"prices": [[0, 5], [253402300799999, 1.0]], "market_caps": null}'

    assert parse_daily_closes(body) == {date(1970, 1, 1): 5.0}


def test_daily_closes_of_an_empty_list_is_empty() -> None:
    assert parse_daily_closes('{"prices": []}') == {}
