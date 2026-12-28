"""Recognition alert routing to camera-group officers (Phase A). ADDITIVE, reversible and IDEMPOTENT: no existing row, column or constraint changes.

  officer_assignments   + receive_recognition (default false), + is_leader (default false); at most ONE leader per group (unique partial index)
  notification_outbox   + alert_id (nullable), + group_id (nullable); a lookup index on alert_id. SQLite gets plain columns, exactly like the start-up patcher in app/db.py
                        (db._NEW_COLUMNS); PostgreSQL also gets the foreign key.
  alert_routing         NEW: the responsibility outcome of every alert (one row per alert), with the accountability columns later phases fill
  alert_responses       NEW: append-only history of what officers did about an alert

IDEMPOTENT ON PURPOSE: the application's start-up code (create_all + db._add_missing_columns + db._ensure_alert_routing_indexes) builds these same objects when the server
starts on an older SQLite file. Every step here first looks at what already exists and skips it, so running this revision before OR after a restart never fails with a
duplicate column, table or index, and never changes anything twice. No row is read, copied or rewritten (no table rebuild on upgrade).

Nothing in this revision sends a message or changes who is notified. Run it explicitly and, for a database holding real data, only after a verified backup:
    alembic stamp 0024      (only for a database that was never under Alembic: the live SQLite file)
    alembic upgrade head

Revision ID: 0025
Revises: 0024
"""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")
NEW_TABLES = ["alert_routing", "alert_responses"]


def _org():
    return sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _add(table: str, column: sa.Column) -> None:
    if column.name not in _columns(table):
        op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    tables = set(sa.inspect(bind).get_table_names())

    _add("officer_assignments", sa.Column("receive_recognition", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add("officer_assignments", sa.Column("is_leader", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add("notification_outbox", sa.Column("alert_id", sa.Integer(), nullable=True))
    _add("notification_outbox", sa.Column("group_id", sa.Integer(), nullable=True))
    if not sqlite:  # SQLite cannot add a foreign key to an existing table without rebuilding it; the application guards the link itself
        fks = {f["name"] for f in sa.inspect(bind).get_foreign_keys("notification_outbox")}
        if "fk_notification_outbox_alert" not in fks:
            op.create_foreign_key("fk_notification_outbox_alert", "notification_outbox", "alerts", ["alert_id"], ["id"], ondelete="SET NULL")
    op.execute("CREATE INDEX IF NOT EXISTS ix_notification_outbox_alert_id ON notification_outbox (alert_id)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_officer_assignments_one_leader ON officer_assignments (group_id) WHERE is_leader")

    if "alert_routing" not in tables:
        op.create_table(
            "alert_routing",
            sa.Column("id", sa.Integer(), primary_key=True), _org(),
            sa.Column("alert_id", sa.Integer(), sa.ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("camera_id", sa.Integer(), nullable=True),
            sa.Column("group_id", sa.Integer(), nullable=True),
            sa.Column("outcome", sa.String(32), nullable=False),
            sa.Column("mode", sa.String(10), nullable=False, server_default="off"),
            sa.Column("reason", sa.String(300), nullable=False, server_default=""),
            sa.Column("planned_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp(), index=True),
            sa.Column("acknowledged_by_officer_id", sa.Integer(), nullable=True),
            sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
            sa.Column("accepted_by_officer_id", sa.Integer(), nullable=True),
            sa.Column("accepted_at", sa.DateTime(), nullable=True),
            sa.Column("action_taken", sa.String(500), nullable=False, server_default=""),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("escalation_level", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("escalated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("alert_id", name="uq_alert_routing_alert"),
        )
    if "alert_responses" not in tables:
        op.create_table(
            "alert_responses",
            sa.Column("id", sa.Integer(), primary_key=True), _org(),
            sa.Column("alert_id", sa.Integer(), sa.ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("officer_id", sa.Integer(), sa.ForeignKey("officers.id", ondelete="SET NULL"), nullable=True),
            sa.Column("response", sa.String(16), nullable=False),
            sa.Column("note", sa.String(500), nullable=False, server_default=""),
            sa.Column("by_user", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        )
    if not sqlite:
        for t in NEW_TABLES:
            op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
            op.execute(f"CREATE POLICY tenant_isolation ON {t} USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    tables = set(sa.inspect(bind).get_table_names())
    for t in ("alert_responses", "alert_routing"):
        if t in tables:
            op.drop_table(t)
    op.execute("DROP INDEX IF EXISTS uq_officer_assignments_one_leader")
    op.execute("DROP INDEX IF EXISTS ix_notification_outbox_alert_id")
    if not sqlite and "alert_id" in _columns("notification_outbox"):
        fks = {f["name"] for f in sa.inspect(bind).get_foreign_keys("notification_outbox")}
        if "fk_notification_outbox_alert" in fks:
            op.drop_constraint("fk_notification_outbox_alert", "notification_outbox", type_="foreignkey")
    for table, names in (("notification_outbox", ("group_id", "alert_id")), ("officer_assignments", ("is_leader", "receive_recognition"))):
        have = _columns(table)
        for n in names:
            if n in have:
                op.drop_column(table, n)  # SQLite 3.35+ drops a column in place (no table rebuild)
