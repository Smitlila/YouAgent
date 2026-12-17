"""Rendering, publish metadata revisions, approval binding and API idempotency (M2b).

- `publish_metadata`: immutable revisions of a run's title, description and tags, with the
  SHA-256 of their canonical form that approvals bind to (D-044).
- `approvals.publish_metadata_id`: the exact metadata revision an approval covers. No code
  path could create an approval before M2b; the upgrade refuses to run if any exist.
- `renders`: idempotency key and input hash (one render per exact set of inputs), size,
  WebVTT captions and the contact sheet.
- `scenes.variant`: per-scene regeneration counter (new seed, new asset).
- `workflow_runs`: the current render and metadata under review, and `last_retry_at`.
- `idempotency_keys`: stored first responses for `Idempotency-Key` (D-046).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16 23:25:33.517228+00:00
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
    ]


def upgrade() -> None:
    existing = op.get_bind().execute(sa.text("SELECT count(*) FROM approvals")).scalar_one()
    if existing:
        raise RuntimeError(
            "approvals already has rows; they cannot be bound to a metadata revision. "
            "This should be impossible before M2b; investigate before migrating."
        )

    op.create_table(
        "idempotency_keys",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_idempotency_keys_user_id_users"), ondelete="CASCADE",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_keys")),
        sa.UniqueConstraint("user_id", "key", name=op.f("uq_idempotency_keys_user_id_key")),
    )
    op.create_index("ix_idempotency_keys_expires_at", "idempotency_keys", ["expires_at"])

    op.create_table(
        "publish_metadata",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("parent_revision", sa.Integer(), nullable=True),
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("tags", sa.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("contains_synthetic_media", sa.Boolean(), nullable=False),
        sa.Column("author", sa.String(length=16), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "author IN ('agent', 'owner')", name=op.f("ck_publish_metadata_author_valid")
        ),
        sa.CheckConstraint(
            "char_length(title) BETWEEN 1 AND 100", name=op.f("ck_publish_metadata_title_length")
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_publish_metadata_revision_positive")),
        sa.ForeignKeyConstraint(
            ["run_id"], ["workflow_runs.id"],
            name=op.f("fk_publish_metadata_run_id_workflow_runs"), ondelete="CASCADE",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["script_id"], ["scripts.id"],
            name=op.f("fk_publish_metadata_script_id_scripts"), ondelete="RESTRICT",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publish_metadata")),
        sa.UniqueConstraint("run_id", "revision", name=op.f("uq_publish_metadata_run_id_revision")),
    )
    op.create_index(op.f("ix_publish_metadata_script_id"), "publish_metadata", ["script_id"])

    op.add_column("approvals", sa.Column("publish_metadata_id", sa.Uuid(), nullable=False))
    op.create_index(
        op.f("ix_approvals_publish_metadata_id"), "approvals", ["publish_metadata_id"]
    )
    op.create_foreign_key(
        op.f("fk_approvals_publish_metadata_id_publish_metadata"),
        "approvals", "publish_metadata", ["publish_metadata_id"], ["id"], ondelete="RESTRICT",
    )  # fmt: skip

    op.add_column("renders", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.add_column("renders", sa.Column("input_sha256", sa.String(length=64), nullable=True))
    op.add_column("renders", sa.Column("size_bytes", sa.BigInteger(), nullable=True))
    op.add_column("renders", sa.Column("captions_vtt_uri", sa.Text(), nullable=True))
    op.add_column("renders", sa.Column("contact_sheet_uri", sa.Text(), nullable=True))
    op.create_unique_constraint(op.f("uq_renders_idempotency_key"), "renders", ["idempotency_key"])

    op.add_column(
        "scenes", sa.Column("variant", sa.Integer(), server_default=sa.text("0"), nullable=False)
    )
    op.create_check_constraint(op.f("ck_scenes_variant_non_negative"), "scenes", "variant >= 0")

    op.add_column("workflow_runs", sa.Column("current_render_id", sa.Uuid(), nullable=True))
    op.add_column("workflow_runs", sa.Column("current_metadata_id", sa.Uuid(), nullable=True))
    op.add_column(
        "workflow_runs", sa.Column("last_retry_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        op.f("ix_workflow_runs_current_metadata_id"), "workflow_runs", ["current_metadata_id"]
    )
    op.create_index(
        op.f("ix_workflow_runs_current_render_id"), "workflow_runs", ["current_render_id"]
    )
    op.create_foreign_key(
        op.f("fk_workflow_runs_current_metadata_id_publish_metadata"),
        "workflow_runs", "publish_metadata", ["current_metadata_id"], ["id"], ondelete="SET NULL",
    )  # fmt: skip
    op.create_foreign_key(
        op.f("fk_workflow_runs_current_render_id_renders"),
        "workflow_runs", "renders", ["current_render_id"], ["id"], ondelete="SET NULL",
    )  # fmt: skip


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_workflow_runs_current_render_id_renders"), "workflow_runs", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_workflow_runs_current_metadata_id_publish_metadata"),
        "workflow_runs",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_workflow_runs_current_render_id"), table_name="workflow_runs")
    op.drop_index(op.f("ix_workflow_runs_current_metadata_id"), table_name="workflow_runs")
    op.drop_column("workflow_runs", "last_retry_at")
    op.drop_column("workflow_runs", "current_metadata_id")
    op.drop_column("workflow_runs", "current_render_id")
    op.drop_constraint(op.f("ck_scenes_variant_non_negative"), "scenes", type_="check")
    op.drop_column("scenes", "variant")
    op.drop_constraint(op.f("uq_renders_idempotency_key"), "renders", type_="unique")
    for column in (
        "contact_sheet_uri", "captions_vtt_uri", "size_bytes", "input_sha256", "idempotency_key"
    ):  # fmt: skip
        op.drop_column("renders", column)
    op.drop_constraint(
        op.f("fk_approvals_publish_metadata_id_publish_metadata"), "approvals", type_="foreignkey"
    )
    op.drop_index(op.f("ix_approvals_publish_metadata_id"), table_name="approvals")
    op.drop_column("approvals", "publish_metadata_id")
    op.drop_index(op.f("ix_publish_metadata_script_id"), table_name="publish_metadata")
    op.drop_table("publish_metadata")
    op.drop_index("ix_idempotency_keys_expires_at", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
