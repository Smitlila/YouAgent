from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.conftest import make_settings


def test_defaults_are_safe() -> None:
    settings = make_settings()
    assert settings.live_mode is False
    assert settings.db_port == 55432
    assert settings.redis_port == 56379


def test_database_url_uses_psycopg_and_masks_password() -> None:
    url = make_settings().database_url
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "unit-db-password"
    assert "unit-db-password" not in str(url)


def test_redis_url_quotes_special_characters() -> None:
    settings = make_settings(redis_db=3)
    assert settings.redis_url == "redis://:unit%2Fredis%40password@127.0.0.1:56379/3"


def test_secrets_are_not_in_repr() -> None:
    text = repr(make_settings())
    for secret in ("unit-db-password", "unit/redis@password", "unit-s3-secret"):
        assert secret not in text


@pytest.mark.parametrize("field", ["POSTGRES_PASSWORD", "REDIS_PASSWORD", "s3_secret_access_key"])
@pytest.mark.parametrize("value", ["", "change-me", "change-me-later"])
def test_placeholder_secrets_are_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match="placeholder"):
        make_settings(**{field: value})


def test_soft_limit_must_be_below_hard_limit() -> None:
    with pytest.raises(ValidationError, match="task_soft_time_limit_s"):
        make_settings(task_time_limit_s=100, task_soft_time_limit_s=100)


def test_visibility_timeout_must_exceed_hard_limit() -> None:
    with pytest.raises(ValidationError, match="broker_visibility_timeout_s"):
        make_settings(broker_visibility_timeout_s=2700)


def test_redispatch_window_must_exceed_longest_live_delivery() -> None:
    with pytest.raises(ValidationError, match="outbox_redispatch_after_s"):
        make_settings(outbox_redispatch_after_s=13_500)  # == 10_800 + 2_700
    assert make_settings(outbox_redispatch_after_s=13_501).outbox_redispatch_after_s == 13_501


def test_production_requires_secure_cookies_and_json_logs() -> None:
    with pytest.raises(ValidationError, match="cookie_secure"):
        make_settings(environment="production", cookie_secure=False, log_json=True)
    with pytest.raises(ValidationError, match="log_json"):
        make_settings(environment="production", cookie_secure=True, log_json=False)
    assert (
        make_settings(environment="production", cookie_secure=True, log_json=True).environment
        == "production"
    )


def test_settings_are_immutable() -> None:
    settings = make_settings()
    with pytest.raises(ValidationError):
        settings.live_mode = True  # type: ignore[misc]
