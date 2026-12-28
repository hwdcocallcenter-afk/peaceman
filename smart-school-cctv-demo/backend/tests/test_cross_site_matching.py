"""Cross-site matching: an eligible, enrolled person is recognised at any camera of their own organisation; a match at another site is a
cross-site WARNING for review (never a silent 'normal'), and only identified registered people raise alerts. Also covers the skipped-person
explanation, the recorded-video path, and strict tenant isolation on the LIVE worker path.

Uses generated/fixture photos and the real analyser; no threshold is changed. Each test runs on its own temporary database.
"""
import numpy as np
from sqlalchemy import func, select

from app import db as dbm
from app import face, live, service, videoanalysis
from app.config import settings
from app.db import Alert, Branch, Camera, Event, FaceTemplate, Organization, Student
from test_live import branch_id, camera, enroll, recognize, update
from test_video_investigation import photos  # noqa: F401  (a face large enough to pass the quality gates)


def alerts_count():
    with dbm.session_factory(system=True) as s:
        return s.scalar(select(func.count(Alert.id)))


def student_row(code):
    with dbm.session_factory(system=True) as s:
        return s.scalar(select(Student).where(Student.student_code == code))


def set_consent(code, status):
    with dbm.session_factory(system=True) as s:
        st = s.scalar(select(Student).where(Student.student_code == code))
        st.consent_status = status
        s.commit()


# ---------------------------------------------------------------- cross-site matching
def test_a_person_registered_at_one_site_is_recognised_at_another_as_a_cross_site_warning(client, lena):
    enroll(client, "DEMO-1001", lena)
    update(client, "DEMO-1001", applicable_branch_ids=[branch_id(client, "Riverside Campus")])
    res = recognize(client, camera(client, "CAM-02"), lena)  # CAM-02 is at Hillcrest
    assert res["outcome"] == "cross_branch" and res["event"]["student"]["student_code"] == "DEMO-1001"
    assert res["event"]["registered_branch"]["name"] == "Riverside Campus" and res["event"]["observed_branch"]["name"] == "Hillcrest Campus"
    assert res["alert_id"] is not None  # a cross-site match is reviewed by a person


def test_the_site_list_no_longer_decides_where_a_person_is_matched(client, lena):
    enroll(client, "DEMO-1001", lena)
    assert recognize(client, camera(client, "CAM-01"), lena)["outcome"] == "normal"  # no list: same site
    update(client, "DEMO-1001", applicable_branch_ids=[branch_id(client, "Lakeview Campus")])
    for code in ("CAM-01", "CAM-02", "CAM-03", "CAM-04"):  # every site, including ones not on the list
        res = recognize(client, camera(client, code), lena)
        assert res["outcome"] in ("normal", "cross_branch") and res["event"]["student"]["student_code"] == "DEMO-1001", code


# ---------------------------------------------------------------- alert eligibility
def test_an_unknown_face_at_any_site_raises_no_alert(client, lena, messi):
    enroll(client, "DEMO-1001", lena)
    before = alerts_count()
    for code in ("CAM-01", "CAM-02"):
        res = recognize(client, camera(client, code), messi)  # someone who is NOT enrolled
        assert res["outcome"] in ("unrecognized", "rejected") and res.get("event") is None or res["event"]["student"] is None
    assert alerts_count() == before  # no alert, no email, no SMS for an unknown face


def test_a_withdrawn_consent_is_not_matched_even_across_sites(client, lena):
    enroll(client, "DEMO-1001", lena)
    set_consent("DEMO-1001", "withdrawn")
    res = recognize(client, camera(client, "CAM-02"), lena)
    assert res["outcome"] == "unrecognized" and res["event"]["student"] is None
    assert res["diagnostics"]["skipped_records"] == {"Consent withdrawn": 1}


def test_the_skipped_person_explanation_says_no_one_was_compared(client, lena):
    enroll(client, "DEMO-1001", lena)
    set_consent("DEMO-1001", "withdrawn")
    res = recognize(client, camera(client, "CAM-02"), lena)
    assert res["diagnostics"]["eligible_templates"] == 0 and res["diagnostics"]["enrolled_templates"] == 1
    assert "no eligible enrolled person" in res["event"]["detail"].lower()  # the stored reason, not a guess about the face


