"""Tenant isolation (docs/CLOUD_ARCHITECTURE.md section 3.3). Organization 1 is the default (logged-in `client`);
organization 2 owns its own people, cameras, events and audit entries. Everything is synthetic."""
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update

from app import db as dbm
from app import hub
from app.config import settings
from app.db import (Alert, AuditLog, Branch, Camera, CameraHealth, Event, FaceTemplate, Organization, ReferencePhoto,
                    Student, WatchRule)
from app.main import app, get_db, require_admin, require_user
from app.tenancy import CrossTenantError, TenantContextError
from conftest import TEST_DATABASE_URL, sign_in_as

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))

B = 2
B_MARKERS = ("B-STU-1", "B-CAM-1", "B-Branch", "B Person", "tenant-b-secret-detail", "B-AUDIT-MARK", "b-admin")
A_MARKERS = ("DEMO-1001", "Riverside Campus", "Ava Thornton")


@pytest.fixture
def tenants(client):
    with dbm.session_factory(system=True) as s:
        s.add(Organization(id=B, name="Other org"))
        s.commit()
    with dbm.session_factory(org_id=B) as s:
        br = Branch(name="B-Branch", city="B-City")
        s.add(br)
        s.flush()
        st = Student(student_code="B-STU-1", full_name="B Person", branch_id=br.id, consent_status="granted")
        cam = Camera(code="B-CAM-1", name="B Gate", branch_id=br.id, source_type="simulated", status="demo")
        s.add_all([st, cam])
        s.flush()
        photo, rule = ReferencePhoto(student_id=st.id, image=b"gAAAA-b-photo"), WatchRule(student_id=st.id, name="B-rule", kind="cross_site")
        s.add_all([FaceTemplate(student_id=st.id, embedding=b"gAAAA-b-template"), photo, rule, CameraHealth(camera_id=cam.id)])
        ev = Event(camera_id=cam.id, observed_branch_id=br.id, student_id=st.id, registered_branch_id=br.id,
                   outcome="cross_branch", detail="tenant-b-secret-detail")
        s.add(ev)
        s.flush()
        al = Alert(event_id=ev.id, kind="cross_branch")
        s.add_all([al, AuditLog(actor="b-admin", role="admin", action="B-AUDIT-MARK")])
        s.commit()
        return dict(branch=br.id, student=st.id, camera=cam.id, event=ev.id, alert=al.id, photo=photo.id, rule=rule.id)


@pytest.fixture
def client_b(tenants):
    c = TestClient(app)
    sign_in_as(c, "b-admin", "org_admin", B)
    return c


def b_state():
    """B's rows, read as the system, to prove nothing happened to them."""
    with dbm.session_factory(system=True) as s:
        st = s.scalars(select(Student).where(Student.organization_id == B)).all()
        return {"students": [(x.student_code, x.full_name, x.status, x.branch_id) for x in st],
                "cameras": s.scalar(select(func.count()).select_from(Camera).where(Camera.organization_id == B)),
                "rules": s.scalar(select(func.count()).select_from(WatchRule).where(WatchRule.organization_id == B)),
                "alerts": s.scalars(select(Alert.status).where(Alert.organization_id == B)).all(),
                "templates": s.scalar(select(func.count()).select_from(FaceTemplate).where(FaceTemplate.organization_id == B)),
                "photos": s.scalar(select(func.count()).select_from(ReferencePhoto).where(ReferencePhoto.organization_id == B)),
                "events": s.scalar(select(func.count()).select_from(Event).where(Event.organization_id == B))}


# ------------------------------------------------------------------ reads
LISTINGS = ["/api/branches", "/api/students", "/api/cameras", "/api/cameras/health", "/api/events", "/api/alerts",
            "/api/audit", "/api/dashboard", "/api/events?q=B-STU-1", "/api/audit?q=B-AUDIT-MARK"]


