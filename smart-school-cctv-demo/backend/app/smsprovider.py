"""Provider seam for incident SMS (Phase 2b-1): the adapter interface, test adapters, the registry, the destination guard, offline configuration checking and secret
redaction. THERE IS NO REAL PROVIDER IN THIS FILE OR ANYWHERE IN THIS VERSION: the production registry is empty, nothing here imports a network library, and nothing here
reads a credential unless a registered provider declares it. A provider that is not registered cannot be selected, so every "live" setting fails closed to a dry run.

Modes (INCIDENT_SMS_MODE; anything else counts as off):
  off        nothing is planned
  dry_run    messages are planned, queued, limited and recorded; nothing is sent
  live_test  real sending is possible, but ONLY to the single approved INCIDENT_SMS_TEST_NUMBER (checked three independent times), text marked [TEST]
  live       real sending to officers; needs a named provider, its credentials, INCIDENT_SMS_ORG_ID and INCIDENT_SMS_LIVE_CONFIRM
Whatever is requested, the EFFECTIVE mode is dry_run unless every requirement of the requested mode is met (fail closed). Real sending is further held back by the
runtime switch, which starts paused (see outbox.py), by the recorded SMS consent of each officer, and by the rate limits.

Credentials: only environment variables whose names start with INCIDENT_SMS_ (never SMS_PROVIDER or TWILIO_*, which belong to the identity-alert path), read only for the
names the selected provider declares, never stored, logged, shown or returned: reports and records carry variable NAMES, never values.
"""
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Optional

PHONE_OK = re.compile(r"^\+[1-9]\d{6,14}$")
CONFIRM_PHRASE = "SEND_REAL_SMS_TO_OFFICERS"   # the second key for live mode
ENV_PREFIX = "INCIDENT_SMS_"
MODES = ("off", "dry_run", "live_test", "live")


def normalize_number(p: Optional[str]) -> str:
    """The one form a number is compared in: spaces, dots, dashes and brackets removed, a leading 00 read as +."""
    s = re.sub(r"[\s.\-()]", "", p or "")
    return "+" + s[2:] if s.startswith("00") else s


def mask_number(p: str) -> str:
    n = normalize_number(p)
    return n[:3] + "*" * max(len(n) - 6, 3) + n[-3:] if n else ""


def testing() -> bool:
    """True under the test runner. Real providers refuse to be built then; test-only providers refuse to be built otherwise."""
    return "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))


# ---------------------------------------------------------------- results and the interface
@dataclass
class SendResult:
    status: str               # dry_run | sent (accepted by the provider) | retry (temporary failure) | rejected (permanent) | anything else = unknown
    provider_id: str = ""
    detail: str = ""
    provider_status: str = ""  # the provider's own word, shown as is
    error_code: str = ""
    retry_after_s: float = 0.0
    segments_billed: int = 0
    provider_level: bool = False   # a refusal about the ACCOUNT or provider (credentials, balance, sender ID), not about this one message: the circuit breaker counts it
    delivery_state: str = ""       # one of DELIVERY_STATES: what is KNOWN about whether the message reached the provider


# What is known about a send, in the order of certainty. The transport can only establish the first two; the adapter assigns the others from the provider's answer.
NOT_SENT = "NOT_SENT"                     # verified: no request byte was written to the network, so a retry cannot duplicate the message
POSSIBLY_SENT = "POSSIBLY_SENT"           # request bytes were written, the answer is missing or broken: the message may have reached the provider; NEVER re-sent
PROVIDER_ACCEPTED = "PROVIDER_ACCEPTED"   # the provider returned a documented acceptance (code 200 with a message id)
PROVIDER_REFUSED = "PROVIDER_REFUSED"     # the provider returned a documented refusal: it did not accept the message
UNKNOWN = "UNKNOWN"                       # an answer arrived but is not a documented response: whether the message was accepted is unknown; NEVER re-sent
DELIVERY_STATES = (NOT_SENT, POSSIBLY_SENT, PROVIDER_ACCEPTED, PROVIDER_REFUSED, UNKNOWN)


