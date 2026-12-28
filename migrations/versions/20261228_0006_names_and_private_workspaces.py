"""Names on accounts (asked once after the first sign-in).

Private staff workspaces need no schema change: each account's content is moved into its own
workspace by app/core/workspaces.py the first time the account is used.

Revision ID: 20261228_0006
Revises: 20261215_0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261228_0006"
down_revision: str | Sequence[str] | None = "20261215_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("users")}
    if "full_name" not in columns:
        op.add_column("users", sa.Column("full_name", sa.String(120), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_column("full_name")
