"""Usage counts and consents (Phase 7).

Revision ID: 20261215_0004
Revises: 20261204_0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_0004"
down_revision: str | Sequence[str] | None = "20261204_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _has("usage_events"):
        op.create_table(
            "usage_events",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(100), nullable=False),
            sa.Column("user_email", sa.String(254), nullable=False),
            sa.Column("kind", sa.String(40), nullable=False),
            sa.Column("units", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        for column in ("tenant_id", "user_email", "kind", "created_at"):
            op.create_index(f"ix_usage_events_{column}", "usage_events", [column])
    if not _has("consents"):
        op.create_table(
            "consents",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("user_email", sa.String(254), nullable=False),
            sa.Column("tenant_id", sa.String(100), nullable=False),
            sa.Column("kind", sa.String(40), nullable=False),
            sa.Column("version", sa.String(20), nullable=False),
            sa.Column("details", sa.JSON(), nullable=False),
            sa.Column("given_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        )
        for column in ("user_email", "tenant_id", "kind"):
            op.create_index(f"ix_consents_{column}", "consents", [column])


def downgrade() -> None:
    for table in ("consents", "usage_events"):
        if _has(table):
            op.drop_table(table)
