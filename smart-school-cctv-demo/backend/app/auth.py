"""Authentication: Argon2id passwords, server-side revocable sessions, TOTP MFA, CSRF, lockout, atomic rate limiting.

The auth tables (users, memberships, auth_sessions, rate_limits) are platform-level, not tenant-scoped: login has to find
the account before the organization is known. Only this module touches them, always through ``system`` sessions.
Nothing here logs or returns passwords, tokens, TOTP secrets or hashes.
"""
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from sqlalchemy import delete, select, text, update

from . import audit, crypto
from .config import settings
from .db import AuthSession, Membership, User, session_factory, utcnow

_ph = PasswordHasher()  # Argon2id with the library's current recommended parameters
_dummy: Optional[str] = None
ROLE_OF = {"org_admin": "admin", "reviewer": "reviewer"}  # membership role -> role the routes understand (RBAC comes later)
THROTTLED = "Too many attempts; try again later."
MFA_MAX_ATTEMPTS = 5


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Principal:
    user_id: int
    username: str
    role: str
    org_id: int
    token_hash: str


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored: str, password: str) -> bool:
    try:
        return _ph.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


def _dummy_hash() -> str:
    global _dummy
    if _dummy is None:
        _dummy = _ph.hash(secrets.token_urlsafe(16))
    return _dummy


# ---------------------------------------------------------------- atomic rate limiting / lockout
def rate_limit(key: str, limit: int, window_s: float) -> bool:
    """Count one hit on ``key`` in a fixed window with a single atomic upsert; False once the limit is exceeded."""
    now = time.time()
    with session_factory(system=True) as s:
        n = s.execute(text(
            "INSERT INTO rate_limits (key, window_start, count) VALUES (:k, :now, 1) "
            "ON CONFLICT (key) DO UPDATE SET "
            "count = CASE WHEN rate_limits.window_start <= :cutoff THEN 1 ELSE rate_limits.count + 1 END, "
            "window_start = CASE WHEN rate_limits.window_start <= :cutoff THEN :now ELSE rate_limits.window_start END "
            "RETURNING count"), {"k": key, "now": now, "cutoff": now - window_s}).scalar()
        s.commit()
    return n <= limit


def _ukey(username: str) -> str:
    return hashlib.sha256(username.strip().lower().encode()).hexdigest()[:32]


def _locked(ukey: str) -> bool:
    """Lockout is tracked per username whether or not the account exists, so the response never reveals which names are real."""
    with session_factory(system=True) as s:
        until = s.execute(text("SELECT window_start FROM rate_limits WHERE key = :k"), {"k": f"lock:{ukey}"}).scalar()
    return until is not None and until > time.time()


def _record_failure(ukey: str) -> None:
    window = settings.lockout_minutes * 60
    if not rate_limit(f"fail:{ukey}", settings.login_max_failures - 1, window):  # this was the Nth failure
        with session_factory(system=True) as s:
            s.execute(text(
                "INSERT INTO rate_limits (key, window_start, count) VALUES (:k, :until, 1) "
                "ON CONFLICT (key) DO UPDATE SET window_start = :until, count = 1"),
                {"k": f"lock:{ukey}", "until": time.time() + window})
            s.execute(text("DELETE FROM rate_limits WHERE key = :k"), {"k": f"fail:{ukey}"})
            s.commit()


def _clear_failures(ukey: str) -> None:
    with session_factory(system=True) as s:
        s.execute(text("DELETE FROM rate_limits WHERE key = :k"), {"k": f"fail:{ukey}"})
        s.commit()


def cleanup() -> None:
    cutoff = utcnow() - timedelta(days=7)
    with session_factory(system=True) as s:
        s.execute(delete(AuthSession).where((AuthSession.expires_at < cutoff) | (AuthSession.revoked_at < cutoff)))
        s.execute(text("DELETE FROM rate_limits WHERE window_start < :c AND key NOT LIKE 'lock:%'"), {"c": time.time() - 86400})
        s.execute(text("DELETE FROM rate_limits WHERE key LIKE 'lock:%' AND window_start < :c"), {"c": time.time()})
        s.commit()


