"""Hormuud SMS adapter (Phase 2b-2), built ONLY from Hormuud's public documentation (see docs/HORMUUD_SMS_CONTRACT.md for sources, decisions and everything marked
UNKNOWN / UNVERIFIED). It is exercised only against recorded fixtures.

THERE IS NO NETWORK CODE HERE. The adapter speaks through a transport callable (smsprovider.HttpRequest -> HttpResponse); this version installs none, so the adapter cannot
reach Hormuud and its configuration check reports that, keeping live_test / live in dry run. The real transport is Phase 2b-3 and needs separate approval.

One authentication method, chosen explicitly (INCIDENT_SMS_HORMUUD_AUTH = bearer | basic), never combined and with no fallback:
  bearer  POST /token (password grant) before EVERY send or status request (the token lifetime is not documented, so no token is kept), then "Authorization: Bearer"; send on api/SendSMS
  basic   "Authorization: Basic base64(username:password)"; send on api/sms/Send
Only documented response codes are interpreted (200, 201, 203, 204, 205, 206, 207, 500); anything else is UNKNOWN and the message is never re-sent. HTTP status codes are not
documented and are not interpreted. Delivery status values are not documented, so none is mapped to delivered / undelivered (STATUS_VOCABULARY is empty on purpose).
Credentials come only from INCIDENT_SMS_HORMUUD_* variables; the Twilio identity-alert settings are never read.
"""
import base64
import json
import re
from typing import Mapping, Optional
from urllib.parse import urlencode

from . import smsprovider as sp
from . import smstransport
from .config import settings

BASE_URL = "https://smsapi.hormuud.com/"           # documented; deliberately not configurable
TOKEN_PATH = "token"
SEND_PATH = {"bearer": "api/SendSMS", "basic": "api/sms/Send"}
DELIVERY_PATH = "api/GetDelivery"
AUTH_METHODS = ("bearer", "basic")

# Documented response codes (Documentation.pdf, "RESPOND CODES") with their documented meanings.
CODES = {"200": "SUCCESS", "201": "Authentication Failed", "203": "Invalid Sender ID", "204": "Zero Balance (Prepaid Account)",
         "205": "Insufficient Balance (Prepaid Account)", "206": "The allowed message parts are exceeded", "207": "Wrong mobile number", "500": "Unknown Error"}
ACCOUNT_LEVEL = {"201", "203", "204", "205"}        # decision: about the account, so the circuit breaker counts them
MESSAGE_LEVEL = {"206", "207"}                      # decision: about this message only
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
# VERIFICATION STATUS. Every item below is something this adapter RELIES ON that Hormuud's documentation does NOT confirm. They are all False and stay False until Hormuud
# confirms them or a separately approved live test has observed them AND this file, docs/HORMUUD_SMS_CONTRACT.md and the tests are changed together. Nothing here is a
# "production-confirmed Hormuud rule".
VERIFICATION = {
    "number_form_252_to_9_digits": False,       # +252 + 9 digits is sent as the 9-digit sample form "61xxxxxxx": a reading of ONE documented sample, not a documented rule
    "delivery_endpoints_authentication": False,  # api/GetDelivery uses the same method as sending: an ASSUMPTION; the documentation names no authentication for it
    "delivery_status_values": False,             # the values of Status / DLRStatus are not documented: nothing is mapped (STATUS_VOCABULARY is empty)
    "token_lifetime_and_response_fields": False,  # only access_token is documented; lifetime, token_type, expires_in and token errors are not
    "error_response_body_shape": False,          # the codes are documented, the body that carries them (and whether HTTP statuses accompany them) is not
    "refid_deduplication": False,                # not stated, so no idempotency is claimed
    "code_to_decision_mapping": False,           # which documented code is account-level / message-level / unclear is OUR decision, not Hormuud's statement
    "rate_and_length_limits": False,             # not stated
    "sender_id_rules": False,                    # only that a sender ID must be approved; senderid is Required (help site) vs Optional (PDF 2022): the stricter reading is used
    "timeouts": False,                           # not stated; one image shows an 18 s send, which is an observation only
}
UNVERIFIED = (
    "The +252 to nine-digit conversion of the destination number is NOT a confirmed Hormuud rule (it follows one documented sample, 61xxxxxxx); other numbers are refused.",
    "The authentication of the delivery endpoints is NOT documented; the same method as for sending is ASSUMED.",
    "The delivery status values are NOT documented; none is mapped to delivered or undelivered.",
    "The token lifetime and response fields (beyond access_token) and the error body shape are NOT documented.",
    "How each documented response code is acted on (account-level, message-level, unclear) is this project's decision, not Hormuud's statement.",
    "Rate limits, message length limits, refid de-duplication and timeouts are NOT documented.",
)

