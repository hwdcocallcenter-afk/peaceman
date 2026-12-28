"""Camera health incidents (Phase 1B, observe-only): two new tenant tables. Additive and reversible: no existing row or column changes.

health_incidents       one fault of one camera or recorder; a partial unique index allows ONE open incident per subject and fault type.
health_incident_events the incident's own log (opened, updated, recovered, reopened, closed).
Nothing in this revision sends a message.

Revision ID: 0020
Revises: 0019
"""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")
TABLES = ["health_incidents", "health_incident_events"]


def _org():
    return sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)


def upgrade() -> None:
    op.create_table(
        "health_incidents",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("subject_key", sa.String(32), nullable=False),
        sa.Column("camera_id", sa.Integer(), sa.ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True, index=True),
        sa.Column("nvr_id", sa.Integer(), sa.ForeignKey("nvr_devices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("subject_label", sa.String(120), nullable=False, server_default=""),
        sa.Column("state", sa.String(12), nullable=False, server_default="open"),
        sa.Column("opened_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp(), index=True),
        sa.Column("last_bad_at", sa.DateTime(), nullable=True),
        sa.Column("recovered_at", sa.DateTime(), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("flap_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("summary", sa.String(300), nullable=False, server_default=""),
        sa.Column("mode", sa.String(16), nullable=False, server_default="observe_only"),
        sa.Column("would_notify_at", sa.DateTime(), nullable=True),
        sa.Column("would_notify_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("uq_health_incident_open", "health_incidents", ["organization_id", "subject_key", "kind"], unique=True,
                    sqlite_where=sa.text("closed_at IS NULL"), postgresql_where=sa.text("closed_at IS NULL"))
    op.create_table(
        "health_incident_events",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("incident_id", sa.Integer(), sa.ForeignKey("health_incidents.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("ts", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("event", sa.String(16), nullable=False),
        sa.Column("detail", sa.String(300), nullable=False, server_default=""),
    )
    if op.get_bind().dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
            op.execute(f"CREATE POLICY tenant_isolation ON {t} USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("health_incident_events")
    op.drop_index("uq_health_incident_open", table_name="health_incidents")
    op.drop_table("health_incidents")
