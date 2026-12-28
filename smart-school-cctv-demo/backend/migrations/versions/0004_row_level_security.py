"""Stage 2 step 1: Postgres row-level security on every tenant table (defense in depth behind the application scoping).

The application sets app.org_id (or app.system for maintenance workers) per transaction. Roles that are superusers or have
BYPASSRLS ignore these policies; the application must connect as a plain role. SQLite has no RLS: no-op there.

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ["alerts", "audit_log", "branches", "camera_health", "camera_health_buckets", "cameras", "events",
          "face_templates", "reference_photos", "students", "watch_rules"]
PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for t in TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
        op.execute(f"CREATE POLICY tenant_isolation ON {t} USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for t in TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
        op.execute(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY")
