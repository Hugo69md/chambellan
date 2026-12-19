"""tasks

Revision ID: 0001
Revises:
Create Date: 2026-11-12
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATUSES = ("inbox", "backlog", "planned", "in_progress", "done", "dropped", "someday")


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(*STATUSES, name="taskstatus", native_enum=False, length=16),
            nullable=False,
        ),
        sa.Column("created_via", sa.String(16), nullable=False),
        sa.Column("estimate_min", sa.Integer(), nullable=True),
        sa.Column("gcal_event_id", sa.String(64), nullable=True, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("tasks")