@dataclass
class StatusResult:
    state: str                # delivered | undelivered | pending | unknown
    provider_status: str = ""
    error_code: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Capabilities:
    supports_idempotency: bool = False   # the provider itself ignores a repeated key (the outbox never re-sends an unclear attempt either way)
    supports_status_poll: bool = False   # fetch_status works; without it a message stays "sent" (accepted) and is never claimed to be delivered
    max_body: int = 480
    needs_sender_id: bool = False


class ProviderError(Exception):
    pass


class TransportFailure(ProviderError):
    """A failure of the network transport. Carries ONLY a state and a stable kind: never the request, a header, an address, a number or any text the network produced."""
    delivery_state = UNKNOWN

    def __init__(self, kind: str, detail: str = ""):
        self.kind = kind
        super().__init__(f"{self.delivery_state}: {detail or kind}")


class NotSentFailure(TransportFailure):
    delivery_state = NOT_SENT


class PossiblySentFailure(TransportFailure):
    delivery_state = POSSIBLY_SENT


@dataclass
class HttpRequest:
    method: str
    url: str
    headers: dict
    body: bytes
    timeout: float


@dataclass
class HttpResponse:
    status: int
    headers: dict
    body: bytes


class NoTransport:
    """The transport of a build that has none: using it never opens a connection, it only says so. The real transport is a later, separately approved step."""
    available = False

    def __call__(self, request: "HttpRequest") -> "HttpResponse":
        raise NotSentFailure("no_transport", "this version has no network transport (it is not activated)")


class Provider:
    """What every SMS adapter must implement. An adapter never opens a connection before send/fetch_status are called, never raises an error that contains a secret or a number,
    and enforces its own connect and read timeouts (the outbox also enforces a hard deadline around every call)."""
    name = "base"
    capabilities = Capabilities()
    required_env: tuple = ()       # names of the INCIDENT_SMS_* variables this adapter needs
    optional_env: tuple = ()       # INCIDENT_SMS_* variables it understands but does not need
    unverified: tuple = ()         # behaviours the adapter relies on that the provider's documentation does not confirm: shown in every configuration report
    call_timeout_s: Optional[float] = None

    def __init__(self, env: Optional[Mapping[str, str]] = None):
        self.env = dict(env or {})

    def __repr__(self) -> str:  # never shows the configuration it holds
        return f"<{type(self).__name__} {self.name}>"

    def validate_config(self, env: Mapping[str, str]) -> list[str]:
        """Offline check of the configuration: problems as plain sentences naming variables, never values. No network."""
        out = []
        for name in self.required_env:
            if not name.startswith(ENV_PREFIX):
                out.append(f"the provider declares {name}, which is not an {ENV_PREFIX}* variable")
            elif not (env.get(name) or "").strip():
                out.append(f"{name} is not set")
        return out

    def send(self, to: str, body: str, key: str) -> SendResult:
        raise NotImplementedError

    def fetch_status(self, message_id: str) -> StatusResult:
        return StatusResult("unknown", detail="this provider cannot report delivery")


class DryRunProvider(Provider):
    """Sends nothing. The only provider of the production build."""
    name = "dry_run"

    def send(self, to: str, body: str, key: str) -> SendResult:
        return SendResult("dry_run", "", "dry run: nothing was sent")


