"""Authentication foundations: Argon2id, server-side sessions, CSRF, lockout, atomic rate limiting, TOTP MFA."""
import hashlib
import threading
import time
from datetime import timedelta

import pyotp
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app import auth
from app import db as dbm
from app.config import settings
from app.db import AuthSession, User, utcnow
from app.main import app


def fresh():
    return TestClient(app)


def login(c, user="admin", pw="pw-test"):
    return c.post("/api/auth/login", json={"username": user, "password": pw})


def user_row(email="admin"):
    with dbm.session_factory(system=True) as s:
        return s.scalars(select(User).where(User.email == email)).first()


# ------------------------------------------------------------------ passwords and accounts
def test_passwords_are_argon2id_and_env_accounts_are_real_users(client):
    for email, pw in (("admin", "pw-test"), ("rev", "rev-pw")):
        u = user_row(email)
        assert u.password_hash.startswith("$argon2id$") and pw not in u.password_hash and u.source == "env"
    assert auth.verify_password(user_row("admin").password_hash, "pw-test") and not auth.verify_password(user_row().password_hash, "x")


def test_env_password_change_updates_hash_and_signs_out_and_empty_password_disables(client, monkeypatch):
    other = fresh()
    assert login(other).status_code == 200 and other.get("/api/auth/me").status_code == 200
    monkeypatch.setattr(settings, "admin_password", "new-pw")
    monkeypatch.setattr(settings, "reviewer_password", "")
    auth.sync_env_accounts()
    assert other.get("/api/auth/me").status_code == 401
    assert login(fresh(), "admin", "pw-test").status_code == 401 and login(fresh(), "admin", "new-pw").status_code == 200
    assert login(fresh(), "rev", "rev-pw").status_code == 401  # disabled


# ------------------------------------------------------------------ sessions
def test_session_cookie_is_opaque_and_only_its_hash_is_stored(client):
    r = login(fresh())
    cookies = r.headers.get_list("set-cookie")
    session = next(c for c in cookies if c.startswith("session="))
    csrf = next(c for c in cookies if c.startswith("csrf="))
    assert "HttpOnly" in session and "SameSite=strict" in session and "HttpOnly" not in csrf
    token = client.cookies.get("session")
    assert len(token) >= 40 and "|" not in token and "." not in token
    with dbm.session_factory(system=True) as s:
        rows = s.scalars(select(AuthSession)).all()
        assert any(x.token_hash == hashlib.sha256(token.encode()).hexdigest() for x in rows)
        assert not any(token in repr(vars(x)) for x in rows)


def test_logout_revokes_server_side_even_if_the_cookie_is_replayed(client):
    replay = fresh()
    replay.cookies.set("session", client.cookies.get("session"))
    assert replay.get("/api/auth/me").status_code == 200
    client.post("/api/auth/logout")
    assert replay.get("/api/auth/me").status_code == 401


def test_logout_all_revokes_every_session_of_the_user(client):
    second = fresh()
    login(second)
    assert second.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout-all").status_code == 200
    assert second.get("/api/auth/me").status_code == 401 and client.get("/api/auth/me").status_code == 401


