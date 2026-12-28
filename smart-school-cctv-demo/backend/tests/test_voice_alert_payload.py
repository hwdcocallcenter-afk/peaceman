"""The data behind a spoken alert: the person's name and id come from the matched registered-person record, never from anywhere else."""
from app import db as dbm
from test_somali_alerts_and_snapshots import alert_of, cam, enroll, live, rename, student  # noqa: F401
from test_tenant_isolation import client_b, tenants  # noqa: F401


def test_each_registered_person_produces_their_own_name_and_record_id(client, lena, messi, relaxed_gates):
    rename(client, "DEMO-1001", "Fatima Nur Warsame")
    rename(client, "DEMO-1002", "Abdirahman Yusuf Hersi")
    enroll(client, "DEMO-1001", lena)
    enroll(client, "DEMO-1002", messi)
    a = live(client, "CAM-02", lena)
    b = live(client, "CAM-02", messi)
    for res, code, name in ((a, "DEMO-1001", "Fatima Nur Warsame"), (b, "DEMO-1002", "Abdirahman Yusuf Hersi")):
        rec = student(client, code)
        st = res["event"]["student"]
        assert st["id"] == rec["id"] and st["student_code"] == code and st["full_name"] == name, st
        alert = alert_of(client, res)
        assert alert["event"]["student"]["id"] == rec["id"] and alert["event"]["student"]["full_name"] == name
        assert res["event"]["camera"]["code"] == "CAM-02" and "district_verified" in res["event"]["camera"]
    assert a["event"]["student"]["id"] != b["event"]["student"]["id"]


def test_a_renamed_person_is_announced_with_the_new_registered_name(client, lena):
    enroll(client, "DEMO-1001", lena)
    rename(client, "DEMO-1001", "Xaawo Nuur")
    res = live(client, "CAM-02", lena)
    assert res["event"]["student"]["full_name"] == "Xaawo Nuur"


def test_an_unknown_face_carries_no_person_and_raises_no_alert(client, lena, messi, relaxed_gates):
    enroll(client, "DEMO-1001", lena)                      # only Lena is registered
    res = live(client, "CAM-02", messi)                    # someone else entirely
    assert res.get("alert_id") in (None, 0)
    assert res.get("event") is None or res["event"].get("student") is None


def test_a_person_of_another_organization_is_never_in_this_organizations_alerts(client, client_b, tenants, lena):  # noqa: F811
    enroll(client, "DEMO-1001", lena)
    res = live(client, "CAM-02", lena)
    names = {a["event"]["student"]["full_name"] for a in client.get("/api/alerts").json() if a["event"]["student"]}
    other = {s["full_name"] for s in client_b.get("/api/students").json()}
    assert res["event"]["student"]["full_name"] in names
    assert names.isdisjoint(other)
