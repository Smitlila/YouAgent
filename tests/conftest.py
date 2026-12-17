"""Test-wide configuration.

Tests never touch development data: they use the `youagent_test` database and
Redis logical DB 15. This module runs before any test module imports the
application, so the cached settings and the module-level Celery app see these
overrides.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

import pytest

os.environ["YOUAGENT_ENVIRONMENT"] = "test"
os.environ["POSTGRES_DB"] = "youagent_test"
os.environ["YOUAGENT_REDIS_DB"] = "15"
os.environ["YOUAGENT_LOG_JSON"] = "false"
os.environ["YOUAGENT_LOG_LEVEL"] = "WARNING"
# Faster final encodes; superfast still produces H.264 High (ultrafast would be Baseline).
os.environ["YOUAGENT_RENDER_X264_PRESET"] = "superfast"
os.environ["YOUAGENT_SSE_POLL_INTERVAL_S"] = "0.05"


from backend.core.settings import Settings

TEST_DB_NAME = "youagent_test"


def make_settings(**overrides: Any) -> Settings:
    """Settings independent of `.env`, for unit tests."""
    values: dict[str, Any] = {
        "POSTGRES_PASSWORD": "unit-db-password",
        "REDIS_PASSWORD": "unit/redis@password",
        "s3_access_key_id": "GK00000000000000000000000000000000",
        "s3_secret_access_key": "unit-s3-secret",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def pytest_sessionstart(session: pytest.Session) -> None:
    """The mock video provider and media tests run FFmpeg; stop early if it is missing."""
    if shutil.which("ffmpeg") is None:
        pytest.exit("The test suite needs FFmpeg on PATH (D-036).", returncode=4)
