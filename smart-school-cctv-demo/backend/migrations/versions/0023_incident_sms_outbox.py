"""Incident SMS outbox (Phase 2a, dry run): the notification_outbox table and two organisation-level officer roles. Additive and reversible: no existing row changes.

officers.is_senior / officers.is_it_team  organisation-level roles (default false for everyone).
notification_outbox                       one planned message to one officer about one health incident; unique per (organisation, dedupe_key). It stores no phone number.
Nothing in this revision sends a message, and no provider exists yet.

Revision ID: 0023
Revises: 0022
"""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")


def upgrade() -> None:
    op.add_column("officers", sa.Column("is_senior", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("officers", sa.Column("is_it_team", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("incident_id", sa.Integer(), sa.ForeignKey("health_incidents.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("officer_id", sa.Integer(), sa.ForeignKey("officers.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("recipient_label", sa.String(120), nullable=False, server_default=""),
        sa.Column("role", sa.String(12), nullable=False, server_default="group"),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("dedupe_key", sa.String(80), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("segments", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(14), nullable=False, server_default="queued"),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hold_until", sa.DateTime(), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("provider", sa.String(16), nullable=False, server_default=""),
        sa.Column("provider_message_id", sa.String(80), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("organization_id", "dedupe_key", name="uq_outbox_dedupe"),
    )
    op.create_index("ix_outbox_status_due", "notification_outbox", ["status", "next_attempt_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE notification_outbox ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE notification_outbox FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON notification_outbox")
        op.execute(f"CREATE POLICY tenant_isolation ON notification_outbox USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("notification_outbox")
    op.drop_column("officers", "is_it_team")
    op.drop_column("officers", "is_senior")