@pytest.mark.parametrize("path", LISTINGS)
def test_listings_show_only_own_organization(client, client_b, path):
    a, b = client.get(path), client_b.get(path)
    assert a.status_code == 200 and b.status_code == 200, (path, a.text[:200], b.text[:200])
    assert not any(m in a.text for m in B_MARKERS), f"org 1 saw org 2 data on {path}"
    assert not any(m in b.text for m in A_MARKERS), f"org 2 saw org 1 data on {path}"


def test_aggregates_count_only_own_rows(client, client_b):
    assert client.get("/api/dashboard").json()["students_enrolled"] == 9
    assert client_b.get("/api/dashboard").json()["students_enrolled"] == 1


# ------------------------------------------------------------------ object-level access by id
def _student_body(branch_id):
    return {"student_code": "ZZ-9", "full_name": "Intruder", "branch_id": branch_id}


def test_foreign_ids_are_404_on_every_object_route(client, tenants):
    t = tenants
    before = b_state()
    rule = {"name": "x", "kind": "cross_site"}
    cases = [("PUT", f"/api/students/{t['student']}", _student_body(1)),
             ("POST", f"/api/students/{t['student']}/status", {"status": "inactive"}),
             ("DELETE", f"/api/students/{t['student']}", None),
             ("DELETE", f"/api/students/{t['student']}/templates", None),
             ("GET", f"/api/students/{t['student']}/photos/{t['photo']}", None),
             ("POST", f"/api/students/{t['student']}/rules", rule),
             ("PUT", f"/api/rules/{t['rule']}", rule),
             ("DELETE", f"/api/rules/{t['rule']}", None),
             ("PUT", f"/api/cameras/{t['camera']}", {"branch_id": 1}),
             ("GET", f"/api/cameras/{t['camera']}/stream", None),
             ("POST", f"/api/alerts/{t['alert']}/review", {"action": "acknowledge"}),
             ("GET", f"/api/events/{t['event']}/evidence", None),
             ("POST", f"/api/ai/alerts/{t['alert']}", {"mode": "summary"}),
             # routes added with the camera-setup and photo work: another organization's ids must be just as invisible
             ("GET", f"/api/cameras/{t['camera']}/frame", None),
             ("GET", f"/api/cameras/{t['camera']}/source", None),
             ("POST", f"/api/cameras/{t['camera']}/disconnect", None),
             ("GET", f"/api/events/{t['event']}/evidence/thumb", None),
             ("GET", f"/api/alerts/{t['alert']}/notifications", None),
             ("POST", f"/api/students/{t['student']}/photos/{t['photo']}/enroll", None)]
    for method, path, body in cases:
        r = client.request(method, path, json=body) if body is not None else client.request(method, path)
        assert r.status_code == 404, f"{method} {path} -> {r.status_code} {r.text[:120]}"
    assert b_state() == before


def test_organization_from_client_is_ignored(client, client_b):
    branch = client.get("/api/branches").json()[0]["id"]
    r = client.post("/api/students?organization_id=2", json={**_student_body(branch), "organization_id": 2},
                    headers={"X-Organization-Id": "2", "X-Tenant": "2"})
    assert r.status_code == 201, r.text
    with dbm.session_factory(system=True) as s:
        assert s.scalar(select(Student.organization_id).where(Student.student_code == "ZZ-9")) == 1
    assert "ZZ-9" not in client_b.get("/api/students").text


def test_cannot_point_own_records_at_another_organizations_records(client, tenants):
    r = client.post("/api/students", json=_student_body(tenants["branch"]))
    assert r.status_code in (400, 404, 422), r.text
    own_cam = next(c for c in client.get("/api/cameras").json())
    r = client.put(f"/api/cameras/{own_cam['id']}", json={"branch_id": tenants["branch"]})
    assert r.status_code in (400, 404, 422), r.text
    assert next(c for c in client.get("/api/cameras").json() if c["id"] == own_cam["id"])["branch"]["id"] == own_cam["branch"]["id"]


