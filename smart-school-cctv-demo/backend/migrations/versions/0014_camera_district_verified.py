"""An administrator can confirm a camera's district label

Two nullable columns on cameras. Additive and reversible: no existing row changes (every camera starts unconfirmed).

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cameras", sa.Column("district_verified_at", sa.DateTime(), nullable=True))
    op.add_column("cameras", sa.Column("district_verified_by", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("cameras") as batch:
        batch.drop_column("district_verified_by")
        batch.drop_column("district_verified_at")
