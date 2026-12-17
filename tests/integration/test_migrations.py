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
    assert "langgraph" not in inspect(engine).get_schema_names()
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_proc WHERE proname = 'youagent_forbid_mutation'")
            ).scalar_one()
            == 0
        )

    command.upgrade(config, "head")
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert len(tables) == 31  # 0004 adds publish_metadata and idempotency_keys
    with engine.connect() as conn:
        triggers = set(
            conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars()
        )
    assert {"cost_ledger_append_only", "audit_events_append_only"} <= triggers
    # 0003: LangGraph's checkpoint tables live in their own schema, fully migrated.
    assert set(inspect(engine).get_table_names(schema="langgraph")) == {
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
    }
    with engine.connect() as conn:
        applied = conn.execute(text("SELECT count(*) FROM langgraph.checkpoint_migrations"))
        assert applied.scalar_one() >= 10
        kinds = conn.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE conname = 'ck_assets_kind_valid'"
            )
        ).scalar_one()
    assert "alignment" in kinds
    run_columns = {c["name"] for c in inspect(engine).get_columns("workflow_runs")}
    assert {
        "spend_estimate_micro_usd",
        "spend_decision",
        "spend_decided_at",
        "spend_decided_by_id",
    } <= run_columns


def test_0003_downgrades_and_upgrades_cleanly(engine: Engine) -> None:
    config = alembic_config()
    command.downgrade(config, "0002")
    assert "langgraph" not in inspect(engine).get_schema_names()
    assert "spend_decision" not in {c["name"] for c in inspect(engine).get_columns("workflow_runs")}
    command.upgrade(config, "head")
    assert "langgraph" in inspect(engine).get_schema_names()


def test_models_and_migrations_have_no_drift(engine: Engine) -> None:
    command.check(alembic_config())  # raises if autogenerate would emit operations


def test_single_linear_head() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert len(script.get_heads()) == 1