# The values Hormuud reports as a message status are NOT DOCUMENTED anywhere: nothing is mapped to delivered or undelivered. Add a value here only after it has been observed
# in a real delivery report and the change has been approved.
STATUS_VOCABULARY: dict[str, str] = {}              # raw status text -> "delivered" | "undelivered" | "pending"   (UNVERIFIED: empty)

TOKEN_TIMEOUT_S = 10.0     # not documented; one image in the PDF shows a send taking 18 s, so the send timeout is generous
SEND_TIMEOUT_S = 25.0


def to_documented_mobile(number: str) -> Optional[str]:
    """The only documented example of the `mobile` field is the nine-digit local form "61xxxxxxx". A Somali international number (+252 and nine digits) is turned into it; any other
    number is refused here without a request (its form is not documented).

    THIS IS NOT A CONFIRMED HORMUUD RULE (VERIFICATION["number_form_252_to_9_digits"] is False). It is the reading of one documented sample. Whether Hormuud also accepts
    252... or +252..., and whether this form really reaches a phone, is UNVERIFIED and can only be learned in a separately approved live test."""
    n = sp.normalize_number(number)
    m = re.fullmatch(r"\+252(\d{9})", n)
    return m.group(1) if m else None


def _json(body: bytes) -> Optional[dict]:
    try:
        v = json.loads((body or b"").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return v if isinstance(v, dict) else None


class HormuudProvider(sp.Provider):
    name = "hormuud"
    required_env = ("INCIDENT_SMS_HORMUUD_AUTH", "INCIDENT_SMS_HORMUUD_USERNAME", "INCIDENT_SMS_HORMUUD_PASSWORD", "INCIDENT_SMS_HORMUUD_SENDER_ID")
    optional_env = ("INCIDENT_SMS_HORMUUD_POLL", "INCIDENT_SMS_NETWORK")
    unverified = UNVERIFIED
    call_timeout_s = TOKEN_TIMEOUT_S + SEND_TIMEOUT_S + 5

    def __init__(self, env: Optional[Mapping[str, str]] = None, transport=None):
        super().__init__(env)
        self.transport = transport or sp.NoTransport()
        poll = (self.env.get("INCIDENT_SMS_HORMUUD_POLL") or "").strip().lower() == "true"
        # Idempotency: whether `refid` de-duplicates is NOT STATED, so none is claimed. Status polling is off unless explicitly enabled; its authentication is NOT documented and
        # the same method as for sending is ASSUMED (VERIFICATION["delivery_endpoints_authentication"] is False): polling must not be relied on until that is confirmed.
        self.capabilities = sp.Capabilities(supports_idempotency=False, supports_status_poll=poll, needs_sender_id=True)

    # -- offline configuration check
    def validate_config(self, env: Mapping[str, str]) -> list[str]:
        problems = super().validate_config(env)
        auth = (env.get("INCIDENT_SMS_HORMUUD_AUTH") or "").strip().lower()
        if auth and auth not in AUTH_METHODS:
            problems.append("INCIDENT_SMS_HORMUUD_AUTH must be bearer or basic")
        sender = env.get("INCIDENT_SMS_HORMUUD_SENDER_ID") or ""
        if sender and (sender != sender.strip() or any(ord(c) < 32 or ord(c) > 126 for c in sender)):
            problems.append("INCIDENT_SMS_HORMUUD_SENDER_ID has spaces around it or characters that are not plain printable ASCII")
        if getattr(self.transport, "available", True) is False:
            problems.append("this version has no network transport for Hormuud (it is a later, separately approved step)")
            why = smstransport.activation_problems(env, settings.sms_incidents_mode)
            problems += why or ["the network transport could not be initialised (check antivirus or firewall software on this computer)"]
        return problems

    # -- authentication (exactly one method, never mixed)
    def _method(self) -> str:
        m = (self.env.get("INCIDENT_SMS_HORMUUD_AUTH") or "").strip().lower()
        if m not in AUTH_METHODS:
            raise sp.ProviderError("the Hormuud authentication method is not configured")
        return m

    def _credentials(self) -> tuple[str, str]:
        u, p = self.env.get("INCIDENT_SMS_HORMUUD_USERNAME") or "", self.env.get("INCIDENT_SMS_HORMUUD_PASSWORD") or ""
        if not u or not p:
            raise sp.ProviderError("the Hormuud username or password is not configured")
        return u, p

    def _auth_header(self) -> tuple[Optional[dict], Optional[sp.SendResult]]:
        """The Authorization header for the configured method, or (None, a retryable account-level failure) if a token could not be obtained. Nothing has been sent to the
        message endpoint at that point, so a failure here can be retried without any risk of a duplicate message."""
        method = self._method()
        user, password = self._credentials()
        if method == "basic":
            return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")}, None
        body = urlencode({"grant_type": "password", "username": user, "password": password}).encode("ascii")
        try:
            resp = self.transport(sp.HttpRequest("POST", BASE_URL + TOKEN_PATH, {"Content-Type": "application/x-www-form-urlencoded"}, body, TOKEN_TIMEOUT_S))
        except Exception as e:  # noqa: BLE001 - never include anything the transport says: it could repeat the request
            kind = e.kind if isinstance(e, sp.TransportFailure) else smstransport.classify(e)
            return None, sp.SendResult("retry", "", f"the token request failed ({kind}); nothing was sent", error_code="token", provider_level=True, delivery_state=sp.NOT_SENT)
        token = (_json(resp.body) or {}).get("access_token")
        if not isinstance(token, str) or not token.strip():
            return None, sp.SendResult("retry", "", "no access token was obtained; nothing was sent", error_code="token", provider_level=True, delivery_state=sp.NOT_SENT)
        return {"Authorization": "Bearer " + token}, None

    # -- send
    def send(self, to: str, body: str, key: str) -> sp.SendResult:
        mobile = to_documented_mobile(to)
        if mobile is None:
            return sp.SendResult("rejected", "", "the number form for this country is not documented by the provider; nothing was sent", error_code="format", delivery_state=sp.NOT_SENT)
        auth, failure = self._auth_header()
        if failure is not None:
            return failure
        payload = {"refid": key, "mobile": mobile, "message": body, "senderid": self.env.get("INCIDENT_SMS_HORMUUD_SENDER_ID", ""),
                   "mType": -1, "eType": -1, "validity": 0, "delivery": 0, "UDH": ""}
        headers = {"Content-Type": "application/json", "Accept": "application/json", **auth}
        try:
            resp = self.transport(sp.HttpRequest("POST", BASE_URL + SEND_PATH[self._method()], headers, json.dumps(payload).encode("utf-8"), SEND_TIMEOUT_S))
        except sp.NotSentFailure as e:  # VERIFIED at the socket: no request byte left this computer, so a retry cannot duplicate the message
            return sp.SendResult("retry", "", f"NOT_SENT ({e.kind}); nothing reached Hormuud", error_code="net", provider_level=True, delivery_state=sp.NOT_SENT)
        except Exception as e:  # noqa: BLE001 - anything else may have happened after the request left: the outbox marks it unconfirmed and never re-sends it
            kind = e.kind if isinstance(e, sp.TransportFailure) else smstransport.classify(e)
            raise sp.PossiblySentFailure(kind, f"transport error ({kind}); the message may have reached the provider") from None
        return self._interpret_send(resp)

    def _interpret_send(self, resp: sp.HttpResponse) -> sp.SendResult:
        data = _json(resp.body)
        code = data.get("ResponseCode") if data else None
        if not isinstance(code, str):
            return sp.SendResult("unknown", "", "the answer was not a documented Hormuud response; whether the message was accepted is unknown", delivery_state=sp.UNKNOWN)
        if code == "200":
            d = data.get("Data")
            mid = d.get("MessageID") if isinstance(d, dict) else None
            if isinstance(mid, str) and mid.strip():
                total = ((d.get("Details") or {}).get("TotalSMS")) if isinstance(d.get("Details"), dict) else None
                extra = f" (TotalSMS={total})" if isinstance(total, int) and not isinstance(total, bool) else ""
                return sp.SendResult("sent", mid.strip(), f"accepted by Hormuud{extra}", provider_status="200", delivery_state=sp.PROVIDER_ACCEPTED)
            return sp.SendResult("unknown", "", "code 200 without a MessageID; whether the message was accepted is unknown", provider_status="200", delivery_state=sp.UNKNOWN)
        if code in ACCOUNT_LEVEL:
            return sp.SendResult("rejected", "", f"Hormuud code {code}: {CODES[code]}", provider_status=code, error_code=code, provider_level=True, delivery_state=sp.PROVIDER_REFUSED)
        if code in MESSAGE_LEVEL:
            return sp.SendResult("rejected", "", f"Hormuud code {code}: {CODES[code]}", provider_status=code, error_code=code, delivery_state=sp.PROVIDER_REFUSED)
        if code == "500":
            return sp.SendResult("unknown", "", "Hormuud code 500: Unknown Error; the message may or may not have been accepted", provider_status=code, error_code=code, delivery_state=sp.UNKNOWN)
        return sp.SendResult("unknown", "", "an undocumented Hormuud response code (UNVERIFIED); whether the message was accepted is unknown", provider_status=re.sub(r"[^0-9A-Za-z]", "", code)[:10],
                             delivery_state=sp.UNKNOWN)

    # -- delivery status (polling; only when explicitly enabled)
    def fetch_status(self, message_id: str) -> sp.StatusResult:
        if not self.capabilities.supports_status_poll:
            return sp.StatusResult("unknown", detail="delivery polling is not enabled for this provider")
        auth, failure = self._auth_header()
        if failure is not None:
            return sp.StatusResult("unknown", detail="no authorisation could be obtained to ask for the delivery status")
        headers = {"Content-Type": "application/json", "Accept": "application/json", **auth}  # ASSUMPTION (UNVERIFIED): the delivery endpoint takes the same authorisation as sending
        try:
            resp = self.transport(sp.HttpRequest("POST", BASE_URL + DELIVERY_PATH, headers, json.dumps({"MessageId": message_id}).encode("utf-8"), SEND_TIMEOUT_S))
        except Exception as e:  # noqa: BLE001
            kind = e.kind if isinstance(e, sp.TransportFailure) else smstransport.classify(e)
            raise sp.ProviderError(f"transport error ({kind})") from None
        data = _json(resp.body)
        d = data.get("Data") if data else None
        if not isinstance(d, dict) or d.get("MessageID") != message_id or not isinstance(d.get("Status"), str):
            return sp.StatusResult("unknown", detail="the answer was not a documented delivery response for this message")
        raw = d["Status"]
        state = STATUS_VOCABULARY.get(raw.strip(), "unknown")   # nothing is mapped (UNVERIFIED), so this is "unknown" until values are observed and approved
        return sp.StatusResult(state, provider_status=re.sub(r"[^0-9A-Za-z _.\-]", "", raw)[:40], detail="Hormuud's own status word is recorded as reported")


def _factory(env: Mapping[str, str]) -> HormuudProvider:
    """The registered way to obtain the adapter. The transport is the real HTTPS transport ONLY if every activation lock is open (smstransport.activation_problems); in this stage
    the program itself keeps it locked, so this always yields the placeholder that refuses to connect."""
    transport, _problems = smstransport.build_transport(env, settings.sms_incidents_mode)
    return HormuudProvider(env, transport=transport)


sp.register("hormuud", _factory, test_only=False)
