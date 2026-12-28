"""Recorder clip exports: who exported which recorder period, when, and the SHA-256 of the stored file

One new tenant table. Additive and reversible: no existing row changes.

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")


def upgrade() -> None:
    op.create_table(
        "recording_exports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("nvr_id", sa.Integer(), nullable=True),
        sa.Column("nvr_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("channel", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.DateTime(), nullable=False),
        sa.Column("end_at", sa.DateTime(), nullable=False),
        sa.Column("requested_by", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("status", sa.String(12), nullable=False, server_default="done"),
        sa.Column("message", sa.String(300), nullable=False, server_default=""),
        sa.Column("stored_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("extension", sa.String(8), nullable=False, server_default=""),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("browser_playable", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE recording_exports ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE recording_exports FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON recording_exports")
        op.execute(f"CREATE POLICY tenant_isolation ON recording_exports USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("recording_exports")