# ---------------------------------------------------------------- accounts
def sync_env_accounts() -> None:
    """The two accounts configured in .env become real users in the default organization. Changing the password in
    .env updates the stored hash (and signs that account out); an empty password disables the account."""
    org = settings.default_org_id
    for role, username, password in (("org_admin", settings.admin_username, settings.admin_password),
                                     ("reviewer", settings.reviewer_username, settings.reviewer_password)):
        with session_factory(system=True) as s:
            u = s.scalars(select(User).where(User.organization_id == org, User.email == username)).first()
            if u is not None and u.source != "env":
                continue  # never take over a non-bootstrap account
            if not password:
                if u is not None and u.status != "disabled":
                    u.status = "disabled"
                    _revoke_all(s, u.id)
                    s.commit()
                continue
            if u is None:
                u = User(organization_id=org, email=username, password_hash=hash_password(password), source="env")
                s.add(u)
                s.flush()
                s.add(Membership(user_id=u.id, organization_id=org, role=role))
            else:
                if not u.password_hash or not verify_password(u.password_hash, password):
                    u.password_hash = hash_password(password)
                    _revoke_all(s, u.id)
                u.status = "active"
                m = s.scalars(select(Membership).where(Membership.user_id == u.id, Membership.organization_id == org)).first()
                if m is None:
                    s.add(Membership(user_id=u.id, organization_id=org, role=role))
                elif m.role != role:
                    m.role = role
            s.commit()


def _role(s, user: User) -> Optional[str]:
    m = s.scalars(select(Membership).where(Membership.user_id == user.id, Membership.organization_id == user.organization_id)).first()
    return ROLE_OF.get(m.role) if m else None


def _audit(org: int, actor: str, role: str, action: str, status: int) -> None:
    with session_factory(system=True) as s:  # explicit organization: the actor may not be signed in yet
        audit.log(s, actor[:64], role, action, status, org_id=org)


# ---------------------------------------------------------------- sessions
def create_session(user_id: int, ip: str = "", kind: str = "session") -> str:
    token = secrets.token_urlsafe(32)
    life = timedelta(hours=settings.session_hours) if kind == "session" else timedelta(minutes=settings.mfa_challenge_minutes)
    with session_factory(system=True) as s:
        s.add(AuthSession(token_hash=_h(token), kind=kind, user_id=user_id, expires_at=utcnow() + life, ip=ip[:64]))
        s.commit()
    return token


def _revoke_all(s, user_id: int, keep_hash: Optional[str] = None) -> None:
    q = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)).values(revoked_at=utcnow())
    if keep_hash:
        q = q.where(AuthSession.token_hash != keep_hash)
    s.execute(q)


def revoke_session(token: Optional[str]) -> None:
    if not token:
        return
    with session_factory(system=True) as s:
        s.execute(update(AuthSession).where(AuthSession.token_hash == _h(token), AuthSession.revoked_at.is_(None))
                  .values(revoked_at=utcnow()))
        s.commit()


def revoke_user_sessions(user_id: int, keep_token: Optional[str] = None) -> None:
    with session_factory(system=True) as s:
        _revoke_all(s, user_id, _h(keep_token) if keep_token else None)
        s.commit()


def resolve_session(token: Optional[str]) -> Optional[Principal]:
    if not token or len(token) > 200:
        return None
    now = utcnow()
    with session_factory(system=True) as s:
        row = s.scalars(select(AuthSession).where(AuthSession.token_hash == _h(token), AuthSession.kind == "session",
                                                   AuthSession.revoked_at.is_(None))).first()
        if row is None or row.expires_at <= now or row.last_seen_at < now - timedelta(minutes=settings.session_idle_minutes):
            return None
        user = s.get(User, row.user_id)
        if user is None or user.status != "active" or user.organization_id is None:
            return None
        role = _role(s, user)
        if role is None:
            return None
        if row.last_seen_at < now - timedelta(seconds=60):  # one write a minute at most
            row.last_seen_at = now
            s.commit()
        return Principal(user.id, user.email, role, user.organization_id, row.token_hash)


def csrf_for(token: str) -> str:
    return hmac.new(settings.session_secret.encode(), b"csrf:" + _h(token).encode(), hashlib.sha256).hexdigest()


def csrf_ok(p: Principal, supplied: Optional[str]) -> bool:
    expected = hmac.new(settings.session_secret.encode(), b"csrf:" + p.token_hash.encode(), hashlib.sha256).hexdigest()
    return bool(supplied) and hmac.compare_digest(expected, supplied)


# ---------------------------------------------------------------- login
def login(username: str, password: str, ip: str) -> tuple[str, str, Optional[Principal]]:
    """Password step. Returns ("session", token, user info) or ("mfa", challenge_token, None)."""
    if not rate_limit(f"login-ip:{ip}", settings.login_attempts_per_minute, 60):
        raise AuthError(429, THROTTLED)
    ukey = _ukey(username)
    if _locked(ukey):
        raise AuthError(429, THROTTLED)
    org = settings.default_org_id  # accounts are looked up in the default organization until org-qualified login exists
    with session_factory(system=True) as s:
        u = s.scalars(select(User).where(User.organization_id == org, User.email == username)).first()
        usable = u is not None and u.status == "active" and bool(u.password_hash)
        valid = verify_password(u.password_hash if usable else _dummy_hash(), password)  # always one Argon2 verification
        role = _role(s, u) if usable else None
        ok = bool(usable and valid and role)
        if ok:
            if _ph.check_needs_rehash(u.password_hash):
                u.password_hash = hash_password(password)
            uid, name, mfa = u.id, u.email, u.mfa_enabled
            s.commit()
        else:
            audit.log(s, username[:64], "", "login failed", 401, org_id=org)
    if not ok:  # counters are written after the lookup session is closed (SQLite allows one writer at a time)
        _record_failure(ukey)
        raise AuthError(401, "Invalid credentials.")
    _clear_failures(ukey)
    if mfa:
        return "mfa", create_session(uid, ip, "mfa_challenge"), None
    return "session", create_session(uid, ip), _finish(uid, name, role, org)