def test_idle_and_absolute_timeouts(client):
    token = client.cookies.get("session")
    h = hashlib.sha256(token.encode()).hexdigest()
    with dbm.session_factory(system=True) as s:
        s.execute(update(AuthSession).where(AuthSession.token_hash == h)
                  .values(last_seen_at=utcnow() - timedelta(minutes=settings.session_idle_minutes + 1)))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401  # idle too long
    c2 = fresh()
    login(c2)
    h2 = hashlib.sha256(c2.cookies.get("session").encode()).hexdigest()
    with dbm.session_factory(system=True) as s:
        s.execute(update(AuthSession).where(AuthSession.token_hash == h2).values(expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    assert c2.get("/api/auth/me").status_code == 401  # absolute lifetime over


def test_disabled_user_loses_access_immediately(client):
    with dbm.session_factory(system=True) as s:
        s.execute(update(User).where(User.email == "admin").values(status="disabled"))
        s.commit()
    assert client.get("/api/auth/me").status_code == 401


# ------------------------------------------------------------------ CSRF
def test_csrf_is_required_for_every_state_change(client):
    client.event_hooks["request"].clear()  # behave like a page that forgot the header
    assert client.get("/api/auth/me").status_code == 200  # reads need no token
    assert client.post("/api/ai/daily-summary", json={}).status_code == 403
    assert client.post("/api/ai/daily-summary", json={}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    good = client.cookies.get("csrf")
    assert client.post("/api/ai/daily-summary", json={}, headers={"X-CSRF-Token": good}).status_code == 200
    other = fresh()
    login(other)  # another session's token does not work here
    assert client.post("/api/ai/daily-summary", json={}, headers={"X-CSRF-Token": other.cookies.get("csrf")}).status_code == 403


# ------------------------------------------------------------------ lockout and rate limiting
def test_lockout_applies_to_real_and_unknown_names_alike_and_resets_on_success(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_minute", 1000)
    for name in ("admin", "nobody-here"):
        c = fresh()
        codes = [login(c, name, "bad").status_code for _ in range(5)]
        assert codes == [401] * 5
        assert login(c, name, "pw-test").status_code == 429  # locked, even with the right password
    ukey = auth._ukey("admin")
    with dbm.session_factory(system=True) as s:  # time passes: the lock window ends
        s.execute(text("UPDATE rate_limits SET window_start = :t WHERE key = :k"), {"t": time.time() - 1, "k": f"lock:{ukey}"})
        s.commit()
    assert login(fresh(), "admin", "pw-test").status_code == 200
    c = fresh()  # a success wipes earlier failures, so slow guessing never accumulates
    for _ in range(2):
        assert [login(c, "rev", "bad").status_code for _ in range(4)] == [401] * 4
        assert login(c, "rev", "rev-pw").status_code == 200


def test_per_address_rate_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_minute", 4)  # the signed-in fixture already used one attempt
    c = fresh()
    assert [login(c, "admin", "bad").status_code for _ in range(3)] == [401] * 3
    assert login(c, "admin", "pw-test").status_code == 429


def test_rate_limit_counter_is_atomic_under_concurrency(client):
    results, lock = [], threading.Lock()

    def hit():
        ok = auth.rate_limit("t:atomic", 10, 60)
        with lock:
            results.append(ok)
    threads = [threading.Thread(target=hit) for _ in range(30)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 30 and sum(results) == 10


def test_auth_events_are_audited_without_secrets(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_minute", 1000)
    login(fresh(), "admin", "super-secret-wrong-pw")
    text_ = client.get("/api/audit").text
    assert "login failed" in text_ and "super-secret-wrong-pw" not in text_ and client.cookies.get("session") not in text_


# ------------------------------------------------------------------ TOTP MFA
def enroll(c):
    secret = c.post("/api/auth/mfa/setup").json()["secret"]
    totp = pyotp.TOTP(secret)
    assert c.post("/api/auth/mfa/enable", json={"code": totp.now()}).status_code == 200
    return secret, totp


def later(totp, steps=1):
    return totp.at(time.time() + 30 * steps)  # a code from a newer step than the one used while enrolling


def test_mfa_secret_is_stored_encrypted_and_setup_is_not_active_until_confirmed(client):
    secret = client.post("/api/auth/mfa/setup").json()["secret"]
    u = user_row()
    assert not u.mfa_enabled and u.mfa_secret_enc and secret.encode() not in u.mfa_secret_enc
    assert client.post("/api/auth/mfa/enable", json={"code": "000000"}).status_code == 401
    assert not user_row().mfa_enabled


def test_mfa_login_flow_replay_and_challenge_limits(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_minute", 1000)
    _, totp = enroll(client)
    client.post("/api/auth/logout")
    c = fresh()
    r = login(c)
    assert r.json()["mfa_required"] is True and c.cookies.get("session") is None  # password alone gives no session
    challenge = r.json()["challenge"]
    c.cookies.set("session", challenge)
    assert c.get("/api/auth/me").status_code == 401  # a challenge is not a session
    c.cookies.clear()
    assert c.post("/api/auth/login/mfa", json={"challenge": challenge, "code": "123456"}).status_code == 401
    code = later(totp)
    ok = c.post("/api/auth/login/mfa", json={"challenge": challenge, "code": code})
    assert ok.status_code == 200 and c.get("/api/auth/me").status_code == 200
    again = fresh().post("/api/auth/login", json={"username": "admin", "password": "pw-test"}).json()["challenge"]
    replay = fresh().post("/api/auth/login/mfa", json={"challenge": again, "code": code})
    assert replay.status_code == 401  # the same code cannot be used twice
    third = login(fresh()).json()["challenge"]
    codes = [fresh().post("/api/auth/login/mfa", json={"challenge": third, "code": "000000"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429  # attempts are capped...
    assert fresh().post("/api/auth/login/mfa", json={"challenge": third, "code": later(totp, 1)}).status_code == 401  # ...and the challenge dies


def test_mfa_disable_needs_password_and_a_fresh_code(client):
    _, totp = enroll(client)
    assert client.post("/api/auth/mfa/disable", json={"password": "wrong", "code": later(totp)}).status_code == 401
    assert client.post("/api/auth/mfa/disable", json={"password": "pw-test", "code": later(totp)}).status_code == 200
    u = user_row()
    assert not u.mfa_enabled and u.mfa_secret_enc is None
    assert "mfa_required" not in login(fresh()).json()
