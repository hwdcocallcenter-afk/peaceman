import atexit
import os
import shutil
import tempfile
import warnings
from pathlib import Path

# SAFETY (before anything of the application is imported): no test run may ever see the live SmartCamira database. The settings read DATABASE_PATH from the environment first and
# only then from .env, so pointing it at an empty throw-away folder here means even a test that forgets to patch its own database cannot open the live file. DATABASE_URL (Postgres)
# is emptied for the same reason; the Postgres test mode uses TEST_DATABASE_URL, which has its own "name must contain test" guard below.
_GUARD_DIR = Path(tempfile.mkdtemp(prefix="smartcamira-test-guard-"))
atexit.register(shutil.rmtree, _GUARD_DIR, True)
os.environ["DATABASE_PATH"] = str(_GUARD_DIR / "never-the-live-database.db")
os.environ["DATABASE_URL"] = ""
LIVE_DATA_DIR = (Path(__file__).resolve().parents[1] / "data").resolve()  # backend/data: the live database, its lock file and its backups live here

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db as _dbm
from app.config import settings
from app.main import app

_real_init_engine = _dbm.init_engine


def _refuse_live_database(path=None):
    """Every way of opening a database goes through init_engine: refuse the live data folder, whatever path or setting is given."""
    target = Path(path) if path is not None else Path(settings.database_path)
    if not settings.database_url and LIVE_DATA_DIR in (target.resolve(), *target.resolve().parents):
        raise RuntimeError(f"a test tried to open a database inside the live data folder ({LIVE_DATA_DIR}): refused")
    return _real_init_engine(path)


_dbm.init_engine = _refuse_live_database

FIX = Path(__file__).parent / "fixtures"
warnings.filterwarnings("ignore")


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()  # set to run the suite on Postgres instead of SQLite


