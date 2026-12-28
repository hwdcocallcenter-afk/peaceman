"""Audit log export: administrators only, filtered like the screen, safe to open in a spreadsheet, and the export itself is recorded."""
import csv
import io

from app import db as dbm
from app.config import settings
from app.db import AuditLog


def add_rows():
    with dbm.session_factory(org_id=settings.default_org_id) as s:
        s.add_all([AuditLog(actor="=cmd|' /C calc'!A0", role="admin", action="+SUM(1,1) injected", status_code=200, detail="@detail"),
                   AuditLog(actor="alice", role="admin", action="camera CAM-01 renamed", status_code=200, detail="plain, with comma and \"quotes\"")])
        s.commit()


def parse(text):
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))


def test_export_has_a_header_filters_and_neutralises_spreadsheet_formulas(client):
    add_rows()
    r = client.get("/api/audit/export")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'attachment; filename="audit-' in r.headers["content-disposition"] and r.headers["cache-control"] == "no-store"
    rows = parse(r.text)
    assert rows[0] == ["id", "time_utc", "actor", "role", "action", "status", "detail"]
    body = {x[2]: x for x in rows[1:]}
    assert "'=cmd|' /C calc'!A0" in body, "a leading = + - @ is defanged with an apostrophe"
    assert body["alice"][6] == 'plain, with comma and "quotes"', "commas and quotes survive"
    assert any(x[4] == "'+SUM(1,1) injected" for x in rows[1:]) and any(x[6] == "'@detail" for x in rows[1:])
    only = parse(client.get("/api/audit/export?actor=alice").text)
    assert {x[2] for x in only[1:]} == {"alice"}
    assert all("renamed" in x[4] for x in parse(client.get("/api/audit/export?q=renamed").text)[1:])
    assert client.get("/api/audit/export?date_from=2999-01-01").text.lstrip("\ufeff").count("\n") == 1, "future start: header only"
    assert client.get("/api/audit/export?date_from=not-a-date").status_code == 400


def test_the_export_is_itself_audited_and_the_list_takes_the_same_dates(client):
    client.get("/api/audit/export?q=zzz")
    log = client.get("/api/audit?q=audit log exported").json()
    assert log and "rows=" in log[0]["detail"] and "q=zzz" in log[0]["detail"]
    assert client.get("/api/audit?date_from=2999-01-01").json() == []


def test_only_administrators_may_export(client):
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get("/api/audit/export").status_code in (401, 403)
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert rev.get("/api/audit/export").status_code == 403
