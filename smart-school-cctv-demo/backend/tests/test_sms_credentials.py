"""Protected credential store (Phase 2b-3b): Windows DPAPI, user scope, outside the project and every synchronised folder. EVERY secret in these tests is a CANARY: a made-up string that
exists only here. The real store is never created (the test setup redirects the account's default folder into a throw-away one), nothing contacts Hormuud, nothing is sent."""
import base64
import io
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db as dbm
from app import outbox
from app import smscredentials as sc
from app import smshormuud as hm
from app import smsprovider as sp
from app.config import settings
from app.db import AuditLog, NotificationOutbox

REAL_DEFAULT = sc.account_default_dir   # captured at import, before the test setup redirects it
BACKEND = Path(__file__).parents[1]
USER, PASSWORD, NUMBER = "CANARY-USER-7f3a91", "CANARY-PASS-c0ffee-42!", "+252610000099"
CANARIES = (USER, PASSWORD, "252610000099")
GOOD = {"INCIDENT_SMS_HORMUUD_AUTH": "basic", "INCIDENT_SMS_HORMUUD_USERNAME": USER, "INCIDENT_SMS_HORMUUD_PASSWORD": PASSWORD, "INCIDENT_SMS_HORMUUD_SENDER_ID": "TESTSENDER",
        "INCIDENT_SMS_TEST_NUMBER": NUMBER}
windows = pytest.mark.skipif(not sc.WINDOWS, reason="DPAPI exists only on Windows")


class RealLike(sp.FakeProvider):
    """Stands in for a real provider (registered as NOT test-only): its credentials must come from the protected store."""
    name = "reallike"
    required_env = sc.REQUIRED_KEYS
    optional_env = ("INCIDENT_SMS_HORMUUD_POLL", "INCIDENT_SMS_NETWORK")


@pytest.fixture(scope="module", autouse=True)
def the_real_store_is_never_created():
    before = REAL_DEFAULT().exists()
    yield
    assert REAL_DEFAULT().exists() == before, "a test created (or removed) the account's real credential folder"


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "cred"


def stored(folder, values=None):
    return sc.save(dict(values or GOOD), folder)


def raw_bytes(folder) -> bytes:
    return (folder / sc.FILE_NAME).read_bytes()


def has_canary(blob: bytes) -> bool:
    forms = []
    for c in CANARIES:
        b = c.encode()
        forms += [b, c.encode("utf-16le"), base64.b64encode(b), b.hex().encode(), b.hex().upper().encode(), base64.b64encode(c.encode("utf-16le"))]
    return any(f in blob for f in forms)


# ================================================================ the protection itself
@windows
def test_the_file_holds_no_readable_secret_and_the_values_round_trip(folder):
    st = stored(folder)
    assert st.ok and st.present and sorted(st.fields) == sorted(GOOD) and st.created_by == sc.account_name() and st.created_at
    blob = raw_bytes(folder)
    assert not has_canary(blob)
    env = json.loads(blob)
    assert set(env) == {"format", "provider", "created_at", "created_by", "blob"} and env["format"] == 1 and env["provider"] == "hormuud"
    assert sc.load(folder) == GOOD
    assert sorted(p.name for p in folder.iterdir()) == [sc.FILE_NAME, sc.LOG_NAME]  # no temporary file, no copy, no backup is left behind


