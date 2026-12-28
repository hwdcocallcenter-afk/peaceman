"""HTTPS transport for the Hormuud SMS API (Phase 2b-3a): real, production-grade implementation, built ONLY from the Python standard library, and LOCKED: in this stage it is
never installed and never runs against Hormuud. Its tests run it against a server on this computer.

What it guarantees (each point has tests):
  * the destination is fixed: https://smsapi.hormuud.com:443 (constants), nothing else; no redirect is followed; no proxy from the environment is used (http.client never reads one,
    and nothing here does); certificates and host names are verified (TLS 1.2 or newer, the system's trusted roots); no connection is reused;
  * only the documented paths, only POST, only three request headers, a small body: anything else is refused BEFORE a socket exists;
  * every request has a connect timeout, a read timeout and an overall deadline, a cap on the answer's size, and the connection is always closed;
  * nothing is logged, and a failure carries only a state and a stable kind, never an address, header, number, secret or any text from the network;
  * every failure says what is KNOWN about whether the message left this computer:
      NOT_SENT       no request byte was written (counted at the socket, not assumed): a retry cannot duplicate the message
      POSSIBLY_SENT  request bytes were written but the answer is missing or broken: the message may have reached Hormuud and is NEVER re-sent
    (PROVIDER_ACCEPTED, PROVIDER_REFUSED and UNKNOWN are assigned by the adapter from Hormuud's documented answer; see smshormuud.py.)

Activation is fail-closed and doubly locked (build_transport): the code constant NETWORK_ACTIVATION_APPROVED must be changed by a later, explicitly approved step (2b-3c), AND
INCIDENT_SMS_NETWORK=enabled must be set, AND the requested mode must be live_test or live, AND it must not be the test runner. Until then build_transport returns the
placeholder that refuses to connect, whatever the environment says.
"""
import http.client
import re
import socket
import ssl
import time
from dataclasses import dataclass
from typing import Mapping, Optional

from . import smsprovider as sp

HOST = "smsapi.hormuud.com"          # documented; fixed
PORT = 443
ALLOWED_PATHS = ("/token", "/api/SendSMS", "/api/sms/Send", "/api/GetDelivery")   # the documented endpoints this project uses; nothing else
ALLOWED_METHODS = ("POST",)
ALLOWED_REQUEST_HEADERS = ("content-type", "accept", "authorization")
MAX_REQUEST_BODY = 16 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
CONNECT_TIMEOUT_S = 10.0             # connect and TLS handshake
READ_TIMEOUT_S = 25.0                # each wait for data
TOTAL_TIMEOUT_S = 40.0               # the whole request, answer included
CHUNK = 4096
KEPT_RESPONSE_HEADERS = ("content-type", "content-length", "date")

# Activation lock 1 of 2: a deliberate source change, made only by the separately approved live-test step (2b-3c). In this stage it is, and must stay, False.
NETWORK_ACTIVATION_APPROVED = False


