"""Video Investigation: long recordings. Saved position (checkpoint), scope, measured speed and where the file came from.

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

COLUMNS = [
    ("resume_frame", sa.Integer(), "0"), ("resumed", sa.Integer(), "0"), ("unknown_seen", sa.Integer(), "0"), ("uncertain_seen", sa.Integer(), "0"),
    ("speed_fps", sa.Float(), "0"),
]


def upgrade() -> None:
    for name, typ, default in COLUMNS:
        op.add_column("video_jobs", sa.Column(name, typ, nullable=False, server_default=default))
    op.add_column("video_jobs", sa.Column("checkpoint_at", sa.DateTime(), nullable=True))
    op.add_column("video_jobs", sa.Column("scope", sa.String(10), nullable=False, server_default="all"))
    op.add_column("video_jobs", sa.Column("source", sa.String(8), nullable=False, server_default="upload"))


def downgrade() -> None:
    with op.batch_alter_table("video_jobs") as batch:
        for name in ("source", "scope", "checkpoint_at"):
            batch.drop_column(name)
        for name, _, _ in reversed(COLUMNS):
            batch.drop_column(name)
