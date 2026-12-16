"""LangGraph checkpointer schema, spend decision on runs, narration links on scripts.

- `langgraph` schema: LangGraph's PostgresSaver tables (D-007, carried over from M1 by
  D-032). They live in their own schema so Alembic's autogenerate (public schema only)
  never sees them as drift. `PostgresSaver.setup()` uses CREATE INDEX CONCURRENTLY, so it
  runs on a separate autocommit connection while Alembic's own connection is idle in an
  autocommit block (an open Alembic transaction would make the concurrent index build wait
  forever). A future langgraph-checkpoint-postgres release that adds checkpointer
  migrations needs a new revision that calls `setup()` again.
- `workflow_runs`: spend estimate and the owner's spend decision (spec §02, §08).
- `scripts`: links to the single-pass narration and its alignment (D-011).
- `assets.kind`: adds `alignment` (word timings stored as a JSON object).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16 18:26:37.445706+00:00
"""

from collections.abc import Sequence

import psycopg
import sqlalchemy as sa
from alembic import op
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LANGGRAPH_SCHEMA = "langgraph"
ASSET_KINDS_OLD = "'image', 'video', 'narration', 'music', 'sfx', 'captions', 'other'"
ASSET_KINDS_NEW = "'image', 'video', 'narration', 'music', 'sfx', 'captions', 'alignment', 'other'"


def _setup_langgraph_checkpointer() -> None:
    url = op.get_bind().engine.url
    with psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname=url.database,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
        connect_timeout=10,
        options=f"-c search_path={LANGGRAPH_SCHEMA}",
    ) as conn:
        PostgresSaver(conn).setup()


def upgrade() -> None:
    op.add_column("scripts", sa.Column("narration_asset_id", sa.Uuid(), nullable=True))
    op.add_column("scripts", sa.Column("alignment_asset_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_scripts_alignment_asset_id"), "scripts", ["alignment_asset_id"])
    op.create_index(op.f("ix_scripts_narration_asset_id"), "scripts", ["narration_asset_id"])
    op.create_foreign_key(
        op.f("fk_scripts_alignment_asset_id_assets"),
        "scripts", "assets", ["alignment_asset_id"], ["id"], ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_scripts_narration_asset_id_assets"),
        "scripts", "assets", ["narration_asset_id"], ["id"], ondelete="SET NULL",
    )

    op.add_column("workflow_runs", sa.Column("spend_estimate_micro_usd", sa.BigInteger()))
    op.add_column("workflow_runs", sa.Column("spend_decision", sa.String(length=16)))
    op.add_column("workflow_runs", sa.Column("spend_decided_at", sa.DateTime(timezone=True)))
    op.add_column("workflow_runs", sa.Column("spend_decided_by_id", sa.Uuid()))
    op.create_index(
        op.f("ix_workflow_runs_spend_decided_by_id"), "workflow_runs", ["spend_decided_by_id"]
    )
    op.create_foreign_key(
        op.f("fk_workflow_runs_spend_decided_by_id_users"),
        "workflow_runs", "users", ["spend_decided_by_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_workflow_runs_spend_estimate_non_negative"),
        "workflow_runs",
        "spend_estimate_micro_usd IS NULL OR spend_estimate_micro_usd >= 0",
    )
    op.create_check_constraint(
        op.f("ck_workflow_runs_spend_decision_valid"),
        "workflow_runs",
        "spend_decision IN ('approved', 'rejected')",
    )

    op.drop_constraint(op.f("ck_assets_kind_valid"), "assets", type_="check")
    op.create_check_constraint(op.f("ck_assets_kind_valid"), "assets", f"kind IN ({ASSET_KINDS_NEW})")

    with op.get_context().autocommit_block():
        op.execute(f"CREATE SCHEMA IF NOT EXISTS {LANGGRAPH_SCHEMA}")
        _setup_langgraph_checkpointer()


def downgrade() -> None:
    op.execute(f"DROP SCHEMA IF EXISTS {LANGGRAPH_SCHEMA} CASCADE")

    op.execute("DELETE FROM assets WHERE kind = 'alignment'")
    op.drop_constraint(op.f("ck_assets_kind_valid"), "assets", type_="check")
    op.create_check_constraint(op.f("ck_assets_kind_valid"), "assets", f"kind IN ({ASSET_KINDS_OLD})")

    op.drop_constraint(op.f("ck_workflow_runs_spend_decision_valid"), "workflow_runs", type_="check")
    op.drop_constraint(
        op.f("ck_workflow_runs_spend_estimate_non_negative"), "workflow_runs", type_="check"
    )
    op.drop_constraint(
        op.f("fk_workflow_runs_spend_decided_by_id_users"), "workflow_runs", type_="foreignkey"
    )
    op.drop_index(op.f("ix_workflow_runs_spend_decided_by_id"), table_name="workflow_runs")
    op.drop_column("workflow_runs", "spend_decided_by_id")
    op.drop_column("workflow_runs", "spend_decided_at")
    op.drop_column("workflow_runs", "spend_decision")
    op.drop_column("workflow_runs", "spend_estimate_micro_usd")

    op.drop_constraint(op.f("fk_scripts_narration_asset_id_assets"), "scripts", type_="foreignkey")
    op.drop_constraint(op.f("fk_scripts_alignment_asset_id_assets"), "scripts", type_="foreignkey")
    op.drop_index(op.f("ix_scripts_narration_asset_id"), table_name="scripts")
    op.drop_index(op.f("ix_scripts_alignment_asset_id"), table_name="scripts")
    op.drop_column("scripts", "alignment_asset_id")
    op.drop_column("scripts", "narration_asset_id")