def _finish(uid: int, name: str, role: str, org: int) -> Principal:
    with session_factory(system=True) as s:
        s.execute(update(User).where(User.id == uid).values(last_login_at=utcnow()))
        s.commit()
    _audit(org, name, role, "login", 200)
    return Principal(uid, name, role, org, "")


def complete_mfa(challenge: str, code: str, ip: str) -> tuple[str, Principal]:
    if not rate_limit(f"login-ip:{ip}", settings.login_attempts_per_minute, 60):
        raise AuthError(429, THROTTLED)
    now = utcnow()
    with session_factory(system=True) as s:
        row = s.scalars(select(AuthSession).where(AuthSession.token_hash == _h(challenge or ""), AuthSession.kind == "mfa_challenge",
                                                   AuthSession.revoked_at.is_(None))).first()
        if row is None or row.expires_at <= now:
            raise AuthError(401, "Verification expired; sign in again.")
        n = s.execute(update(AuthSession).where(AuthSession.id == row.id).values(attempts=AuthSession.attempts + 1)
                      .returning(AuthSession.attempts)).scalar()
        s.commit()
        if n > MFA_MAX_ATTEMPTS:
            row.revoked_at = now
            s.commit()
            raise AuthError(429, THROTTLED)
        user = s.get(User, row.user_id)
        role = _role(s, user) if user and user.status == "active" else None
        org = user.organization_id if user else None
        if not (role and user.mfa_enabled and verify_totp(s, user, code)):
            audit.log(s, (user.email if user else "?")[:64], "", "mfa failed", 401, org_id=org or settings.default_org_id)
            raise AuthError(401, "Invalid code.")
        row.revoked_at = now
        uid, name = user.id, user.email
        s.commit()
    return create_session(uid, ip), _finish(uid, name, role, org)


# ---------------------------------------------------------------- TOTP
def verify_totp(s, user: User, code: str) -> bool:
    """Accept a code from the previous, current or next 30 s step, once only (replay guard, updated atomically)."""
    if not user.mfa_secret_enc or not (code or "").strip().isdigit():
        return False
    totp = pyotp.TOTP(crypto.decrypt_text(user.mfa_secret_enc.decode()))
    cur = int(time.time() // 30)
    for step in (cur - 1, cur, cur + 1):
        if hmac.compare_digest(totp.at(step * 30), code.strip()):
            won = s.execute(update(User).where(User.id == user.id, (User.mfa_last_step.is_(None)) | (User.mfa_last_step < step))
                            .values(mfa_last_step=step)).rowcount
            s.commit()
            return won == 1
    return False


def mfa_begin(user_id: int) -> tuple[str, str]:
    secret = pyotp.random_base32()
    with session_factory(system=True) as s:
        u = s.get(User, user_id)
        if u.mfa_enabled:
            raise AuthError(409, "MFA is already enabled; disable it first.")
        u.mfa_secret_enc = crypto.encrypt_text(secret).encode()
        s.commit()
        return secret, pyotp.TOTP(secret).provisioning_uri(name=u.email, issuer_name=settings.mfa_issuer)


def mfa_enable(user_id: int, code: str) -> None:
    with session_factory(system=True) as s:
        u = s.get(User, user_id)
        if u.mfa_enabled or not u.mfa_secret_enc:
            raise AuthError(409, "Start MFA setup first.")
        if not verify_totp(s, u, code):
            raise AuthError(401, "Invalid code.")
        u.mfa_enabled = True
        s.commit()


def mfa_disable(user_id: int, password: str, code: str, keep_token: Optional[str]) -> None:
    with session_factory(system=True) as s:
        u = s.get(User, user_id)
        if not u.mfa_enabled:
            raise AuthError(409, "MFA is not enabled.")
        if not (u.password_hash and verify_password(u.password_hash, password)) or not verify_totp(s, u, code):
            raise AuthError(401, "Invalid password or code.")
        u.mfa_enabled, u.mfa_secret_enc, u.mfa_last_step = False, None, None
        _revoke_all(s, u.id, _h(keep_token) if keep_token else None)
        s.commit()