@windows
def test_tampering_a_wrong_application_or_a_foreign_format_is_refused(folder):
    stored(folder)
    f = folder / sc.FILE_NAME
    good = json.loads(f.read_text(encoding="utf-8"))

    def write(env):
        f.write_text(env if isinstance(env, str) else json.dumps(env), encoding="utf-8")
        sc._forget()
    blob = bytearray(base64.b64decode(good["blob"]))
    blob[len(blob) // 2] ^= 0x01
    write({**good, "blob": base64.b64encode(bytes(blob)).decode()})
    with pytest.raises(sc.CredentialError) as e:
        sc.load(folder)
    assert e.value.kind == "cannot_decrypt"
    write({**good, "blob": good["blob"][:-12]})
    with pytest.raises(sc.CredentialError):
        sc.load(folder)
    for bad in ({**good, "provider": "twilio"}, {**good, "format": 2}, "not json at all", "[]", {**good, "blob": "###"}):
        write(bad)
        with pytest.raises(sc.CredentialError) as e:
            sc.load(folder)
        assert e.value.kind == "bad_format"
    other = base64.b64encode(sc.protect(json.dumps(GOOD).encode(), entropy=b"another-application")).decode()  # protected for a different application
    write({**good, "blob": other})
    with pytest.raises(sc.CredentialError) as e:
        sc.load(folder)
    assert e.value.kind == "cannot_decrypt"
    extra = base64.b64encode(sc.protect(json.dumps({**GOOD, "SOMETHING_ELSE": "x"}).encode())).decode()
    write({**good, "blob": extra})
    with pytest.raises(sc.CredentialError) as e:
        sc.load(folder)
    assert e.value.kind == "bad_format"
    shown = str(e.value) + repr(e.value)
    assert not any(c in shown for c in CANARIES)


@windows
def test_the_recorded_creator_is_information_only_and_nothing_names_a_fixed_account(folder, monkeypatch):
    stored(folder)
    f = folder / sc.FILE_NAME
    env = json.loads(f.read_text(encoding="utf-8"))
    env["created_by"] = "SOME-OTHER-DOMAIN\\someone-else"
    f.write_text(json.dumps(env), encoding="utf-8")
    sc._forget()
    assert sc.load(folder) == GOOD  # never checked: the final service account may differ from whoever set things up
    for rel in ("app/smscredentials.py", "scripts/store_incident_sms_credentials.py"):
        src = (BACKEND / rel).read_text(encoding="utf-8")
        assert "DESKTOP-QC0QTBM" not in src and "\\\\HP" not in src and "HP\\\\" not in src and "\"HP\"" not in src, rel
    monkeypatch.setenv("LOCALAPPDATA", str(folder.parent / "AppDataOfAnotherAccount"))
    monkeypatch.setenv("USERDOMAIN", "CORP")
    monkeypatch.setattr(sc.getpass, "getuser", lambda: "svc-cctv")
    assert REAL_DEFAULT() == folder.parent / "AppDataOfAnotherAccount" / "SoydenCCTV" / "secrets"  # derived from whichever account is running
    assert sc.account_name() == "CORP\\svc-cctv"
    monkeypatch.setenv(sc.DIR_ENV, str(folder.parent / "chosen"))
    assert sc.store_dir() == folder.parent / "chosen" and sc.store_dir(folder) == folder


# ================================================================ where it may live
def test_the_folder_must_be_outside_the_project_and_every_synchronised_folder(tmp_path, monkeypatch):
    fake_dropbox = tmp_path / "MySync"
    (fake_dropbox / "inner").mkdir(parents=True)
    monkeypatch.setattr(sc, "sync_roots", lambda: [fake_dropbox])
    root = sc.project_root()
    cases = {"inside the project": root / "backend" / "secrets" / "x", "project root itself": root, "inside a synchronised folder": fake_dropbox / "inner" / "store",
             "synchronised folder itself": fake_dropbox, "named like Dropbox": tmp_path / "Dropbox" / "s", "named like OneDrive": tmp_path / "OneDrive - Contoso" / "s",
             "named like Google Drive": tmp_path / "Google Drive" / "s", "named like iCloud": tmp_path / "iCloudDrive" / "s", "network path": Path("\\\\server\\share\\store")}
    for why, p in cases.items():
        assert sc.location_problems(p), why
        assert not sc.status(p).ok
    assert sc.location_problems(tmp_path / "plain" / "store") == []
    # nothing was created in a refused place
    for p in (fake_dropbox / "inner" / "store", tmp_path / "Dropbox" / "s"):
        with pytest.raises(sc.CredentialError) as e:
            sc.save(GOOD, p)
        assert e.value.kind in ("location", "unsupported") and not p.exists()


@windows
def test_a_junction_into_a_synchronised_folder_is_seen_through(tmp_path, monkeypatch):
    synced = tmp_path / "SyncedPlace"
    (synced / "target").mkdir(parents=True)
    monkeypatch.setattr(sc, "sync_roots", lambda: [synced])
    link = tmp_path / "innocent-looking"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(synced / "target")], capture_output=True)
    if r.returncode != 0:
        pytest.skip("a junction could not be created on this computer")
    assert sc.location_problems(link / "store")
    with pytest.raises(sc.CredentialError) as e:
        sc.save(GOOD, link / "store")
    assert e.value.kind == "location" and not (synced / "target" / "store").exists()


