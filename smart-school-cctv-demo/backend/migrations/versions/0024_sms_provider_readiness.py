"""Incident SMS provider readiness (Phase 2b-1): delivery-status metadata, the runtime sending switch and the SMS consent record. Additive and reversible: no existing row changes.

notification_outbox   + provider_status, provider_error_code, billed_segments, status_checks, next_status_check_at, delivered_at (+ an index for the status checks)
officers              + sms_consent (false for everyone), sms_consent_at, sms_consent_by          consent is never assumed
notification_switch   one row per organisation; NO ROW MEANS PAUSED. Nothing is inserted here, so after this migration sending is paused everywhere.
Nothing in this revision sends a message, and no provider exists.

Revision ID: 0024
Revises: 0023
"""
from alembic import op
import sqlalchemy as sa

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")


def upgrade() -> None:
    op.add_column("notification_outbox", sa.Column("provider_status", sa.String(40), nullable=False, server_default=""))
    op.add_column("notification_outbox", sa.Column("provider_error_code", sa.String(40), nullable=False, server_default=""))
    op.add_column("notification_outbox", sa.Column("billed_segments", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("notification_outbox", sa.Column("status_checks", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("notification_outbox", sa.Column("next_status_check_at", sa.DateTime(), nullable=True))
    op.add_column("notification_outbox", sa.Column("delivered_at", sa.DateTime(), nullable=True))
    op.create_index("ix_outbox_receipt_due", "notification_outbox", ["status", "next_status_check_at"])
    op.add_column("officers", sa.Column("sms_consent", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("officers", sa.Column("sms_consent_at", sa.DateTime(), nullable=True))
    op.add_column("officers", sa.Column("sms_consent_by", sa.String(64), nullable=True))
    op.create_table(
        "notification_switch",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("reason", sa.String(300), nullable=False, server_default=""),
        sa.Column("changed_by", sa.String(64), nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("organization_id", name="uq_switch_org"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE notification_switch ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE notification_switch FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON notification_switch")
        op.execute(f"CREATE POLICY tenant_isolation ON notification_switch USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("notification_switch")
    op.drop_column("officers", "sms_consent_by")
    op.drop_column("officers", "sms_consent_at")
    op.drop_column("officers", "sms_consent")
    op.drop_index("ix_outbox_receipt_due", table_name="notification_outbox")
    for c in ("delivered_at", "next_status_check_at", "status_checks", "billed_segments", "provider_error_code", "provider_status"):
        op.drop_column("notification_outbox", c)
