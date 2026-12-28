"""Camera groups and officers (Phase 1A): one camera = one group, explicit moves, per-group officer permissions, encrypted numbers, audit, tenant isolation.
Everything is synthetic; nothing is sent anywhere."""
import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import db as dbm
from app import groups
from app.config import settings
from app.db import AuditLog, Camera, CameraGroupMember, Officer
from app.main import app
from conftest import sign_in_as

PHONE = "+252612345678"
PHONE2 = "+252698765432"


def cams(client):
    return client.get("/api/camera-groups/unassigned").json()


def mk_group(client, name="Block A", **kw):
    r = client.post("/api/camera-groups", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def mk_officer(client, name="Officer One", phone=PHONE, **kw):
    r = client.post("/api/officers", json={"full_name": name, "designation": "Security Supervisor", "mobile": phone, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def camera_fingerprint():
    with dbm.session_factory(system=True) as s:
        rows = s.execute(text("SELECT * FROM cameras ORDER BY id")).fetchall()
        return hashlib.sha256(json.dumps([list(map(str, r)) for r in rows]).encode()).hexdigest(), len(rows)


def nvr_fingerprint():
    with dbm.session_factory(system=True) as s:
        out = []
        for t in ("recorders", "camera_health"):
            try:
                out.append([list(map(str, r)) for r in s.execute(text(f"SELECT * FROM {t} ORDER BY id")).fetchall()])
            except Exception:
                out.append([])
        return hashlib.sha256(json.dumps(out).encode()).hexdigest()


def test_camera_assigned_to_one_group(client):
    free = cams(client)
    assert len(free) >= 2
    g = mk_group(client)
    r = client.post(f"/api/camera-groups/{g['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    assert r.status_code == 200
    assert [c["id"] for c in r.json()["cameras"]] == [free[0]["id"]]
    assert free[0]["id"] not in [c["id"] for c in cams(client)]
    assert client.post(f"/api/camera-groups/{g['id']}/cameras", json={"camera_ids": [free[0]["id"]]}).status_code == 200  # idempotent


def test_duplicate_assignment_rejected_naming_current_group(client):
    free = cams(client)
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [free[0]["id"], free[1]["id"]]})
    r = client.post(f"/api/camera-groups/{b['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    assert r.status_code == 409
    body = r.json()
    assert "Block A" in body["detail"] and free[0]["code"] in body["detail"]
    assert body["conflicts"][0]["current_group_name"] == "Block A"
    assert client.get(f"/api/camera-groups/{b['id']}").json()["cameras"] == []
    # all or nothing: a free camera in the same request is not assigned either
    r = client.post(f"/api/camera-groups/{b['id']}/cameras", json={"camera_ids": [free[2]["id"], free[0]["id"]]})
    assert r.status_code == 409
    assert client.get(f"/api/camera-groups/{b['id']}").json()["cameras"] == []


def test_database_itself_refuses_a_second_group(client):
    free = cams(client)
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    from sqlalchemy.exc import IntegrityError
    with dbm.session_factory(org_id=1) as s:
        s.add(CameraGroupMember(group_id=b["id"], camera_id=free[0]["id"]))
        with pytest.raises(IntegrityError):
            s.commit()


def test_explicit_transfer_works_and_is_audited(client):
    free = cams(client)
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    r = client.post(f"/api/camera-groups/{b['id']}/cameras", json={"camera_ids": [free[0]["id"]], "move": True})
    assert r.status_code == 200 and [c["id"] for c in r.json()["cameras"]] == [free[0]["id"]]
    assert client.get(f"/api/camera-groups/{a['id']}").json()["cameras"] == []
    with dbm.session_factory(org_id=1) as s:
        n = s.scalars(select(CameraGroupMember).where(CameraGroupMember.camera_id == free[0]["id"])).all()
        assert len(n) == 1 and n[0].group_id == b["id"]
        acts = [x.action for x in s.scalars(select(AuditLog))]
    assert any("moved to group" in x for x in acts)


def test_camera_ids_and_nvr_mappings_unchanged(client):
    before = (camera_fingerprint(), nvr_fingerprint())
    free = cams(client)
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [c["id"] for c in free[:3]]})
    client.post(f"/api/camera-groups/{b['id']}/cameras", json={"camera_ids": [free[0]["id"]], "move": True})
    client.delete(f"/api/camera-groups/{a['id']}/cameras/{free[1]['id']}")
    client.put(f"/api/camera-groups/{a['id']}", json={"name": "Block A", "active": False})
    assert (camera_fingerprint(), nvr_fingerprint()) == before


def test_unknown_camera_and_deactivated_group(client):
    g = mk_group(client)
    assert client.post(f"/api/camera-groups/{g['id']}/cameras", json={"camera_ids": [999999]}).status_code == 404
    client.put(f"/api/camera-groups/{g['id']}", json={"name": "Block A", "active": False})
    assert client.post(f"/api/camera-groups/{g['id']}/cameras", json={"camera_ids": [cams(client)[0]["id"]]}).status_code == 409


def test_group_crud_unique_name_and_no_delete(client):
    g = mk_group(client, "Block A", description="north")
    assert client.post("/api/camera-groups", json={"name": "block a"}).status_code == 409
    r = client.put(f"/api/camera-groups/{g['id']}", json={"name": "Block A2", "description": "north", "active": True})
    assert r.status_code == 200 and r.json()["name"] == "Block A2"
    r = client.put(f"/api/camera-groups/{g['id']}", json={"name": "Block A2", "description": "north", "active": False})
    assert r.json()["active"] is False
    assert client.delete(f"/api/camera-groups/{g['id']}").status_code in (404, 405)
    with dbm.session_factory(org_id=1) as s:
        assert any("deactivated" in x.action for x in s.scalars(select(AuditLog)))


def test_one_officer_in_several_groups_with_own_permissions(client):
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    o = mk_officer(client)
    r = client.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json={"receive_fault": True})
    assert r.status_code == 200
    r = client.put(f"/api/officers/{o['id']}/assignments/{b['id']}", json={"receive_fault": False})
    assert r.status_code == 200
    asg = {x["group_name"]: x for x in client.get(f"/api/officers/{o['id']}").json()["assignments"]}
    assert asg["Block A"]["receive_fault"] is True and asg["Block B"]["receive_fault"] is False
    ga = client.get(f"/api/camera-groups/{a['id']}").json()
    assert ga["officers"][0]["officer_id"] == o["id"]
    assert client.delete(f"/api/officers/{o['id']}/assignments/{b['id']}").status_code == 200
    assert len(client.get(f"/api/officers/{o['id']}").json()["assignments"]) == 1


