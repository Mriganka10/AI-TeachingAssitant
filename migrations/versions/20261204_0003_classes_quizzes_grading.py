"""Classes with share links, live QR quizzes, assignments and submissions.

Revision ID: 20261204_0003
Revises: 20260806_0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0003"
down_revision: str | Sequence[str] | None = "20260806_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TZ = sa.DateTime(timezone=True)


def _missing(name: str) -> bool:
    return not sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if _missing("classrooms"):
        op.create_table(
            "classrooms",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
            sa.Column("owner_email", sa.String(254), nullable=False, index=True),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("subject", sa.String(200), nullable=False, server_default=""),
            sa.Column("join_code", sa.String(12), nullable=False, unique=True, index=True),
            sa.Column("share_token", sa.String(64), nullable=False, unique=True, index=True),
            sa.Column("joining_open", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", TZ, nullable=False),
        )
    if _missing("class_members"):
        op.create_table(
            "class_members",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("class_id", sa.String(36), sa.ForeignKey("classrooms.id"), nullable=False, index=True),
            sa.Column("user_id", sa.String(36), nullable=False, index=True),
            sa.Column("email", sa.String(254), nullable=False, index=True),
            sa.Column("display_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("joined_at", TZ, nullable=False),
            sa.UniqueConstraint("class_id", "email", name="uq_class_member"),
        )
    if _missing("class_shares"):
        op.create_table(
            "class_shares",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("class_id", sa.String(36), sa.ForeignKey("classrooms.id"), nullable=False, index=True),
            sa.Column("kind", sa.String(20), nullable=False, index=True),
            sa.Column("ref_id", sa.String(36), nullable=False, index=True),
            sa.Column("title", sa.String(300), nullable=False),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("shared_by", sa.String(254), nullable=False),
            sa.Column("created_at", TZ, nullable=False),
            sa.UniqueConstraint("class_id", "kind", "ref_id", name="uq_class_share"),
        )
    if _missing("quizzes"):
        op.create_table(
            "quizzes",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
            sa.Column("owner_email", sa.String(254), nullable=False, index=True),
            sa.Column("class_id", sa.String(36), nullable=True, index=True),
            sa.Column("title", sa.String(300), nullable=False),
            sa.Column("language", sa.String(40), nullable=False, server_default="English"),
            sa.Column("source", sa.JSON(), nullable=False),
            sa.Column("questions", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, index=True, server_default="draft"),
            sa.Column("code", sa.String(12), nullable=False, unique=True, index=True),
            sa.Column("shuffle", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", TZ, nullable=False),
            sa.Column("opened_at", TZ, nullable=True),
            sa.Column("closed_at", TZ, nullable=True),
        )
    if _missing("quiz_responses"):
        op.create_table(
            "quiz_responses",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("quiz_id", sa.String(36), sa.ForeignKey("quizzes.id"), nullable=False, index=True),
            sa.Column("participant_hash", sa.String(64), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("roll_number", sa.String(60), nullable=False, server_default=""),
            sa.Column("email", sa.String(254), nullable=True),
            sa.Column("answers", sa.JSON(), nullable=False),
            sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("seconds_taken", sa.Integer(), nullable=True),
            sa.Column("submitted_at", TZ, nullable=False),
            sa.UniqueConstraint("quiz_id", "participant_hash", name="uq_quiz_participant"),
        )
    if _missing("assignments"):
        op.create_table(
            "assignments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(100), nullable=False, index=True),
            sa.Column("class_id", sa.String(36), sa.ForeignKey("classrooms.id"), nullable=False, index=True),
            sa.Column("owner_email", sa.String(254), nullable=False),
            sa.Column("title", sa.String(300), nullable=False),
            sa.Column("question", sa.Text(), nullable=False),
            sa.Column("model_answer", sa.Text(), nullable=False, server_default=""),
            sa.Column("rubric", sa.Text(), nullable=False, server_default=""),
            sa.Column("max_marks", sa.Integer(), nullable=False, server_default="10"),
            sa.Column("language", sa.String(40), nullable=False, server_default="English"),
            sa.Column("accepting", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("grades_released", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", TZ, nullable=False),
        )
    if _missing("submissions"):
        op.create_table(
            "submissions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("assignment_id", sa.String(36), sa.ForeignKey("assignments.id"), nullable=False, index=True),
            sa.Column("email", sa.String(254), nullable=False, index=True),
            sa.Column("student_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column("files", sa.JSON(), nullable=False),
            sa.Column("grade", sa.JSON(), nullable=True),
            sa.Column("graded_at", TZ, nullable=True),
            sa.Column("submitted_at", TZ, nullable=False),
            sa.UniqueConstraint("assignment_id", "email", name="uq_submission"),
        )


def downgrade() -> None:
    for name in (
        "submissions",
        "assignments",
        "quiz_responses",
        "quizzes",
        "class_shares",
        "class_members",
        "classrooms",
    ):
        if not _missing(name):
            op.drop_table(name)
