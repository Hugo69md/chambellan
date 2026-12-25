"""planner fields on tasks

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as t:
        t.add_column(sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()))
        t.add_column(sa.Column("block_min", sa.Integer(), nullable=True))
        t.add_column(sa.Column("not_before", sa.DateTime(), nullable=True))
        t.add_column(sa.Column("postpone_count", sa.Integer(), nullable=False, server_default="0"))
        t.add_column(sa.Column("not_done_reason", sa.String(16), nullable=True))
        t.add_column(sa.Column("gcal_ok", sa.Boolean(), nullable=False, server_default=sa.false()))
    # Times so far were all given by the user; events with an id were written by Phase 1/2.
    op.execute("UPDATE tasks SET pinned = 1 WHERE start IS NOT NULL")
    op.execute("UPDATE tasks SET gcal_ok = 1 WHERE gcal_event_id IS NOT NULL")


def downgrade() -> None:
    with op.batch_alter_table("tasks") as t:
        for c in (
            "gcal_ok",
            "not_done_reason",
            "postpone_count",
            "not_before",
            "block_min",
            "pinned",
        ):
            t.drop_column(c)
