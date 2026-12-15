"""Live game mode for quizzes (mode, seconds per question, game state, points) and question
papers for assignments.

Revision ID: 20261215_0005
Revises: 20261215_0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_0005"
down_revision: str | Sequence[str] | None = "20261215_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    quiz = _columns("quizzes")
    if "mode" not in quiz:
        op.add_column("quizzes", sa.Column("mode", sa.String(10), nullable=False, server_default="self"))
    if "seconds_per_question" not in quiz:
        op.add_column("quizzes", sa.Column("seconds_per_question", sa.Integer(), nullable=False, server_default="20"))
    if "live" not in quiz:
        op.add_column("quizzes", sa.Column("live", sa.JSON(), nullable=True))
    if "points" not in _columns("quiz_responses"):
        op.add_column("quiz_responses", sa.Column("points", sa.Integer(), nullable=False, server_default="0"))
    if "paper" not in _columns("assignments"):
        op.add_column("assignments", sa.Column("paper", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("assignments") as batch:
        batch.drop_column("paper")
    with op.batch_alter_table("quiz_responses") as batch:
        batch.drop_column("points")
    with op.batch_alter_table("quizzes") as batch:
        batch.drop_column("live")
        batch.drop_column("seconds_per_question")
        batch.drop_column("mode")
