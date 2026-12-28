"""Hormuud SMS adapter (Phase 2b-2), tested ONLY against recorded fixtures built from Hormuud's public documentation (docs/HORMUUD_SMS_CONTRACT.md, tests/fixtures/hormuud).
No connection is ever opened (the global test guard would stop it), there are no credentials or real numbers here, and nothing is sent."""
import base64
import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from sqlalchemy import select

from app import notify, outbox
from app import db as dbm
from app import smshormuud as hm
from app import smsprovider as sp
from app.config import settings
from app.db import AuditLog, NotificationOutbox, Officer
from test_health_incidents import STEP, nrig, outage  # noqa: F401
from test_incident_sms_outbox import NUMBERS, audit_texts, play, rows, synthetic, w  # noqa: F401
from test_incident_sms_providers import resume, yard_fault

FIX = Path(__file__).parent / "fixtures" / "hormuud"
USER, PASSWORD, SENDER = "api-user@example.test", "p@ss w0rd&=%+", "TESTSENDER"
BEARER = {"INCIDENT_SMS_HORMUUD_AUTH": "bearer", "INCIDENT_SMS_HORMUUD_USERNAME": USER, "INCIDENT_SMS_HORMUUD_PASSWORD": PASSWORD, "INCIDENT_SMS_HORMUUD_SENDER_ID": SENDER}
BASIC = {**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": "basic"}
MID = "00000000-0000-0000-0000-000000000001"
ROOT = "https://smsapi.hormuud.com/"


def fx(name: str) -> bytes:
    return (FIX / name).read_bytes()


class FixtureTransport:
    """Answers each request from a recorded fixture (or raises what it is told to) and RECORDS every request, so a test can check it is exactly what the documentation describes."""

    def __init__(self, routes: dict):
        self.routes = {k: list(v) if isinstance(v, list) else [v] for k, v in routes.items()}
        self.requests: list[sp.HttpRequest] = []

    def __call__(self, req: sp.HttpRequest) -> sp.HttpResponse:
        self.requests.append(req)
        path = req.url.replace(ROOT, "")
        queue = self.routes.get(path)
        if not queue:
            raise AssertionError(f"unexpected request to {path}")
        step = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return step(req)
        status, body = step
        return sp.HttpResponse(status, {}, body)

    def paths(self):
        return [r.url.replace(ROOT, "") for r in self.requests]


def provider(env=BEARER, **routes):
    base = {"token": (200, fx("token_response.json")), "api/SendSMS": (200, fx("send_success.json")), "api/sms/Send": (200, fx("send_success.json")),
            "api/GetDelivery": (200, fx("delivery_response.json"))}
    base.update(routes)
    t = FixtureTransport(base)
    return hm.HormuudProvider(env, transport=t), t


# ================================================================ the fixtures themselves
DOCUMENTED = {"token": {"access_token"},
              "send": {"ResponseCode", "ResponseMessage", "Data"}, "send.Data": {"MessageID", "Description", "DeliveryCallBack", "Details"},
              "send.Details": {"TextLength", "TotalCharacters", "TotalSMS", "IsGMS7Bit", "ContainsUnicode", "IsMultipart", "ExtensionSet", "UnicodeSet", "MessageParts"},
              "error": {"ResponseCode", "ResponseMessage"},
              "dlr": {"ResponseCode", "ResponseMessage", "Data"}, "dlr.Data": {"MessageID", "SMSCID", "Org", "Dest", "Status"}}


def test_the_recorded_fixtures_contain_only_documented_fields():
    t = json.loads(fx("token_response.json"))
    assert set(t) <= DOCUMENTED["token"]
    s = json.loads(fx("send_success.json"))
    assert set(s) <= DOCUMENTED["send"] and set(s["Data"]) <= DOCUMENTED["send.Data"] and set(s["Data"]["Details"]) <= DOCUMENTED["send.Details"]
    for code in ("201", "203", "204", "205", "206", "207", "500"):
        e = json.loads(fx(f"send_code_{code}.json"))
        assert set(e) <= DOCUMENTED["error"] and e["ResponseCode"] == code and e["ResponseMessage"] == hm.CODES[code]
    d = json.loads(fx("delivery_response.json"))
    assert set(d) <= DOCUMENTED["dlr"] and set(d["Data"]) <= DOCUMENTED["dlr.Data"]
    assert d["Data"]["Status"] == "UNVERIFIED-STATUS-VALUE"  # the real values are not documented, so the fixture does not pretend
    assert (FIX / "README.md").read_text(encoding="utf-8").count("NOT DOCUMENTED") >= 1 and "invented on purpose" in (FIX / "README.md").read_text(encoding="utf-8")


def test_the_documented_codes_are_exactly_the_documented_ones():
    assert hm.CODES == {"200": "SUCCESS", "201": "Authentication Failed", "203": "Invalid Sender ID", "204": "Zero Balance (Prepaid Account)",
                        "205": "Insufficient Balance (Prepaid Account)", "206": "The allowed message parts are exceeded", "207": "Wrong mobile number", "500": "Unknown Error"}
    assert hm.ACCOUNT_LEVEL | hm.MESSAGE_LEVEL | {"200", "500"} == set(hm.CODES)  # every documented code has a decision, and nothing else does
    assert hm.STATUS_VOCABULARY == {}  # the delivery status values are NOT documented: nothing is mapped


# ================================================================ interface and configuration
def test_the_adapter_honours_the_interface():
    p, _ = provider()
    assert p.name == "hormuud" and isinstance(p.capabilities, sp.Capabilities) and p.capabilities.supports_idempotency is False and p.capabilities.needs_sender_id is True
    assert all(n.startswith("INCIDENT_SMS_") for n in p.required_env + p.optional_env)
    assert not any("TWILIO" in n or n == "SMS_PROVIDER" for n in p.required_env + p.optional_env)
    res = p.send("+252611000004", "hello", "key-1")
    assert isinstance(res, sp.SendResult) and res.status == "sent"
    assert isinstance(p.fetch_status(MID), sp.StatusResult)
    assert "api-user" not in repr(p) and PASSWORD not in repr(p) and repr(p) == "<HormuudProvider hormuud>"


def test_configuration_problems_name_variables_never_values():
    p, _ = provider()
    assert p.validate_config(BEARER) == [] and p.validate_config(BASIC) == []
    missing = p.validate_config({})
    assert [m.split(" ")[0] for m in missing] == list(p.required_env)
    bad = p.validate_config({**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": "token"})
    assert bad == ["INCIDENT_SMS_HORMUUD_AUTH must be bearer or basic"]
    assert p.validate_config({**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": ""})[0] == "INCIDENT_SMS_HORMUUD_AUTH is not set"
    assert any("SENDER_ID" in x for x in p.validate_config({**BEARER, "INCIDENT_SMS_HORMUUD_SENDER_ID": " SENDER\n"}))
    dump = json.dumps(p.validate_config({**BEARER, "INCIDENT_SMS_HORMUUD_USERNAME": ""}))
    assert PASSWORD not in dump and USER not in dump
    nowhere = hm.HormuudProvider(BEARER)  # no transport installed, as in this version
    assert any("no network transport" in x for x in nowhere.validate_config(BEARER))
    with pytest.raises(sp.ProviderError, match="no network transport"):
        nowhere.transport(sp.HttpRequest("POST", ROOT + "token", {}, b"", 1))


def test_this_version_cannot_reach_hormuud_and_says_so_through_the_configuration_check(monkeypatch):
    assert "hormuud" in sp._REGISTRY and sp._REGISTRY["hormuud"][1] is False  # a real (not test-only) provider, in the production registry
    assert sp.available("hormuud") is False  # which cannot be built while the tests run
    for k, v in BEARER.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud")
    monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and r.can_send_real is False and any("under the test runner" in p for p in r.problems)
    # and outside the tests the missing transport would still hold it back
    monkeypatch.setattr(sp, "testing", lambda: False)
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("no network transport" in p for p in r.problems) and PASSWORD not in json.dumps(r.public())


# ================================================================ authentication: exactly one method, never mixed
def test_bearer_gets_a_token_before_every_send_and_uses_only_the_documented_request_shapes():
    p, t = provider()
    res = p.send("+252611000004", "Camera down", "42:down:7")
    assert t.paths() == ["token", "api/SendSMS"] and res.status == "sent"
    tok, send = t.requests
    assert (tok.method, tok.url, tok.headers) == ("POST", ROOT + "token", {"Content-Type": "application/x-www-form-urlencoded"})
    assert parse_qs(tok.body.decode("ascii")) == {"grant_type": ["password"], "username": [USER], "password": [PASSWORD]}  # special characters survive URL-encoding
    assert b"p@ss w0rd" not in tok.body  # the raw password is never in the body, only its encoded form
    assert (send.method, send.url) == ("POST", ROOT + "api/SendSMS")
    assert send.headers["Authorization"] == "Bearer TOKEN-PLACEHOLDER" and send.headers["Content-Type"] == "application/json" and "Basic" not in json.dumps(send.headers)
    assert json.loads(send.body) == {"refid": "42:down:7", "mobile": "611000004", "message": "Camera down", "senderid": SENDER, "mType": -1, "eType": -1, "validity": 0, "delivery": 0, "UDH": ""}
    p.send("+252611000004", "again", "k2")
    assert t.paths() == ["token", "api/SendSMS", "token", "api/SendSMS"]  # the token lifetime is NOT STATED: none is kept or reused


def test_basic_sends_one_request_with_a_basic_header_and_never_asks_for_a_token():
    p, t = provider(BASIC)
    res = p.send("+252611000004", "Camera down", "42:down:7")
    assert t.paths() == ["api/sms/Send"] and res.status == "sent"
    (req,) = t.requests
    assert req.headers["Authorization"] == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode() and "Bearer" not in req.headers["Authorization"]
    assert json.loads(req.body)["mobile"] == "611000004" and set(json.loads(req.body)) == {"refid", "mobile", "message", "senderid", "mType", "eType", "validity", "delivery", "UDH"}


def test_the_two_methods_are_never_combined_and_an_unset_method_sends_nothing():
    for env, endpoint, other in ((BEARER, "api/SendSMS", "api/sms/Send"), (BASIC, "api/sms/Send", "api/SendSMS")):
        p, t = provider(env, **{endpoint: (200, fx("send_code_201.json"))})
        res = p.send("+252611000004", "x", "k")
        assert res.status == "rejected" and other not in t.paths()  # a refusal never leads to trying the other method
        assert [r.headers.get("Authorization", "").split(" ")[0] for r in t.requests if "token" not in r.url] == ["Bearer" if env is BEARER else "Basic"]
    for unset in ("", "token", "digest"):
        p, t = provider({**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": unset})
        with pytest.raises(sp.ProviderError, match="not configured"):
            p.send("+252611000004", "x", "k")
        assert t.requests == []


# ================================================================ send responses
def test_a_documented_success_is_accepted_and_the_message_id_is_kept():
    p, _ = provider()
    r = p.send("+252611000004", "x", "k")
    assert (r.status, r.provider_id, r.provider_status) == ("sent", MID, "200") and "TotalSMS=3" in r.detail and r.segments_billed == 0  # TotalSMS is not claimed to be "billed"
    assert "252611000004" not in r.detail and "611000004" not in r.detail


@pytest.mark.parametrize("code,status,account", [("201", "rejected", True), ("203", "rejected", True), ("204", "rejected", True), ("205", "rejected", True),
                                                   ("206", "rejected", False), ("207", "rejected", False), ("500", "unknown", False)])
def test_each_documented_code_is_interpreted_by_its_documented_meaning(code, status, account):
    p, _ = provider(**{"api/SendSMS": (200, fx(f"send_code_{code}.json"))})
    r = p.send("+252611000004", "x", "k")
    assert r.status == status and r.provider_level is account and r.error_code == code and hm.CODES[code] in r.detail
    if code == "500":
        assert "may or may not have been accepted" in r.detail  # never treated as a clean failure: it must not be re-sent


def test_the_http_status_is_not_interpreted_only_the_documented_body_is():
    for http in (200, 400, 401, 500, 503):
        p, _ = provider(**{"api/SendSMS": (http, fx("send_code_207.json"))})
        assert p.send("+252611000004", "x", "k").error_code == "207"  # the documentation gives no HTTP status codes
        ok, _ = provider(**{"api/SendSMS": (http, fx("send_success.json"))})
        assert ok.send("+252611000004", "x", "k").status == "sent"


@pytest.mark.parametrize("body", [fx("synthetic_negative/send_code_undocumented.json"), fx("synthetic_negative/send_200_without_messageid.json"),
                                  fx("synthetic_negative/not_json.txt"), b"", b"[]", b'{"ResponseCode": 200}', b'{"ResponseCode": "200", "Data": {"MessageID": ""}}'])
def test_anything_undocumented_is_unknown_and_so_never_resent(body):
    p, _ = provider(**{"api/SendSMS": (200, body)})
    r = p.send("+252611000004", "x", "k")
    assert r.status == "unknown" and r.provider_id == "" and not r.provider_level


def test_a_missing_token_is_a_retryable_account_level_failure_and_nothing_is_sent():
    for answer in ((200, fx("synthetic_negative/token_without_access_token.json")), (400, fx("synthetic_negative/not_json.txt")), (200, b"{}"), (200, b'{"access_token": ""}'),
                   RuntimeError(f"boom {PASSWORD}"), TimeoutError()):
        p, t = provider(token=answer)
        r = p.send("+252611000004", "x", "k")
        assert (r.status, r.provider_level, r.error_code) == ("retry", True, "token") and t.paths() == ["token"]  # the message endpoint was never called: a retry cannot duplicate
        assert PASSWORD not in r.detail and USER not in r.detail and "boom" not in r.detail


def test_a_failure_on_the_send_request_itself_is_an_unclear_outcome_and_leaks_nothing():
    p, t = provider(**{"api/SendSMS": TimeoutError(f"read timed out {PASSWORD} TOKEN-PLACEHOLDER")})
    with pytest.raises(sp.ProviderError) as e:
        p.send("+252611000004", "x", "k")
    assert str(e.value) == "POSSIBLY_SENT: transport error (timeout); the message may have reached the provider" and e.value.delivery_state == "POSSIBLY_SENT"
    assert PASSWORD not in str(e.value) and "TOKEN" not in str(e.value) and e.value.__cause__ is None
    assert t.paths() == ["token", "api/SendSMS"]  # sent once, never retried by the adapter


# ================================================================ destination and fixed fields
def test_only_the_documented_number_form_is_sent():
    p, t = provider()
    for good in ("+252611000004", "+252 61 100 0004", "00252-611-000004"):
        assert p.send(good, "x", "k").status == "sent"
        assert json.loads(t.requests[-1].body)["mobile"] == "611000004"
    n = len(t.requests)
    for other in ("+15550001111", "+25261100000", "+2526110000044", "611000004", "0611000004", "", "abc"):
        r = p.send(other, "x", "k")
        assert r.status == "rejected" and r.error_code == "format" and not r.provider_level and "not documented" in r.detail
    assert len(t.requests) == n  # a number whose form is not documented never produces a request, not even a token request


def test_the_fixed_fields_follow_the_documented_guidance():
    p, t = provider()
    p.send("+252611000004", "Kamarada CAM-03 ma shaqaynayo.\nCamera CAM-03 is down.", "7:escalation:3")
    body = json.loads(t.requests[-1].body)
    assert body["senderid"] == SENDER and body["refid"] == "7:escalation:3" and body["message"].count("\n") == 1
    assert (body["mType"], body["eType"], body["validity"], body["delivery"], body["UDH"]) == (-1, -1, 0, 0, "") and "RequestDate" not in body


# ================================================================ delivery reports
def test_delivery_polling_is_off_by_default_and_asks_nothing():
    p, t = provider()
    assert p.capabilities.supports_status_poll is False
    st = p.fetch_status(MID)
    assert st.state == "unknown" and "not enabled" in st.detail and t.requests == []


def test_polling_when_enabled_uses_the_documented_request_and_never_invents_a_state():
    p, t = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"})
    assert p.capabilities.supports_status_poll is True
    st = p.fetch_status(MID)
    assert t.paths() == ["token", "api/GetDelivery"]
    req = t.requests[-1]
    assert (req.method, req.url) == ("POST", ROOT + "api/GetDelivery") and json.loads(req.body) == {"MessageId": MID} and req.headers["Authorization"] == "Bearer TOKEN-PLACEHOLDER"
    assert (st.state, st.provider_status) == ("unknown", "UNVERIFIED-STATUS-VALUE")  # Hormuud's own word is recorded; no meaning is attached to it
    for odd in (fx("synthetic_negative/delivery_other_message.json"), fx("synthetic_negative/not_json.txt"), b"{}"):
        q, _ = provider({**BASIC, "INCIDENT_SMS_HORMUUD_POLL": "true"}, **{"api/GetDelivery": (200, odd)})
        assert q.fetch_status(MID).state == "unknown"  # another message's report, or garbage: unknown


def test_a_status_word_can_only_gain_a_meaning_through_the_reviewed_vocabulary(monkeypatch):
    p, _ = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"})
    monkeypatch.setitem(hm.STATUS_VOCABULARY, "UNVERIFIED-STATUS-VALUE", "delivered")  # stands in for a future, reviewed entry
    assert p.fetch_status(MID).state == "delivered"
    monkeypatch.delitem(hm.STATUS_VOCABULARY, "UNVERIFIED-STATUS-VALUE")
    assert p.fetch_status(MID).state == "unknown"


def test_polling_failures_never_claim_anything():
    p, t = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"}, token=(400, b"nope"))
    assert p.fetch_status(MID).state == "unknown" and t.paths() == ["token"]
    q, _ = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"}, **{"api/GetDelivery": ConnectionError("down")})
    with pytest.raises(sp.ProviderError, match="transport error"):
        q.fetch_status(MID)


# ================================================================ no network, no Twilio, no secrets
def test_the_adapter_has_no_network_code_and_never_touches_the_identity_alert_settings():
    import inspect
    src = inspect.getsource(hm)
    for banned in ("import socket", "import urllib.request", "from urllib.request", "http.client", "import requests", "urlopen", "create_connection", "ssl.", "settings.twilio",
                   "settings.sms_provider", "getenv(", "os.environ", 'getenv("SMS_PROVIDER', "notify"):
        assert banned not in src, banned
    assert "TWILIO" not in src.replace("Twilio identity-alert", "") and notify.sms_configured() is False


def test_secrets_are_scrubbed_from_anything_that_could_be_stored(monkeypatch):
    for k, v in BEARER.items():
        monkeypatch.setenv(k, v)
    secrets = sp.secret_values()
    assert PASSWORD in secrets and USER in secrets and "bearer" not in secrets and SENDER not in secrets  # the method name and the sender ID are not secrets
    assert sp.scrub(f"failed for {USER} with {PASSWORD} at +252611000004", secrets) == "failed for *** with *** at ***"


# ================================================================ the whole pipeline with the Hormuud adapter (fixtures only)
@pytest.fixture
def hz(w, monkeypatch):
    """live_test where the adapter is the REAL Hormuud adapter talking to recorded fixtures (registered under a test-only alias, because a real provider cannot exist under the tests)."""
    holder = SimpleNamespace(t=None, p=None)

    holder.t = FixtureTransport({"token": (200, fx("token_response.json")), "api/SendSMS": (200, fx("send_success.json")), "api/sms/Send": (200, fx("send_success.json")),
                                 "api/GetDelivery": (200, fx("delivery_response.json"))})

    def factory(env):  # every instance talks through the holder, so a test can swap what the fixtures answer
        holder.p = hm.HormuudProvider(env, transport=lambda req: holder.t(req))
        return holder.p
    sp.register("hormuud_fixture", factory, test_only=True)
    monkeypatch.setattr(outbox, "provider", outbox._DEFAULT_PROVIDER)
    for k, v in BEARER.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud_fixture")
    monkeypatch.setattr(settings, "incident_sms_test_number", NUMBERS[w.ids["Y1"]])
    with dbm.session_factory(org_id=1) as s:
        for o in s.scalars(select(Officer)):
            o.sms_consent = True
        s.commit()
    resume(1)
    yield SimpleNamespace(w=w, h=holder)
    sp.unregister("hormuud_fixture")


def test_a_message_flows_through_the_outbox_the_guards_and_the_hormuud_adapter(hz, caplog):
    with caplog.at_level(logging.DEBUG):
        yard_fault(hz.w)
    [r] = rows()
    assert r.status == "sent" and r.provider == "hormuud" and r.provider_message_id == MID and r.attempts == 1
    assert hz.h.t.paths() == ["token", "api/SendSMS"]
    body = json.loads(hz.h.t.requests[-1].body)
    assert body["mobile"] == "611000004" and body["refid"] == r.dedupe_key and body["message"].startswith("[TEST] CCTV #") and body["senderid"] == SENDER
    everything = " ".join([r.reason, r.provider_message_id, r.provider_status, r.provider_error_code, r.body, caplog.text] + audit_texts())
    for secret in (PASSWORD, USER, "TOKEN-PLACEHOLDER", "252611000004", "611000004"):
        assert secret not in everything, secret
    assert str(hz.w.box.active_provider().inner) == "<HormuudProvider hormuud>"


def test_the_single_number_guard_still_holds_with_the_hormuud_adapter(hz):
    w = hz.w
    w.rig.go(10)
    outage(w.rig, 0)
    w.rig.set([w.rig.cam_id], "down")
    play(w, 220)
    sent = [r for r in rows() if r.status == "sent"]
    assert len(sent) == 1 and len(hz.h.t.requests) == 2  # one token request and one send, for the one approved number; everyone else was stopped before the adapter
    assert json.loads(hz.h.t.requests[-1].body)["mobile"] == "611000004"


def test_account_level_refusals_trip_the_breaker_but_message_level_ones_do_not(hz, monkeypatch):
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    synthetic(hz.w, 6, officer="Y1", prefix="a")
    hz.w.box.process()  # builds the adapter; fixtures still answer success for these first sends
    hz.h.t.routes["api/SendSMS"] = [(200, fx("send_code_207.json"))]
    synthetic(hz.w, 6, officer="Y1", prefix="m")
    hz.w.box.process()
    assert hz.w.box.breaker_open is False and [r.status for r in rows() if r.dedupe_key.startswith("m:")] == ["failed"] * 6  # wrong numbers say nothing about the provider
    hz.h.t.routes["api/SendSMS"] = [(200, fx("send_code_201.json"))]
    synthetic(hz.w, 7, officer="Y1", prefix="c")
    calls = len(hz.h.t.requests)
    hz.w.box.process()
    assert hz.w.box.breaker_open is True and len(hz.h.t.requests) - calls == 10  # five refusals (token + send each), then it stopped asking
    with dbm.session_factory(org_id=1) as s:
        assert outbox.switch_paused(s, 1) is True
    assert [r.status for r in rows() if r.dedupe_key.startswith("c:")].count("queued") == 2  # the rest wait


def test_code_500_a_timeout_and_a_hung_adapter_are_unconfirmed_and_never_resent(hz, monkeypatch):
    monkeypatch.setattr(settings, "sms_max_per_recipient_hour", 100)
    hz.h.t = FixtureTransport({"token": (200, fx("token_response.json")), "api/SendSMS": [(200, fx("send_code_500.json")), TimeoutError("read timed out")]})
    synthetic(hz.w, 2, officer="Y1", prefix="u")
    hz.w.box.process()
    assert [r.status for r in rows()] == ["unconfirmed", "unconfirmed"] and all("not re-sent" in r.reason for r in rows())
    sends = [p for p in hz.h.t.paths() if p == "api/SendSMS"]
    hz.w.rig.now += 9000
    hz.w.box.process()
    assert [p for p in hz.h.t.paths() if p == "api/SendSMS"] == sends  # an unclear send is never repeated

    release = threading.Event()

    def hang(req):
        release.wait(2)
        return sp.HttpResponse(200, {}, fx("send_success.json"))
    hz.h.t = FixtureTransport({"token": (200, fx("token_response.json")), "api/SendSMS": hang})
    monkeypatch.setattr(hm.HormuudProvider, "call_timeout_s", 0.2)
    hz.w.box._prov_key = None  # rebuild the provider and its guard so they pick up the shorter deadline
    hz.w.box._guards.clear()
    synthetic(hz.w, 1, officer="Y1", prefix="z")
    t0 = time.monotonic()
    hz.w.box.process()
    release.set()
    assert time.monotonic() - t0 < 1.5 and rows()[-1].status == "unconfirmed" and "no answer within" in rows()[-1].reason


def test_polling_through_the_outbox_never_marks_delivered_while_the_vocabulary_is_empty(hz, monkeypatch):
    monkeypatch.setenv("INCIDENT_SMS_HORMUUD_POLL", "true")
    monkeypatch.setattr(settings, "incident_sms_receipt_timeout_s", 2000)
    hz.w.box._prov_key = None
    synthetic(hz.w, 1, officer="Y1", prefix="p")
    hz.w.box.process()
    [r] = rows()
    assert r.status == "sent" and r.next_status_check_at is not None and r.provider_message_id == MID
    for _ in range(30):
        hz.w.rig.now += 700
        hz.w.box.process()
        if rows()[0].status != "sent":
            break
    [r] = rows()
    assert r.status == "no_receipt" and r.provider_status == "UNVERIFIED-STATUS-VALUE" and r.delivered_at is None and r.status_checks >= 2
    assert hz.h.t.paths().count("api/SendSMS") == 1  # asked about it many times, sent it once


# ================================================================ the boundaries of Phase 2b-2 (see docs/HORMUUD_SMS_CONTRACT.md, "Boundaries of this phase")
EXPECTED_FLAGS = {"number_form_252_to_9_digits", "delivery_endpoints_authentication", "delivery_status_values", "token_lifetime_and_response_fields", "error_response_body_shape",
                  "refid_deduplication", "code_to_decision_mapping", "rate_and_length_limits", "sender_id_rules", "timeouts"}


def test_boundary_1_every_undocumented_reliance_is_tracked_and_none_is_marked_verified():
    assert set(hm.VERIFICATION) == EXPECTED_FLAGS
    assert [k for k, v in hm.VERIFICATION.items() if v] == []  # flipping one is a deliberate act that must also change the code, the document and this test
    text = " ".join(hm.UNVERIFIED)
    for must in ("+252 to nine-digit", "NOT a confirmed Hormuud rule", "delivery endpoints is NOT documented", "ASSUMED", "status values are NOT documented", "token lifetime", "decision, not Hormuud's statement",
                 "Rate limits"):
        assert must in text, must
    assert hm.HormuudProvider.unverified == hm.UNVERIFIED and sp.AllowlistGuard(sp.FakeProvider(), []).unverified == ()  # a guard around a provider passes ITS list through


def test_boundary_1_the_unverified_list_is_shown_in_every_configuration_report(monkeypatch, capsys):
    for k, v in BEARER.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sp, "testing", lambda: False)  # outside the tests, where Hormuud can be selected, the report must carry the list
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud")
    monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
    r = sp.evaluate(settings)
    assert r.unverified == list(hm.UNVERIFIED) and r.public()["unverified"] == list(hm.UNVERIFIED)
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_incident_sms", Path(__file__).parents[1] / "scripts" / "check_incident_sms.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import io
    out = io.StringIO()
    mod.main(out=out)
    text = out.getvalue()
    assert text.count("UNVERIFIED     :") == len(hm.UNVERIFIED) and "not a confirmed Hormuud rule".lower() in text.lower() and PASSWORD not in text


def test_boundary_2_the_number_conversion_is_documented_as_unconfirmed_and_other_numbers_are_refused():
    assert "NOT A CONFIRMED HORMUUD RULE" in hm.to_documented_mobile.__doc__ and hm.VERIFICATION["number_form_252_to_9_digits"] is False
    doc = (Path(__file__).parents[2] / "docs" / "HORMUUD_SMS_CONTRACT.md").read_text(encoding="utf-8")
    assert "NOT a confirmed Hormuud rule" in doc and "Number format (UNVERIFIED: not a confirmed Hormuud rule)" in doc
    p, t = provider()
    assert p.send("+15550001111", "x", "k").status == "rejected" and t.requests == []


def test_boundary_3_the_delivery_authentication_is_an_assumption_and_polling_is_off(monkeypatch):
    import inspect
    assert hm.VERIFICATION["delivery_endpoints_authentication"] is False
    src = inspect.getsource(hm.HormuudProvider.fetch_status) + inspect.getsource(hm.HormuudProvider.__init__)
    assert "ASSUMPTION" in src and "UNVERIFIED" in src
    doc = (Path(__file__).parents[2] / "docs" / "HORMUUD_SMS_CONTRACT.md").read_text(encoding="utf-8")
    assert "ASSUMPTION, UNVERIFIED" in doc and "must not be relied on until Hormuud confirms it" in doc
    p, t = provider()
    assert p.capabilities.supports_status_poll is False and p.fetch_status(MID).state == "unknown" and t.requests == []  # off unless explicitly enabled


def test_boundary_4_the_status_mapping_is_empty_and_nothing_in_the_program_fills_it():
    import re
    from pathlib import Path as P
    assert hm.STATUS_VOCABULARY == {}
    for f in (P(__file__).parents[1] / "app").glob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"STATUS_VOCABULARY\s*(\[[^\]]*\]\s*=|\.update\(|\.setdefault\(|=\s*\{[^}])", text.replace("STATUS_VOCABULARY: dict[str, str] = {}", "")), f.name
    p, _ = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"})
    for word in ("DELIVRD", "Delivered", "delivered", "DELIVERED", "UNDELIV", "Undelivered", "FAILED", "1", "0", "sent"):
        q, _ = provider({**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"}, **{"api/GetDelivery": (200, json.dumps({"ResponseCode": "x", "ResponseMessage": "y", "Data": {"MessageID": MID, "SMSCID": "a", "Org": "b", "Dest": "c", "Status": word}}).encode())})
        assert q.fetch_status(MID).state == "unknown", word  # not even obvious words are guessed at


def test_boundary_5_no_transport_live_modes_fail_closed_and_the_safety_controls_are_unchanged(client, monkeypatch):
    p = hm.HormuudProvider(BEARER)
    assert type(p.transport) is sp.NoTransport and p.transport.available is False
    r = p.send("+252611000004", "x", "k")  # bearer: it cannot even ask for a token, so nothing is sent and no connection is attempted
    assert (r.status, r.error_code, r.provider_level) == ("retry", "token", True) and "nothing was sent" in r.detail
    q = hm.HormuudProvider(BASIC)
    r = q.send("+252611000004", "x", "k")  # basic: the one request cannot be made; verified NOT_SENT, so retryable, and nothing was sent
    assert (r.status, r.error_code, r.delivery_state, r.provider_level) == ("retry", "net", "NOT_SENT", True)
    import inspect
    for module in (hm, sp, outbox):
        src = inspect.getsource(module)
        for banned in ("import socket", "urllib.request", "from urllib.request", "http.client", "import requests", "import httpx", "urlopen", "create_connection", "import ssl", "ssl."):
            assert banned not in src, (module.__name__, banned)
    for k, v in {**BEARER, "INCIDENT_SMS_HORMUUD_POLL": "true"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sp, "testing", lambda: False)
    monkeypatch.setattr(settings, "incident_sms_live_confirm", sp.CONFIRM_PHRASE)
    monkeypatch.setattr(settings, "incident_sms_org_id", 1)
    monkeypatch.setattr(settings, "incidents_enabled", True)
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud")
    monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
    for mode in ("live_test", "live"):
        monkeypatch.setattr(settings, "sms_incidents_mode", mode)
        r = sp.evaluate(settings)
        assert r.requested == mode and r.effective == "dry_run" and r.can_send_real is False and any("no network transport" in x for x in r.problems), mode
    # the controls from Phase 2b-1 are all still there
    assert hm.HormuudProvider.call_timeout_s and settings.incident_sms_breaker_failures == 5 and sp.CONFIRM_PHRASE and outbox.switch_paused.__doc__ is None
    with dbm.session_factory(org_id=1) as s:
        assert outbox.switch_paused(s, 1) is True  # sending still starts paused
