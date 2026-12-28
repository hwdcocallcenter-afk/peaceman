"""Migration 0025 (alert routing) and the application's start-up schema patcher build the SAME objects and never conflict, in either order, any number of times.
Everything runs on SYNTHETIC databases created in the test's temporary folder: no project data is read, copied or written."""
import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
NEW_TABLES = {"alert_routing", "alert_responses"}
NEW_COLS = {"officer_assignments": {"receive_recognition", "is_leader"}, "notification_outbox": {"alert_id", "group_id"}}
PRE_EXISTING_DRIFT = {"uq_notification_email_once"}  # an older index the start-up code adds on top of the Alembic chain; unrelated to Phase A and already present in the live file
NEW_INDEXES = {"uq_officer_assignments_one_leader", "ix_notification_outbox_alert_id", "ix_alert_routing_created_at", "ix_alert_routing_organization_id", "ix_alert_responses_alert_id"}


def alembic(db: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db}")
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True)


def startup(db: Path) -> subprocess.CompletedProcess:
    """What a server start does to the schema: the application's own init_engine, on this one file."""
    code = f"import sys; sys.path.insert(0, r'{BACKEND}'); from pathlib import Path; from app import db as d; d.init_engine(Path(r'{db}')); print('OK')"
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, env=dict(os.environ, DATABASE_URL=""))


