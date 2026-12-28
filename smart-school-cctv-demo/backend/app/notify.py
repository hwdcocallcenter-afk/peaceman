"""Notifications for reliable identity matches. Local-first: nothing leaves the machine unless SMS or Gmail is configured.

Email (Gmail SMTP) carries the alert text only: no photographs, video frames or embeddings. Credentials come from the
environment (GMAIL_ADDRESS, GMAIL_APP_PASSWORD, ALERT_RECIPIENT_EMAIL) and are never logged or returned. One email per alert
at most (a unique database index), and the delivery log says "sent" only after Gmail accepted the message.

An SMS contains the alert text only (registered name unless NOTIFY_INCLUDE_NAME=false, camera, site, time, similarity).
It never contains photographs, video frames or embeddings. Delivery status is recorded truthfully: if SMS is not
configured the log says "unavailable", never "sent".
"""
import base64
import json
import logging
import re
import smtplib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable, Optional

from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError

from . import crypto, gmail_api, messages
from .config import settings
from .db import Alert, Event, NotificationLog, NotificationRecipient, session_factory, utcnow

log = logging.getLogger("notify")
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")  # E.164
IDENTITY_KINDS = ("recognition", "cross_branch", "rule_match")  # unknown faces and technical events never notify

# Injectable for tests: (url, form dict, account sid, auth token) -> HTTP status code
Transport = Callable[[str, dict, str, str], int]


def _http_post(url: str, form: dict, user: str, password: str) -> int:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


transport: Transport = _http_post


def sms_configured() -> bool:
    return (settings.sms_provider == "twilio" and bool(settings.twilio_account_sid)
            and bool(settings.twilio_auth_token) and bool(settings.twilio_from))


def mask(phone: str) -> str:
    return phone[:3] + "*" * max(len(phone) - 6, 3) + phone[-3:]


def valid_phone(p: str) -> bool:
    return bool(PHONE_RE.match(p))


def message_for(alert: Alert) -> str:
    e = alert.event
    who = (f"{e.student.full_name} ({e.student.student_code})" if settings.notify_include_name else e.student.student_code) \
        if e.student else "a registered person"
    score = f"{e.similarity:.2f}" if e.similarity is not None else "n/a"
    where = f"{e.camera.code} {e.camera.name}" + (f" ({e.camera.district} district, configured label)" if e.camera.district else "")
    return (f"Possible match: {who} - {where}, {e.observed_branch.name}, "
            f"{e.ts.strftime('%Y-%m-%d %H:%M')} UTC, similarity {score}. This is an identification candidate, "
            f"not proof; please verify before acting.")


def _send_sms(to: str, body: str) -> tuple[str, str]:
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json"
    try:
        code = transport(url, {"To": to, "From": settings.twilio_from, "Body": body},
                         settings.twilio_account_sid, settings.twilio_auth_token)
    except Exception as e:  # noqa: BLE001 - never include the number or token in the log
        return "failed", f"transport error: {type(e).__name__}"
    return ("sent", f"provider accepted (HTTP {code})") if 200 <= code < 300 else ("failed", f"provider rejected (HTTP {code})")


def dispatch(alert_id: int, org_id: int) -> list[dict]:
    """Notify every eligible recipient of one alert and record what really happened. Safe to call from any thread."""
    out = []
    with session_factory(org_id=org_id) as s:
        alert = s.get(Alert, alert_id)
        if (alert is None or alert.kind not in IDENTITY_KINDS or alert.event.student is None
                or alert.event.input_source == "sample"):  # unknown faces, technical events and seeded sample rows never notify
            return out
        body = message_for(alert)
        obs_branch = alert.event.observed_branch_id
        for r in s.scalars(select(NotificationRecipient).where(NotificationRecipient.enabled.is_(True))):
            sites = {int(x) for x in r.branch_ids.split(",") if x.strip().isdigit()}
            if sites and obs_branch not in sites:
                continue
            if r.channel != "sms":
                status, detail = "unavailable", f"channel '{r.channel}' is not supported"
            elif not sms_configured():
                status, detail = "unavailable", "SMS is not configured on this system; no message was sent"
            else:
                status, detail = _send_sms(crypto.decrypt_text(r.destination_enc), body)
            s.add(NotificationLog(alert_id=alert.id, recipient_id=r.id, recipient_name=r.name, channel=r.channel,
                                  status=status, detail=detail))
            out.append({"recipient": r.name, "status": status})
        s.commit()
        if email_eligible(alert):
            out += _email_for_alert(s, alert, org_id)
    return out


