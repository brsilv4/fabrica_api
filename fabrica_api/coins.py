"""Moedas do top 100: modelo e leitura da resposta de /coins/markets do CoinGecko."""

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError


class Coin(BaseModel):
    """Uma moeda. Os apelidos de validação são os nomes dos campos no CoinGecko."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    rank: int = Field(validation_alias="market_cap_rank")
    id: str
    symbol: str
    name: str
    price_usd: float = Field(validation_alias="current_price")
    market_cap_usd: float = Field(validation_alias="market_cap")
    # Sem valor padrão: a chave precisa vir na resposta, mesmo que com null.
    change_24h_percent: float | None = Field(
        validation_alias="price_change_percentage_24h"
    )


class MarketsFormatError(ValueError):
    """Resposta de /coins/markets fora do formato. A mensagem pode sair em /health."""


_MARKETS = TypeAdapter(list[Coin])


def parse_markets(body: str | bytes) -> list[Coin]:
    """Converte o corpo cru da resposta, na ordem recebida; um item ruim recusa tudo."""
    try:
        return _MARKETS.validate_json(body)
    except ValidationError as error:
        # `from None`: o texto do ValidationError repete o valor recebido.
        raise MarketsFormatError(_describe(error)) from None


def _describe(error: ValidationError) -> str:
    """Aponta o primeiro problema só pelo índice do item e pelo nome do campo."""
    location = error.errors(
        include_url=False, include_context=False, include_input=False
    )[0]["loc"]
    message = "resposta fora do formato"
    if not location:
        return message
    message += f": item {location[0]}"
    if len(location) > 1:
        message += f", campo {location[1]}"
    return message