# ---------------------------------------------------------------- failures: a state and a stable kind, nothing else
def classify(exc: BaseException) -> str:
    """A stable word for what went wrong. Never the exception's text, which could name an address or repeat what was sent."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "tls_verification"
    if isinstance(exc, ssl.SSLError):
        return "tls_handshake"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, (ConnectionAbortedError,)) or getattr(exc, "winerror", None) == 10053:
        return "aborted_by_local_software"   # Windows error 10053: an antivirus or firewall on this computer cut the connection
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, ConnectionResetError):
        return "reset"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, (http.client.IncompleteRead, http.client.BadStatusLine, http.client.HTTPException)):
        return "protocol"
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, OSError):
        return "network"
    return "internal"


class CountingSocket:
    """Wraps the connected socket and counts the bytes handed to it, so "no request byte was sent" is a measured fact."""

    def __init__(self, sock):
        self._sock = sock
        self.bytes_sent = 0

    def sendall(self, data, *a):
        if len(data):
            self.bytes_sent += len(data)   # counted BEFORE the call: if it fails halfway the bytes may have left, so they count as sent
        return self._sock.sendall(data, *a)

    def send(self, data, *a):
        if len(data):
            self.bytes_sent += len(data)
        return self._sock.send(data, *a)

    def __getattr__(self, name):
        return getattr(self._sock, name)


@dataclass(frozen=True)
class Limits:
    connect_timeout_s: float = CONNECT_TIMEOUT_S
    read_timeout_s: float = READ_TIMEOUT_S
    total_timeout_s: float = TOTAL_TIMEOUT_S
    max_response_bytes: int = MAX_RESPONSE_BYTES
    max_request_bytes: int = MAX_REQUEST_BODY


class _LocalConnection(http.client.HTTPSConnection):
    """For tests only: connects to an address on THIS computer while the logical host name (certificate check, Host header) stays the real one."""

    def __init__(self, host, port, timeout, context, connect_to):
        super().__init__(host, port, timeout=timeout, context=context)
        self._connect_to = connect_to

    def connect(self):
        sock = socket.create_connection(self._connect_to, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _is_loopback(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


class HttpsTransport:
    """Callable transport: HttpRequest -> HttpResponse, or a sp.NotSentFailure / sp.PossiblySentFailure. One connection per request, always closed.

    The host, port and TLS context are constructor arguments ONLY so that tests can point it at a server on this computer. Production code constructs it with the defaults
    (build_transport), which are the fixed Hormuud destination and the system's default, verifying TLS context."""
    available = True

    def __init__(self, host: str = HOST, port: int = PORT, ssl_context: Optional[ssl.SSLContext] = None, limits: Limits = Limits(), connection_factory=None,
                 connect_to: Optional[tuple] = None):
        if connect_to is not None and not _is_loopback(connect_to[0]):
            raise ValueError("connect_to is for tests and accepts only an address on this computer")   # production never passes it, and it can never point elsewhere
        self.host, self.port, self.limits = host, port, limits
        self._factory, self._connect_to = connection_factory, connect_to
        if ssl_context is None:
            ssl_context = ssl.create_default_context()   # verifies certificates and host names; may raise OSError/ssl.SSLError (reported by build_transport, before any send)
            ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ssl_context = ssl_context

    def __repr__(self) -> str:
        return f"<HttpsTransport {self.host}:{self.port}>"

    # -- refuse anything outside the documented use BEFORE any socket exists
    def _check(self, req: sp.HttpRequest) -> str:
        def refuse(why: str):
            raise sp.NotSentFailure("refused_request", f"the request was refused before sending ({why})")
        if req.method not in ALLOWED_METHODS:
            refuse("method")
        m = re.fullmatch(r"https://([^/@:?#\s]+)(?::(\d+))?(/[A-Za-z0-9/_\-.]*)", req.url or "")
        if not m:
            refuse("address form")
        host, port, path = m.group(1), int(m.group(2) or 443), m.group(3)
        if host.lower() != self.host.lower() or port != self.port:
            refuse("destination")
        if path not in ALLOWED_PATHS:
            refuse("path")
        for k, v in (req.headers or {}).items():
            if k.lower() not in ALLOWED_REQUEST_HEADERS:
                refuse("header")
            if not isinstance(v, str) or re.search(r"[\r\n\x00]", v) or len(v) > 4096:
                refuse("header value")
        if not isinstance(req.body, (bytes, bytearray)) or len(req.body) > self.limits.max_request_bytes:
            refuse("body")
        return path

    def _connection(self):
        if self._factory is not None:
            return self._factory(self.host, self.port, self.limits.connect_timeout_s, self.ssl_context)
        if self._connect_to is not None:
            return _LocalConnection(self.host, self.port, self.limits.connect_timeout_s, self.ssl_context, self._connect_to)
        return http.client.HTTPSConnection(self.host, self.port, timeout=self.limits.connect_timeout_s, context=self.ssl_context)

    def __call__(self, req: sp.HttpRequest) -> sp.HttpResponse:
        path = self._check(req)
        conn = self._connection()
        counter: Optional[CountingSocket] = None
        started = time.monotonic()
        try:
            try:
                conn.connect()                      # DNS, TCP and the TLS handshake: nothing of the request has been written yet
            except BaseException as e:  # noqa: BLE001
                raise sp.NotSentFailure(classify(e), f"could not connect ({classify(e)}); nothing was sent") from None
            counter = CountingSocket(conn.sock)
            conn.sock = counter
            counter.settimeout(self.limits.read_timeout_s)
            try:
                conn.putrequest("POST", path, skip_accept_encoding=True)
                for k, v in (req.headers or {}).items():
                    conn.putheader(k, v)
                conn.putheader("Content-Length", str(len(req.body)))
                conn.putheader("Connection", "close")
                conn.endheaders(bytes(req.body))
            except BaseException as e:  # noqa: BLE001
                if counter.bytes_sent == 0:
                    raise sp.NotSentFailure(classify(e), f"the request could not be written ({classify(e)}); nothing was sent") from None
                raise sp.PossiblySentFailure(classify(e), f"the request was being written when it failed ({classify(e)}); it may have reached the provider") from None
            try:
                resp = conn.getresponse()
                chunks, size = [], 0
                while True:
                    if time.monotonic() - started > self.limits.total_timeout_s:
                        raise TimeoutError
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.limits.max_response_bytes:
                        raise sp.PossiblySentFailure("response_too_large", "the answer was larger than allowed; the message may have reached the provider")
                    chunks.append(chunk)
                headers = {k.lower(): v for k, v in resp.getheaders() if k.lower() in KEPT_RESPONSE_HEADERS}
                return sp.HttpResponse(resp.status, headers, b"".join(chunks))   # a redirect is NOT followed: its status is simply returned (and not understood by the adapter)
            except sp.TransportFailure:
                raise
            except BaseException as e:  # noqa: BLE001
                raise sp.PossiblySentFailure(classify(e), f"no usable answer ({classify(e)}); the message may have reached the provider") from None
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- activation (fail closed)
def activation_problems(environ: Mapping[str, str], requested_mode: str) -> list[str]:
    """Why the real transport is NOT installed (empty only when every lock is open). Names variables and facts, never values."""
    out = []
    if not NETWORK_ACTIVATION_APPROVED:
        out.append("the network transport is locked in the program itself (it is activated only by a separately approved step)")
    if (environ.get("INCIDENT_SMS_NETWORK") or "").strip().lower() != "enabled":
        out.append("INCIDENT_SMS_NETWORK is not set to enabled")
    if requested_mode not in ("live_test", "live"):
        out.append("the requested mode is not live_test or live")
    if sp.testing():
        out.append("the network transport is never installed while the tests run")
    return out


def build_transport(environ: Mapping[str, str], requested_mode: str):
    """(transport, problems). Returns the real HttpsTransport only if every lock is open AND a TLS context can be created; otherwise the placeholder that refuses to connect.
    Creating the transport performs no network I/O."""
    problems = activation_problems(environ, requested_mode)
    if problems:
        return sp.NoTransport(), problems
    try:
        return HttpsTransport(), []
    except Exception as e:  # noqa: BLE001 - e.g. antivirus software refusing the TLS context: a configuration problem found before any send
        return sp.NoTransport(), [f"TLS could not be initialised ({classify(e)}); check antivirus or firewall software on this computer"]