# ---------------------------------------------------------------- history shows camera, site and time
def test_the_alert_history_carries_camera_site_and_time_of_the_cross_site_match(client, lena):
    enroll(client, "DEMO-1001", lena)
    res = recognize(client, camera(client, "CAM-02"), lena)
    alert = next(a for a in client.get("/api/alerts").json() if a["id"] == res["alert_id"])
    ev = alert["event"]
    assert ev["camera"]["code"] == "CAM-02" and ev["observed_branch"]["name"] == "Hillcrest Campus"
    assert ev["ts"] and ev["student"]["student_code"] == "DEMO-1001" and ev["registered_branch"]["name"] == "Riverside Campus"


# ---------------------------------------------------------------- recorded video follows the same policy
def test_recorded_video_matches_the_same_people_as_live_at_any_site(client, lena):
    enroll(client, "DEMO-1001", lena)
    update(client, "DEMO-1001", applicable_branch_ids=[branch_id(client, "Riverside Campus")])
    with dbm.session_factory(org_id=1) as db:
        for name in ("Hillcrest Campus", "Lakeview Campus", "Riverside Campus"):
            got = videoanalysis.eligible_templates(db, branch_id(client, name))
            assert len(got) == 1, name  # the person is compared at every site, as live recognition does


# ---------------------------------------------------------------- strict tenant isolation
def _decode(data):
    import cv2
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def _fresh_org_b_person(messi_frame):
    """Organisation B with its own enrolled person (a different face), created directly so the test does not depend on other fixtures."""
    eng = face.get_engine()
    vec = eng.analyze_all(messi_frame)[0].feature
    with dbm.session_factory(system=True) as s:
        if s.get(Organization, 2) is None:
            s.add(Organization(id=2, name="Other org"))
            s.flush()
        br = Branch(name="B-Site", city="B-City", organization_id=2)
        s.add(br)
        s.flush()
        st = Student(student_code="B-ONLY", full_name="Organisation B only", branch_id=br.id, consent_status="granted", review_status="approved",
                     status="active", organization_id=2)
        s.add(st)
        s.flush()
        s.add(FaceTemplate(student_id=st.id, embedding=service.crypto.encrypt(face.to_bytes(vec)), organization_id=2))
        s.commit()


def test_the_live_worker_never_matches_a_person_of_another_organisation(client, lena, photos):
    """Organisation A's camera sees the face of a person who is enrolled ONLY in organisation B: no match, no event for B's person.
    The positive control in the same test proves the live path still recognises organisation A's own enrolled people."""
    enroll(client, "DEMO-1001", lena)  # organisation A's own person
    b_face = photos["messi"][0]  # a face large enough to pass the quality gates (the usable size used by the other tests)
    _fresh_org_b_person(b_face)
    cam_id = camera(client, "CAM-01")["id"]
    w = live.Worker(cam_id, "ip", "rtsp://fake/x")
    with dbm.session_factory(system=True) as s:  # a network camera that is connected (the live worker only handles connected sources)
        s.get(Camera, cam_id).source_type = "ip"
        s.get(Camera, cam_id).status = "online"
        s.commit()
    assert face.get_engine().analyze_all(b_face)[0].ok, "the probe face must pass the quality gates, or the test proves nothing"
    w._process(b_face)  # a face that only organisation B has enrolled
    with dbm.session_factory(system=True) as s:
        b = s.scalar(select(Student).where(Student.student_code == "B-ONLY"))
        assert s.scalar(select(func.count(Event.id)).where(Event.student_id == b.id)) == 0, "organisation B's person was matched in organisation A"
    w._process(_decode(lena))  # organisation A's own person is still recognised by the live path (control)
    with dbm.session_factory(system=True) as s:
        a = s.scalar(select(Student).where(Student.student_code == "DEMO-1001"))
        assert s.scalar(select(func.count(Event.id)).where(Event.student_id == a.id)) >= 1


def test_recorded_video_only_compares_people_of_its_own_organisation(client, lena, photos):
    enroll(client, "DEMO-1001", lena)
    _fresh_org_b_person(photos["messi"][0])
    with dbm.session_factory(org_id=1) as db:
        ids = {sid for sid, _ in videoanalysis.eligible_templates(db, branch_id(client, "Riverside Campus"))}
        a_id = student_row("DEMO-1001").id
    assert ids == {a_id}, "a recorded video of organisation A compared someone from organisation B"
