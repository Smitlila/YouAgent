"""Process resources owned by the API's lifespan."""

from __future__ import annotations

from dataclasses import dataclass

import redis
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.core.settings import Settings
from backend.providers.storage.base import ObjectStorage


@dataclass(slots=True)
class AppState:
    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    redis: redis.Redis
    storage: ObjectStorage
    migration_head: str | None
