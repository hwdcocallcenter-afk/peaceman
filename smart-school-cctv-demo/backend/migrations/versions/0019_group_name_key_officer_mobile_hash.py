"""Camera groups and officers (Phase 1A review fixes): group names unique ignoring case, officer numbers unique per organisation. Additive.

camera_groups.name_key  the name with spaces collapsed and case folded, filled here from the existing names; unique per organisation.
officers.mobile_hash    keyed hash (HMAC) of the normalised number; unique per organisation. It needs the encryption key, so it is not filled here:
                        an officer saved before this revision is still checked by decrypting, and gets its hash when next saved.

Revision ID: 0019
Revises: 0018
"""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def _key(name: str) -> str:  # the same rule as app.db.group_name_key (copied: a migration must not change when the app does)
    return " ".join((name or "").split()).casefold()


def upgrade() -> None:
    with op.batch_alter_table("camera_groups") as b:
        b.add_column(sa.Column("name_key", sa.String(80), nullable=True))
    conn = op.get_bind()
    for gid, name in conn.execute(sa.text("SELECT id, name FROM camera_groups")).fetchall():
        conn.execute(sa.text("UPDATE camera_groups SET name_key = :k WHERE id = :i"), {"k": _key(name), "i": gid})
    with op.batch_alter_table("camera_groups") as b:
        b.alter_column("name_key", existing_type=sa.String(80), nullable=False)
        b.create_unique_constraint("uq_camera_groups_org_name_key", ["organization_id", "name_key"])
    with op.batch_alter_table("officers") as b:
        b.add_column(sa.Column("mobile_hash", sa.String(64), nullable=True))
        b.create_unique_constraint("uq_officers_org_mobile", ["organization_id", "mobile_hash"])


def downgrade() -> None:
    with op.batch_alter_table("officers") as b:
        b.drop_constraint("uq_officers_org_mobile", type_="unique")
        b.drop_column("mobile_hash")
    with op.batch_alter_table("camera_groups") as b:
        b.drop_constraint("uq_camera_groups_org_name_key", type_="unique")
        b.drop_column("name_key")