run_inline = False  # tests set True for deterministic delivery


def dispatch_async(alert_id: int, org_id: int) -> None:
    """Fire-and-forget so a slow SMS provider can never delay recognition."""
    if run_inline:
        dispatch(alert_id, org_id)
        return

    def run():
        try:
            dispatch(alert_id, org_id)
        except Exception as e:  # noqa: BLE001
            log.warning("notification dispatch failed: %s", type(e).__name__)
    threading.Thread(target=run, daemon=True, name=f"notify-{alert_id}").start()


# ---------------------------------------------------------------- email (Gmail SMTP)
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
SMTP_HOST, SMTP_PORT, SMTP_STARTTLS_PORT = "smtp.gmail.com", 465, 587
via = ""  # which secure method the last real connection used (shown in delivery details; never a secret)
RETRY_DELAYS = (2.0, 6.0)  # seconds before each further attempt; only for temporary network failures
CONNECT_TIMEOUT = 12  # seconds for each connection step, so a silent network cannot hold an alert for long
RETRY_AFTER = timedelta(minutes=2)  # a later, separate round for alerts that Gmail could not be reached for
MAX_ROUNDS = 4  # rounds in total (each round is one attempt), then the alert stays "failed" with its reason
KIND_LABEL = {"recognition": "Registered person recognised", "cross_branch": "Cross-site warning", "rule_match": "Rule triggered"}
last_test: dict = {}
_test_lock = threading.Lock()


def severity(kind: str, priority: str) -> str:
    """high = a rule marked high priority; medium = a cross-site or rule match; low = a registered person at their own site."""
    if priority == "high":
        return "high"
    return "medium" if kind in ("cross_branch", "rule_match") else "low"


def _clean(s: object) -> str:
    return " ".join(str(s).split())  # no line breaks can ever reach a mail header


def email_transport() -> str:
    """"gmail_api" (HTTPS) or "smtp". auto = the Gmail API once it has been authorised, otherwise SMTP."""
    t = settings.email_transport
    if t in ("gmail_api", "smtp"):
        return t
    return "gmail_api" if gmail_api.ready() else "smtp"


def email_problem() -> Optional[str]:
    """Why email cannot be sent (None = fully configured). Never contains a secret."""
    if email_transport() == "gmail_api":
        missing = [n for n, v in (("GMAIL_ADDRESS", settings.gmail_address), ("ALERT_RECIPIENT_EMAIL", settings.alert_recipient_email),
                                  ("GMAIL_OAUTH_CLIENT_ID", settings.gmail_oauth_client_id),
                                  ("GMAIL_OAUTH_CLIENT_SECRET", settings.gmail_oauth_client_secret)) if not v]
        if not missing and not gmail_api.authorised():
            return "is not authorised yet: run backend/scripts/gmail_authorize.py once"
    else:
        missing = [n for n, v in (("GMAIL_ADDRESS", settings.gmail_address), ("GMAIL_APP_PASSWORD", settings.gmail_app_password),
                                  ("ALERT_RECIPIENT_EMAIL", settings.alert_recipient_email)) if not v]
    if missing:
        return "is not configured: set " + ", ".join(missing)
    if not EMAIL_RE.match(settings.gmail_address):
        return "is not configured correctly: GMAIL_ADDRESS is not a valid email address"
    if not EMAIL_RE.match(settings.alert_recipient_email):
        return "is not configured correctly: ALERT_RECIPIENT_EMAIL is not a valid email address"
    return None


