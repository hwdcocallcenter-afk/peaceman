"""Camera district label (a configured location label, not a site and not an authorisation).

Existing cameras CAM-01..CAM-05 that have no label receive the configured defaults; every other camera keeps NULL.
Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

DEFAULTS = {"CAM-01": "Hodan", "CAM-02": "Cabdicasiis", "CAM-03": "Wadajir", "CAM-04": "Yaaqshiid", "CAM-05": "Heliwaa"}


def upgrade() -> None:
    op.add_column("cameras", sa.Column("district", sa.String(80), nullable=True))
    for code, name in DEFAULTS.items():
        op.execute(sa.text("UPDATE cameras SET district = :d WHERE code = :c AND district IS NULL").bindparams(d=name, c=code))


def downgrade() -> None:
    with op.batch_alter_table("cameras") as batch:
        batch.drop_column("district")
