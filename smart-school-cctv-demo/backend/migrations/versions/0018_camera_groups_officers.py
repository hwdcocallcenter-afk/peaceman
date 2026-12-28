"""Camera groups and officers (Phase 1A): four new tenant tables. Additive and reversible: no existing row or column changes.

ONE CAMERA = ONE GROUP is enforced by a unique constraint on camera_group_members.camera_id.
The mobile number is stored encrypted (officers.mobile_enc). Nothing in this revision sends a message.

Revision ID: 0018
Revises: 0017
"""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

PRED = ("(organization_id = NULLIF(current_setting('app.org_id', true), '')::int "
        "OR current_setting('app.system', true) = 'on')")
TABLES = ["camera_groups", "camera_group_members", "officers", "officer_assignments"]


def _org():
    return sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)


def upgrade() -> None:
    op.create_table(
        "camera_groups",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("organization_id", "name"),
    )
    op.create_table(
        "camera_group_members",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("group_id", sa.Integer(), sa.ForeignKey("camera_groups.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("camera_id", sa.Integer(), sa.ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False),
        sa.Column("assigned_by", sa.String(64), nullable=True),
        sa.Column("assigned_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.UniqueConstraint("camera_id", name="uq_camera_group_members_camera"),
    )
    op.create_table(
        "officers",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("designation", sa.String(120), nullable=False),
        sa.Column("mobile_enc", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("user_id", name="uq_officers_user"),
    )
    op.create_table(
        "officer_assignments",
        sa.Column("id", sa.Integer(), primary_key=True), _org(),
        sa.Column("officer_id", sa.Integer(), sa.ForeignKey("officers.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("group_id", sa.Integer(), sa.ForeignKey("camera_groups.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("receive_fault", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("receive_investigation", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("view_evidence", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("assigned_by", sa.String(64), nullable=True),
        sa.Column("assigned_at", sa.DateTime(), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("officer_id", "group_id", name="uq_officer_assignments_officer_group"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
            op.execute(f"CREATE POLICY tenant_isolation ON {t} USING {PRED} WITH CHECK {PRED}")


def downgrade() -> None:
    op.drop_table("officer_assignments")
    op.drop_table("officers")
    op.drop_table("camera_group_members")
    op.drop_table("camera_groups")