def email_configured() -> bool:
    return email_problem() is None


def mask_email(a: str) -> str:
    local, _, domain = (a or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else ""


_tl = threading.local()  # per sending thread: where the current attempt is (a label only, never a secret)
_preferred = ""  # "ssl" or "starttls": the method that last worked, tried first next time


def _at(stage: str) -> None:
    _tl.stage = stage


LOCAL_ABORT = ("the connection was cut by software on THIS computer (Windows error 10053), not by Gmail; antivirus email "
               "scanning such as Avast Mail Shield does this: exclude smtp.gmail.com or turn off its email scanning")


def _locally_aborted(e: BaseException) -> bool:
    """Windows error 10053: "an established connection was aborted by the software in your host machine"."""
    for x in (e, e.__context__, e.__cause__):
        if isinstance(x, ConnectionAbortedError) or getattr(x, "winerror", None) == 10053:
            return True
    return "10053" in str(e)


def _describe(e: BaseException) -> str:
    """Safe, specific failure text: the error type and the step it happened in. Never server text, addresses or passwords."""
    text = f"{type(e).__name__} during {getattr(_tl, 'stage', 'connection')}"
    return f"{text}: {LOCAL_ABORT}" if _locally_aborted(e) else text


def _open(method: str, ctx: ssl.SSLContext) -> tuple[smtplib.SMTP, str]:
    """Connect, secure and greet Gmail with ONE method. The certificate chain and host name are verified (ctx) before anything
    else is sent; no credentials are sent here."""
    if method == "ssl":
        _at(f"TLS connection on port {SMTP_PORT}")
        return smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=CONNECT_TIMEOUT, context=ctx), f"port {SMTP_PORT} (SSL)"
    _at(f"connection on port {SMTP_STARTTLS_PORT}")
    s = smtplib.SMTP(SMTP_HOST, SMTP_STARTTLS_PORT, timeout=CONNECT_TIMEOUT)
    try:
        s.ehlo()
        _at(f"STARTTLS on port {SMTP_STARTTLS_PORT}")
        s.starttls(context=ctx)
        s.ehlo()
    except BaseException:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
        raise
    return s, f"port {SMTP_STARTTLS_PORT} (STARTTLS)"


def _gmail_run(action: Callable[[smtplib.SMTP], object]) -> None:
    """Open a verified connection, sign in, run `action`. Port 465 (implicit TLS) and port 587 (STARTTLS) are both tried, the one
    that last worked first. The other method is tried when the first cannot be connected, secured or signed in over (an untrusted
    certificate, or the connection being closed on us, as antivirus mail scanners such as Avast Mail Shield can do). Certificate
    and host name checking is ON for both and is never relaxed. A wrong password, a refused address or a failure while the message
    itself is being sent is NOT retried on the other method (the answer would be the same, or the message could be sent twice)."""
    global via, _preferred
    ctx = ssl.create_default_context()
    methods = ["starttls", "ssl"] if _preferred == "starttls" else ["ssl", "starttls"]
    cert_err: Optional[BaseException] = None
    other_err: Optional[BaseException] = None
    other_stage = ""
    for method in methods:
        _at("start")
        try:
            s, label = _open(method, ctx)
            with s:
                via = label
                _at(f"sign-in on {label}")
                s.login(settings.gmail_address, settings.gmail_app_password)
                _at(f"sending on {label}")
                action(s)
            _preferred = method
            return
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
            raise
        except ssl.SSLCertVerificationError as e:
            cert_err = cert_err or e
        except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
            if getattr(_tl, "stage", "").startswith("sending"):
                raise  # the message may already be with Gmail: never send it a second time on another connection
            stage = getattr(_tl, "stage", "")
            if other_err is None or stage.startswith("sign-in"):  # keep the failure that got furthest
                other_err, other_stage = e, stage
    # Report the method that got furthest. A connection that passed the certificate check and then failed at sign-in says more
    # than the other port's untrusted certificate (regression: that cause was hidden behind "certificate not trusted").
    if other_err is not None and (cert_err is None or other_stage.startswith("sign-in")):
        _at(other_stage)
        raise other_err
    raise cert_err  # type: ignore[misc]


