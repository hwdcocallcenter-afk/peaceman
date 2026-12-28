"""Stage 2 step 1: organization_id on every tenant table; per-organization uniqueness.

Existing rows (if any) are backfilled into a single "Default organization". Run on a COPY of any database holding real
data; never in place.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = ["alerts", "audit_log", "branches", "camera_health", "camera_health_buckets", "cameras", "events",
          "face_templates", "reference_photos", "students", "watch_rules"]
NULLABLE = {"audit_log"}  # platform-level entries have no organization
# Postgres auto-names of the old single-column unique constraints, replaced by per-organization ones.
UNIQUE_SWAPS = [("branches", "branches_name_key", "uq_branches_org_name", ["organization_id", "name"]),
                ("students", "students_student_code_key", "uq_students_org_code", ["organization_id", "student_code"]),
                ("cameras", "cameras_code_key", "uq_cameras_org_code", ["organization_id", "code"])]


def upgrade() -> None:
    for t in TABLES:
        op.add_column(t, sa.Column("organization_id", sa.Integer(), nullable=True))
    op.execute("INSERT INTO organizations (name, status, created_at) SELECT 'Default organization', 'active', CURRENT_TIMESTAMP "
               "WHERE EXISTS (SELECT 1 FROM branches) AND NOT EXISTS (SELECT 1 FROM organizations)")
    for t in TABLES:
        op.execute(f"UPDATE {t} SET organization_id = (SELECT MIN(id) FROM organizations) WHERE organization_id IS NULL")
    for t in TABLES:
        with op.batch_alter_table(t) as batch:
            if t not in NULLABLE:
                batch.alter_column("organization_id", existing_type=sa.Integer(), nullable=False)
            batch.create_foreign_key(f"fk_{t}_organization_id", "organizations", ["organization_id"], ["id"], ondelete="CASCADE")
            batch.create_index(f"ix_{t}_organization_id", ["organization_id"])
    if op.get_bind().dialect.name == "postgresql":  # SQLite cannot drop the unnamed legacy constraints without a rebuild
        for t, old, new, cols in UNIQUE_SWAPS:
            op.drop_constraint(old, t, type_="unique")
            op.create_unique_constraint(new, t, cols)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for t, old, new, cols in UNIQUE_SWAPS:
            op.drop_constraint(new, t, type_="unique")
            op.create_unique_constraint(old, t, cols[1:])
    for t in TABLES:
        with op.batch_alter_table(t) as batch:
            batch.drop_index(f"ix_{t}_organization_id")
            batch.drop_constraint(f"fk_{t}_organization_id", type_="foreignkey")
            batch.drop_column("organization_id")