def test_each_organization_audit_trail_is_its_own(client, client_b, tenants):
    assert client_b.post(f"/api/students/{tenants['student']}/status", json={"status": "inactive"}).status_code == 200
    with dbm.session_factory(system=True) as s:
        last = s.scalars(select(AuditLog).where(AuditLog.actor == "b-admin").order_by(AuditLog.id.desc())).first()
        assert last.organization_id == B and "status" in last.action
    assert "b-admin" not in client.get("/api/audit").text
    rows_b = client_b.get("/api/audit").json()
    assert rows_b and {r["actor"] for r in rows_b} == {"b-admin"}  # org 2 sees only its own entries, none of org 1's logins


# ------------------------------------------------------------------ sessions
def test_session_organization_comes_from_the_server_side_record(client, tenants):
    assert client.get("/api/students").status_code == 200
    assert TestClient(app).get("/api/students", cookies={"session": "x" * 43}).status_code == 401  # unknown token
    tampered = TestClient(app)
    tampered.cookies.set("session", client.cookies.get("session")[:-2] + "zz")
    assert tampered.get("/api/students").status_code == 401
    with dbm.session_factory(system=True) as s:
        s.add(Organization(id=3, name="Empty org"))
        s.commit()
    empty = TestClient(app)
    sign_in_as(empty, "nobody", "org_admin", 3)
    assert empty.get("/api/students").json() == []  # a real session in an organization with no data sees nothing
    assert empty.get("/api/auth/me").json()["username"] == "nobody"

# ------------------------------------------------------------------ the query layer itself
def test_orm_reads_and_bulk_writes_are_scoped(tenants):
    before = b_state()
    with dbm.session_factory(org_id=1) as s:
        assert s.scalar(select(func.count()).select_from(Student).where(Student.student_code == "B-STU-1")) == 0
        assert s.get(Student, tenants["student"]) is None
        assert s.scalars(select(Student)).all() and all(x.organization_id == 1 for x in s.scalars(select(Student)))
        assert s.execute(update(Student).values(status="inactive")).rowcount == 9
        assert s.execute(delete(WatchRule)).rowcount >= 0
        s.commit()
    assert b_state() == before


def test_unbound_session_is_default_deny(tenants):
    with dbm.session_factory() as s:
        with pytest.raises(TenantContextError):
            s.execute(select(Student)).all()
        s.rollback()
        s.add(Branch(name="nowhere"))
        with pytest.raises(TenantContextError):
            s.commit()


def test_writes_across_organizations_are_refused(tenants):
    with dbm.session_factory(org_id=B) as s:
        s.add(Branch(name="smuggled", organization_id=1))
        with pytest.raises(CrossTenantError):
            s.commit()
    with dbm.session_factory(org_id=B) as s:
        br = s.scalars(select(Branch)).first()
        br.organization_id = 1
        with pytest.raises(CrossTenantError):
            s.commit()
    with dbm.session_factory(org_id=B) as s:
        with s.no_autoflush:
            s.add(Camera(code="X-1", name="x", branch_id=1, source_type="simulated"))  # branch 1 belongs to org 1
        with pytest.raises(CrossTenantError):
            s.commit()
    with dbm.session_factory(system=True) as s:
        s.add(Branch(name="orphan"))  # system writes must still name an owner
        with pytest.raises(CrossTenantError):
            s.commit()


def test_codes_are_unique_per_organization_not_globally(tenants):
    with dbm.session_factory(org_id=B) as s:
        s.add(Branch(name="Riverside Campus"))  # same name as org 1's branch
        s.commit()
        s.add(Branch(name="Riverside Campus"))
        with pytest.raises(Exception):
            s.commit()


# ------------------------------------------------------------------ live events
def test_hub_never_crosses_organizations(client, client_b, tenants):
    got_a, got_b = [], []
    un_a, un_b = hub.subscribe(got_a.append, 1), hub.subscribe(got_b.append, B)
    try:
        hub.publish({"type": "x"}, B)
        assert got_b == [{"type": "x"}] and got_a == []
        alert = client.get("/api/alerts").json()[0]["id"]
        assert client.post(f"/api/alerts/{alert}/review", json={"action": "acknowledge"}).status_code == 200
        assert [m["type"] for m in got_a] == ["alert_update"] and got_b == [{"type": "x"}]
    finally:
        un_a()
        un_b()