def _gmail_send(msg: EmailMessage) -> None:
    def deliver(s: smtplib.SMTP) -> None:
        refused = s.send_message(msg)
        if refused:  # Gmail accepted the connection but not the recipient: that is not a delivery
            raise smtplib.SMTPRecipientsRefused(refused)
    _gmail_run(deliver)


def _api_send(msg: EmailMessage) -> None:
    global via
    via = "Gmail API (HTTPS)"
    gmail_api.send(msg)


def _send_by_transport(msg: EmailMessage) -> None:
    (_api_send if email_transport() == "gmail_api" else _gmail_send)(msg)


smtp_send: Callable[[EmailMessage], None] = _send_by_transport  # replaced in tests: nothing real is contacted


UNTRUSTED_CERT = ("This computer does not trust the security certificate Gmail presented. An antivirus or firewall that scans secure "
                  "email (for example Avast Mail Shield) is probably intercepting the connection: turn off its email/SSL scanning for "
                  "smtp.gmail.com, then restart the app. Certificate checking is never switched off.")


def send_email(msg: EmailMessage, retries: bool = True) -> tuple[str, str]:
    """("sent" | "failed", detail). Detail never contains the password, addresses or server text."""
    delays = (0.0,) + (tuple(RETRY_DELAYS) if retries else ())
    last = "unknown"
    for n, delay in enumerate(delays, 1):
        if delay:
            time.sleep(delay)
        try:
            smtp_send(msg)
            return "sent", f"accepted by {SMTP_HOST}" + (f" via {via}" if via else "") + (f" on attempt {n}" if n > 1 else "")
        except smtplib.SMTPAuthenticationError:
            return "failed", ("Gmail rejected the sign-in: check GMAIL_ADDRESS and use a 16-character app password "
                              "(2-Step Verification must be on)")
        except ssl.SSLCertVerificationError:
            return "failed", UNTRUSTED_CERT  # permanent until the computer's security software is changed: no point retrying
        except gmail_api.ApiAuthError as e:
            return "failed", (f"Google refused the saved Gmail API authorisation ({e}): run backend/scripts/gmail_authorize.py "
                              "again, then restart the app")
        except gmail_api.ApiRefused as e:
            return "failed", f"the Gmail API refused the message ({e})"
        except gmail_api.ApiTemporary as e:
            last = f"Gmail API {e}"  # temporary: try again
            continue
        except smtplib.SMTPRecipientsRefused:
            return "failed", "Gmail refused the recipient address"
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
            return "failed", f"Gmail refused the message (SMTP {getattr(e, 'smtp_code', '?')})"
        except (smtplib.SMTPException, socket.timeout, TimeoutError, ConnectionError, OSError, ssl.SSLError) as e:
            last = _describe(e)  # temporary: try again
        except Exception as e:  # noqa: BLE001
            return "failed", f"unexpected error: {type(e).__name__}"
    return "failed", f"could not reach Gmail after {len(delays)} attempt(s) ({last}); the alert itself was recorded"


_ROUND = re.compile(r"\[round (\d+)\]$")