def test_investigation_and_evidence_permissions_refused_without_legal_approval(client, monkeypatch):
    assert settings.investigation_legal_approval is False
    a = mk_group(client)
    o = mk_officer(client)
    for body in ({"receive_investigation": True}, {"view_evidence": True}):
        r = client.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json=body)
        assert r.status_code == 409 and "legal approval" in r.json()["detail"]
    monkeypatch.setattr(settings, "investigation_legal_approval", True)
    assert client.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json={"receive_investigation": True}).status_code == 200


def test_recipients_exclude_inactive_officers_groups_and_unpermitted(client, monkeypatch):
    free = cams(client)
    a = mk_group(client)
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    on = mk_officer(client, "Active Officer", PHONE)
    off = mk_officer(client, "Inactive Officer", PHONE2)
    nope = mk_officer(client, "No Permission", "+252611111111")
    for o in (on, off):
        client.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json={"receive_fault": True})
    client.put(f"/api/officers/{nope['id']}/assignments/{a['id']}", json={"receive_fault": False})
    client.put(f"/api/officers/{off['id']}", json={"full_name": "Inactive Officer", "designation": "x", "active": False})

    def who(cid, kind="fault"):
        with dbm.session_factory(org_id=1) as s:
            return [r["name"] for r in groups.eligible_recipients(s, cid, kind)]
    assert who(free[0]["id"]) == ["Active Officer"]
    assert who(free[1]["id"]) == []                       # ungrouped camera
    assert who(free[0]["id"], "investigation") == []      # no legal approval
    client.put(f"/api/camera-groups/{a['id']}", json={"name": "Block A", "active": False})
    assert who(free[0]["id"]) == []                       # inactive group