class FakeProvider(Provider):
    """A scripted adapter for tests and contract checks: each call takes the next scripted outcome (a result, or an exception to raise); afterwards it accepts. Records what it
    was asked, including numbers, in memory only. It cannot be built outside the test runner."""
    name = "fake"
    capabilities = Capabilities(supports_idempotency=True, supports_status_poll=True, max_body=480)
    required_env = ("INCIDENT_SMS_API_KEY",)

    def __init__(self, env=None, script=None, statuses=None, delay: float = 0.0, poll_script=None):
        super().__init__(env)
        self.script, self.calls, self.lock, self.delay = list(script or []), [], threading.Lock(), delay
        self.statuses = dict(statuses or {})   # message id -> StatusResult, or a list of them used in order
        self.poll_script = list(poll_script or [])
        self.polls: list = []
        self.sent_keys: list = []

    def send(self, to: str, body: str, key: str) -> SendResult:
        with self.lock:
            self.calls.append((key, to, body))
            step = self.script.pop(0) if self.script else SendResult("sent", f"fake-{len(self.calls)}", "accepted", "queued")
            if isinstance(step, SendResult) and step.status == "sent":
                self.sent_keys.append(key)
        if self.delay:
            import time
            time.sleep(self.delay)
        if isinstance(step, BaseException):
            raise step
        return step

    def fetch_status(self, message_id: str) -> StatusResult:
        with self.lock:
            self.polls.append(message_id)
            if self.poll_script:
                step = self.poll_script.pop(0)
            else:
                step = self.statuses.get(message_id, StatusResult("pending", "queued"))
        if isinstance(step, BaseException):
            raise step
        return step


class NoStatusProvider(FakeProvider):
    """Accepts messages but cannot report delivery (the second kind of real provider)."""
    name = "fake_nostatus"
    capabilities = Capabilities(supports_idempotency=False, supports_status_poll=False)

    def fetch_status(self, message_id: str) -> StatusResult:
        self.polls.append(message_id)
        return StatusResult("unknown", detail="this provider cannot report delivery")


class AllowlistGuard(Provider):
    """The third and last check of the single-number test: wraps a provider and refuses, without calling it, any destination that is not on the approved list."""

    def __init__(self, inner: Provider, allowed: Iterable[str]):
        super().__init__(inner.env)
        self.inner, self.allowed = inner, {normalize_number(a) for a in allowed if a}
        self.name, self.capabilities, self.call_timeout_s = inner.name, inner.capabilities, inner.call_timeout_s
        self.required_env = inner.required_env
        self.unverified = inner.unverified

    def validate_config(self, env):
        return self.inner.validate_config(env)

    def send(self, to: str, body: str, key: str) -> SendResult:
        if not self.allowed or normalize_number(to) not in self.allowed:
            return SendResult("rejected", "", "destination is not on the approved test list; nothing was sent", error_code="not_allowed")
        return self.inner.send(to, body, key)

    def fetch_status(self, message_id: str) -> StatusResult:
        return self.inner.fetch_status(message_id)


# ---------------------------------------------------------------- registry (EMPTY in production)
_REGISTRY: dict[str, tuple[Callable[[Mapping[str, str]], Provider], bool]] = {}


def register(name: str, factory: Callable[[Mapping[str, str]], Provider], test_only: bool = False) -> None:
    _REGISTRY[name.strip().lower()] = (factory, test_only)


def unregister(name: str) -> None:
    _REGISTRY.pop(name.strip().lower(), None)


def registered(name: str) -> bool:
    return (name or "").strip().lower() in _REGISTRY


def available(name: str) -> bool:
    entry = _REGISTRY.get((name or "").strip().lower())
    return bool(entry) and (entry[1] == testing())   # real providers only outside the test runner, test providers only inside it


def build(name: str, env: Mapping[str, str]) -> Provider:
    key = (name or "").strip().lower()
    entry = _REGISTRY.get(key)
    if entry is None:
        raise ProviderError(f"the SMS provider '{key}' is not available in this version")
    factory, test_only = entry
    if test_only and not testing():
        raise ProviderError(f"'{key}' is a test adapter and cannot be used outside the tests")
    if not test_only and testing():
        raise ProviderError("a real SMS provider cannot be built while the tests run")
    return factory(env)


