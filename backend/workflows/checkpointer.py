"""LangGraph's PostgresSaver on a per-process psycopg pool (D-007).

The checkpointer tables live in the `langgraph` schema (migration 0003 created them), so
connections set `search_path=langgraph`. PostgresSaver requires autocommit connections,
`prepare_threshold=0` and dict rows. The pool is created lazily in each worker process
after fork and closed on shutdown; `setup()` is never called at runtime.
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from backend.core.settings import Settings

LANGGRAPH_SCHEMA = "langgraph"


CheckpointerPool = ConnectionPool[Connection[DictRow]]


def create_checkpointer_pool(settings: Settings) -> CheckpointerPool:
    conninfo = make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password.get_secret_value(),
        dbname=settings.db_name,
        connect_timeout=settings.db_connect_timeout_s,
        application_name="youagent-checkpointer",
        options=(
            f"-c search_path={LANGGRAPH_SCHEMA} -c timezone=UTC "
            f"-c statement_timeout={settings.db_statement_timeout_ms}"
        ),
    )
    return ConnectionPool(
        conninfo,
        connection_class=Connection[DictRow],
        min_size=1,
        max_size=settings.checkpointer_pool_max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        timeout=10,
        name="youagent-checkpointer",
        open=True,
    )
