"""Automatic recording discovery: what each recorder holds (metadata only) and how far that can be trusted

Two new tenant tables and one new column (nvr_devices.scan_enabled, default off). Additive and reversible: no existing row changes.

Revision ID: 0017
Revises: 0016
"""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")
TABLES = ["recording_index", "recording_scan_state"]


def upgrade() -> None:
    op.add_column("nvr_devices", sa.Column("scan_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "recording_index",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("nvr_id", sa.Integer(), sa.ForeignKey("nvr_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.DateTime(), nullable=False),
        sa.Column("end_at", sa.DateTime(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False, server_default="continuous"),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("scanned_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
    )
    op.create_index("ix_recording_index_lookup", "recording_index", ["nvr_id", "channel", "day"])
    op.create_table(
        "recording_scan_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("nvr_id", sa.Integer(), sa.ForeignKey("nvr_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="never_scanned"),
        sa.Column("message", sa.String(300), nullable=False, server_default=""),
        sa.Column("covered_from", sa.DateTime(), nullable=True),
        sa.Column("covered_to", sa.DateTime(), nullable=True),
        sa.Column("last_scan_at", sa.DateTime(), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(), nullable=True),
        sa.Column("partial_days", sa.String(400), nullable=False, server_default=""),
        sa.Column("clock_offset_s", sa.Integer(), nullable=True),
        sa.UniqueConstraint("nvr_id", "channel"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
            op.execute(f"CREATE POLICY tenant_isolation ON {t} USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("recording_scan_state")
    op.drop_index("ix_recording_index_lookup", table_name="recording_index")
    op.drop_table("recording_index")
    with op.batch_alter_table("nvr_devices") as batch:
        batch.drop_column("scan_enabled")
