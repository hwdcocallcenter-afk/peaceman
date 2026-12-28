"""Snapshot evidence metadata on events: when the frame was captured, where it came from, and why it is missing.

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("events", sa.Column("evidence_at", sa.DateTime(), nullable=True))
    op.add_column("events", sa.Column("evidence_source", sa.String(16), nullable=True))
    op.add_column("events", sa.Column("evidence_reason", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("events") as batch:
        batch.drop_column("evidence_reason")
        batch.drop_column("evidence_source")
        batch.drop_column("evidence_at")
