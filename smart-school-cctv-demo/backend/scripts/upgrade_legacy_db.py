"""Make a multi-organization COPY of a pre-multi-tenant SQLite database. The source file is only read, never modified.

    python scripts/upgrade_legacy_db.py <source.db> <new_copy.db>

All existing rows go to the default organization. Afterwards point DATABASE_PATH at the copy. (SQLite cannot drop the
old global UNIQUE constraints without rebuilding tables, so on the copy codes/names stay globally unique; the Postgres
migration 0003 makes them per-organization.) Encrypted columns are copied byte for byte: keys are not touched.
"""
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import Base, Membership, Organization, User  # noqa: E402

TENANT_TABLES = ["alerts", "audit_log", "branches", "camera_health", "camera_health_buckets", "cameras", "events",
                 "face_templates", "reference_photos", "students", "watch_rules"]


def main(src: str, dest: str) -> int:
    s, d = Path(src), Path(dest)
    if not s.is_file():
        print(f"Source not found: {s}", file=sys.stderr)
        return 1
    if d.exists():
        print(f"Refusing to overwrite existing file: {d}", file=sys.stderr)
        return 1
    if s.resolve() == d.resolve():
        print("Source and destination must differ.", file=sys.stderr)
        return 1
    shutil.copyfile(s, d)  # the source is opened read-only by this copy and never again
    engine = create_engine(f"sqlite:///{d}")
    Base.metadata.create_all(engine, tables=[Organization.__table__, User.__table__, Membership.__table__])
    engine.dispose()
    org = settings.default_org_id
    con = sqlite3.connect(d)
    try:
        if not con.execute("SELECT 1 FROM organizations WHERE id=?", (org,)).fetchone():
            con.execute("INSERT INTO organizations (id, name, status, created_at) VALUES (?, 'Default organization', 'active', "
                        "CURRENT_TIMESTAMP)", (org,))
        existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in TENANT_TABLES:
            if t not in existing:
                continue
            have = {r[1] for r in con.execute(f"PRAGMA table_info({t})")}
            if "organization_id" not in have:
                null = "" if t == "audit_log" else f" NOT NULL DEFAULT {int(org)}"
                con.execute(f"ALTER TABLE {t} ADD COLUMN organization_id INTEGER{null} REFERENCES organizations(id)")
            con.execute(f"UPDATE {t} SET organization_id = ? WHERE organization_id IS NULL", (org,))
            con.execute(f"CREATE INDEX IF NOT EXISTS ix_{t}_organization_id ON {t} (organization_id)")
        con.commit()
    finally:
        con.close()
    print(f"Created {d} (all existing rows assigned to organization {org}); source left untouched.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