def _reset_postgres(url: str) -> None:
    """Empty the throwaway test database. Refuses any database whose name does not contain 'test'."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    name = make_url(url).database or ""
    assert "test" in name.lower(), f"refusing to reset non-test database {name!r}"
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    eng.dispose()


def _is_local_address(address) -> bool:
    """Loopback or a local socket path only: nothing a test runs may reach another machine."""
    import ipaddress
    if not isinstance(address, tuple):
        return True  # a unix-domain path
    host = address[0]
    if isinstance(host, bytes):
        host = host.decode(errors="ignore")
    if host in ("", "localhost", "0.0.0.0", "::"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _real_sms_and_external_network_are_impossible(monkeypatch, tmp_path):
    """Phase 2b-1 global guard. In EVERY test: whatever .env or the environment says, incident SMS is off with no provider, no INCIDENT_SMS_* variable exists, and no connection to
    anything but this machine can be opened (a test that tries fails loudly). A test that needs a provider registers a test-only fake adapter, which cannot exist outside the tests."""
    import socket
    for name in [k for k in os.environ if k.startswith("INCIDENT_SMS_")]:
        monkeypatch.delenv(name)
    for attr, value in (("sms_incidents_mode", "off"), ("incident_sms_provider", ""), ("incident_sms_test_number", ""), ("incident_sms_live_confirm", ""), ("incident_sms_org_id", 0)):
        monkeypatch.setattr(settings, attr, value)
    from app import smscredentials
    monkeypatch.setattr(smscredentials, "account_default_dir", lambda: tmp_path / "sms-credentials-never-created-by-tests")  # no test can read or create the account's real store
    smscredentials._forget()
    from app import smsprovider
    smsprovider.clear_secrets()
    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        if not _is_local_address(address):
            raise AssertionError(f"a test tried to open a network connection to {address!r}: tests may only talk to this machine")
        return real_connect(self, address)

    def guarded_create(address, *a, **k):
        if not _is_local_address(address):
            raise AssertionError(f"a test tried to open a network connection to {address!r}: tests may only talk to this machine")
        return real_create(address, *a, **k)
    real_create = socket.create_connection
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "create_connection", guarded_create)
    yield


@pytest.fixture(autouse=True)
def _recorder_monitor_isolated(monkeypatch):
    """Every test starts with an empty live recorder status and no background probe thread (which would otherwise probe test recorders on a timer).
    Tests that need a fresh observation record it explicitly; test_recorder_status.py drives its own monitor instances."""
    from app import recorder_monitor
    recorder_monitor.monitor._state.clear()
    monkeypatch.setattr(recorder_monitor.monitor, "start", lambda: None)
    from app import alert_router
    monkeypatch.setattr(alert_router.sweeper, "start", lambda: None)  # tests call route_missing() directly
    monkeypatch.setattr(settings, "alert_routing_mode", "off")  # every test starts with routing at its default (off); tests that need dry_run set it themselves
    yield
    recorder_monitor.monitor._state.clear()


@pytest.fixture(autouse=True)
def _no_real_gmail_api(tmp_path, monkeypatch):
    """Every test: never the real saved Gmail API token, never a real call to Google."""
    from app import gmail_api
    monkeypatch.setattr(settings, "email_transport", "auto")
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", "")
    monkeypatch.setattr(settings, "gmail_token_file", tmp_path / "gmail" / "gmail_token.enc")

    def _no_real_google(*a, **k):
        raise AssertionError("a test tried to contact Google")
    monkeypatch.setattr(gmail_api, "http_post", _no_real_google)
    gmail_api.forget_access_token()
    yield
    gmail_api.forget_access_token()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "t.db")
    monkeypatch.setattr(settings, "database_url", TEST_DATABASE_URL)  # never the real DATABASE_URL
    if TEST_DATABASE_URL:
        _reset_postgres(TEST_DATABASE_URL)
    monkeypatch.setattr(settings, "admin_username", "admin")
    monkeypatch.setattr(settings, "admin_password", "pw-test")
    monkeypatch.setattr(settings, "cooldown_seconds", 0)
    monkeypatch.setattr(settings, "seed_camera_profile", "demo")  # the suite is written against the demo cameras; the "real" profile has its own tests
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "key_file", tmp_path / "keys" / "template.key")
    monkeypatch.setattr(settings, "encryption_key", "")
    monkeypatch.setattr(settings, "demo_media_dir", tmp_path / "media")
    monkeypatch.setattr(settings, "reviewer_username", "rev")
    monkeypatch.setattr(settings, "reviewer_password", "rev-pw")
    monkeypatch.setattr(settings, "presence_gap_seconds", 10)
    from app import service
    service.reset_tracks()
    monkeypatch.setattr(settings, "match_confirm_frames", 1)  # most tests send one frame; the multi-frame tests set it themselves
    service._diag_last.clear()
    # Email: no test may ever reach a real mailbox, even if real Gmail credentials are later put in .env.
    for name in ("gmail_address", "gmail_app_password", "alert_recipient_email", "gmail_oauth_client_id", "gmail_oauth_client_secret"):
        monkeypatch.setattr(settings, name, "")
    from app import notify

    def _no_real_smtp(msg):
        raise AssertionError("a test tried to send a real email")
    monkeypatch.setattr(notify, "smtp_send", _no_real_smtp)
    notify.last_test.clear()
    monkeypatch.setattr(settings, "live_workers_enabled", False)
    monkeypatch.setattr(settings, "incidents_enabled", False)  # the health incident engine has its own tests; no background thread beside the others
    monkeypatch.setattr(settings, "evidence_enabled", False)
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": "admin", "password": "pw-test"}).status_code == 200
        yield c


@pytest.fixture(autouse=True)
def _video_isolation(tmp_path, monkeypatch):
    """Video investigation: videos go to a throwaway folder, no background thread or analysis process is started by the app
    under test (tests call manager.tick() themselves), and the real manager is left as it was."""
    from app import videojobs
    monkeypatch.setattr(settings, "investigation_dir", tmp_path / "investigations")
    monkeypatch.setattr(settings, "video_restrict_acl", False)
    monkeypatch.setattr(settings, "video_require_local", False)
    monkeypatch.setattr(settings, "server_lock_enabled", False)  # lock tests turn it on themselves; the shared lock file is never touched
    fresh = videojobs.Manager()
    monkeypatch.setattr(videojobs, "manager", fresh)
    monkeypatch.setattr(fresh, "start", lambda: None)
    monkeypatch.setattr(fresh, "stop", lambda: None)
    yield


@pytest.fixture(autouse=True)
def csrf_header_on_every_client(monkeypatch):
    """Browsers echo the readable `csrf` cookie in X-CSRF-Token; do the same for every TestClient (and stay out of the way
    when a test sets the header itself). Tests that need a client WITHOUT this behaviour call `client.event_hooks["request"].clear()`."""
    original = TestClient.__init__

    def init(self, *a, **k):
        original(self, *a, **k)

        def hook(request):
            token = self.cookies.get("csrf")
            if token and "x-csrf-token" not in request.headers:
                request.headers["X-CSRF-Token"] = token
        self.event_hooks["request"].append(hook)

    monkeypatch.setattr(TestClient, "__init__", init)


def sign_in_as(client, email, role, org, status="active"):
    """Give `client` a real server-side session for a (created if needed) user, bypassing the password step."""
    from app import auth, db as dbm
    from app.db import Membership, User
    with dbm.session_factory(system=True) as s:
        u = s.scalars(select(User).where(User.organization_id == org, User.email == email)).first()
        if u is None:
            u = User(organization_id=org, email=email, password_hash=None, source="test", status=status)
            s.add(u)
            s.flush()
            s.add(Membership(user_id=u.id, organization_id=org, role=role))
        s.commit()
        uid = u.id
    token = auth.create_session(uid)
    client.cookies.set("session", token)
    client.cookies.set("csrf", auth.csrf_for(token))
    return token


@pytest.fixture
def lena() -> bytes:
    return (FIX / "lena.jpg").read_bytes()


@pytest.fixture
def messi() -> bytes:
    return (FIX / "messi5.jpg").read_bytes()


@pytest.fixture
def relaxed_gates(monkeypatch):
    """The messi5 sample face is only ~30px wide; relax quality gates so it can act as a second identity."""
    monkeypatch.setattr(settings, "min_face_px", 20)
    monkeypatch.setattr(settings, "min_sharpness", 0)


def img(name, data):
    return {"image": (name, data, "image/jpeg")}




def make_cameras_real():
    """Turn the seeded simulated cameras into IP-camera records (no worker runs: live workers are off in tests)."""
    from app import db as dbm
    from app.db import Camera
    with dbm.session_factory(system=True) as s:
        for cam in s.scalars(select(Camera).where(Camera.source_type == "simulated")):
            cam.source_type, cam.status = "ip", "online"
        s.commit()