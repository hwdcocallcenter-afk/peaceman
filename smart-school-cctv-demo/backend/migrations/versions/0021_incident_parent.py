"""Recorder-to-camera incident correlation (Phase 1B): health_incidents.parent_incident_id. Additive and reversible: one nullable column, no existing row changes.

A camera incident caused by a recorder outage points at that recorder incident. Nothing is merged or removed: both keep their own lifecycle and log.
A row can never be its own parent (CHECK on PostgreSQL; the model has it for new SQLite files and the engine enforces it everywhere).

Revision ID: 0021
Revises: 0020
"""
from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        op.add_column("health_incidents", sa.Column("parent_incident_id", sa.Integer(), sa.ForeignKey("health_incidents.id", ondelete="SET NULL"), nullable=True))
        op.create_check_constraint("ck_health_incident_not_own_parent", "health_incidents", "parent_incident_id IS NULL OR parent_incident_id <> id")
    else:  # SQLite cannot add a constraint to an existing table without rebuilding it (and the partial unique index with it): a plain nullable column is enough
        op.add_column("health_incidents", sa.Column("parent_incident_id", sa.Integer(), nullable=True))
    op.create_index("ix_health_incidents_parent_incident_id", "health_incidents", ["parent_incident_id"])


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":  # the application may have created the self-parent triggers (see 0022); they name the column, so they go first
        op.execute("DROP TRIGGER IF EXISTS trg_health_incident_no_self_parent_ins")
        op.execute("DROP TRIGGER IF EXISTS trg_health_incident_no_self_parent_upd")
    op.drop_index("ix_health_incidents_parent_incident_id", table_name="health_incidents")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint("ck_health_incident_not_own_parent", "health_incidents", type_="check")
    op.drop_column("health_incidents", "parent_incident_id")