def test_unauthorized_users_denied(client):
    g = mk_group(client)
    o = mk_officer(client)
    calls = [("get", "/api/camera-groups"), ("get", "/api/camera-groups/unassigned"), ("get", f"/api/camera-groups/{g['id']}"), ("post", "/api/camera-groups"),
             ("get", "/api/officers"), ("get", f"/api/officers/{o['id']}"), ("post", "/api/officers"), ("get", f"/api/officers/{o['id']}/history"),
             ("put", f"/api/officers/{o['id']}/assignments/{g['id']}")]
    anon = TestClient(app)
    rev = TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    for who, want in ((anon, {401, 403}), (rev, {403})):
        for m, url in calls:
            r = getattr(who, m)(url, **({"json": {"name": "x"}} if m in ("post", "put") else {}))
            assert r.status_code in want, (m, url, r.status_code)


def test_tenant_isolation(client):
    with dbm.session_factory(system=True) as s:
        s.add(dbm.Organization(id=2, name="Other org"))
        s.commit()
    with dbm.session_factory(org_id=2) as s:
        br = dbm.Branch(name="B-Branch", city="B-City")
        s.add(br)
        s.flush()
        s.add(Camera(code="B-CAM-1", name="B Gate", branch_id=br.id, source_type="simulated", status="demo"))
        s.commit()
    a = mk_group(client, "Block A")
    o = mk_officer(client)
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    assert b.get("/api/camera-groups").json() == [] and b.get("/api/officers").json() == []
    assert b.get(f"/api/camera-groups/{a['id']}").status_code == 404
    assert b.get(f"/api/officers/{o['id']}").status_code == 404
    assert b.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json={"receive_fault": True}).status_code == 404
    a_cam = cams(client)[0]["id"]
    gb = b.post("/api/camera-groups", json={"name": "Block A"})   # same name is fine in another organisation
    assert gb.status_code == 201
    assert b.post(f"/api/camera-groups/{gb.json()['id']}/cameras", json={"camera_ids": [a_cam]}).status_code == 404  # A's camera is invisible to B
    assert b.post("/api/officers", json={"full_name": "x", "designation": "y", "mobile": PHONE}).status_code == 201  # the number is not shared across organisations


def test_mobile_encrypted_masked_and_audit_has_no_number(client, caplog):
    o = mk_officer(client)
    assert PHONE not in json.dumps(o) and o["mobile"].endswith(PHONE[-3:]) and "*" in o["mobile"]
    assert PHONE not in client.get("/api/officers").text
    with dbm.session_factory(org_id=1) as s:
        raw = s.get(Officer, o["id"]).mobile_enc
        assert PHONE not in raw and PHONE[1:] not in raw
        log_text = " ".join(f"{x.action} {x.detail}" for x in s.scalars(select(AuditLog)))
    assert PHONE not in log_text and PHONE[1:] not in log_text
    client.put(f"/api/officers/{o['id']}", json={"full_name": "Officer One", "designation": "x", "mobile": PHONE2})
    with dbm.session_factory(org_id=1) as s:
        log_text = " ".join(f"{x.action} {x.detail}" for x in s.scalars(select(AuditLog)))
    assert PHONE2 not in log_text and PHONE not in log_text
    assert PHONE not in caplog.text and PHONE2 not in caplog.text


