"""Video Investigation results page: where each face was (fractions of the frame, no pixels) and whether an encrypted thumbnail file exists.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("video_findings", sa.Column("boxes", sa.Text(), nullable=False, server_default=""))
    op.add_column("video_findings", sa.Column("has_thumb", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("video_findings") as batch:
        batch.drop_column("has_thumb")
        batch.drop_column("boxes")
