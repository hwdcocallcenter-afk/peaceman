"""Video Investigation: the video's codec, and the state of creating missing thumbnails for an already finished analysis.

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("video_jobs", sa.Column("codec", sa.String(12), nullable=False, server_default=""))
    op.add_column("video_jobs", sa.Column("thumbs_state", sa.String(10), nullable=False, server_default=""))
    op.add_column("video_jobs", sa.Column("thumbs_note", sa.String(300), nullable=False, server_default=""))
    op.add_column("video_jobs", sa.Column("thumbs_progress", sa.Float(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("video_jobs") as batch:
        batch.drop_column("thumbs_progress")
        batch.drop_column("thumbs_note")
        batch.drop_column("thumbs_state")
        batch.drop_column("codec")
