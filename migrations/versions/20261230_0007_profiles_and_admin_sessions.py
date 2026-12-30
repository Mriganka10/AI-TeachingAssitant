"""Sign-up details on accounts, and admin sessions.

users.profile: department, mobile and experience (teachers and researchers); course, batch,
specialisation or CGPA, and mobile (students). Asked once after sign-in; see app/core/profile.py.
auth_sessions.is_admin: the session was opened through the admin sign-in (ADMIN_EMAILS only).

Revision ID: 20261230_0007
Revises: 20261228_0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261230_0007"
down_revision: str | Sequence[str] | None = "20261228_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "profile" not in _columns("users"):
        op.add_column("users", sa.Column("profile", sa.JSON(), nullable=True))
    if "is_admin" not in _columns("auth_sessions"):
        op.add_column("auth_sessions", sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("auth_sessions") as batch:
        batch.drop_column("is_admin")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("profile")
