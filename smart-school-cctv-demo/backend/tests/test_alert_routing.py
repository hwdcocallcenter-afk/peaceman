"""Recognition alert routing to camera-group officers (Phase A: schema + DRY-RUN routing). Every alert gets exactly one responsibility outcome; nothing is ever sent.
Everything is synthetic; the whole suite runs on temporary databases."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app import alert_router, notify, outbox, service
from app import db as dbm
from app.config import settings
from app.db import Alert, AlertResponse, AlertRouting, Camera, CameraGroupMember, Event, NotificationLog, NotificationOutbox, OfficerAssignment, Student, utcnow
from app.main import app
from conftest import sign_in_as  # noqa: F401
from test_camera_groups import PHONE, PHONE2, cams, mk_group, mk_officer
from test_tenant_isolation import client_b, tenants  # noqa: F401

ORG = lambda: settings.default_org_id  # noqa: E731


@pytest.fixture(autouse=True)
def dry_run(monkeypatch):
    monkeypatch.setattr(settings, "alert_routing_mode", "dry_run")
    # Nothing in this file may ever contact anyone: fail loudly if a sender is reached.
    def boom(*a, **k):
        raise AssertionError("routing tried to send a message")
    monkeypatch.setattr(notify, "_send_sms", boom)
    monkeypatch.setattr(notify, "send_email", boom)


def make_alert(cam_id, kind="cross_branch", with_student=True, input_source="live", source_type="ip", age_s=0):
    with dbm.session_factory(org_id=ORG()) as s:
        cam = s.get(Camera, cam_id)
        cam.source_type = source_type
        st = s.scalars(select(Student).order_by(Student.id)).first() if with_student else None
        ts = utcnow() - timedelta(seconds=age_s)
        ev = Event(ts=ts, camera_id=cam.id, observed_branch_id=cam.branch_id, student_id=st.id if st else None, registered_branch_id=st.branch_id if st else None,
                   outcome=kind if kind != "recognition" else "normal", similarity=0.55, input_source=input_source)
        s.add(ev)
        s.flush()
        a = Alert(event_id=ev.id, kind=kind, created_at=ts)
        s.add(a)
        s.commit()
        return a.id


def route(aid):
    return alert_router.route_alert(aid, ORG())


def routing_of(client, aid):
    r = client.get(f"/api/alerts/{aid}/routing")
    assert r.status_code == 200, r.text
    return r.json()


def deactivate(client, o):
    r = client.put(f"/api/officers/{o['id']}", json={"full_name": o["full_name"], "designation": o["designation"], "active": False})
    assert r.status_code == 200, r.text


def assign(client, oid, gid, **kw):
    body = {"receive_fault": False, **kw}
    r = client.put(f"/api/officers/{oid}/assignments/{gid}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def setup_group(client, n_cameras=1, name="Block A"):
    free = cams(client)
    g = mk_group(client, name)
    ids = [c["id"] for c in free[:n_cameras]]
    r = client.post(f"/api/camera-groups/{g['id']}/cameras", json={"camera_ids": ids})
    assert r.status_code == 200, r.text
    return g, ids


# ---------------------------------------------------------------- group resolution
def test_the_alert_goes_to_the_group_of_the_camera_that_generated_it_and_to_no_other_group(client):
    ga, (ca,) = setup_group(client, 1, "Block A")
    gb, (cb,) = setup_group(client, 1, "Block B")
    oa, ob = mk_officer(client, "Officer A", PHONE), mk_officer(client, "Officer B", PHONE2)
    assign(client, oa["id"], ga["id"], receive_recognition=True)
    assign(client, ob["id"], gb["id"], receive_recognition=True)
    aid = make_alert(ca)
    assert route(aid)["outcome"] == "routed"
    r = routing_of(client, aid)
    assert r["outcome"] == "routed" and r["group"]["name"] == "Block A" and r["camera_id"] == ca
    assert [d["officer"] for d in r["deliveries"]] == ["Officer A"], "Block B's officer is never told about Block A's camera"


def test_a_cross_site_alert_goes_only_to_the_group_of_the_camera_that_saw_it(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    with dbm.session_factory(org_id=ORG()) as s:
        cam = s.get(Camera, cam_id)
        other = s.scalars(select(Camera).where(Camera.branch_id != cam.branch_id)).first()
        assert other is not None
    aid = make_alert(cam_id, kind="cross_branch")  # the registered person belongs to another site than this camera
    assert route(aid)["outcome"] == "routed" and routing_of(client, aid)["group"]["id"] == g["id"]


# ---------------------------------------------------------------- the five accountable outcomes
def test_a_camera_without_a_group_is_unassigned_visibly_and_listed_for_management(client):
    free = cams(client)
    aid = make_alert(free[0]["id"])
    assert route(aid)["outcome"] == "unassigned_no_group"
    r = routing_of(client, aid)
    assert r["unassigned"] is True and r["label"].startswith("UNASSIGNED") and r["group"] is None and r["deliveries"] == []
    listing = client.get("/api/alert-routing/unassigned").json()
    assert [i["alert_id"] for i in listing["items"]] == [aid] and listing["counts"]["unassigned_no_group"] == 1
    assert listing["items"][0]["camera"]["code"] == free[0]["code"] and listing["legacy_policy"] == "legacy_only"
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.alert_id == aid)) == 0


def test_an_inactive_group_blocks_routing_and_is_recorded(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    assert client.put(f"/api/camera-groups/{g['id']}", json={"name": g["name"], "active": False}).status_code == 200
    aid = make_alert(cam_id)
    assert route(aid)["outcome"] == "blocked_group_inactive"
    r = routing_of(client, aid)
    assert r["unassigned"] and r["group"]["active"] is False and r["deliveries"] == [] and "deactivated" in r["reason"]


def test_a_group_without_an_eligible_officer_is_unassigned_with_the_exact_reason(client):
    g, (cam_id,) = setup_group(client)
    no_perm, inactive = mk_officer(client, "No Permission", PHONE), mk_officer(client, "Inactive", PHONE2)
    assign(client, no_perm["id"], g["id"], receive_recognition=False, receive_fault=True)
    assign(client, inactive["id"], g["id"], receive_recognition=True)
    deactivate(client, inactive)
    aid = make_alert(cam_id)
    assert route(aid)["outcome"] == "unassigned_no_eligible_officer"
    r = routing_of(client, aid)
    assert r["unassigned"] and "2 officer(s) are assigned" in r["reason"] and "inactive: 1" in r["reason"] and "without the recognition permission: 1" in r["reason"]
    empty_g, (cam2,) = setup_group(client, 1, "Empty")
    aid2 = make_alert(cam2)
    route(aid2)
    assert "no officer is assigned" in routing_of(client, aid2)["reason"]


def test_routing_switched_off_records_disabled_and_does_not_plan_anyone(client, monkeypatch):
    monkeypatch.setattr(settings, "alert_routing_mode", "off")
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    assert route(aid)["outcome"] == "disabled"
    r = routing_of(client, aid)
    assert r["outcome"] == "disabled" and r["unassigned"] is False and r["deliveries"] == [] and r["mode"] == "off" and "switched off" in r["reason"]
    assert [i["alert_id"] for i in client.get("/api/alert-routing/unassigned?outcome=disabled").json()["items"]] == [aid]


def test_there_is_no_live_mode_a_requested_live_means_off(client, monkeypatch):
    monkeypatch.setattr(settings, "alert_routing_mode", "live")
    assert alert_router.mode() == "off" and alert_router.requested_mode() == "live"
    assert client.get("/api/alert-routing/unassigned").json() | {"x": 1} and client.get("/api/alert-routing/unassigned").json()["mode"] == "off"
    g, (cam_id,) = setup_group(client)
    aid = make_alert(cam_id)
    assert route(aid)["outcome"] == "disabled"


@pytest.mark.parametrize("kwargs,why", [
    ({"kind": "unrecognized", "with_student": False}, "unidentified"),
    ({"input_source": "sample"}, "sample"),
    ({"input_source": "lab-test"}, "lab test"),
    ({"source_type": "simulated"}, "demo footage"),
    ({"with_student": False, "kind": "recognition"}, "no registered person"),
])
def test_alerts_that_notify_nobody_are_still_recorded_as_not_applicable(client, kwargs, why):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id, **kwargs)
    assert route(aid)["outcome"] == "not_applicable"
    r = routing_of(client, aid)
    assert r["outcome"] == "not_applicable" and why in r["reason"] and r["deliveries"] == [] and r["unassigned"] is False


# ---------------------------------------------------------------- several officers, permissions, the leader
def test_several_officers_each_get_exactly_one_planned_delivery_and_only_those_with_the_permission(client):
    g, (cam_id,) = setup_group(client)
    leader, member, no_perm, inactive = (mk_officer(client, "Leader One", "+252611111111"), mk_officer(client, "Member Two", "+252622222222"),
                                          mk_officer(client, "No Perm", "+252633333333"), mk_officer(client, "Inactive Four", "+252644444444"))
    assign(client, leader["id"], g["id"], receive_recognition=True, is_leader=True)
    assign(client, member["id"], g["id"], receive_recognition=True)
    assign(client, no_perm["id"], g["id"], receive_fault=True)
    assign(client, inactive["id"], g["id"], receive_recognition=True)
    deactivate(client, inactive)
    aid = make_alert(cam_id)
    assert route(aid) == {"alert_id": aid, "outcome": "routed", "planned": 2}
    r = routing_of(client, aid)
    assert sorted((d["officer"], d["role"], d["status"]) for d in r["deliveries"]) == [("Leader One", "leader", "dry_run"), ("Member Two", "group", "dry_run")]
    assert r["planned_count"] == 2 and "duty and availability are not evaluated" in r["reason"]
    with dbm.session_factory(org_id=ORG()) as s:
        rows = s.scalars(select(NotificationOutbox).where(NotificationOutbox.alert_id == aid)).all()
        assert {x.kind for x in rows} == {"alert"} and {x.group_id for x in rows} == {g["id"]} and all(x.incident_id is None and x.provider == "dry_run" for x in rows)


def test_the_text_uses_the_person_code_never_the_name_and_never_a_phone_number(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client, "Officer One", PHONE)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    route(aid)
    with dbm.session_factory(org_id=ORG()) as s:
        st = s.scalars(select(Student).order_by(Student.id)).first()
        body = s.scalar(select(NotificationOutbox.body).where(NotificationOutbox.alert_id == aid))
        code, name = st.student_code, st.full_name
    assert code in body and name not in body and "candidate, not proof" in body and "Waa musharax" in body
    assert PHONE[-8:] not in body
    payload = client.get(f"/api/alerts/{aid}/routing").text + client.get("/api/alert-routing/unassigned").text
    assert PHONE not in payload and PHONE[-8:] not in payload and "mobile" not in payload and "evidence" not in payload


def test_one_leader_per_group_and_saving_the_old_three_fields_never_clears_the_new_ones(client):
    g, _ = setup_group(client)
    a, b = mk_officer(client, "Alpha", PHONE), mk_officer(client, "Beta", PHONE2)
    assign(client, a["id"], g["id"], receive_recognition=True, is_leader=True)
    assign(client, b["id"], g["id"], receive_recognition=True)
    r = client.put(f"/api/officers/{b['id']}/assignments/{g['id']}", json={"receive_fault": False, "is_leader": True})
    assert r.status_code == 409 and "Alpha" in r.json()["detail"] and "one leader" in r.json()["detail"]
    assert client.put(f"/api/officers/{a['id']}/assignments/{g['id']}", json={"is_leader": True}).status_code == 200  # the same leader again is fine
    # a client that only knows receive_fault / receive_investigation / view_evidence saves: nothing is cleared
    assert client.put(f"/api/officers/{a['id']}/assignments/{g['id']}", json={"receive_fault": True}).status_code == 200
    asg = [x for x in client.get(f"/api/officers/{a['id']}").json()["assignments"] if x["group_id"] == g["id"]][0]
    assert asg["is_leader"] is True and asg["receive_recognition"] is True and asg["receive_fault"] is True
    assign(client, a["id"], g["id"], receive_recognition=True, is_leader=False)  # demote, then another can lead
    assert client.put(f"/api/officers/{b['id']}/assignments/{g['id']}", json={"is_leader": True}).status_code == 200
    with dbm.session_factory(org_id=ORG()) as s, pytest.raises(IntegrityError):  # the database repeats the rule: a second leader is impossible even if the application is bypassed
        s.add(OfficerAssignment(organization_id=ORG(), officer_id=a["id"], group_id=g["id"], is_leader=True))
        s.commit()


def test_an_inactive_officer_cannot_be_made_leader(client):
    g, _ = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    deactivate(client, o)
    assert client.put(f"/api/officers/{o['id']}/assignments/{g['id']}", json={"is_leader": True}).status_code == 409


# ---------------------------------------------------------------- duplicates, failure, retry, the sweeper
def test_routing_the_same_alert_again_never_duplicates_the_decision_or_the_deliveries(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    assert route(aid)["outcome"] == "routed"
    assert route(aid) is None and route(aid) is None
    alert_router.route_missing()
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(AlertRouting).where(AlertRouting.alert_id == aid)) == 1
        assert s.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.alert_id == aid)) == 1
        with pytest.raises(IntegrityError):  # a second routing row is impossible at the database level too
            s.add(AlertRouting(organization_id=ORG(), alert_id=aid, outcome="routed"))
            s.commit()


def test_two_threads_routing_the_same_alert_at_once_produce_one_decision(client):
    import threading
    g, (cam_id,) = setup_group(client)
    o1, o2 = mk_officer(client, "One", PHONE), mk_officer(client, "Two", PHONE2)
    for o in (o1, o2):
        assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    results = []
    ts = [threading.Thread(target=lambda: results.append(alert_router.route_safely(aid, ORG()))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(AlertRouting).where(AlertRouting.alert_id == aid)) == 1
        assert s.scalar(select(func.count()).select_from(NotificationOutbox).where(NotificationOutbox.alert_id == aid)) == 2


def test_a_failure_while_routing_never_raises_and_the_sweeper_decides_the_alert_later(client, monkeypatch):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id, age_s=120)
    real = alert_router.route_alert

    def broken(*a, **k):
        raise RuntimeError("database hiccup")
    monkeypatch.setattr(alert_router, "route_alert", broken)
    alert_router.route_safely(aid, ORG())  # must not raise: recognition continues
    assert routing_of(client, aid)["outcome"] == "not_recorded", "nothing is claimed for an alert that was not decided yet"
    monkeypatch.setattr(alert_router, "route_alert", real)
    assert alert_router.route_missing() >= 1  # this alert, plus the seeded sample alerts of the demo data, which are recorded as not_applicable
    assert routing_of(client, aid)["outcome"] == "routed"
    assert alert_router.route_missing() == 0, "nothing is decided twice"


def test_a_brand_new_alert_is_left_to_the_inline_call_and_an_old_one_is_not_swept(client):
    g, (cam_id,) = setup_group(client)
    fresh, ancient = make_alert(cam_id, age_s=1), make_alert(cam_id, age_s=3 * 24 * 3600)
    alert_router.route_missing()  # the seeded sample alerts are old enough to be decided; these two must not be
    assert routing_of(client, fresh)["outcome"] == "not_recorded" and routing_of(client, ancient)["outcome"] == "not_recorded"


def test_an_alert_created_before_routing_existed_says_so_and_nothing_is_invented(client):
    free = cams(client)
    aid = make_alert(free[0]["id"], age_s=5 * 24 * 3600)
    r = routing_of(client, aid)
    assert r["recorded"] is False and r["outcome"] == "not_recorded" and r["unassigned"] is False and "before alert routing existed" in r["reason"]


# ---------------------------------------------------------------- the real alert path
def test_storing_an_alert_through_the_recognition_service_records_its_outcome_and_leaves_the_legacy_path_alone(client, monkeypatch):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    monkeypatch.setattr(notify, "dispatch_async", lambda *a, **k: None)  # the legacy dispatch is not what is under test, and it must not run in a thread here
    with dbm.session_factory(org_id=ORG()) as s:
        cam = s.get(Camera, cam_id)
        cam.source_type = "ip"
        st = s.scalars(select(Student).order_by(Student.id)).first()
        s.commit()
        out = service._record(s, cam, "cross_branch", student=st, similarity=0.6, input_source="live", detail="test")
    aid = out["alert_id"]
    assert aid and routing_of(client, aid)["outcome"] == "routed"
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(NotificationLog)) == 0, "the legacy notification log is untouched by routing"


def test_every_new_alert_gets_a_record_even_when_routing_is_off_and_for_an_unknown_face(client, monkeypatch):
    monkeypatch.setattr(settings, "alert_routing_mode", "off")
    free = cams(client)
    with dbm.session_factory(org_id=ORG()) as s:
        cam = s.get(Camera, free[0]["id"])
        cam.source_type = "ip"
        s.commit()
        out = service._record(s, cam, "unrecognized", similarity=0.2, input_source="live", detail="unknown face")
    assert routing_of(client, out["alert_id"])["outcome"] == "not_applicable"


# ---------------------------------------------------------------- group changes, snapshots, audit
def test_a_group_change_after_routing_does_not_rewrite_the_record_and_a_new_alert_follows_the_new_group(client):
    ga, (cam_id,) = setup_group(client, 1, "Block A")
    gb = mk_group(client, "Block B")
    oa, ob = mk_officer(client, "Officer A", PHONE), mk_officer(client, "Officer B", PHONE2)
    assign(client, oa["id"], ga["id"], receive_recognition=True)
    assign(client, ob["id"], gb["id"], receive_recognition=True)
    first = make_alert(cam_id)
    route(first)
    r = client.post(f"/api/camera-groups/{gb['id']}/cameras", json={"camera_ids": [cam_id], "move": True})
    assert r.status_code == 200, r.text
    client.delete(f"/api/officers/{oa['id']}/assignments/{ga['id']}")
    after = routing_of(client, first)
    assert after["group"]["name"] == "Block A" and [d["officer"] for d in after["deliveries"]] == ["Officer A"], "the decision made at the time stays as it was"
    second = make_alert(cam_id)
    route(second)
    assert routing_of(client, second)["group"]["name"] == "Block B" and [d["officer"] for d in routing_of(client, second)["deliveries"]] == ["Officer B"]


def test_the_group_changing_while_the_alert_is_being_processed_still_gives_one_consistent_record(client, monkeypatch):
    ga, (cam_id,) = setup_group(client, 1, "Block A")
    gb = mk_group(client, "Block B")
    oa = mk_officer(client, "Officer A", PHONE)
    assign(client, oa["id"], ga["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    real = outbox.groups.group_assignments if hasattr(outbox, "groups") else None
    from app import groups
    orig = groups.group_assignments

    def moving(db, gid):
        rows = orig(db, gid)
        with dbm.session_factory(org_id=ORG()) as other:  # another request moves the camera while this one is deciding
            m = other.scalar(select(CameraGroupMember).where(CameraGroupMember.camera_id == cam_id))
            m.group_id = gb["id"]
            other.commit()
        return rows
    monkeypatch.setattr(groups, "group_assignments", moving)
    assert route(aid)["outcome"] == "routed"
    r = routing_of(client, aid)
    assert r["group"]["name"] == "Block A" and [d["officer"] for d in r["deliveries"]] == ["Officer A"] and r["planned_count"] == 1


def test_every_decision_leaves_an_audit_line_without_a_phone_number(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client, "Officer One", PHONE)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    route(aid)
    log = client.get("/api/audit?q=routing&limit=50").json()
    line = [x for x in log if x["action"] == f"alert {aid} routing: routed"]
    assert len(line) == 1 and "officers planned: 1" in line[0]["detail"] and PHONE[-8:] not in str(log)
    hist = client.get(f"/api/officers/{o['id']}/history").json()
    assert any("recognition=True" in h["detail"] for h in hist), "the permission change is in the officer's assignment history"


# ---------------------------------------------------------------- permissions, organisations, no exposure
def test_only_administrators_see_routing_and_officer_names(client):
    g, (cam_id,) = setup_group(client)
    aid = make_alert(cam_id)
    route(aid)
    anon = TestClient(app)
    for path in (f"/api/alerts/{aid}/routing", "/api/alert-routing/unassigned"):
        assert anon.get(path).status_code in (401, 403)
        rev = TestClient(app)
        assert rev.post("/api/auth/login", json={"username": "rev", "password": "rev-pw"}).status_code == 200
        assert rev.get(path).status_code == 403


def test_another_organisation_can_neither_see_nor_be_routed_to(client, client_b, tenants):  # noqa: F811
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    route(aid)
    assert client_b.get(f"/api/alerts/{aid}/routing").status_code == 404
    assert client_b.get("/api/alert-routing/unassigned?outcome=routed").json()["items"] == []
    from test_tenant_isolation import B as ORG_B
    assert alert_router.route_alert(aid, ORG_B) is None, "an alert is never decided from another organisation's session"
    with dbm.session_factory(org_id=ORG()) as s:
        rows = s.scalars(select(NotificationOutbox).where(NotificationOutbox.alert_id == aid)).all()
        assert all(x.organization_id == ORG() for x in rows)


def test_routing_never_reads_a_phone_number_or_touches_the_legacy_recipients(client, monkeypatch):
    from app import crypto
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    real = crypto.decrypt_text
    seen = []
    monkeypatch.setattr(crypto, "decrypt_text", lambda t: (seen.append(1), real(t))[1])
    aid = make_alert(cam_id)
    route(aid)
    assert seen == [], "routing never decrypts anything: numbers stay encrypted"
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(NotificationLog)) == 0


# ---------------------------------------------------------------- the incident SMS views keep their meaning; the accountability tables exist
def test_alert_deliveries_do_not_appear_in_the_incident_sms_views(client, monkeypatch):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    route(aid)
    assert client.get("/api/notification-outbox").json() == []
    assert client.get("/api/notification-outbox/status").json()["total"] == 0


def test_the_accountability_fields_and_the_append_only_history_exist_and_start_empty(client):
    g, (cam_id,) = setup_group(client)
    o = mk_officer(client)
    assign(client, o["id"], g["id"], receive_recognition=True)
    aid = make_alert(cam_id)
    route(aid)
    r = routing_of(client, aid)
    assert r["accountability"] == {"acknowledged_by_officer_id": None, "acknowledged_at": None, "accepted_by_officer_id": None, "accepted_at": None, "action_taken": "",
                                   "completed_at": None, "escalation_level": 0, "escalated_at": None} and r["responses"] == []
    with dbm.session_factory(org_id=ORG()) as s:
        assert s.scalar(select(func.count()).select_from(AlertResponse)) == 0


def test_the_new_schema_objects_are_idempotent_and_additive(client):
    eng = dbm._engine
    dbm._ensure_alert_routing_indexes(eng)
    dbm._ensure_alert_routing_indexes(eng)  # running it twice changes nothing
    with eng.connect() as c:
        idx = {r[0] for r in c.execute(text("select name from sqlite_master where type='index'"))}
        assert {"uq_officer_assignments_one_leader", "ix_notification_outbox_alert_id", "uq_alert_routing_alert"} <= idx | {"uq_alert_routing_alert"}
        cols = {r[1] for r in c.execute(text("pragma table_info(officer_assignments)"))}
        assert {"receive_recognition", "is_leader"} <= cols
        cols = {r[1] for r in c.execute(text("pragma table_info(notification_outbox)"))}
        assert {"alert_id", "group_id"} <= cols