def schema(db: Path) -> dict:
    c = sqlite3.connect(db)
    tables = {t for (t,) in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")}
    cols = {t: {r[1] for r in c.execute(f'pragma table_info("{t}")')} for t in tables}
    idx = {r[0] for r in c.execute("select name from sqlite_master where type='index' and name not like 'sqlite_%'")}
    leader = c.execute("select sql from sqlite_master where name='uq_officer_assignments_one_leader'").fetchone()
    c.close()
    return {"tables": tables, "cols": cols, "indexes": idx, "leader_sql": leader[0] if leader else None}


def ok(r: subprocess.CompletedProcess, what: str) -> None:
    assert r.returncode == 0, f"{what} failed:\n{(r.stdout + r.stderr)[-1500:]}"


def check_new(s: dict) -> None:
    assert NEW_TABLES <= s["tables"], "both new tables exist"
    for t, cols in NEW_COLS.items():
        assert cols <= s["cols"][t], f"{t} has {cols}"
    assert {"uq_officer_assignments_one_leader", "ix_notification_outbox_alert_id"} <= s["indexes"]
    assert s["leader_sql"] and "WHERE" in s["leader_sql"].upper() and "is_leader" in s["leader_sql"]


def test_alembic_from_empty_then_the_start_up_patcher_changes_nothing(tmp_path):
    db = tmp_path / "a.db"
    ok(alembic(db, "upgrade", "head"), "alembic upgrade head")
    before = schema(db)
    check_new(before)
    ok(startup(db), "start-up code after alembic")
    after = schema(db)
    assert after["indexes"] - before["indexes"] <= PRE_EXISTING_DRIFT, "the start-up patcher adds no Phase A index: everything was already there"
    assert {k: v for k, v in after.items() if k != "indexes"} == {k: v for k, v in before.items() if k != "indexes"}, "and no table, column or index definition changed"


def test_start_up_first_then_alembic_is_a_clean_no_op(tmp_path):
    db = tmp_path / "b.db"
    ok(startup(db), "start-up code on an empty file")
    before = schema(db)
    check_new(before)
    ok(alembic(db, "stamp", "0024"), "alembic stamp 0024")
    ok(alembic(db, "upgrade", "head"), "alembic upgrade head after the schema already exists (no duplicate column / table / index)")
    after = {k: v for k, v in schema(db).items()}
    assert after["tables"] - before["tables"] == {"alembic_version"} and after["cols"]["officer_assignments"] == before["cols"]["officer_assignments"]
    assert after["indexes"] == before["indexes"] and after["leader_sql"] == before["leader_sql"]


def test_an_old_database_upgraded_either_way_ends_with_the_same_objects(tmp_path):
    old = tmp_path / "old.db"
    ok(alembic(old, "upgrade", "0024"), "alembic upgrade 0024")
    pre = schema(old)
    assert not (NEW_TABLES & pre["tables"]) and "is_leader" not in pre["cols"]["officer_assignments"], "this is the pre-Phase-A schema"
    via_alembic, via_startup = tmp_path / "x.db", tmp_path / "y.db"
    for f in (via_alembic, via_startup):
        f.write_bytes(old.read_bytes())
    ok(alembic(via_alembic, "upgrade", "head"), "alembic 0024 -> 0025")
    ok(startup(via_startup), "start-up code on the 0024 file")
    a, b = schema(via_alembic), schema(via_startup)
    check_new(a), check_new(b)
    assert a["tables"] - {"alembic_version"} == b["tables"] - {"alembic_version"} and a["indexes"] - PRE_EXISTING_DRIFT == b["indexes"] - PRE_EXISTING_DRIFT
    for t in list(NEW_COLS) + sorted(NEW_TABLES):
        assert a["cols"][t] == b["cols"][t], f"{t}: the same columns either way"


def test_every_step_can_be_repeated_and_reversed(tmp_path):
    db = tmp_path / "r.db"
    ok(alembic(db, "upgrade", "0024"), "to 0024")
    ok(startup(db), "start-up adds the Phase A objects")
    ok(startup(db), "start-up again: nothing to do")
    ok(alembic(db, "upgrade", "head"), "alembic upgrade on top of the start-up changes")
    ok(alembic(db, "upgrade", "head"), "alembic upgrade again")
    ok(alembic(db, "downgrade", "-1"), "downgrade removes only the Phase A objects")
    s = schema(db)
    assert not (NEW_TABLES & s["tables"]) and "is_leader" not in s["cols"]["officer_assignments"] and "alert_id" not in s["cols"]["notification_outbox"]
    assert not ({"uq_officer_assignments_one_leader", "ix_notification_outbox_alert_id"} & s["indexes"])
    ok(startup(db), "start-up re-creates them after a downgrade")
    check_new(schema(db))


def test_existing_rows_are_untouched_and_new_flags_default_to_off(tmp_path):
    db = tmp_path / "d.db"
    ok(alembic(db, "upgrade", "0024"), "to 0024")
    c = sqlite3.connect(db)
    c.execute("insert into organizations (id, name) values (1, 'Org')") if "created_at" not in {r[1] for r in c.execute("pragma table_info(organizations)")} else None
    cols = [r for r in c.execute("pragma table_info(organizations)")]
    c.close()
    # build the rows through the application's own models at the OLD schema is not possible after the models changed, so insert with raw SQL using only NOT NULL columns
    c = sqlite3.connect(db)
    def notnull(table):
        return [(r[1], r[2]) for r in c.execute(f"pragma table_info({table})") if r[3] and r[4] is None and not r[5]]
    def put(table, **vals):
        need = {n: vals[n] for n, _t in notnull(table) if n in vals}
        missing = [n for n, _t in notnull(table) if n not in vals]
        assert not missing, f"{table} needs {missing}"
        keys = list(vals)
        c.execute(f"insert into {table} ({','.join(keys)}) values ({','.join('?' * len(keys))})", [vals[k] for k in keys])
    c.execute("insert or ignore into organizations (id, name) values (1, 'Org')")
    put("camera_groups", id=1, organization_id=1, name="G", name_key="g", description="", active=1)
    put("officers", id=1, organization_id=1, full_name="O", designation="D", mobile_enc="enc", active=1, is_senior=0, is_it_team=0, sms_consent=0)
    put("officer_assignments", id=1, organization_id=1, officer_id=1, group_id=1, receive_fault=1, receive_investigation=0, view_evidence=0)
    c.commit()

    def digest():
        h = hashlib.sha256()
        for t in ("organizations", "camera_groups", "officers"):
            h.update(repr(list(c.execute(f"select * from {t} order by 1"))).encode())
        return h.hexdigest()
    before_rows = list(c.execute("select id, officer_id, group_id, receive_fault, receive_investigation, view_evidence from officer_assignments"))
    before_hash = digest()
    c.close()
    ok(alembic(db, "upgrade", "head"), "alembic 0024 -> 0025 on a database with rows")
    c = sqlite3.connect(db)
    assert list(c.execute("select id, officer_id, group_id, receive_fault, receive_investigation, view_evidence from officer_assignments")) == before_rows
    assert list(c.execute("select receive_recognition, is_leader from officer_assignments")) == [(0, 0)], "existing assignments start with the new permissions OFF"
    assert digest() == before_hash
    c.close()