def retry_temporary_failures() -> int:
    """Automatic, bounded second chance: an eligible alert whose email failed only because Gmail could not be reached is tried
    again a few minutes later, at most MAX_ROUNDS times in total and only while the alert is still recent. A wrong password,
    an untrusted certificate or a refused address is never retried here: those need a person to fix the setting."""
    if not email_configured():
        return 0
    now = utcnow()
    org = settings.default_org_id
    sent = 0
    with session_factory(org_id=org) as s:
        rows = list(s.scalars(
            select(NotificationLog).join(Alert, Alert.id == NotificationLog.alert_id)
            .where(NotificationLog.channel == "email", NotificationLog.status == "failed",
                   NotificationLog.detail.like("could not reach Gmail%"), NotificationLog.ts <= now - RETRY_AFTER,
                   Alert.created_at >= now - CATCHUP_WINDOW)
            .order_by(NotificationLog.id)))
        for row in rows:
            m = _ROUND.search(row.detail or "")
            rnd = int(m.group(1)) if m else 1
            alert = s.get(Alert, row.alert_id)
            if rnd >= MAX_ROUNDS or alert is None or not email_eligible(alert):
                continue
            row.status, row.ts = "sending", now  # claimed; a crash leaves "sending", which recover_interrupted() reports honestly
            s.commit()
            status, detail = send_email(build_alert_email(alert), retries=False)
            if status == "failed" and detail.startswith("could not reach Gmail"):
                detail = f"{detail} [round {rnd + 1}]"
            row.status, row.detail, row.ts = status, detail, utcnow()
            s.commit()
            sent += status == "sent"
    return sent


def _local(ts) -> str:
    return f"{messages.local_time(ts)} {messages.tz_name()} ({ts.strftime('%Y-%m-%d %H:%M:%S')} UTC)"


def build_alert_email(alert: Alert) -> EmailMessage:
    e = alert.event
    sev = severity(alert.kind, e.priority).upper()
    label = KIND_LABEL.get(alert.kind, alert.kind)
    who = (f"{e.student.full_name} ({e.student.student_code})" if settings.notify_include_name else e.student.student_code) \
        if e.student else "a registered person"
    lines = [f"Type: {label}", f"Severity: {sev}", f"Camera: {e.camera.code} {e.camera.name}", f"Site: {e.observed_branch.name}"]
    if e.camera.district:
        lines.append(f"District: {e.camera.district} (configured label, not verified)")
    lines += [f"Time: {_local(e.ts)}", f"Person: {who}"]
    if e.registered_branch:
        lines.append(f"Registered site: {e.registered_branch.name}")
    if e.similarity is not None:
        lines.append(f"Similarity: {e.similarity:.2f}")
    if e.rule_name:
        lines.append(f"Rule: {e.rule_name}")
    demo = e.camera.source_type in ("simulated", "video_file")  # prerecorded footage is never presented as a real camera
    lines.append("Source: " + ("demo footage (not a real camera feed)" if demo else "live camera"))
    body = ("Smart CCTV Camera - new alert\n\n" + "\n".join(_clean(x) for x in lines) +
            f"\n\nAlert #{alert.id}\n\nThis is an identification candidate, not proof of identity. A person must verify it before "
            "any action is taken. This email contains no photographs or face data.\n")
    msg = EmailMessage()
    msg["Subject"] = _clean(f"[Smart CCTV Camera] {sev} alert: {label} - {e.camera.code} {e.observed_branch.name}")
    msg["From"] = settings.gmail_address
    msg["To"] = settings.alert_recipient_email
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="smart-cctv.local")
    msg.set_content(body)
    return msg


def email_eligible(alert: Alert) -> bool:
    """Only a real, live detection of an IDENTIFIED registered person is ever emailed. Unknown faces, camera (technical) events,
    seeded sample rows and manual test images ("lab-test") never are."""
    e = alert.event
    return alert.kind in IDENTITY_KINDS and e.student is not None and e.input_source == "live"


def _email_for_alert(s, alert: Alert, org_id: int) -> list[dict]:
    """Claim, then send, at most one email for this alert. The claim row is committed first, so a second sender is refused by
    the unique index instead of sending again. The mailbox in the environment belongs to the default organization only."""
    if org_id != settings.default_org_id:
        return []
    if not (settings.gmail_address or settings.gmail_app_password or settings.alert_recipient_email):
        return []  # email was never set up: nobody asked for it, so there is nothing to record per alert
    problem = email_problem()
    row = NotificationLog(alert_id=alert.id, recipient_id=None, recipient_name=mask_email(settings.alert_recipient_email) or "email",
                          channel="email", status="unavailable" if problem else "sending",
                          detail=f"email {problem}; no email was sent" if problem else "")
    s.add(row)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        return [{"recipient": "email", "status": "duplicate-skipped"}]
    if not problem:
        row.status, row.detail = send_email(build_alert_email(alert))
        row.ts = utcnow()
        s.commit()
    return [{"recipient": row.recipient_name, "status": row.status}]


