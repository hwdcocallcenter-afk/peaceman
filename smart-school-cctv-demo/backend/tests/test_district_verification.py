"""A camera's district is spoken in alerts only after an administrator has confirmed it. Seeded default labels are guesses and stay unconfirmed."""
import sqlite3

from fastapi.testclient import TestClient

from app import db as dbm
from app import service
from app.config import settings
from app.main import app
from test_districts_and_history import cam, decode, student  # noqa: F401
from test_tenant_isolation import B, client_b, tenants  # noqa: F401
from test_camera_setup import camera
from conftest import img


def audit_actions(client):
    return [a["action"] + " | " + a["detail"] for a in client.get("/api/audit?limit=300").json()]


def test_seeded_districts_are_never_confirmed(client):
    rows = client.get("/api/cameras").json()
    assert rows and all(c["district"] for c in rows)
    assert all(c["district_verified"] is False and c["district_verified_by"] is None for c in rows)


def test_an_administrator_can_confirm_and_withdraw_a_district_and_it_is_audited(client):
    cid = camera(client, "CAM-02")["id"]
    r = client.put(f"/api/cameras/{cid}", json={"district_verified": True})
    assert r.status_code == 200
    c = camera(client, "CAM-02")
    assert c["district_verified"] is True and c["district_verified_by"] == "admin" and c["district_verified_at"]
    assert any("CAM-02 district confirmed" in a and "Cabdicasiis" in a for a in audit_actions(client))
    assert client.put(f"/api/cameras/{cid}", json={"district_verified": False}).status_code == 200
    assert camera(client, "CAM-02")["district_verified"] is False
    assert any("CAM-02 district confirmation withdrawn" in a for a in audit_actions(client))


def test_changing_the_district_withdraws_the_confirmation(client):
    cid = camera(client, "CAM-03")["id"]
    client.put(f"/api/cameras/{cid}", json={"district_verified": True})
    assert camera(client, "CAM-03")["district_verified"] is True
    client.put(f"/api/cameras/{cid}", json={"district": "Howlwadaag"})
    c = camera(client, "CAM-03")
    assert c["district"] == "Howlwadaag" and c["district_verified"] is False
    assert any("earlier confirmation withdrawn" in a for a in audit_actions(client))
    # the same request may set and confirm
    client.put(f"/api/cameras/{cid}", json={"district": "Wadajir", "district_verified": True})
    c = camera(client, "CAM-03")
    assert c["district"] == "Wadajir" and c["district_verified"] is True
    # saving the same label again keeps the confirmation
    client.put(f"/api/cameras/{cid}", json={"district": "Wadajir"})
    assert camera(client, "CAM-03")["district_verified"] is True


def test_a_missing_district_cannot_be_confirmed(client):
    cid = camera(client, "CAM-04")["id"]
    client.put(f"/api/cameras/{cid}", json={"district": ""})
    assert camera(client, "CAM-04")["district"] is None
    r = client.put(f"/api/cameras/{cid}", json={"district_verified": True})
    assert r.status_code == 422 and "district first" in r.json()["detail"]
    assert camera(client, "CAM-04")["district_verified"] is False


def test_only_an_administrator_can_confirm(client):
    cid = camera(client, "CAM-01")["id"]
    with TestClient(app) as anon:
        assert anon.put(f"/api/cameras/{cid}", json={"district_verified": True}).status_code == 401
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        csrf = rv.cookies.get("csrf")
        r = rv.put(f"/api/cameras/{cid}", json={"district_verified": True}, headers={"X-CSRF-Token": csrf})
        assert r.status_code == 403
    assert camera(client, "CAM-01")["district_verified"] is False


def test_the_flag_travels_with_live_alert_events(client):
    with dbm.session_factory(system=True) as s:
        c = s.query(dbm.Camera).filter_by(code="CAM-02").one()
        assert service.district_verified(c) is False
        c.district_verified_at = dbm.utcnow()
        s.commit()
        assert service.district_verified(c) is True
        c.district = None
        s.commit()
        assert service.district_verified(c) is False, "no district, nothing to confirm"


def test_another_organization_cannot_confirm_or_see_this_ones_flag(client, client_b, tenants):  # noqa: F811
    cid = tenants["camera"]
    r = client.put(f"/api/cameras/{cid}", json={"district_verified": True})
    assert r.status_code == 404


def test_the_columns_are_added_to_an_existing_database_without_touching_rows(tmp_path):
    p = tmp_path / "old.db"
    eng = dbm.create_engine(f"sqlite:///{p}")
    dbm.Base.metadata.create_all(eng)
    con = sqlite3.connect(p)  # make it look like a database from before this change
    con.execute("alter table cameras drop column district_verified_at")
    con.execute("alter table cameras drop column district_verified_by")
    con.execute("insert into cameras (code, name, branch_id, source_type, status, district, organization_id) values ('CAM-01','Gate',1,'none','offline','Hodan',1)")
    con.commit(); con.close()
    dbm._add_missing_columns(eng)
    dbm._add_missing_columns(eng)  # running it again changes nothing
    con = sqlite3.connect(p)
    cols = [r[1] for r in con.execute("pragma table_info(cameras)")]
    assert "district_verified_at" in cols and "district_verified_by" in cols
    assert con.execute("select code, district, district_verified_at, district_verified_by from cameras").fetchall() == [("CAM-01", "Hodan", None, None)]