@windows
def test_the_real_dropbox_folder_of_this_computer_is_refused_when_it_can_be_found():
    roots = sc.sync_roots()
    for root in roots:
        assert sc.location_problems(root / "any" / "folder")
    assert sc.location_problems(sc.project_root() / "anything")


# ================================================================ who may read the folder
@windows
def test_the_folder_is_restricted_and_a_loosened_folder_is_refused_on_every_load(folder, monkeypatch):
    monkeypatch.setattr(sc, "ACL_RECHECK_S", 0)
    stored(folder)
    assert sc.acl_problems(folder) == [] and sc.load(folder) == GOOD
    for sid, why in (("*S-1-1-0", "everyone"), ("*S-1-5-32-545", "all users"), ("*S-1-5-11", "authenticated users")):
        subprocess.run(["icacls", str(folder), "/grant", f"{sid}:(OI)(CI)R"], capture_output=True, check=True)
        problems = sc.acl_problems(folder)
        assert problems and "broad group" in problems[0], why
        with pytest.raises(sc.CredentialError) as e:
            sc.load(folder)
        assert e.value.kind == "acl" and not sc.status(folder).ok
        subprocess.run(["icacls", str(folder), "/remove", sid], capture_output=True, check=True)
        assert sc.acl_problems(folder) == [] and sc.load(folder) == GOOD
    subprocess.run(["icacls", str(folder), "/inheritance:e"], capture_output=True, check=True)  # inherit the parent's rights again
    assert any("inherits" in p for p in sc.acl_problems(folder))
    with pytest.raises(sc.CredentialError) as e:
        sc.load(folder)
    assert e.value.kind == "acl"


@windows
def test_the_granted_rights_are_the_running_account_and_system_only(folder):
    stored(folder)
    tmp = folder.parent / "acl.txt"
    subprocess.run(["icacls", str(folder), "/save", str(tmp)], capture_output=True, check=True)
    raw = tmp.read_bytes()
    text = raw.decode("utf-16", errors="ignore") if (raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:8]) else raw.decode("utf-8", errors="ignore")
    import re
    sids = re.findall(r"\(A;[^;]*;[^;]*;;;([^)]+)\)", text)
    assert len(sids) == 2 and ("SY" in sids or "S-1-5-18" in sids) and not set(sids) & sc.BROAD_SIDS
    assert re.search(r"D:P", text)  # protected: nothing inherited


# ================================================================ rotation, removal, no overwrite
@windows
def test_a_store_is_not_overwritten_and_rotation_replaces_it_atomically(folder):
    stored(folder)
    with pytest.raises(sc.CredentialError) as e:
        sc.save(GOOD, folder)
    assert e.value.kind == "exists"
    with pytest.raises(sc.CredentialError) as e:
        sc.save(GOOD, folder.parent / "nothing-here", rotate=True)
    assert e.value.kind == "missing"
    new = {**GOOD, "INCIDENT_SMS_HORMUUD_USERNAME": "CANARY-USER-ROTATED-1", "INCIDENT_SMS_HORMUUD_PASSWORD": "CANARY-PASS-ROTATED-2"}
    before = raw_bytes(folder)
    st = sc.save(new, folder, rotate=True)
    after = raw_bytes(folder)
    assert st.ok and before != after and sc.load(folder) == new
    assert b"CANARY" not in after and not has_canary(after)
    assert sorted(p.name for p in folder.iterdir()) == [sc.FILE_NAME, sc.LOG_NAME]
    log = (folder / sc.LOG_NAME).read_text(encoding="utf-8")
    assert [l.split("\t")[1] for l in log.strip().splitlines()] == ["created", "rotated"] and all(l.split("\t")[2] == sc.account_name() for l in log.strip().splitlines())
    assert "CANARY" not in log