def credentials(provider_class_env: Iterable[str], environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """Only the INCIDENT_SMS_* variables a provider declares, nothing else from the environment. Used ONLY for test-only adapters: a real provider's credentials come from the
    protected store and from nowhere else (see provider_env)."""
    return {n: environ.get(n, "") for n in provider_class_env if n.startswith(ENV_PREFIX)}


def is_test_only(name: str) -> bool:
    entry = _REGISTRY.get((name or "").strip().lower())
    return bool(entry and entry[1])


def provider_env(name: str, prov: "Provider", environ: Optional[Mapping[str, str]] = None):
    """The configuration for a provider: (env for the adapter, problems, credential-store summary or None, the approved test number from the store or None).
    A TEST-ONLY adapter reads its fake settings from the environment (it can exist only under the tests). A REAL provider's credentials come ONLY from the protected store:
    credentials in the environment or in any .env file are rejected and ignored; only non-secret switches (polling, network activation) may come from the environment."""
    environ = os.environ if environ is None else environ
    names = tuple(prov.required_env) + tuple(prov.optional_env)
    if is_test_only(name):
        return credentials(names, environ), [], None, None
    from . import smscredentials as sc
    problems = sc.env_problems(environ)
    st = sc.status()
    values: dict = {}
    if st.ok:
        try:
            values = sc.load()
        except sc.CredentialError as e:
            problems.append(str(e))
    else:
        problems += st.problems
    flags = {n: environ.get(n, "") for n in prov.optional_env if n.startswith(ENV_PREFIX) and n not in sc.CREDENTIAL_ENV_NAMES}
    return {**flags, **{k: v for k, v in values.items() if k != "INCIDENT_SMS_TEST_NUMBER"}}, problems, st.public(), values.get("INCIDENT_SMS_TEST_NUMBER")


# ---------------------------------------------------------------- redaction
_NUMBERISH = re.compile(r"\+?\d[\d \-().]{5,}\d")


def scrub(text: Optional[str], secrets: Iterable[str] = (), numbers: bool = True) -> str:
    """Remove every known secret and, unless numbers=False, anything that looks like a phone number from text that is about to be stored or logged. numbers=False is for
    identifiers the provider assigns (message ids, status words): a long run of digits and dashes in an id is not a phone number and must stay readable."""
    out = text or ""
    for s in sorted({x for x in secrets if x and len(x) >= 4}, key=len, reverse=True):
        out = out.replace(s, "***")
    return _NUMBERISH.sub("***", out) if numbers else out


_SECRETS: set = set()   # secrets loaded from the protected store: registered here so that every redaction covers them


def register_secret(value: str) -> None:
    if value and len(value) >= 4:
        _SECRETS.add(value)


def clear_secrets() -> None:
    _SECRETS.clear()


def secret_values(environ: Mapping[str, str] = os.environ) -> list[str]:
    """Every INCIDENT_SMS_* value that could be a secret (the mode and the plain numbers are not), for redaction."""
    skip = {"INCIDENT_SMS_MODE", "INCIDENT_SMS_PROVIDER", "INCIDENT_SMS_ORG_ID", "INCIDENT_SMS_HORMUUD_AUTH", "INCIDENT_SMS_HORMUUD_SENDER_ID", "INCIDENT_SMS_HORMUUD_POLL",
            "INCIDENT_SMS_NETWORK"}
    return [v for k, v in environ.items() if k.startswith(ENV_PREFIX) and k not in skip and v and len(v) >= 4] + [
        v for k in ("INCIDENT_SMS_LIVE_CONFIRM",) if (v := environ.get(k))] + list(_SECRETS)


class RedactingFilter:
    """A logging filter: whatever is logged by the SMS modules never contains a secret value."""

    def filter(self, record) -> bool:
        try:
            record.msg = scrub(record.getMessage(), secret_values())
            record.args = ()
        except Exception:  # noqa: BLE001 - never let logging fail
            pass
        return True


# ---------------------------------------------------------------- offline configuration check
@dataclass
class ConfigReport:
    requested: str
    effective: str
    problems: list = field(default_factory=list)
    provider: Optional[str] = None
    test_number: str = ""            # masked, and only when exactly one valid number is configured
    test_numbers: tuple = field(default=(), repr=False)   # normalised, for the guards (never returned by the API, never in a repr)
    org_id: int = 0
    can_send_real: bool = False      # every requirement of live_test / live is met (the runtime switch and consent still apply)
    unverified: list = field(default_factory=list)   # what the selected provider's adapter assumes without documentation (so nothing here is a confirmed rule)
    credentials: Optional[dict] = None               # the protected credential store's state for a real provider: presence, problems, field NAMES, never a value

    def public(self) -> dict:
        return {"requested": self.requested, "effective": self.effective, "problems": list(self.problems), "provider": self.provider, "test_number": self.test_number,
                "org_id": self.org_id or None, "can_send_real": self.can_send_real, "unverified": list(self.unverified), "credentials": self.credentials}


def parse_numbers(raw: str) -> list[str]:
    return [normalize_number(x) for x in re.split(r"[,;\n]+", raw or "") if x.strip()]


def evaluate(cfg, environ: Mapping[str, str] = os.environ) -> ConfigReport:
    """Check the configuration without touching the network. `cfg` is the Settings object. Never raises; never returns a secret or a full number."""
    requested = (cfg.sms_incidents_mode or "off").strip().lower()
    if requested == "off":
        return ConfigReport("off", "off")
    if requested not in MODES:
        return ConfigReport(requested, "off", [f"the mode '{requested[:20]}' is not one of off, dry_run, live_test, live; treated as off"])
    if requested == "dry_run":
        return ConfigReport("dry_run", "dry_run", provider="dry_run")
    problems: list[str] = []
    name = (cfg.incident_sms_provider or "").strip().lower()
    provider_name: Optional[str] = None
    unverified: list = []
    creds_summary: Optional[dict] = None
    store_number: Optional[str] = None
    real = False
    if not name:
        problems.append("INCIDENT_SMS_PROVIDER is not set")
    elif not registered(name):
        problems.append(f"the SMS provider '{name[:30]}' is not available in this version")
    elif not available(name):
        problems.append(f"'{name[:30]}' cannot be used under the test runner" if testing() else f"'{name[:30]}' is a test adapter and cannot be used here")
    else:
        try:
            prov = build(name, {})
            real = not is_test_only(name)
            env, store_problems, creds_summary, store_number = provider_env(name, prov, environ)
            problems += store_problems
            problems += prov.validate_config(env)
            provider_name = name   # the registry key that was selected
            unverified = list(prov.unverified)
        except ProviderError as e:
            problems.append(str(e))
        except Exception as e:  # noqa: BLE001
            problems.append(f"the provider could not be checked ({type(e).__name__})")
    numbers: list[str] = []
    masked = ""
    org = int(cfg.incident_sms_org_id or 0)
    if requested == "live_test":
        if real and (cfg.incident_sms_test_number or "").strip():
            problems.append("INCIDENT_SMS_TEST_NUMBER is set outside the protected credential store; it is rejected and ignored")
        numbers = parse_numbers(store_number if real else cfg.incident_sms_test_number)
        if not numbers:
            problems.append("INCIDENT_SMS_TEST_NUMBER is not set")
        elif len(numbers) > 1:
            problems.append("INCIDENT_SMS_TEST_NUMBER must be exactly one number")
        elif not PHONE_OK.match(numbers[0]):
            problems.append("INCIDENT_SMS_TEST_NUMBER is not a valid international number")
        else:
            masked = mask_number(numbers[0])
        if len(numbers) != 1 or not PHONE_OK.match(numbers[0] if numbers else ""):
            numbers = []
    if requested == "live":
        if (cfg.incident_sms_live_confirm or "") != CONFIRM_PHRASE:
            problems.append("INCIDENT_SMS_LIVE_CONFIRM does not carry the confirmation phrase")
        if org <= 0:
            problems.append("INCIDENT_SMS_ORG_ID is not set (the credentials must be bound to one organisation)")
        if not cfg.incidents_enabled:
            problems.append("the incident engine is off (HEALTH_INCIDENTS_ENABLED)")
        if testing():
            problems.append("real sending is not possible while the tests run")
    if problems:
        return ConfigReport(requested, "dry_run", problems, provider_name, masked, (), org, False, unverified, creds_summary)  # fail closed
    return ConfigReport(requested, requested, [], provider_name, masked, tuple(numbers), org, True, unverified, creds_summary)