def test_officer_validation_and_user_link(client):
    assert client.post("/api/officers", json={"full_name": "A", "designation": "B", "mobile": "0612345"}).status_code == 422
    assert client.post("/api/officers", json={"full_name": "A", "designation": "B"}).status_code == 422
    mk_officer(client, "First", PHONE)
    assert client.post("/api/officers", json={"full_name": "Dup", "designation": "B", "mobile": PHONE}).status_code == 409
    users = client.get("/api/officers/users").json()
    assert users
    uid = users[0]["id"]
    o = mk_officer(client, "Linked", PHONE2, user_id=uid)
    assert o["user"]["id"] == uid
    assert client.post("/api/officers", json={"full_name": "Second", "designation": "B", "mobile": "+252622222222", "user_id": uid}).status_code == 409
    assert client.post("/api/officers", json={"full_name": "Ghost", "designation": "B", "mobile": "+252633333333", "user_id": 987654}).status_code == 404


def test_officer_edit_keeps_number_when_blank_and_history_is_audited(client):
    o = mk_officer(client)
    client.put(f"/api/officers/{o['id']}", json={"full_name": "Officer Renamed", "designation": "Head"})
    r = client.put(f"/api/officers/{o['id']}", json={"full_name": "Officer Renamed", "designation": "Head", "active": False})
    assert r.status_code == 200 and r.json()["active"] is False and r.json()["mobile"] == o["mobile"]
    h = client.get(f"/api/officers/{o['id']}/history").json()
    acts = [x["action"] for x in h]
    assert any("created" in x for x in acts) and any("deactivated" in x for x in acts)
    assert all(x["actor"] == "admin" for x in h)
    assert PHONE not in json.dumps(h)


# ---------------------------------------------------------------- review fixes: number uniqueness, case-insensitive names, masking, group history
def second_org_admin():
    with dbm.session_factory(system=True) as s:
        if s.get(dbm.Organization, 2) is None:
            s.add(dbm.Organization(id=2, name="Other org"))
            s.commit()
    b = TestClient(app)
    sign_in_as(b, "b-admin", "org_admin", 2)
    return b


def test_duplicate_number_in_same_org_rejected_after_normalising(client):
    mk_officer(client, "First", PHONE)
    for same in (PHONE, "+252 61 234 5678", "+252-61-234-5678", "00252612345678", " +252 (61) 234.5678 "):
        r = client.post("/api/officers", json={"full_name": "Dup", "designation": "B", "mobile": same})
        assert r.status_code == 409 and "First" in r.json()["detail"], (same, r.status_code)
        assert PHONE not in r.text
    o2 = mk_officer(client, "Second", PHONE2)
    r = client.put(f"/api/officers/{o2['id']}", json={"full_name": "Second", "designation": "x", "mobile": "00 252 612 345 678"})
    assert r.status_code == 409  # editing to another officer's number is refused too
    o3 = mk_officer(client, "Spaced", "+252 63 000 0001")
    with dbm.session_factory(org_id=1) as s:
        assert groups.crypto.decrypt_text(s.get(Officer, o3["id"]).mobile_enc) == "+252630000001"  # stored normalised (and encrypted)


def test_same_number_allowed_in_another_organisation(client):
    mk_officer(client, "A officer", PHONE)
    b = second_org_admin()
    r = b.post("/api/officers", json={"full_name": "B officer", "designation": "x", "mobile": PHONE})
    assert r.status_code == 201  # uniqueness is per organisation: tenants never learn of each other's numbers
    assert b.post("/api/officers", json={"full_name": "B dup", "designation": "x", "mobile": PHONE}).status_code == 409


