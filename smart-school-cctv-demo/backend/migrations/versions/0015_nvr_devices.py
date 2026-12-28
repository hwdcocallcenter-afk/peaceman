"""Registered recorders (NVR): address and login entered once, reused for channel discovery and streaming

One new tenant table. Additive and reversible: no existing row changes.

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")


def upgrade() -> None:
    op.create_table(
        "nvr_devices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("vendor", sa.String(16), nullable=False, server_default="dahua"),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False, server_default="554"),
        sa.Column("http_port", sa.Integer(), nullable=False, server_default="80"),
        sa.Column("username", sa.String(100), nullable=False),
        sa.Column("password_enc", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("status_message", sa.String(300), nullable=False, server_default=""),
        sa.Column("channel_count", sa.Integer(), nullable=True),
        sa.Column("channels_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("organization_id", "host", "port"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE nvr_devices ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE nvr_devices FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON nvr_devices")
        op.execute(f"CREATE POLICY tenant_isolation ON nvr_devices USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("nvr_devices")
