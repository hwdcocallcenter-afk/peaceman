"""Gmail API transport: alert emails sent over HTTPS (port 443) instead of SMTP (465/587).

Used where security software blocks or breaks Gmail's mail ports. Certificate and host-name checking stay ON (the default
SSL context). Only the "gmail.send" permission is requested: this app can send mail, never read it.

Secrets: the OAuth client id/secret come from the environment; the refresh token is stored ENCRYPTED (the app's Fernet key)
in settings.gmail_token_file, written once by scripts/gmail_authorize.py. None of them is ever logged, returned by the API or
put in an error message. The short-lived access token is kept in memory only.
"""
import base64
import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Callable, Optional

from . import crypto
from .config import settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
SCOPES = "openid email https://www.googleapis.com/auth/gmail.send"  # openid/email only to show WHICH account was authorised
TIMEOUT = 15


class ApiAuthError(Exception):
    """Google refused the saved authorisation (revoked, expired, wrong client). Needs a person: never retried."""


class ApiRefused(Exception):
    """Google refused the message itself (HTTP 4xx). Never retried."""

    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


class ApiTemporary(Exception):
    """Google could not be reached, timed out, or asked us to slow down (429/5xx). Retried a bounded number of times."""


def _post(url: str, body: bytes, headers: dict) -> tuple[int, dict]:
    """POST over verified HTTPS. Returns (status, json). Response bodies are parsed, never logged."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl.create_default_context()) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read() or b"{}")
        except ValueError:
            data = {}
        return e.code, data
    except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError) as e:
        raise ApiTemporary(type(getattr(e, "reason", None) or e).__name__) from e


http_post: Callable[[str, bytes, dict], tuple[int, dict]] = _post  # replaced in tests: nothing real is contacted

_lock = threading.Lock()
_access: dict = {"token": None, "expires": 0.0}


def client_configured() -> bool:
    return bool(settings.gmail_oauth_client_id and settings.gmail_oauth_client_secret)


def authorised() -> bool:
    return settings.gmail_token_file.exists()


def ready() -> bool:
    return client_configured() and authorised()


def save_authorisation(refresh_token: str, account: str = "") -> None:
    """Stores the refresh token encrypted at rest. Overwrites an earlier authorisation."""
    path = settings.gmail_token_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(crypto.encrypt_text(json.dumps({"refresh_token": refresh_token, "account": account})), encoding="utf-8")
    forget_access_token()


def authorised_account() -> str:
    """The Google account that approved sending (shown masked by the caller), or "" if unknown."""
    try:
        return _stored().get("account", "")
    except ApiAuthError:
        return ""


def _stored() -> dict:
    try:
        return json.loads(crypto.decrypt_text(settings.gmail_token_file.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise ApiAuthError("not authorised yet") from None
    except Exception:  # noqa: BLE001 - wrong key or damaged file: say so without details
        raise ApiAuthError("the saved authorisation cannot be read") from None


def forget_access_token() -> None:
    with _lock:
        _access.update(token=None, expires=0.0)


def access_token() -> str:
    """A valid access token, refreshed from the encrypted refresh token when needed."""
    with _lock:
        if _access["token"] and time.time() < _access["expires"] - 60:
            return _access["token"]
        if not client_configured():
            raise ApiAuthError("GMAIL_OAUTH_CLIENT_ID / GMAIL_OAUTH_CLIENT_SECRET are not set")
        body = urllib.parse.urlencode({
            "client_id": settings.gmail_oauth_client_id, "client_secret": settings.gmail_oauth_client_secret,
            "refresh_token": _stored()["refresh_token"], "grant_type": "refresh_token"}).encode()
        code, data = http_post(TOKEN_URL, body, {"Content-Type": "application/x-www-form-urlencoded"})
        if code in (400, 401) and data.get("error") in ("invalid_grant", "invalid_client", "unauthorized_client"):
            raise ApiAuthError(data["error"])  # the error CODE only, never Google's description text
        if code == 429 or code >= 500 or code != 200 or "access_token" not in data:
            raise ApiTemporary(f"token endpoint HTTP {code}")
        _access.update(token=data["access_token"], expires=time.time() + float(data.get("expires_in", 3600)))
        return _access["token"]


def send(msg: EmailMessage) -> str:
    """Sends one message. Returns Gmail's message id ONLY when Gmail accepted it (HTTP 200 with an id)."""
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    body = json.dumps({"raw": raw}).encode()
    for attempt in (1, 2):
        code, data = http_post(SEND_URL, body, {"Authorization": f"Bearer {access_token()}", "Content-Type": "application/json"})
        if code == 200 and data.get("id"):
            return data["id"]
        if code == 401 and attempt == 1:  # the access token expired early: refresh once
            forget_access_token()
            continue
        if code == 401:
            raise ApiAuthError("access token refused")
        if code == 403 and "insufficient" in json.dumps(data).lower():
            raise ApiAuthError("the gmail.send permission was not granted")
        if code == 429 or code >= 500 or code == 200:
            raise ApiTemporary(f"HTTP {code}")
        raise ApiRefused(code)
    raise ApiTemporary("no answer")


def probe() -> None:
    """Proves the saved authorisation works by refreshing the access token. Sends nothing."""
    forget_access_token()
    access_token()


def authorise_url(redirect_uri: str, state: str, challenge: str, login_hint: Optional[str] = None) -> str:
    q = {"client_id": settings.gmail_oauth_client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPES,
         "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    if login_hint:
        q["login_hint"] = login_hint
    return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"


def exchange_code(code: str, redirect_uri: str, verifier: str) -> tuple[str, str]:
    """One-time: authorisation code -> (refresh token, account email). Raises ApiAuthError with a safe reason."""
    body = urllib.parse.urlencode({
        "client_id": settings.gmail_oauth_client_id, "client_secret": settings.gmail_oauth_client_secret, "code": code,
        "code_verifier": verifier, "redirect_uri": redirect_uri, "grant_type": "authorization_code"}).encode()
    status, data = http_post(TOKEN_URL, body, {"Content-Type": "application/x-www-form-urlencoded"})
    if status != 200 or "refresh_token" not in data:
        raise ApiAuthError(data.get("error") or f"HTTP {status}")
    scopes = set((data.get("scope") or "").split())
    if "https://www.googleapis.com/auth/gmail.send" not in scopes:
        raise ApiAuthError("the gmail.send permission was not ticked on Google's consent screen")
    account = ""
    try:  # the id_token came straight from Google over verified HTTPS; only its email claim is read, for display
        payload = data.get("id_token", "").split(".")[1]
        account = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("email", "")
    except (IndexError, ValueError):
        pass
    return data["refresh_token"], account
