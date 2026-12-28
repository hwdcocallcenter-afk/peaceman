"""Self-parent guard for SQLite (Phase 1B): two triggers on health_incidents that refuse a row whose parent_incident_id is its own id.

PostgreSQL already has this as a CHECK constraint (0021). SQLite cannot add a CHECK to an existing table without rebuilding it, so databases made by Alembic or upgraded in
place had only the application's own check. Triggers add the same rule to ANY SQLite file without touching a row, a column or an index: nothing is rebuilt, copied or rewritten.
A no-op on PostgreSQL. Idempotent (IF NOT EXISTS): the application creates the same triggers when it starts, whichever of the two runs first.

Revision ID: 0022
Revises: 0021
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

TRIGGERS = {
    "trg_health_incident_no_self_parent_ins": ("CREATE TRIGGER IF NOT EXISTS trg_health_incident_no_self_parent_ins AFTER INSERT ON health_incidents "
                                               "WHEN NEW.parent_incident_id IS NOT NULL AND NEW.parent_incident_id = NEW.id "
                                               "BEGIN SELECT RAISE(ABORT, 'a health incident cannot be its own parent'); END"),
    "trg_health_incident_no_self_parent_upd": ("CREATE TRIGGER IF NOT EXISTS trg_health_incident_no_self_parent_upd AFTER UPDATE ON health_incidents "
                                               "WHEN NEW.parent_incident_id IS NOT NULL AND NEW.parent_incident_id = NEW.id "
                                               "BEGIN SELECT RAISE(ABORT, 'a health incident cannot be its own parent'); END"),
}


def upgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        for sql in TRIGGERS.values():
            op.execute(sql)


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        for name in TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
