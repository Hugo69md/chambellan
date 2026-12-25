"""task fields, lists, batches, audit log

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as t:
        t.add_column(sa.Column("start", sa.DateTime(), nullable=True))
        t.add_column(sa.Column("day", sa.Date(), nullable=True))
        t.add_column(sa.Column("deadline", sa.Date(), nullable=True))
        t.add_column(sa.Column("urgent", sa.Boolean(), nullable=False, server_default=sa.false()))
        t.add_column(
            sa.Column("important", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        t.add_column(sa.Column("context", sa.String(16), nullable=True))
    op.create_table(
        "list_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("list_name", sa.String(32), nullable=False, index=True),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("checked", sa.Boolean(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("reply_msg_id", sa.Integer(), nullable=True, index=True),
        sa.Column("undone", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("batches.id"), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("entity", sa.String(16), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("action", sa.JSON(), nullable=True),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
    )
    op.create_index("ix_audit_log_batch_id", "audit_log", ["batch_id"])


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("batches")
    op.drop_table("list_items")
    with op.batch_alter_table("tasks") as t:
        for col in ("context", "important", "urgent", "deadline", "day", "start"):
            t.drop_column(col)
