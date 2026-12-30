"""Who may sign in: an approval status on each account, and settings admins change at run time.

users.access: "approved" (every account that exists now), "pending" or "declined".
users.access_decided_by: the admin who approved or declined the account.
app_settings: key/value settings, starting with "signin_access" (open, approval or closed for
students, teachers and researchers; see app/core/access.py).

Revision ID: 20261230_0008
Revises: 20261230_0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261230_0008"
down_revision: str | Sequence[str] | None = "20261230_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("users")}
    if "access" not in columns:
        op.add_column("users", sa.Column("access", sa.String(16), nullable=False, server_default="approved"))
    if "access_decided_by" not in columns:
        op.add_column("users", sa.Column("access_decided_by", sa.String(320), nullable=False, server_default=""))
    if "app_settings" not in inspector.get_table_names():
        op.create_table(
            "app_settings",
            sa.Column("key", sa.String(80), primary_key=True),
            sa.Column("value", sa.JSON(), nullable=False),
            sa.Column("updated_by", sa.String(320), nullable=False, server_default=""),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )


def downgrade() -> None:
    op.drop_table("app_settings")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("access_decided_by")
        batch.drop_column("access")