def test_mobile_hash_is_keyed_and_not_the_number(client):
    o = mk_officer(client)
    with dbm.session_factory(org_id=1) as s:
        row = s.get(Officer, o["id"])
        h = row.mobile_hash
    assert h and len(h) == 64 and PHONE not in h and PHONE[1:] not in h
    assert h != hashlib.sha256(PHONE.encode()).hexdigest() and h != hashlib.sha256(PHONE[1:].encode()).hexdigest()  # not an unkeyed (brute-forceable) hash


def test_database_refuses_same_number_twice_in_one_org(client):
    o = mk_officer(client)
    from sqlalchemy.exc import IntegrityError
    with dbm.session_factory(org_id=1) as s:
        h = s.get(Officer, o["id"]).mobile_hash
        s.add(Officer(full_name="Direct", designation="x", mobile_enc=groups.crypto.encrypt_text(PHONE), mobile_hash=h))
        with pytest.raises(IntegrityError):
            s.commit()


def test_concurrent_duplicate_creation_is_refused_by_the_database(client, monkeypatch):
    """Two requests pass the application check at the same moment: the second insert must be stopped by the unique constraint and answered 409, not 500."""
    mk_officer(client, "First", PHONE)
    real, calls = groups.find_officer_by_mobile, []

    def check_passes_once(db, number, skip=None):  # the pre-check sees nothing (as in a race); the follow-up after the refused insert is real
        calls.append(number)
        return None if len(calls) == 1 else real(db, number, skip)
    monkeypatch.setattr(groups, "find_officer_by_mobile", check_passes_once)
    r = client.post("/api/officers", json={"full_name": "Racer", "designation": "x", "mobile": PHONE})
    assert r.status_code == 409 and "First" in r.json()["detail"]
    with dbm.session_factory(org_id=1) as s:
        assert [o.full_name for o in s.scalars(select(Officer))] == ["First"]