@windows
def test_a_failed_rotation_leaves_the_old_store_exactly_as_it_was(folder, monkeypatch):
    stored(folder)
    before = raw_bytes(folder)
    new = {**GOOD, "INCIDENT_SMS_HORMUUD_PASSWORD": "CANARY-PASS-NEVER-STORED"}
    real_unprotect = sc.unprotect
    calls = {"n": 0}

    def flaky(blob, entropy=sc.ENTROPY):
        calls["n"] += 1
        if calls["n"] >= 2:  # the first call proves the old store is readable; the verification of the NEW copy fails
            raise sc.CredentialError("verify_failed", "x")
        return real_unprotect(blob, entropy)
    monkeypatch.setattr(sc, "unprotect", flaky)
    with pytest.raises(sc.CredentialError):
        sc.save(new, folder, rotate=True)
    monkeypatch.setattr(sc, "unprotect", real_unprotect)
    assert raw_bytes(folder) == before and sc.load(folder) == GOOD and sorted(p.name for p in folder.iterdir()) == [sc.FILE_NAME, sc.LOG_NAME]
    monkeypatch.setattr(sc.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        sc.save(new, folder, rotate=True)
    monkeypatch.undo()
    assert raw_bytes(folder) == before and not [p for p in folder.iterdir() if p.name.startswith(".tmp")]
    (folder / sc.FILE_NAME).write_text("damaged", encoding="utf-8")  # an unreadable store cannot be rotated: reading it is the proof of authority
    sc._forget()
    with pytest.raises(sc.CredentialError):
        sc.save(new, folder, rotate=True)


@windows
def test_removal_overwrites_then_deletes_and_forgets_the_secrets(folder, monkeypatch):
    stored(folder)
    sc.load(folder)
    assert PASSWORD in sp.secret_values()
    original = raw_bytes(folder)
    seen = {}
    real_unlink = Path.unlink

    def spy(self, *a, **k):
        if self.name == sc.FILE_NAME:
            seen["content"] = self.read_bytes()
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", spy)
    assert sc.remove(folder) is True
    assert seen["content"] != original and not has_canary(seen["content"]) and not (folder / sc.FILE_NAME).exists()  # it was overwritten before it was deleted
    assert PASSWORD not in sp.secret_values() and sc.remove(folder) is False
    with pytest.raises(sc.CredentialError) as e:
        sc.load(folder)
    assert e.value.kind == "missing"
    assert [l.split("\t")[1] for l in (folder / sc.LOG_NAME).read_text(encoding="utf-8").strip().splitlines()] == ["created", "removed"]


def test_what_may_be_stored_is_validated_and_nothing_is_created_for_bad_input(folder):
    ok = dict(GOOD)
    assert sc.validate_values(ok) == []
    cases = [({**ok, "INCIDENT_SMS_HORMUUD_AUTH": "token"}, "bearer or basic"), ({**ok, "INCIDENT_SMS_HORMUUD_USERNAME": ""}, "USERNAME is empty"), ({**ok, "INCIDENT_SMS_HORMUUD_PASSWORD": "a\nb"}, "control"),
             ({**ok, "INCIDENT_SMS_HORMUUD_PASSWORD": "x" * 300}, "too long"), ({**ok, "INCIDENT_SMS_HORMUUD_SENDER_ID": " X"}, "SENDER_ID"), ({**ok, "INCIDENT_SMS_TEST_NUMBER": "0612345"}, "valid international"),
             ({**ok, "TWILIO_AUTH_TOKEN": "x"}, "not a field"), ({k: v for k, v in ok.items() if k != "INCIDENT_SMS_HORMUUD_SENDER_ID"}, "SENDER_ID is empty")]
    for values, word in cases:
        problems = sc.validate_values(values)
        assert any(word in p for p in problems), (word, problems)
        assert not any(c in " ".join(problems) for c in CANARIES)
        with pytest.raises(sc.CredentialError) as e:
            sc.save(values, folder)
        assert e.value.kind in ("invalid", "unsupported") and not folder.exists()
    assert sc.validate_values({k: v for k, v in ok.items() if k != "INCIDENT_SMS_TEST_NUMBER"}) == []  # the test number can be added later by rotating


# ================================================================ no fallback: environment and .env credentials are rejected
def test_credentials_in_the_environment_or_in_any_env_file_are_rejected_by_name_never_value(tmp_path):
    (tmp_path / ".env").write_text(f"ADMIN_USERNAME=admin\nINCIDENT_SMS_HORMUUD_PASSWORD={PASSWORD}\n# INCIDENT_SMS_HORMUUD_USERNAME=commented-out\nINCIDENT_SMS_TEST_NUMBER=\n", encoding="utf-8")
    (tmp_path / ".env.bak-before-x").write_text(f"export INCIDENT_SMS_HORMUUD_USERNAME={USER}\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("INCIDENT_SMS_HORMUUD_PASSWORD=put-it-here\n", encoding="utf-8")
    problems = sc.env_problems({}, root=tmp_path)
    text = " | ".join(problems)
    assert len(problems) == 2 and "INCIDENT_SMS_HORMUUD_PASSWORD" in text and ".env " in text + " " and ".env.bak-before-x" in text and "INCIDENT_SMS_HORMUUD_USERNAME" in text
    assert "commented-out" not in text and "TEST_NUMBER" not in text and "put-it-here" not in text and not any(c in text for c in CANARIES)  # comments, empty values and the example file are ignored
    env = sc.env_problems({"INCIDENT_SMS_HORMUUD_PASSWORD": PASSWORD, "INCIDENT_SMS_HORMUUD_AUTH": "basic", "UNRELATED": "x"}, root=tmp_path / "empty")
    assert len(env) == 1 and "environment" in env[0] and "INCIDENT_SMS_HORMUUD_PASSWORD" in env[0] and PASSWORD not in env[0]
    assert sc.env_problems({}, root=tmp_path / "empty") == []


@pytest.fixture
def real_like(monkeypatch):
    sp.register("reallike", lambda env: RealLike(env), test_only=False)  # a real (not test-only) provider: only possible by pretending to be outside the tests
    monkeypatch.setattr(sp, "testing", lambda: False)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "reallike")
    yield
    sp.unregister("reallike")


@windows
def test_a_real_provider_gets_its_credentials_only_from_the_store(real_like, folder, monkeypatch):
    monkeypatch.setenv(sc.DIR_ENV, str(folder))
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("has not been initialised" in p for p in r.problems) and r.credentials["present"] is False and r.can_send_real is False
    # the environment is rejected and ignored, never used as a fallback
    env = {**{k: "ENV-CANARY-should-never-be-used" for k in sc.REQUIRED_KEYS}, "INCIDENT_SMS_HORMUUD_AUTH": "basic"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("rejected and ignored" in p for p in r.problems) and any("has not been initialised" in p for p in r.problems)
    monkeypatch.setattr(settings, "incident_sms_test_number", "+252610000088")
    assert any("outside the protected credential store" in p for p in sp.evaluate(settings).problems)
    monkeypatch.setattr(settings, "incident_sms_test_number", "")
    stored(folder)
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("rejected and ignored" in p for p in r.problems)  # even with a good store, credentials left in the environment are a problem to fix
    for k in env:
        monkeypatch.delenv(k)
    r = sp.evaluate(settings)
    assert (r.effective, r.problems, r.can_send_real, r.test_number, r.test_numbers) == ("live_test", [], True, "+25*******099", ("+252610000099",))
    assert r.credentials["ok"] is True and sorted(r.credentials["fields"]) == sorted(GOOD) and not any(c in json.dumps(r.public()) + repr(r) for c in CANARIES)
    prov = sp.build("reallike", {})
    used, problems, summary, number = sp.provider_env("reallike", prov)
    assert used["INCIDENT_SMS_HORMUUD_USERNAME"] == USER and number == NUMBER and "INCIDENT_SMS_TEST_NUMBER" not in used and problems == []  # the store's values, not the environment's


@windows
def test_a_store_that_misses_a_field_or_sits_in_a_bad_place_keeps_everything_in_dry_run(real_like, folder, monkeypatch, tmp_path):
    monkeypatch.setenv(sc.DIR_ENV, str(folder))
    folder.mkdir()
    sc.restrict_folder(folder)
    partial = {k: v for k, v in GOOD.items() if k not in ("INCIDENT_SMS_HORMUUD_SENDER_ID", "INCIDENT_SMS_TEST_NUMBER")}
    env = {"format": 1, "provider": "hormuud", "created_at": "x", "created_by": "y", "blob": base64.b64encode(sc.protect(json.dumps(partial).encode())).decode()}
    (folder / sc.FILE_NAME).write_text(json.dumps(env), encoding="utf-8")
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("SENDER_ID is missing" in p for p in r.problems) and not any(c in json.dumps(r.public()) for c in CANARIES)
    monkeypatch.setenv(sc.DIR_ENV, str(sc.project_root() / "backend" / "secrets" / "sms"))
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("inside the project" in p for p in r.problems)


def test_without_windows_there_is_no_store_and_everything_stays_in_dry_run(real_like, folder, monkeypatch):
    monkeypatch.setattr(sc, "WINDOWS", False)
    monkeypatch.setenv(sc.DIR_ENV, str(folder))
    st = sc.status(folder)
    assert not st.ok and "needs Windows" in st.problems[0]
    for call in (lambda: sc.load(folder), lambda: sc.save(GOOD, folder), lambda: sc.protect(b"x")):
        with pytest.raises(sc.CredentialError) as e:
            call()
        assert e.value.kind == "unsupported"
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and r.can_send_real is False


# ================================================================ secrets never appear anywhere
@windows
def test_every_loaded_secret_is_registered_for_redaction(folder, caplog):
    assert PASSWORD not in sp.secret_values()
    stored(folder)
    sc.load(folder)
    vals = sp.secret_values()
    assert USER in vals and PASSWORD in vals and NUMBER in vals and "+252610000099".lstrip("+") in " ".join(vals) + "252610000099"
    text = f"failed for {USER} with {PASSWORD} to {NUMBER} / 252610000099"
    assert not any(c in sp.scrub(text, vals) for c in CANARIES)
    with caplog.at_level(logging.DEBUG, logger="outbox"):
        outbox.log.warning("provider said %s %s", PASSWORD, USER)
    assert not any(c in caplog.text for c in CANARIES)
    assert not any(c in outbox.box.scrub(f"x {PASSWORD} y {USER}") for c in CANARIES)


@windows
def test_a_canary_never_reaches_a_log_a_report_the_database_an_api_answer_or_the_disk(real_like, folder, monkeypatch, caplog, client, tmp_path):
    monkeypatch.setenv(sc.DIR_ENV, str(folder))
    stored(folder)
    outputs = []
    with caplog.at_level(logging.DEBUG):
        sc.load(folder)
        outputs += [repr(sc.status(folder)), json.dumps(sc.status(folder).public()), repr(sp.evaluate(settings)), json.dumps(sp.evaluate(settings).public()), repr(settings), str(settings)]
        outputs += [json.dumps(client.get("/api/notification-outbox/config-check").json()), json.dumps(client.get("/api/notification-outbox/status").json())]
        out = io.StringIO()
        import importlib.util
        spec = importlib.util.spec_from_file_location("check_incident_sms", BACKEND / "scripts" / "check_incident_sms.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.main(out=out)
        outputs.append(out.getvalue())
        out2 = io.StringIO()
        spec2 = importlib.util.spec_from_file_location("store_script", BACKEND / "scripts" / "store_incident_sms_credentials.py")
        mod2 = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(mod2)
        mod2.main(["status", "--dir", str(folder)], out=out2)
        outputs.append(out2.getvalue())
        prov = sp.build("reallike", sp.provider_env("reallike", sp.build("reallike", {}))[0])
        outputs += [repr(prov), str(prov)]
    outputs.append(caplog.text)
    with dbm.session_factory(system=True) as s:
        outputs += [f"{a.action} {a.detail}" for a in s.scalars(select(AuditLog))] + [f"{r.body} {r.reason}" for r in s.scalars(select(NotificationOutbox))]
    for text in outputs:
        assert not any(c in text for c in CANARIES), text[:200]
    store_file = folder / sc.FILE_NAME
    for p in tmp_path.rglob("*"):  # nothing else written during the run contains a canary, in any common encoding
        if p.is_file() and p != store_file and not p.name.endswith(".dpapi"):
            assert not has_canary(p.read_bytes()), p
    live_data = sc.project_root() / "backend" / "data"
    for p in live_data.glob("*") if live_data.exists() else []:
        if p.is_file() and p.stat().st_size < 50_000_000:
            assert not has_canary(p.read_bytes()), p.name


# ================================================================ the script the deployment team runs
def run_script(args, answers, folder_expected=None, tty=True, account=None):
    spec_path = BACKEND / "scripts" / "store_incident_sms_credentials.py"
    import importlib.util
    spec = importlib.util.spec_from_file_location("store_script_x", spec_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = io.StringIO()
    it = iter(answers)
    code = mod.main(args, out=out, hidden=lambda prompt: next(it), visible=lambda prompt: next(it), is_tty=tty)
    return code, out.getvalue()


@windows
def test_the_script_initialises_rotates_and_removes_under_typed_confirmations(folder):
    me = sc.account_name()
    base = ["--dir", str(folder), "--expect-account", me]
    code, out = run_script(["init"] + base, ["basic", USER, PASSWORD, PASSWORD, "TESTSENDER", NUMBER])
    assert code == 0 and "Stored." in out and "+25*******099" in out and not any(c in out for c in CANARIES) and sc.load(folder) == GOOD
    code, out = run_script(["init"] + base, ["basic", USER, PASSWORD, PASSWORD, "TESTSENDER", ""])
    assert code == 1 and "already exists" in out and sc.load(folder) == GOOD
    code, out = run_script(["status", "--dir", str(folder)], [])
    assert code == 0 and "ready for use by this account: True" in out and "INCIDENT_SMS_HORMUUD_PASSWORD" in out and not any(c in out for c in CANARIES)
    new_user = "CANARY-USER-SCRIPT-ROTATED"
    code, out = run_script(["rotate"] + base, ["nope"])
    assert code == 1 and "Cancelled" in out and sc.load(folder) == GOOD
    code, out = run_script(["rotate"] + base, ["ROTATE", "bearer", new_user, PASSWORD, PASSWORD, "TESTSENDER", ""])
    assert code == 0 and "Rotated." in out and sc.load(folder)["INCIDENT_SMS_HORMUUD_USERNAME"] == new_user and "INCIDENT_SMS_TEST_NUMBER" not in sc.load(folder)
    code, out = run_script(["remove"] + base, ["REMOVE?"])
    assert code == 1 and "Cancelled" in out and (folder / sc.FILE_NAME).exists()
    code, out = run_script(["remove"] + base, ["REMOVE"])
    assert code == 0 and "Removed." in out and "rotate the API password in the Hormuud portal" in out and not (folder / sc.FILE_NAME).exists()


@windows
def test_the_script_refuses_unsafe_use(folder, tmp_path):
    me = sc.account_name()
    code, out = run_script(["init", "--dir", str(folder), "--expect-account", me], [], tty=False)
    assert code == 2 and "interactive terminal" in out and not folder.exists()
    code, out = run_script(["init", "--dir", str(folder)], [])
    assert code == 2 and "--expect-account" in out and not folder.exists()
    code, out = run_script(["init", "--dir", str(folder), "--expect-account", "SOME\\other-account"], [])
    assert code == 2 and "not as" in out and "runas" in out and not folder.exists()
    code, out = run_script(["init", "--dir", str(sc.project_root() / "backend" / "secrets" / "sms"), "--expect-account", me], [])
    assert code == 2 and ("inside the project" in out or "synchronised" in out) and not (sc.project_root() / "backend" / "secrets" / "sms").exists()
    code, out = run_script(["init", "--dir", str(folder), "--expect-account", me], ["basic", USER, PASSWORD, PASSWORD + "x", "S", ""])
    assert code == 1 and "differ" in out and not folder.exists()
    code, out = run_script(["init", "--dir", str(folder), "--expect-account", me], ["token", USER, PASSWORD, PASSWORD, "S", ""])
    assert code == 1 and "Nothing was stored" in out and "bearer or basic" in out and not folder.exists() and not any(c in out for c in CANARIES)
    for flag in ("--password", "--username", "--secret"):
        with pytest.raises(SystemExit) as e:  # credentials cannot even be passed on the command line
            run_script(["init", flag, "x"], [])
        assert e.value.code == 2


@windows
def test_run_for_real_without_a_terminal_the_script_refuses(folder):
    r = subprocess.run([sys.executable, str(BACKEND / "scripts" / "store_incident_sms_credentials.py"), "init", "--dir", str(folder), "--expect-account", sc.account_name()],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=str(BACKEND), timeout=60)
    assert r.returncode == 2 and "interactive terminal" in r.stdout and not folder.exists()


# ================================================================ the Hormuud provider uses the store, and nothing else changed
@windows
def test_the_registered_hormuud_provider_reads_the_store_and_still_gets_the_locked_transport(folder, monkeypatch):
    monkeypatch.setattr(sp, "testing", lambda: False)
    monkeypatch.setenv(sc.DIR_ENV, str(folder))
    monkeypatch.setenv("INCIDENT_SMS_HORMUUD_POLL", "true")
    monkeypatch.setenv("INCIDENT_SMS_NETWORK", "enabled")
    stored(folder)
    prov = sp.build("hormuud", {})
    env, problems, summary, number = sp.provider_env("hormuud", prov)
    assert problems == [] and summary["ok"] and number == NUMBER
    assert env["INCIDENT_SMS_HORMUUD_USERNAME"] == USER and env["INCIDENT_SMS_HORMUUD_POLL"] == "true" and env["INCIDENT_SMS_NETWORK"] == "enabled"  # switches may come from the environment, credentials may not
    built = sp.build("hormuud", env)
    assert type(built.transport) is sp.NoTransport  # the network lock of stage 2b-3a is unchanged
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud")
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and any("no network transport" in p for p in r.problems) and r.credentials["ok"] is True and not any(c in json.dumps(r.public()) for c in CANARIES)


def test_the_deployment_documentation_exists_and_covers_the_final_service_account():
    doc = (BACKEND.parent / "docs" / "HORMUUD_CREDENTIAL_STORE.md").read_text(encoding="utf-8")
    for must in ("runas", "--expect-account", "NOT bound to the HP account", "service account", "rotate", "remove", "Dropbox", ".env", "check_incident_sms.py", "DPAPI", "re-initialise",
                 "never contacts Hormuud", "Avast"):
        assert must in doc, must
