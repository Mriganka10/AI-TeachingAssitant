"""Account access is approved, pending or rejected (set by a Kairoz admin); "declined" becomes
"rejected". The per-kind open/approval/closed setting is no longer used.

Revision ID: 20261230_0009
Revises: 20261230_0008
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261230_0009"
down_revision: str | Sequence[str] | None = "20261230_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE users SET access = 'rejected' WHERE access = 'declined'")
    op.execute("DELETE FROM app_settings WHERE key = 'signin_access'")


def downgrade() -> None:
    op.execute("UPDATE users SET access = 'declined' WHERE access = 'rejected'")