def send_test_email() -> dict:
    """Administrator test: one real message through the real transport; nothing is claimed unless Gmail accepts it."""
    with _test_lock:
        problem = email_problem()
        if problem:
            res = {"status": "unavailable", "detail": f"email {problem}; no email was sent"}
        else:
            msg = EmailMessage()
            msg["Subject"] = "[Smart CCTV Camera] Test email"
            msg["From"], msg["To"] = settings.gmail_address, settings.alert_recipient_email
            msg["Date"], msg["Message-ID"] = formatdate(localtime=False), make_msgid(domain="smart-cctv.local")
            msg.set_content("This is a test message from Smart CCTV Camera. If you can read it, alert emails can reach this "
                            "address. No alert has occurred.\n")
            status, detail = send_email(msg, retries=False)
            res = {"status": status, "detail": detail}
        last_test.clear()
        last_test.update(res, ts=utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"))
        return dict(last_test)


def dispatch_email(alert_id: int, org_id: int) -> list[dict]:
    """Email part only (used by the catch-up sweep, so SMS is never repeated). Safe to call twice: one claim per alert."""
    with session_factory(org_id=org_id) as s:
        alert = s.get(Alert, alert_id)
        return _email_for_alert(s, alert, org_id) if alert is not None and email_eligible(alert) else []


CATCHUP_WINDOW = timedelta(minutes=15)  # an eligible alert this recent that was never emailed is sent now
CATCHUP_MIN_AGE = timedelta(seconds=20)  # younger alerts are still being handled by their own delivery thread
SWEEP_SECONDS = 60.0
last_check: dict = {}
smtp_probe: Callable[[], None]  # assigned below; replaced in tests
_stop = threading.Event()
_sweeper: Optional[threading.Thread] = None


def send_missed() -> int:
    """Automatic safety net: email recent eligible alerts that have no email record (e.g. the app restarted right after the alert,
    or Gmail was configured moments later). Never touches old alerts, so fixing the settings does not flood the inbox."""
    if not email_configured():
        return 0
    now = utcnow()
    org = settings.default_org_id
    with session_factory(org_id=org) as s:
        ids = list(s.scalars(
            select(Alert.id).join(Event, Event.id == Alert.event_id)
            .where(Alert.kind.in_(IDENTITY_KINDS), Alert.status == "pending", Event.input_source == "live", Event.student_id.is_not(None),
                   Alert.created_at >= now - CATCHUP_WINDOW, Alert.created_at <= now - CATCHUP_MIN_AGE,
                   ~exists().where(NotificationLog.alert_id == Alert.id, NotificationLog.channel == "email"))
            .order_by(Alert.id)))
    sent = 0
    for aid in ids:
        sent += sum(1 for r in dispatch_email(aid, org) if r["status"] == "sent")
    return sent


def _sweep_loop() -> None:
    if _stop.wait(5.0):  # let startup finish first
        return
    while True:
        try:
            send_missed()
            retry_temporary_failures()
        except Exception as e:  # noqa: BLE001 - never let the sweep thread die; log the type only
            log.warning("email catch-up failed: %s", type(e).__name__)
        if _stop.wait(SWEEP_SECONDS):
            return


def _gmail_probe() -> None:
    """Sign in to Gmail and quit: proves the credentials are accepted. No message is sent."""
    if email_transport() == "gmail_api":
        global via
        via = "Gmail API (HTTPS)"
        _at("Gmail API sign-in over HTTPS")
        gmail_api.probe()  # refreshes the access token: proves the authorisation works, sends nothing
        return
    _gmail_run(lambda s: None)


smtp_probe = _gmail_probe


def startup_check() -> None:
    """Say clearly, in the log and in the status API, whether alert emails can be sent. The Gmail sign-in is checked in the
    background (no message is sent). A successful sign-in is NOT proof of delivery: only a sent test email or alert is."""
    stamp = lambda: utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    problem = email_problem()
    last_check.clear()
    if problem:
        last_check.update(status="unavailable", detail=f"email {problem}", ts=stamp())
        log.warning("Email alerts are OFF: email %s. Alerts will NOT be emailed until this is fixed and the app is restarted.", problem)
        return
    log.info("Email alerts are configured (%s -> %s); checking the Gmail sign-in.", mask_email(settings.gmail_address), mask_email(settings.alert_recipient_email))

    def probe() -> None:
        try:
            smtp_probe()
            last_check.update(status="ok", detail="Gmail accepted the sign-in" + (f" via {via}" if via else "") + " (no message was sent)", ts=stamp())
            log.info("Gmail accepted the sign-in for %s; alerts will be emailed automatically.", mask_email(settings.gmail_address))
        except smtplib.SMTPAuthenticationError:
            last_check.update(status="failed", detail="Gmail rejected the sign-in: check GMAIL_ADDRESS and the 16-character app password", ts=stamp())
            log.warning("Gmail REJECTED the sign-in for %s: alerts cannot be emailed. Check the app password.", mask_email(settings.gmail_address))
        except gmail_api.ApiAuthError as e:
            last_check.update(status="failed", detail=f"Google refused the saved Gmail API authorisation ({e}): run "
                                                      "backend/scripts/gmail_authorize.py again", ts=stamp())
            log.warning("Gmail API authorisation was REFUSED (%s): alerts cannot be emailed until it is renewed.", e)
        except ssl.SSLCertVerificationError:
            last_check.update(status="failed", detail=UNTRUSTED_CERT, ts=stamp())
            log.warning("Gmail's certificate is NOT trusted by this computer (an antivirus such as Avast Mail Shield may be intercepting "
                        "secure email). Alerts cannot be emailed until that is fixed.")
        except Exception as e:  # noqa: BLE001
            last_check.update(status="failed", detail=f"could not reach Gmail ({_describe(e)})", ts=stamp())
            log.warning("Could not reach Gmail at startup (%s); sending will be retried when an alert occurs.", type(e).__name__)

    if run_inline:
        probe()
    else:
        threading.Thread(target=probe, daemon=True, name="gmail-startup-check").start()


def start_background() -> None:
    global _sweeper
    _stop.clear()
    startup_check()
    _sweeper = threading.Thread(target=_sweep_loop, daemon=True, name="email-catchup")
    _sweeper.start()


def stop_background() -> None:
    _stop.set()
    if _sweeper is not None:
        _sweeper.join(timeout=3)


def email_status() -> dict:
    problem = email_problem()
    return {"startup_check": dict(last_check) or None, "configured": problem is None, "transport": email_transport(),
            "authorised_account": mask_email(gmail_api.authorised_account()) or None if email_transport() == "gmail_api" else None, "problem": None if problem is None else f"Email {problem}.",
            "sender": mask_email(settings.gmail_address) or None, "recipient": mask_email(settings.alert_recipient_email) or None,
            "last_test": dict(last_test) or None, "verified_by_test": last_test.get("status") == "sent"}


def recover_interrupted() -> int:
    """An email claimed ("sending") by a process that died before finishing can never be confirmed: say so."""
    cutoff = utcnow() - timedelta(minutes=10)
    with session_factory(system=True) as s:
        n = s.execute(update(NotificationLog).where(NotificationLog.channel == "email", NotificationLog.status == "sending",
                                                    NotificationLog.ts < cutoff)
                      .values(status="failed", detail="interrupted before delivery was confirmed; not re-sent")).rowcount
        s.commit()
    return n