# ------------------------------------------------------------------ default-deny route inventory
PUBLIC = {"/api/auth/login", "/api/auth/login/mfa", "/api/auth/logout", "/api/health"}


def test_every_api_route_requires_authentication_except_the_public_ones():
    open_routes, unscoped = set(), set()
    for r in app.routes:
        path = getattr(r, "path", "")
        if not path.startswith("/api/") or not hasattr(r, "dependant"):
            continue
        calls = [d.call for d in r.dependant.dependencies]
        if require_user not in calls and require_admin not in calls:
            open_routes.add(path)
        if any(getattr(c, "__module__", "") == "app.db" and c.__name__ in ("get_db",) for c in calls):
            unscoped.add(path)
    assert open_routes == PUBLIC, f"unexpected unauthenticated routes: {open_routes ^ PUBLIC}"
    assert not unscoped, f"routes using an unscoped session dependency: {unscoped}"
    assert get_db.__module__ == "app.main"


# ------------------------------------------------------------------ Postgres row-level security (needs a plain DB role)
@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Postgres only")
def test_rls_blocks_cross_tenant_raw_sql(tenants):
    from app.tenancy import rls_enforced
    eng = dbm._engine
    if not rls_enforced(eng):
        pytest.skip("connected as a superuser/BYPASSRLS role; run with a plain role to exercise RLS")
    before = b_state()
    with eng.connect() as c:
        c.execute(text("SELECT set_config('app.org_id','1',true), set_config('app.system','off',true)"))
        assert c.execute(text("select count(*) from students where student_code='B-STU-1'")).scalar() == 0
        assert c.execute(text("update students set status='inactive' where organization_id=2")).rowcount == 0
        assert c.execute(text("delete from alerts where organization_id=2")).rowcount == 0
        with pytest.raises(Exception, match="row-level security"):
            c.execute(text("insert into branches (organization_id, name, city, active) values (2,'rls-smuggle','',true)"))
        c.rollback()
        c.execute(text("SELECT set_config('app.org_id','','true'), set_config('app.system','off',true)"))
        assert c.execute(text("select count(*) from students")).scalar() == 0  # no organization set -> nothing visible
        c.rollback()
    assert b_state() == before


# ------------------------------------------------------------------ legacy single-organization files
def _legacy_db(path):
    con = sqlite3.connect(path)
    con.execute("create table branches (id integer primary key, name text unique, city text, active boolean)")
    con.execute("create table students (id integer primary key, student_code text unique, full_name text, branch_id integer)")
    con.execute("create table audit_log (id integer primary key, actor text)")
    con.executemany("insert into branches values (?,?,?,1)", [(1, "Old Campus", "x")])
    con.executemany("insert into students values (?,?,?,1)", [(1, "OLD-1", "Old Person")])
    con.execute("insert into audit_log values (1,'someone')")
    con.commit()
    con.close()


def test_legacy_database_is_refused_and_left_byte_identical(tmp_path):
    p = tmp_path / "legacy.db"
    _legacy_db(p)
    before = p.read_bytes()
    with pytest.raises(dbm.LegacySchemaError):
        dbm.init_engine(p)
    assert p.read_bytes() == before


def test_upgrade_script_copies_never_touches_source(tmp_path):
    import upgrade_legacy_db
    src, dest = tmp_path / "legacy.db", tmp_path / "copy.db"
    _legacy_db(src)
    before = src.read_bytes()
    assert upgrade_legacy_db.main(str(src), str(dest)) == 0
    assert src.read_bytes() == before
    assert upgrade_legacy_db.main(str(src), str(dest)) == 1  # never overwrites
    con = sqlite3.connect(dest)
    assert con.execute("select organization_id from students").fetchall() == [(settings.default_org_id,)]
    assert con.execute("select organization_id from audit_log").fetchall() == [(settings.default_org_id,)]
    assert con.execute("select name from organizations").fetchall() == [("Default organization",)]
    con.close()
    dbm.init_engine(dest)  # the upgraded copy opens normally
