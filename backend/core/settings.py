"""Application settings, loaded from environment variables and `.env`.

Host-side defaults point at the Compose services published on 127.0.0.1 with
non-default ports; inside containers, Compose overrides the host/port values.
Secrets are `SecretStr` so they never appear in reprs or logs.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

Environment = Literal["development", "test", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="YOUAGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    environment: Environment = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True
    live_mode: bool = False

    # --- PostgreSQL -----------------------------------------------------------
    db_host: str = "127.0.0.1"
    db_port: int = Field(default=55432, ge=1, le=65535)
    db_user: str = Field(default="youagent", validation_alias="POSTGRES_USER")
    db_password: SecretStr = Field(validation_alias="POSTGRES_PASSWORD")
    db_name: str = Field(default="youagent", validation_alias="POSTGRES_DB")
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_connect_timeout_s: int = Field(default=5, ge=1, le=60)
    db_statement_timeout_ms: int = Field(default=30_000, ge=100)

    # --- Redis (broker + rate-limit counters; never a source of truth) --------
    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=56379, ge=1, le=65535)
    redis_password: SecretStr = Field(validation_alias="REDIS_PASSWORD")
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_timeout_s: float = Field(default=3.0, gt=0, le=30)

    # --- S3-compatible object storage (Garage locally) ------------------------
    s3_endpoint_url: str = "http://127.0.0.1:53900"
    s3_public_endpoint_url: str = "http://127.0.0.1:53900"
    s3_region: str = "garage"
    s3_bucket: str = "youagent-media"
    s3_access_key_id: SecretStr
    s3_secret_access_key: SecretStr
    s3_presign_max_seconds: int = Field(default=900, ge=1, le=3600)

    # --- HTTP / sessions ------------------------------------------------------
    session_cookie_name: str = "ya_session"
    csrf_cookie_name: str = "ya_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    session_ttl_hours: int = Field(default=12, ge=1, le=24 * 30)
    cookie_secure: bool = False
    allowed_origins: tuple[str, ...] = (
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    )
    login_max_attempts_per_email: int = Field(default=5, ge=1)
    login_max_attempts_per_ip: int = Field(default=20, ge=1)
    login_window_seconds: int = Field(default=900, ge=10)
    metrics_enabled: bool = True

    # --- Background jobs ------------------------------------------------------
    task_time_limit_s: int = Field(default=2700, ge=10)
    task_soft_time_limit_s: int = Field(default=2400, ge=5)
    broker_visibility_timeout_s: int = Field(default=10_800, ge=60)
    outbox_sweep_interval_s: float = Field(default=2.0, gt=0, le=60)
    outbox_max_attempts: int = Field(default=10, ge=1)
    # Dispatched-but-unconsumed events older than this are re-queued by the sweep. Must
    # exceed the longest a live delivery can take (visibility timeout + hard time limit).
    outbox_redispatch_after_s: int = Field(default=14_400, ge=60)

    # --- Creative workflow (M2a) ----------------------------------------------
    providers_config_path: Path = Path("config/providers.yaml")
    # Per-job scratch directories are created under this directory (system temp if unset).
    scratch_dir: Path | None = None
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    media_subprocess_timeout_s: int = Field(default=300, ge=5, le=3600)
    # An active run whose execution lock is free and that has not changed for this long is
    # re-queued by the recovery sweep (a worker died mid-step).
    workflow_stall_after_s: int = Field(default=60, ge=5)
    workflow_recover_interval_s: float = Field(default=30.0, gt=0, le=600)
    # A step abandoned this many times (worker crashes) fails the run instead of looping.
    workflow_max_step_attempts: int = Field(default=5, ge=1, le=50)
    # Countdown before re-trying a delivery whose run is still locked by another worker.
    workflow_lock_retry_s: int = Field(default=5, ge=1, le=300)
    checkpointer_pool_max_size: int = Field(default=4, ge=1, le=20)

    # --- Rendering and QA (M2b, D-042/D-043) ------------------------------------
    # Integrated loudness target (spec §06) and the accepted tolerance around it.
    render_loudness_lufs: float = Field(default=-14.0, ge=-30.0, le=-5.0)
    render_loudness_tolerance_lu: float = Field(default=1.0, gt=0, le=3.0)
    # Ceiling for the measured true peak of the final file (spec §06: <= -1 dBTP).
    render_true_peak_max_dbtp: float = Field(default=-1.0, ge=-9.0, le=0.0)
    # x264 speed/quality trade-off for the final encode (tests use a faster preset).
    render_x264_preset: Literal[
        "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"
    ] = "medium"
    render_x264_crf: int = Field(default=20, ge=14, le=30)
    render_music_enabled: bool = True

    # --- API conventions (M2b) ------------------------------------------------
    idempotency_ttl_hours: int = Field(default=24, ge=1, le=24 * 30)
    sse_poll_interval_s: float = Field(default=1.0, gt=0, le=10)
    sse_heartbeat_s: float = Field(default=15.0, gt=0, le=120)
    # A stream ends after this long; EventSource reconnects with Last-Event-ID.
    sse_max_stream_s: float = Field(default=300.0, gt=0, le=3600)
    presigned_url_ttl_s: int = Field(default=300, ge=30, le=900)

    @model_validator(mode="after")
    def _validate_consistency(self) -> Self:
        if self.task_soft_time_limit_s >= self.task_time_limit_s:
            raise ValueError("task_soft_time_limit_s must be lower than task_time_limit_s")
        if self.broker_visibility_timeout_s <= self.task_time_limit_s:
            # Otherwise Redis re-delivers tasks that are still running (DECISIONS D-008).
            raise ValueError("broker_visibility_timeout_s must exceed task_time_limit_s")
        if (
            self.outbox_redispatch_after_s
            <= self.broker_visibility_timeout_s + self.task_time_limit_s
        ):
            raise ValueError(
                "outbox_redispatch_after_s must exceed broker_visibility_timeout_s"
                " + task_time_limit_s"
            )
        if self.environment == "production":
            if not self.cookie_secure:
                raise ValueError("cookie_secure must be true in production (TLS required)")
            if not self.log_json:
                raise ValueError("log_json must be true in production")
        for name in ("db_password", "redis_password", "s3_secret_access_key"):
            value: SecretStr = getattr(self, name)
            if not value.get_secret_value() or value.get_secret_value().startswith("change-me"):
                raise ValueError(f"{name} is unset or still a placeholder; run `make init-env`")
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    @property
    def redis_url(self) -> str:
        password = quote(self.redis_password.get_secret_value(), safe="")
        return f"redis://:{password}@{self.redis_host}:{self.redis_port}/{self.redis_db}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Validation errors surface at startup with clear messages."""
    return Settings()  # values come from the environment and .env
