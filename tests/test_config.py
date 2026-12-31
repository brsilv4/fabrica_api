import pytest

from fabrica_api.config import ConfigError, Settings


def test_defaults_when_environment_is_empty() -> None:
    settings = Settings.from_env({})

    assert settings.api_key is None
    assert settings.refresh_seconds == 300


def test_reads_both_variables() -> None:
    settings = Settings.from_env(
        {"COINGECKO_API_KEY": " chave-falsa\n", "REFRESH_SECONDS": "600"}
    )

    assert settings.api_key is not None
    assert settings.api_key.get_secret_value() == "chave-falsa"
    assert settings.refresh_seconds == 600


def test_blank_values_count_as_missing() -> None:
    settings = Settings.from_env({"COINGECKO_API_KEY": "  ", "REFRESH_SECONDS": " "})

    assert settings == Settings()


@pytest.mark.parametrize("raw", ["0", "-5", "abc", "1.5"])
def test_invalid_refresh_seconds_is_rejected(raw: str) -> None:
    with pytest.raises(ConfigError, match="REFRESH_SECONDS"):
        Settings.from_env({"REFRESH_SECONDS": raw})


def test_key_never_shows_up_when_settings_are_printed() -> None:
    settings = Settings.from_env({"COINGECKO_API_KEY": "chave-falsa"})

    assert "chave-falsa" not in f"{settings} {settings!r}"
