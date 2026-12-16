from __future__ import annotations

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text

from tests.integration.conftest import alembic_config


def test_downgrade_to_base_and_upgrade_again(engine: Engine) -> None:
    config = alembic_config()
    command.downgrade(config, "base")
    remaining = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert remaining == set()
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'youagent_forbid_mutation'")
            ).scalar_one()
            == 0
        )

    command.upgrade(config, "head")
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert len(tables) == 29
    with engine.connect() as conn:
        triggers = set(
            conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars()
        )
    assert {"cost_ledger_append_only", "audit_events_append_only"} <= triggers


def test_models_and_migrations_have_no_drift(engine: Engine) -> None:
    command.check(alembic_config())  # raises if autogenerate would emit operations


def test_single_linear_head() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert len(script.get_heads()) == 1
