"""Kaydka Sawirrada: the read-only archive of snapshots captured with camera events."""
from datetime import datetime, timedelta

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import crypto
from app import db as dbm
from app import service
from app.config import settings
from app.main import app
from conftest import img
from test_tenant_isolation import client_b, tenants  # noqa: F401


def cam(c, code):
    return next(x for x in c.get("/api/cameras").json() if x["code"] == code)


def student(c, code):
    return next(s for s in c.get("/api/students").json() if s["student_code"] == code)


def big(b):
    return cv2.imencode(".jpg", cv2.resize(cv2.imdecode(np.frombuffer(b, np.uint8), 1), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))[1].tobytes()


def live(c, code, data, source="live"):
    return c.post("/api/recognize", data={"camera_id": cam(c, code)["id"], "input_source": source}, files=img("f.jpg", data)).json()


def enroll(c, code, data):
    assert c.post(f"/api/students/{student(c, code)['id']}/enroll", files=img("a.jpg", data)).status_code == 200


def set_ts(event_id, when):
    with dbm.session_factory(system=True) as s:
        s.get(dbm.Event, event_id).ts = when
        s.commit()


def archive(c, **p):
    r = c.get("/api/snapshots", params=p)
    assert r.status_code == 200, r.text
    return r.json()


def ids(c, **p):
    return [i["id"] for i in archive(c, **p)["items"]]


@pytest.fixture
def world(client, lena, messi, relaxed_gates, monkeypatch):
    """Six events, all real pipeline output: three DEMO, one LIVE, one MANUAL, one with no snapshot kept."""
    monkeypatch.setattr(settings, "evidence_enabled", True)
    enroll(client, "DEMO-1001", lena)
    enroll(client, "DEMO-2001", big(messi))
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "online"})
    base = datetime(2026, 10, 20, 8, 0, 0)
    ev = {}
    ev["demo1"] = live(client, "CAM-01", lena)                  # DEMO-1001 at home, Hodan / Riverside
    ev["demo2"] = live(client, "CAM-02", lena)                  # DEMO-1001 away, Cabdicasiis / Hillcrest
    ev["demo3"] = live(client, "CAM-03", big(messi))            # DEMO-2001 away, Wadajir / Lakeview
    ev["real"] = live(client, "CAM-05", lena)                   # a running (browser) camera: LIVE, Heliwaa
    ev["manual"] = live(client, "CAM-04", lena, source="lab-test")
    monkeypatch.setattr(settings, "evidence_enabled", False)
    ev["gone"] = live(client, "CAM-04", big(messi))             # snapshot storage off for this one
    monkeypatch.setattr(settings, "evidence_enabled", True)
    for i, key in enumerate(("demo1", "demo2", "demo3", "real", "manual", "gone")):
        set_ts(ev[key]["event"]["id"], base + timedelta(days=i, hours=i))
    return {k: v["event"]["id"] for k, v in ev.items()} | {"alerts": {k: v.get("alert_id") for k, v in ev.items()}}


# ---------------------------------------------------------------- listing, labels, thumbnails
def test_archive_lists_saved_snapshots_newest_first_with_all_the_card_fields(client, world):
    a = archive(client)
    assert [i["id"] for i in a["items"]] == [world["manual"], world["real"], world["demo3"], world["demo2"], world["demo1"]]
    assert a["total"] == 5 and a["page"] == 1 and a["pages"] == 1 and a["availability"] == "saved" and a["timezone"] == "Africa/Mogadishu"
    first = a["items"][-1]  # demo1: CAM-01 / Hodan / Riverside, 2026-10-20 08:00 UTC
    assert first["event_id"] == first["id"] == world["demo1"] and first["ts"] == "2026-10-20T08:00:00Z"
    assert (first["camera"]["code"], first["camera"]["name"], first["camera"]["district"]) == ("CAM-01", "Main Gate", "Hodan")
    assert first["observed_branch"]["name"] == "Riverside Campus" and first["match_status"]["so"] == "sugaya xaqiijin"
    assert first["message"]["so"]["headline"].startswith("Ava Thornton ayaa ka muuqday Kaamirada 1 (Main Gate) ee degmada Hodan.")
    assert first["message"]["time_local"] == "2026-10-20 11:00:00" and first["evidence_info"]["captured_at"].endswith("Z")
    assert "not real CCTV" in a["notice"] or "not real CCTV evidence" in a["notice"]