def test_parallel_requests_create_exactly_one_officer(client):
    import threading
    results, start = [], threading.Barrier(6)

    def go(i):
        start.wait()
        results.append(client.post("/api/officers", json={"full_name": f"P{i}", "designation": "x", "mobile": PHONE}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [201, 409, 409, 409, 409, 409], results
    with dbm.session_factory(org_id=1) as s:
        assert len(s.scalars(select(Officer)).all()) == 1


def test_officer_saved_before_the_hash_still_counts_and_gets_the_hash(client):
    o = mk_officer(client)
    with dbm.session_factory(org_id=1) as s:
        s.get(Officer, o["id"]).mobile_hash = None  # as if saved before revision 0019
        s.commit()
    assert client.post("/api/officers", json={"full_name": "Dup", "designation": "x", "mobile": PHONE}).status_code == 409
    client.put(f"/api/officers/{o['id']}", json={"full_name": "Officer One", "designation": "Security Supervisor"})
    with dbm.session_factory(org_id=1) as s:
        assert s.get(Officer, o["id"]).mobile_hash == groups.mobile_hash(PHONE)


def test_masking_format_unchanged(client):
    o = mk_officer(client)
    assert o["mobile"] == "+25*******678"
    assert groups.notify.mask("+252612345678") == "+25*******678"


def test_group_names_unique_ignoring_case_and_spacing(client):
    g = mk_group(client, "Main Gate")
    for same in ("main gate", "MAIN GATE", "  Main   Gate "):
        r = client.post("/api/camera-groups", json={"name": same})
        assert r.status_code == 409 and "Main Gate" in r.json()["detail"], same
    other = mk_group(client, "Back Gate")
    assert client.put(f"/api/camera-groups/{other['id']}", json={"name": "MAIN gate"}).status_code == 409
    r = client.put(f"/api/camera-groups/{g['id']}", json={"name": "MAIN GATE"})  # renaming a group to a new spelling of its own name is fine
    assert r.status_code == 200 and r.json()["name"] == "MAIN GATE"  # the spelling typed is kept for display
    b = second_org_admin()
    assert b.post("/api/camera-groups", json={"name": "main gate"}).status_code == 201  # another organisation may use the name


def test_database_refuses_case_variant_group_name(client):
    mk_group(client, "Main Gate")
    from sqlalchemy.exc import IntegrityError
    with dbm.session_factory(org_id=1) as s:
        s.add(dbm.CameraGroup(name="MAIN GATE"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_group_history_records_every_operation(client):
    free = cams(client)
    a, b = mk_group(client, "Block A"), mk_group(client, "Block B")
    client.put(f"/api/camera-groups/{a['id']}", json={"name": "Block A1", "description": "north"})
    client.post(f"/api/camera-groups/{a['id']}/cameras", json={"camera_ids": [free[0]["id"], free[1]["id"]]})
    client.delete(f"/api/camera-groups/{a['id']}/cameras/{free[1]['id']}")
    client.post(f"/api/camera-groups/{b['id']}/cameras", json={"camera_ids": [free[0]["id"]], "move": True})
    o = mk_officer(client)
    client.put(f"/api/officers/{o['id']}/assignments/{a['id']}", json={"receive_fault": True})
    client.delete(f"/api/officers/{o['id']}/assignments/{a['id']}")
    client.put(f"/api/camera-groups/{a['id']}", json={"name": "Block A1", "description": "north", "active": False})
    client.put(f"/api/camera-groups/{a['id']}", json={"name": "Block A1", "description": "north", "active": True})
    r = client.get(f"/api/camera-groups/{a['id']}/history")
    assert r.status_code == 200
    h = r.json()
    acts = " | ".join(x["action"] + " :: " + x["detail"] for x in h)
    for want in (f"camera group #{a['id']} created", f"camera group #{a['id']} updated", f"camera {free[0]['code']} assigned to group #{a['id']}",
                 f"camera {free[1]['code']} removed from group #{a['id']}", f"camera {free[0]['code']} moved to group #{b['id']}",
                 f"assignment to group #{a['id']} set", f"removed from group #{a['id']}", f"camera group #{a['id']} deactivated", f"camera group #{a['id']} reactivated"):
        assert want in acts, want
    assert "name: 'Block A' -> 'Block A1'" in acts  # what changed
    assert all(x["actor"] == "admin" and x["ts"] for x in h)  # who and when
    assert [x["ts"] for x in h] == sorted((x["ts"] for x in h), reverse=True)  # newest first
    hb = " | ".join(x["action"] + " :: " + x["detail"] for x in client.get(f"/api/camera-groups/{b['id']}/history").json())
    assert f"moved to group #{b['id']}" in hb and f"assigned to group #{a['id']}" not in hb  # B shows the move in, and nothing of A
    assert PHONE not in acts


def test_group_history_does_not_mix_up_similar_ids(client):
    gs = [mk_group(client, f"G{i}") for i in range(12)]  # ids 1..12: "#1" must not match "#11" or "#12"
    free = cams(client)
    client.post(f"/api/camera-groups/{gs[11]['id']}/cameras", json={"camera_ids": [free[0]["id"]]})
    h1 = client.get(f"/api/camera-groups/{gs[0]['id']}/history").json()
    assert [x["action"] for x in h1] == [f"camera group #{gs[0]['id']} created"]


def test_group_history_denied_to_non_admins_and_other_orgs(client):
    g = mk_group(client)
    anon, rev = TestClient(app), TestClient(app)
    assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
    assert anon.get(f"/api/camera-groups/{g['id']}/history").status_code in (401, 403)
    assert rev.get(f"/api/camera-groups/{g['id']}/history").status_code == 403
    b = second_org_admin()
    assert b.get(f"/api/camera-groups/{g['id']}/history").status_code == 404
    gb = b.post("/api/camera-groups", json={"name": "B group"}).json()
    hb = b.get(f"/api/camera-groups/{gb['id']}/history").json()
    assert [x["action"] for x in hb] == [f"camera group #{gb['id']} created"]  # B's own history only, even where ids coincide with A's audit text