def test_every_card_says_live_video_demo_or_manual_and_demo_or_manual_is_never_real_evidence(client, world):
    src = {i["id"]: i["evidence_info"] for i in archive(client)["items"]}
    assert src[world["real"]]["source"] == "live" and "LIVE" in src[world["real"]]["label"]["en"]
    for k in ("demo1", "demo2", "demo3"):
        assert src[world[k]]["source"] == "demo" and "VIDEO DEMO" in src[world[k]]["label"]["en"] and "not a real camera" in src[world[k]]["label"]["en"]
    assert src[world["manual"]]["source"] == "manual" and "not a camera snapshot" in src[world["manual"]]["label"]["en"]
    assert ids(client, source="live") == [world["real"]] and ids(client, source="manual") == [world["manual"]]
    assert sorted(ids(client, source="demo")) == sorted([world["demo1"], world["demo2"], world["demo3"]])


def test_thumbnails_are_small_real_previews_of_the_stored_frame(client, world):
    r = client.get(f"/api/events/{world['real']}/evidence/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers["cache-control"] == "no-store"
    t = cv2.imdecode(np.frombuffer(r.content, np.uint8), 1)
    full = cv2.imdecode(np.frombuffer(client.get(f"/api/events/{world['real']}/evidence").content, np.uint8), 1)
    assert max(t.shape[:2]) <= 240 < max(full.shape[:2]) and abs(t.shape[0] / t.shape[1] - full.shape[0] / full.shape[1]) < 0.02
    assert client.get("/api/events/999999/evidence/thumb").status_code == 404


# ---------------------------------------------------------------- filters, combinations, pagination
def test_filters_work_alone_and_combined(client, world):
    d0 = "2026-10-20"
    assert ids(client, camera_id=cam(client, "CAM-02")["id"]) == [world["demo2"]]
    assert ids(client, district="Wadajir") == [world["demo3"]] and ids(client, district="Heliwaa") == [world["real"]] and ids(client, district="Nowhere") == []
    hill = next(b["id"] for b in client.get("/api/branches").json() if b["name"] == "Hillcrest Campus")
    assert ids(client, branch_id=hill) == [world["demo2"]]
    assert ids(client, date_from=d0, date_to=d0) == [world["demo1"]]
    assert sorted(ids(client, date_from="2026-10-22", date_to="2026-10-23")) == sorted([world["demo3"], world["real"]])
    assert ids(client, date_from="2999-01-01") == []
    # registered person (admin only), by registry ID, name, or id
    assert sorted(ids(client, q="DEMO-1001")) == sorted([world["demo1"], world["demo2"], world["real"], world["manual"]])
    assert ids(client, q="noah") == [world["demo3"]] and ids(client, student_id=student(client, "DEMO-2001")["id"]) == [world["demo3"]]
    # combined = AND
    assert ids(client, q="DEMO-1001", district="Cabdicasiis") == [world["demo2"]]
    assert ids(client, q="DEMO-1001", source="live", camera_id=cam(client, "CAM-05")["id"]) == [world["real"]]
    assert ids(client, q="DEMO-2001", district="Hodan") == [] and ids(client, source="live", district="Hodan") == []
    assert ids(client, date_from=d0, camera_id=cam(client, "CAM-01")["id"], district="Hodan", branch_id=1) == [world["demo1"]]


def test_review_status_filter_and_the_wording_follow_the_human_decision(client, world):
    ok = client.post(f"/api/alerts/{world['alerts']['demo1']}/review", json={"action": "confirm", "notes": "Waan xaqiijiyey"})
    no = client.post(f"/api/alerts/{world['alerts']['demo2']}/review", json={"action": "false_positive", "notes": "Qof kale"})
    assert ok.status_code == no.status_code == 200
    assert ids(client, status="confirmed") == [world["demo1"]] and ids(client, status="rejected") == [world["demo2"]]
    assert sorted(ids(client, status="pending")) == sorted([world["demo3"], world["real"], world["manual"]])
    by = {i["id"]: i for i in archive(client)["items"]}
    assert by[world["demo1"]]["match_status"]["so"] == "la xaqiijiyey" and by[world["demo2"]]["match_status"]["so"] == "la diiday"
    assert by[world["demo2"]]["message"]["so"]["headline"] == "Aqoonsigii waa la diiday; qofka lama xaqiijin."
    assert client.get("/api/snapshots", params={"status": "bogus"}).status_code == 422
    assert client.get("/api/snapshots", params={"source": "bogus"}).status_code == 422
    assert client.get("/api/snapshots", params={"date_from": "bad"}).status_code == 400


def test_pagination(client, world):
    p1, p2, p3 = (archive(client, page_size=2, page=n) for n in (1, 2, 3))
    assert (p1["total"], p1["pages"], len(p1["items"]), len(p2["items"]), len(p3["items"])) == (5, 3, 2, 2, 1)
    seen = [i["id"] for p in (p1, p2, p3) for i in p["items"]]
    assert seen == ids(client) and len(set(seen)) == 5  # no overlap, same order as the full list
    assert archive(client, page_size=2, page=9)["items"] == []
    assert archive(client, page_size=500)["page_size"] == 48 and archive(client, page=0)["page"] == 1
    assert archive(client, page_size=2, page=1, district="Hodan")["total"] == 1  # totals respect the filters


# ---------------------------------------------------------------- missing snapshots, exclusions
def test_missing_snapshots_say_sawir_lama_helin_with_the_reason_and_never_borrow_a_profile_photo(client, world):
    a = archive(client, availability="missing")
    gone = next(i for i in a["items"] if i["id"] == world["gone"])
    assert gone["has_evidence"] is False and gone["evidence_info"]["available"] is False
    assert gone["evidence_info"]["label"]["so"] == "Sawir lama helin" and gone["evidence_info"]["reason_code"] == "disabled"
    assert gone["evidence_info"]["reason"]["so"] == "kaydinka sawirada dhacdooyinka waa la damiyey"
    assert client.get(f"/api/events/{gone['id']}/evidence").status_code == 404
    assert client.get(f"/api/events/{gone['id']}/evidence/thumb").status_code == 404
    assert world["gone"] not in ids(client) and world["gone"] in ids(client, availability="all")
    assert len(archive(client, availability="all")["items"]) == 6
    assert "photo" not in str(gone).lower()  # no registry photo reference is attached to a missing snapshot


def test_samples_failures_and_people_who_are_no_longer_eligible_are_not_listed(client, world):
    everything = ids(client, availability="all", page_size=48)
    with dbm.session_factory(system=True) as s:
        assert not {e.id for e in s.query(dbm.Event).filter(dbm.Event.input_source == "sample")} & set(everything)
    client.put(f"/api/cameras/{cam(client, 'CAM-05')['id']}", json={"status": "offline"})  # a technical event now exists
    assert all(i["outcome"] != "technical" for i in archive(client, availability="all", page_size=48)["items"])
    s2 = student(client, "DEMO-2001")  # authorisation expired: this person's history is withdrawn from view
    client.put(f"/api/students/{s2['id']}", json={"student_code": s2["student_code"], "full_name": s2["full_name"], "branch_id": s2["branch"]["id"], "expires_at": "2026-02-11"})
    assert world["demo3"] not in ids(client, availability="all", page_size=48)
    assert not any("Noah" in str(i) for i in archive(client, availability="all", page_size=48)["items"])


# ---------------------------------------------------------------- viewing, downloading, audit
def test_opening_and_downloading_a_snapshot_is_authorised_and_audited(client, world):
    eid = world["real"]
    with TestClient(app) as anon:
        for path in ("/api/snapshots", f"/api/events/{eid}/evidence", f"/api/events/{eid}/evidence/thumb", f"/api/events/{eid}/evidence?download=true"):
            assert anon.get(path).status_code == 401
    view = client.get(f"/api/events/{eid}/evidence")
    dl = client.get(f"/api/events/{eid}/evidence", params={"download": "true"})
    assert view.status_code == dl.status_code == 200 and view.content == dl.content and view.content[:2] == b"\xff\xd8"
    assert dl.headers["content-disposition"] == f'attachment; filename="evidence-event-{eid}-CAM-05.jpg"'
    assert dl.headers["x-evidence-source"] == "live" and dl.headers["x-evidence-camera"] == "CAM-05"
    rows = client.get("/api/audit?limit=300").json()
    assert len([r for r in rows if r["action"] == f"GET /api/events/{eid}/evidence"]) == 2  # one view, one download
    archive(client, district="Heliwaa", camera_id=cam(client, "CAM-05")["id"])
    rows = client.get("/api/audit?limit=300").json()
    search = next(r for r in rows if r["action"] == "snapshot archive search" and "district='Heliwaa'" in r["detail"])
    assert search["actor"] == "admin" and f"shown_events=[{eid}]" in search["detail"] and "total=1" in search["detail"]
    assert "Ava" not in search["detail"] and "Thornton" not in search["detail"] and "DEMO-1001" not in search["detail"]
    client.get(f"/api/events/{eid}/evidence/thumb")  # gallery previews are covered by the search entry, not one row each
    assert len([r for r in client.get("/api/audit?limit=300").json() if r["action"].endswith("/evidence/thumb")]) == 0


def test_reviewers_can_view_but_cannot_search_by_person(client, world):
    with TestClient(app) as rv:
        rv.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"})
        assert len(rv.get("/api/snapshots").json()["items"]) == 5
        assert rv.get(f"/api/events/{world['real']}/evidence").status_code == 200
        assert rv.get("/api/snapshots", params={"q": "DEMO-1001"}).status_code == 403
        assert rv.get("/api/snapshots", params={"student_id": 1}).status_code == 403
        assert rv.get("/api/snapshots", params={"q": "  "}).status_code == 200  # an empty text box is not a person search
    assert any(r["actor"] == "rev" and r["action"] == "snapshot archive search" for r in client.get("/api/audit?limit=300").json())


# ---------------------------------------------------------------- tenant isolation
def test_each_organization_sees_only_its_own_snapshots(client, client_b, tenants, world):  # noqa: F811
    with dbm.session_factory(system=True) as s:
        ev = s.get(dbm.Event, tenants["event"])
        ev.evidence, ev.evidence_source, ev.evidence_at = crypto.encrypt(cv2.imencode(".jpg", np.full((60, 80, 3), 90, np.uint8))[1].tobytes()), "live", ev.ts
        s.commit()
    mine = archive(client, page_size=48)
    assert tenants["event"] not in [i["id"] for i in mine["items"]] and mine["total"] == 5
    assert client.get(f"/api/events/{tenants['event']}/evidence/thumb").status_code == 404
    theirs = client_b.get("/api/snapshots", params={"page_size": 48}).json()
    assert [i["id"] for i in theirs["items"]] == [tenants["event"]] and theirs["items"][0]["evidence_info"]["source"] == "live"
    assert client_b.get(f"/api/events/{tenants['event']}/evidence/thumb").status_code == 200
    assert client_b.get(f"/api/events/{world['real']}/evidence/thumb").status_code == 404
    assert client.get("/api/snapshots", params={"camera_id": tenants["camera"]}).json()["items"] == []  # another tenant's camera id finds nothing
    assert client_b.get("/api/snapshots", params={"camera_id": cam(client, "CAM-05")["id"]}).json()["items"] == []


# ---------------------------------------------------------------- no extra capture, retention
def test_opening_the_archive_captures_nothing_and_changes_no_evidence(client, world):
    def state():
        with dbm.session_factory(system=True) as s:
            rows = s.query(dbm.Event).order_by(dbm.Event.id).all()
            return [(e.id, e.evidence, e.evidence_at, e.evidence_source, e.evidence_reason) for e in rows]
    before = state()
    for _ in range(3):
        archive(client, availability="all", page_size=48)
        client.get(f"/api/events/{world['real']}/evidence/thumb")
    assert state() == before  # same events, same encrypted blobs, nothing added


def test_retention_removes_snapshots_from_the_archive(client, world):
    old = world["demo1"]
    set_ts(old, dbm.utcnow() - timedelta(days=settings.retention_days + 4))
    assert old in ids(client)
    client.post("/api/admin/retention-run")
    assert old not in ids(client, availability="all", page_size=48)
    assert client.get(f"/api/events/{old}/evidence").status_code == 404 and client.get(f"/api/events/{old}/evidence/thumb").status_code == 404
    assert world["real"] in ids(client)  # recent snapshots are kept


def test_consent_withdrawal_removes_that_persons_snapshots_from_the_archive(client, world):
    s1 = student(client, "DEMO-1001")
    client.put(f"/api/students/{s1['id']}", json={"student_code": s1["student_code"], "full_name": s1["full_name"], "branch_id": s1["branch"]["id"], "consent_status": "withdrawn"})
    left = archive(client, availability="all", page_size=48)["items"]
    assert not any((i["student"] or {}).get("student_code") == "DEMO-1001" for i in left)
    assert world["demo3"] in [i["id"] for i in left]  # someone else's snapshot is untouched
    assert client.get(f"/api/events/{world['real']}/evidence").status_code == 404

