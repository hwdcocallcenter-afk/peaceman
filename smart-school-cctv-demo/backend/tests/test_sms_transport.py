"""Hormuud HTTPS transport (Phase 2b-3a). The transport is REAL code, but it is LOCKED in this stage and these tests never contact Hormuud or anything outside this computer:
they run it against fake connection objects and against a TLS server on 127.0.0.1 (a test certificate, a local address), and the global test guard would stop any other connection."""
import datetime
import http.client
import inspect
import json
import os
import socket
import ssl
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import outbox
from app import smshormuud as hm
from app import smsprovider as sp
from app import smstransport as tr
from app.config import settings
from test_health_incidents import nrig  # noqa: F401  (a fixture)
from test_incident_sms_outbox import w  # noqa: F401  (a fixture)

FIX = Path(__file__).parent / "fixtures" / "hormuud"
URL = "https://smsapi.hormuud.com/api/SendSMS"
HDRS = {"Content-Type": "application/json", "Accept": "application/json", "Authorization": "Bearer TOKEN-PLACEHOLDER"}
BODY = b'{"mobile": "611000004", "message": "x"}'


def req(url=URL, method="POST", headers=None, body=BODY):
    return sp.HttpRequest(method, url, dict(HDRS if headers is None else headers), body, 5.0)


def fx(name: str) -> bytes:
    return (FIX / name).read_bytes()


# ================================================================ requests outside the documented use are refused before any socket exists
class NeverConnect:
    calls = 0

    def __call__(self, *a):
        NeverConnect.calls += 1
        raise AssertionError("a connection object was created for a refused request")


BAD = [
    ("method", dict(method="GET")), ("method put", dict(method="PUT")),
    ("plain http", dict(url="http://smsapi.hormuud.com/api/SendSMS")), ("other host", dict(url="https://example.com/api/SendSMS")),
    ("lookalike host", dict(url="https://smsapi.hormuud.com.evil.test/api/SendSMS")), ("other port", dict(url="https://smsapi.hormuud.com:8443/api/SendSMS")),
    ("userinfo", dict(url="https://user:pw@smsapi.hormuud.com/api/SendSMS")), ("query", dict(url=URL + "?x=1")), ("fragment", dict(url=URL + "#x")),
    ("other path", dict(url="https://smsapi.hormuud.com/api/Other")), ("traversal", dict(url="https://smsapi.hormuud.com/api/../token/x")), ("trailing space", dict(url=URL + " ")),
    ("empty url", dict(url="")), ("bulk endpoint (not used)", dict(url="https://smsapi.hormuud.com/api/Outbound/SendBulkSMS")),
    ("legacy endpoint (not used)", dict(url="https://smsapi.hormuud.com/api/Outbound/SendSMS")), ("callback url (not used)", dict(url="https://smsapi.hormuud.com/api/Delivery/GetDelivery")),
    ("cookie header", dict(headers={**HDRS, "Cookie": "a=b"})), ("host header", dict(headers={**HDRS, "Host": "evil.test"})), ("content-length header", dict(headers={**HDRS, "Content-Length": "1"})),
    ("crlf in header", dict(headers={**HDRS, "Authorization": "Bearer x\r\nX-Evil: 1"})), ("nul in header", dict(headers={**HDRS, "Accept": "a\x00b"})),
    ("non-string header", dict(headers={**HDRS, "Accept": 5})), ("huge header", dict(headers={**HDRS, "Accept": "a" * 5000})),
    ("body too large", dict(body=b"x" * (tr.MAX_REQUEST_BODY + 1))), ("body not bytes", dict(body="text")),
]


@pytest.mark.parametrize("why,kw", BAD, ids=[b[0] for b in BAD])
def test_a_request_outside_the_documented_use_is_refused_before_any_connection_exists(why, kw):
    NeverConnect.calls = 0
    t = tr.HttpsTransport(connection_factory=NeverConnect())
    with pytest.raises(sp.NotSentFailure) as e:
        t(req(**kw))
    assert e.value.kind == "refused_request" and e.value.delivery_state == "NOT_SENT" and NeverConnect.calls == 0


def test_the_four_documented_paths_and_nothing_else_are_allowed():
    assert tr.ALLOWED_PATHS == ("/token", "/api/SendSMS", "/api/sms/Send", "/api/GetDelivery") and tr.ALLOWED_METHODS == ("POST",)
    assert (tr.HOST, tr.PORT) == ("smsapi.hormuud.com", 443) and set(tr.ALLOWED_REQUEST_HEADERS) == {"content-type", "accept", "authorization"}
    t = tr.HttpsTransport(connection_factory=NeverConnect())
    for path in tr.ALLOWED_PATHS:
        assert t._check(req(url="https://smsapi.hormuud.com" + path)) == path
    assert t._check(req(url="https://SMSAPI.Hormuud.com:443/token")) == "/token"   # host case and the default port are the same destination


# ================================================================ with fake connection objects: what is written, what is closed, how failures are named
class FakeSock:
    def __init__(self):
        self.sent = []
        self.timeout = None

    def sendall(self, data, *a):
        self.sent.append(bytes(data))

    def settimeout(self, t):
        self.timeout = t

    def close(self):
        pass


class FakeResp:
    def __init__(self, status=200, headers=None, chunks=(b"{}",), read_error=None):
        self.status, self._headers, self._chunks, self._err = status, headers or [("Content-Type", "application/json"), ("Set-Cookie", "a=b"), ("Server", "x")], list(chunks), read_error

    def getheaders(self):
        return self._headers

    def read(self, n=-1):
        if self._err:
            raise self._err
        return self._chunks.pop(0) if self._chunks else b""


class FakeConn:
    last = None

    def __init__(self, connect_error=None, write="ok", resp=None, resp_error=None):
        self.connect_error, self.write, self.resp, self.resp_error = connect_error, write, resp or FakeResp(), resp_error
        self.sock, self.closed, self.calls, self.headers, self.body = None, 0, [], [], None
        FakeConn.last = self

    def connect(self):
        if self.connect_error:
            raise self.connect_error
        self.sock = FakeSock()

    def putrequest(self, method, path, skip_accept_encoding=False, **kw):
        self.calls.append(("putrequest", method, path, skip_accept_encoding))

    def putheader(self, k, v):
        self.headers.append((k, v))

    def endheaders(self, body=None):
        self.body = body
        if self.write == "fail_before":
            raise ConnectionResetError("secret-token-xyz at 203.0.113.9")
        if self.write == "fail_mid":
            self.sock.sendall(b"POST /api/SendSMS HTTP/1.1\r\n")
            raise ConnectionResetError("secret-token-xyz at 203.0.113.9")
        self.sock.sendall(b"POST ... " + (body or b""))

    def getresponse(self):
        if self.resp_error:
            raise self.resp_error
        return self.resp

    def close(self):
        self.closed += 1


def fake_transport(**kw):
    return tr.HttpsTransport(connection_factory=lambda host, port, timeout, ctx: FakeConn(**kw))


def test_the_request_is_written_exactly_and_the_connection_is_always_closed():
    t = fake_transport()
    r = t(req())
    c = FakeConn.last
    assert c.calls == [("putrequest", "POST", "/api/SendSMS", True)]  # no Accept-Encoding, so the answer is never compressed
    assert dict(c.headers) == {"Content-Type": "application/json", "Accept": "application/json", "Authorization": "Bearer TOKEN-PLACEHOLDER", "Content-Length": str(len(BODY)), "Connection": "close"}
    assert c.body == BODY and c.sock.timeout == tr.READ_TIMEOUT_S and c.closed == 1  # a new connection per request, closed after it
    assert (r.status, r.body) == (200, b"{}") and set(r.headers) == {"content-type"}  # only a few headers are kept; cookies and the like are dropped


@pytest.mark.parametrize("kw", [dict(connect_error=OSError("x")), dict(write="fail_before"), dict(write="fail_mid"), dict(resp_error=TimeoutError()), dict(resp=FakeResp(chunks=[b"x" * 5000], ), ),
                                dict(resp=FakeResp(read_error=ConnectionResetError()))])
def test_the_connection_is_closed_after_every_kind_of_failure(kw):
    t = tr.HttpsTransport(connection_factory=lambda host, port, timeout, ctx: FakeConn(**kw), limits=tr.Limits(max_response_bytes=1000))
    with pytest.raises(sp.TransportFailure):
        t(req())
    assert FakeConn.last.closed == 1


CONNECT_KINDS = [(socket.gaierror(11001, "x"), "dns"), (ConnectionRefusedError(), "refused"), (TimeoutError(), "timeout"), (socket.timeout(), "timeout"),
                 (ssl.SSLCertVerificationError(1, "x"), "tls_verification"), (ssl.SSLError(1, "x"), "tls_handshake"), (ConnectionAbortedError(), "aborted_by_local_software"),
                 (ConnectionResetError(), "reset"), (PermissionError(), "permission"), (OSError("x"), "network"), (RuntimeError("x"), "internal")]


@pytest.mark.parametrize("exc,kind", CONNECT_KINDS, ids=[k for _, k in CONNECT_KINDS])
def test_a_failure_before_anything_is_written_is_not_sent(exc, kind):
    with pytest.raises(sp.NotSentFailure) as e:
        fake_transport(connect_error=exc)(req())
    assert e.value.kind == kind and e.value.delivery_state == "NOT_SENT" and "nothing was sent" in str(e.value)
    assert FakeConn.last.sock is None  # no socket, so nothing can have been written


def test_the_windows_antivirus_abort_is_recognised_by_its_error_number():
    e = OSError(10053, "aborted by the software in your host machine")
    e.winerror = 10053
    assert tr.classify(e) == "aborted_by_local_software"


def test_a_write_that_fails_before_any_byte_is_still_not_sent_but_after_a_byte_it_is_possibly_sent():
    with pytest.raises(sp.NotSentFailure) as e:
        fake_transport(write="fail_before")(req())
    assert e.value.kind == "reset" and "nothing was sent" in str(e.value)
    with pytest.raises(sp.PossiblySentFailure) as e:
        fake_transport(write="fail_mid")(req())
    assert e.value.kind == "reset" and e.value.delivery_state == "POSSIBLY_SENT" and "may have reached" in str(e.value)  # measured at the socket, not assumed


@pytest.mark.parametrize("exc,kind", [(TimeoutError(), "timeout"), (ConnectionResetError(), "reset"), (http.client.BadStatusLine("x"), "protocol"), (http.client.IncompleteRead(b"x"), "protocol"),
                                      (http.client.RemoteDisconnected("x"), "reset"), (ssl.SSLError(1, "x"), "tls_handshake"), (OSError("x"), "network")])
def test_a_failure_after_the_request_was_written_is_possibly_sent(exc, kind):
    for kw in (dict(resp_error=exc), dict(resp=FakeResp(read_error=exc))):
        with pytest.raises(sp.PossiblySentFailure) as e:
            fake_transport(**kw)(req())
        assert e.value.kind == kind and e.value.delivery_state == "POSSIBLY_SENT"


def test_an_answer_larger_than_allowed_is_possibly_sent_and_is_not_kept():
    t = tr.HttpsTransport(connection_factory=lambda h, p, to, c: FakeConn(resp=FakeResp(chunks=[b"x" * 600, b"x" * 600])), limits=tr.Limits(max_response_bytes=1000))
    with pytest.raises(sp.PossiblySentFailure) as e:
        t(req())
    assert e.value.kind == "response_too_large"
    ok = tr.HttpsTransport(connection_factory=lambda h, p, to, c: FakeConn(resp=FakeResp(chunks=[b"x" * 500, b"x" * 500])), limits=tr.Limits(max_response_bytes=1000))
    assert len(ok(req()).body) == 1000  # exactly the limit is fine


def test_the_overall_deadline_covers_a_slow_trickle(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(tr.time, "monotonic", lambda: clock["t"])

    class Slow(FakeResp):
        def read(self, n=-1):
            clock["t"] += 15.0  # every chunk takes 15 s, each well inside the read timeout
            return b"x"
    t = tr.HttpsTransport(connection_factory=lambda h, p, to, c: FakeConn(resp=Slow()), limits=tr.Limits(total_timeout_s=40.0, max_response_bytes=10**6))
    with pytest.raises(sp.PossiblySentFailure) as e:
        t(req())
    assert e.value.kind == "timeout" and clock["t"] <= 60.0  # it stopped after the deadline, not after the trickle


def test_a_failure_never_repeats_what_the_network_or_the_request_contained():
    for kw in (dict(write="fail_before"), dict(write="fail_mid"), dict(connect_error=OSError("secret-token-xyz 203.0.113.9"))):
        with pytest.raises(sp.TransportFailure) as e:
            fake_transport(**kw)(req())
        shown = str(e.value) + repr(e.value) + "".join(traceback.format_exception(e.value))
        assert "secret-token-xyz" not in shown and "203.0.113.9" not in shown and "TOKEN-PLACEHOLDER" not in shown and "611000004" not in shown
        assert e.value.__cause__ is None and e.value.__suppress_context__ is True


def test_a_redirect_is_returned_not_followed():
    t = fake_transport(resp=FakeResp(status=302, headers=[("Location", "https://evil.test/"), ("Content-Type", "text/html")], chunks=[b"moved"]))
    r = t(req())
    assert r.status == 302 and "location" not in r.headers and FakeConn.last.closed == 1


# ================================================================ the real HTTPS code against a TLS server that exists only inside these tests
# Why in memory: this computer's antivirus (Avast Web/Mail Shield) intercepts TLS even on 127.0.0.1 and re-signs certificates, so a loopback socket cannot be trusted to show the
# certificate a test server presents. The in-memory TLS endpoints below run the real TLS protocol (the real ssl module, real certificate and host-name verification) without a
# socket. A few socket-based tests remain and run wherever TLS is not intercepted; here they are skipped, and the report says so.
import io
import queue


def make_certificate(directory: Path, names=("localhost", "smsapi.hormuud.com")):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    import ipaddress
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    now = datetime.datetime.now(datetime.timezone.utc)
    san = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2)).add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)  # a self-signed test certificate that is its own trust anchor; strict verification wants these
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=False, content_commitment=False, key_encipherment=True, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    cf, kf = directory / "cert.pem", directory / "key.pem"
    cf.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kf.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    return cf, kf


class ServerCore:
    """The stand-in for Hormuud (tests only). `behaviour(request)` returns bytes to write, or a command: 'close' (drop without answering), 'slow' (answer after the client's patience is
    gone), 'huge' (an enormous answer). Works on anything with recv / sendall / settimeout / close."""

    def __init__(self, behaviour):
        self.behaviour, self.requests, self.connections = behaviour, [], 0

    def serve_conn(self, c):
        self.connections += 1
        try:
            c.settimeout(3)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = c.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            headers = {k.lower(): v for k, v in (l.split(": ", 1) for l in lines[1:] if ": " in l)}
            n = int(headers.get("content-length", "0"))
            while len(rest) < n:
                rest += c.recv(4096)
            r = SimpleNamespace(line=lines[0], headers=headers, body=rest[:n])
            self.requests.append(r)
            out = self.behaviour(r)
            if out == "close":
                return
            if out == "slow":
                time.sleep(2.5)
                out = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
            if out == "huge":
                c.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
                for _ in range(200):
                    c.sendall(b"x" * 4096)
                return
            c.sendall(out)
        except (OSError, ssl.SSLError, TimeoutError):
            pass
        finally:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass


class MemTls:
    """One end of a TLS connection that lives in memory: the real ssl module over MemoryBIO objects, bytes passed between the two ends through queues. Looks like a socket."""

    def __init__(self, ctx, rx, tx, server_side, server_hostname=None):
        self.inb, self.outb = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.ssl = ctx.wrap_bio(self.inb, self.outb, server_side=server_side, server_hostname=server_hostname)
        self.rx, self.tx, self.timeout, self.closed = rx, tx, 5.0, False

    def _flush(self):
        d = self.outb.read()
        if d:
            self.tx.put(d)

    def _feed(self):
        try:
            d = self.rx.get(timeout=self.timeout or 5.0)
        except queue.Empty:
            raise TimeoutError("timed out") from None
        self.inb.write_eof() if d is None else self.inb.write(d)

    def _io(self, op):
        while True:
            try:
                r = op()
                self._flush()
                return r
            except ssl.SSLWantReadError:
                self._flush()
                self._feed()
            except ssl.SSLWantWriteError:
                self._flush()

    def handshake(self):
        self._io(self.ssl.do_handshake)

    def sendall(self, data, *a):
        self._io(lambda: self.ssl.write(bytes(data)))

    def send(self, data, *a):
        self.sendall(data)
        return len(data)

    def recv(self, n):
        try:
            return self._io(lambda: self.ssl.read(n))
        except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
            return b""

    def recv_into(self, buf, nbytes=0):
        d = self.recv(nbytes or len(buf))
        buf[:len(d)] = d
        return len(d)

    def makefile(self, mode="rb", buffering=None, **kw):
        return io.BufferedReader(socket.SocketIO(self, "r"))

    def _decref_socketios(self):
        pass

    def settimeout(self, t):
        self.timeout = t

    def close(self):
        if not self.closed:
            self.closed = True
            self.tx.put(None)


class MemServer:
    """A TLS server in memory. `factory` is what HttpsTransport takes as connection_factory: a connection that really performs the TLS handshake (certificate and host-name checks included)
    against this server, with no socket."""

    def __init__(self, cert, key, behaviour):
        self.core = ServerCore(behaviour)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.q, self.stop = queue.Queue(), False
        threading.Thread(target=self._loop, daemon=True).start()

    requests = property(lambda self: self.core.requests)
    connections = property(lambda self: self.core.connections)

    def _loop(self):
        while not self.stop:
            try:
                ep = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            threading.Thread(target=self._one, args=(ep,), daemon=True).start()

    def _one(self, ep):
        try:
            ep.handshake()
            self.core.serve_conn(ep)
        except (OSError, ssl.SSLError, TimeoutError):
            pass

    def factory(self, host, port, timeout, ctx):
        server = self

        class Conn(http.client.HTTPSConnection):
            def connect(self):
                c2s, s2c = queue.Queue(), queue.Queue()
                client = MemTls(ctx, rx=s2c, tx=c2s, server_side=False, server_hostname=host)
                client.timeout = timeout
                server.q.put(MemTls(server.ctx, rx=c2s, tx=s2c, server_side=True))
                try:
                    client.handshake()
                except BaseException:
                    client.close()
                    raise
                self.sock = client
        return Conn(host, port, timeout=timeout, context=ctx)

    def close(self):
        self.stop = True


class LocalServer(ServerCore):
    """The same stand-in on a real TLS socket on 127.0.0.1 (used by the few tests that need a real socket; skipped where antivirus software intercepts TLS)."""

    def __init__(self, cert, key, behaviour):
        super().__init__(behaviour)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        self.sock.settimeout(0.2)
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                continue
            threading.Thread(target=self._wrap, args=(c,), daemon=True).start()

    def _wrap(self, c):
        try:
            self.serve_conn(self.ctx.wrap_socket(c, server_side=True))
        except (OSError, ssl.SSLError):
            pass

    def close(self):
        self.stop = True
        self.sock.close()


def ok_answer(body: bytes, status="200 OK"):
    return b"HTTP/1.1 " + status.encode() + b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")
    return SimpleNamespace(cert=make_certificate(d)[0], key=d / "key.pem", dir=d, other=make_certificate(tmp_path_factory.mktemp("pki2"), names=("other.example",)))


@pytest.fixture
def server(pki):
    made = []

    def start(behaviour):
        s = MemServer(pki.cert, pki.key, behaviour)
        made.append(s)
        return s
    yield start
    for s in made:
        s.close()


@pytest.fixture
def real_server(pki):
    """A real TLS socket server on 127.0.0.1. Skips when this computer's antivirus software intercepts TLS (the certificate seen is not the one the server presents)."""
    made = []

    def start(behaviour):
        s = LocalServer(pki.cert, pki.key, behaviour)
        made.append(s)
        probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        probe.check_hostname, probe.verify_mode = False, ssl.CERT_NONE
        raw = socket.create_connection(("127.0.0.1", s.port), 3)
        try:
            seen = probe.wrap_socket(raw, server_hostname="x").getpeercert(binary_form=True)
        finally:
            raw.close()
        from cryptography import x509
        if x509.load_der_x509_certificate(seen).serial_number != x509.load_pem_x509_certificate(pki.cert.read_bytes()).serial_number:
            pytest.skip("TLS on this computer is intercepted by antivirus software (even on 127.0.0.1), so a socket-based TLS test cannot show the server's own certificate; "
                        "the same behaviour is covered by the in-memory TLS tests")
        return s
    yield start
    for s in made:
        s.close()


def client_ctx(cert):
    ctx = ssl.create_default_context(cafile=str(cert))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def local(s, pki, limits=None, host="smsapi.hormuud.com", cert=None):
    """The REAL transport code with the fixed Hormuud host name (certificate check, Host header). A MemServer is reached through its in-memory connection; a LocalServer through its port."""
    limits = limits or tr.Limits(connect_timeout_s=3, read_timeout_s=1.0, total_timeout_s=3.0, max_response_bytes=2048)
    ctx = client_ctx(cert or pki.cert)
    if isinstance(s, MemServer):
        return tr.HttpsTransport(host=host, ssl_context=ctx, connection_factory=s.factory, limits=limits)
    return tr.HttpsTransport(host=host, ssl_context=ctx, connect_to=("127.0.0.1", s.port), limits=limits)


def test_a_real_tls_round_trip_verifies_the_certificate_and_sends_exactly_the_request(server, pki):
    s = server(lambda r: ok_answer(fx("send_success.json")))
    r = local(s, pki)(req())
    assert r.status == 200 and json.loads(r.body)["Data"]["MessageID"] == "00000000-0000-0000-0000-000000000001"
    (got,) = s.requests
    assert got.line == "POST /api/SendSMS HTTP/1.1" and got.body == BODY
    assert got.headers["host"] == "smsapi.hormuud.com" and got.headers["authorization"] == "Bearer TOKEN-PLACEHOLDER" and got.headers["connection"] == "close"
    assert "accept-encoding" not in got.headers and "cookie" not in got.headers and int(got.headers["content-length"]) == len(BODY)


def test_a_certificate_for_another_name_or_from_an_untrusted_issuer_is_refused_before_anything_is_sent(server, pki):
    s = server(lambda r: ok_answer(b"{}"))
    with pytest.raises(sp.NotSentFailure) as e:  # trusted issuer, but the certificate does not name the host being contacted
        local(s, pki, host="not-hormuud.example")(req(url="https://not-hormuud.example/api/SendSMS"))
    assert e.value.kind == "tls_verification"
    with pytest.raises(sp.NotSentFailure) as e:  # the server's certificate is not the one this client trusts
        local(s, pki, cert=pki.other[0])(req())
    assert e.value.kind == "tls_verification" and s.requests == []  # the server never received a request byte


def test_the_default_context_verifies_and_requires_modern_tls():
    t = tr.HttpsTransport()
    assert t.ssl_context.verify_mode == ssl.CERT_REQUIRED and t.ssl_context.check_hostname is True and t.ssl_context.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert (t.host, t.port) == ("smsapi.hormuud.com", 443) and repr(t) == "<HttpsTransport smsapi.hormuud.com:443>"
    with pytest.raises(ValueError, match="only an address on this computer"):
        tr.HttpsTransport(connect_to=("93.184.216.34", 443))  # the test-only hook can never point elsewhere


def test_a_closed_port_is_not_sent(pki):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    with pytest.raises(sp.NotSentFailure) as e:
        tr.HttpsTransport(ssl_context=client_ctx(pki.cert), connect_to=("127.0.0.1", port), limits=tr.Limits(connect_timeout_s=2))(req())
    assert e.value.kind in ("refused", "timeout", "network", "permission") and e.value.delivery_state == "NOT_SENT"


def test_a_server_that_hangs_up_after_the_request_is_possibly_sent(server, pki):
    s = server(lambda r: "close")
    with pytest.raises(sp.PossiblySentFailure) as e:
        local(s, pki)(req())
    assert len(s.requests) == 1 and e.value.delivery_state == "POSSIBLY_SENT"  # the request arrived: it must never be re-sent


def test_a_slow_server_hits_the_deadline_and_the_request_is_possibly_sent(server, pki):
    s = server(lambda r: "slow")
    t0 = time.monotonic()
    with pytest.raises(sp.PossiblySentFailure) as e:
        local(s, pki, limits=tr.Limits(connect_timeout_s=3, read_timeout_s=0.5, total_timeout_s=2.0))(req())
    assert e.value.kind == "timeout" and time.monotonic() - t0 < 2.4 and len(s.requests) == 1


def test_an_enormous_answer_is_cut_off(server, pki):
    s = server(lambda r: "huge")
    with pytest.raises(sp.PossiblySentFailure) as e:
        local(s, pki, limits=tr.Limits(connect_timeout_s=3, read_timeout_s=1.0, total_timeout_s=3.0, max_response_bytes=8192))(req())
    assert e.value.kind == "response_too_large"


def test_a_redirect_is_not_followed(server, pki):
    other = server(lambda r: ok_answer(b'{"followed": true}'))
    s = server(lambda r: b"HTTP/1.1 302 Found\r\nLocation: https://localhost/api/SendSMS\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    r = local(s, pki)(req())
    assert r.status == 302 and r.body == b"" and len(s.requests) == 1 and other.requests == [] and "location" not in r.headers


def test_no_proxy_from_the_environment_is_used_on_a_real_socket(real_server, pki, monkeypatch):
    s = real_server(lambda r: ok_answer(b"{}"))
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(k, f"http://127.0.0.1:{dead_port}")  # a proxy that would refuse (or capture) the connection if the transport honoured it
    try:
        assert local(s, pki)(req()).status == 200 and len(s.requests) == 1
    finally:
        dead.close()


def test_a_real_socket_round_trip_and_certificate_refusal(real_server, pki):
    s = real_server(lambda r: ok_answer(fx("send_success.json")))
    assert local(s, pki)(req()).status == 200 and s.requests[0].headers["host"] == "smsapi.hormuud.com"
    with pytest.raises(sp.NotSentFailure) as e:
        local(s, pki, cert=pki.other[0])(req())
    assert e.value.kind == "tls_verification" and len(s.requests) == 1


def test_a_new_connection_is_made_for_every_request(server, pki):
    s = server(lambda r: ok_answer(b"{}"))
    t = local(s, pki)
    t(req())
    t(req())
    assert s.connections == 2 and len(s.requests) == 2



# ================================================================ the whole adapter through the real transport (the local server plays Hormuud, answering with the recorded fixtures)
BEARER = {"INCIDENT_SMS_HORMUUD_AUTH": "bearer", "INCIDENT_SMS_HORMUUD_USERNAME": "api-user@example.test", "INCIDENT_SMS_HORMUUD_PASSWORD": "p@ss w0rd&=%+", "INCIDENT_SMS_HORMUUD_SENDER_ID": "TESTSENDER"}


def hormuud_server(server, answers):
    def behave(r):
        path = r.line.split(" ")[1]
        a = answers[path]
        return a(r) if callable(a) else a
    return server(behave)


def test_the_adapter_works_end_to_end_over_the_real_transport(server, pki):
    s = hormuud_server(server, {"/token": ok_answer(fx("token_response.json")), "/api/SendSMS": ok_answer(fx("send_success.json")), "/api/sms/Send": ok_answer(fx("send_success.json"))})
    res = hm.HormuudProvider(BEARER, transport=local(s, pki)).send("+252611000004", "Camera down", "42:down:7")
    assert (res.status, res.delivery_state, res.provider_id) == ("sent", "PROVIDER_ACCEPTED", "00000000-0000-0000-0000-000000000001")
    assert [r.line for r in s.requests] == ["POST /token HTTP/1.1", "POST /api/SendSMS HTTP/1.1"] and s.requests[1].headers["authorization"] == "Bearer TOKEN-PLACEHOLDER"
    assert json.loads(s.requests[1].body)["mobile"] == "611000004"
    basic = hm.HormuudProvider({**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": "basic"}, transport=local(s, pki)).send("+252611000004", "x", "k")
    assert basic.delivery_state == "PROVIDER_ACCEPTED" and s.requests[-1].line == "POST /api/sms/Send HTTP/1.1" and s.requests[-1].headers["authorization"].startswith("Basic ")


@pytest.mark.parametrize("code,state", [("201", "PROVIDER_REFUSED"), ("207", "PROVIDER_REFUSED"), ("500", "UNKNOWN")])
def test_documented_answers_become_the_right_delivery_state(server, pki, code, state):
    s = hormuud_server(server, {"/token": ok_answer(fx("token_response.json")), "/api/SendSMS": ok_answer(fx(f"send_code_{code}.json"))})
    res = hm.HormuudProvider(BEARER, transport=local(s, pki)).send("+252611000004", "x", "k")
    assert res.delivery_state == state and res.status in ("rejected", "unknown")


def test_not_sent_is_retryable_possibly_sent_never_is(server, pki):
    s = hormuud_server(server, {"/token": ok_answer(fx("token_response.json")), "/api/SendSMS": lambda r: "close"})
    p = hm.HormuudProvider(BEARER, transport=local(s, pki))
    with pytest.raises(sp.PossiblySentFailure) as e:  # the request reached the server, then no answer: the adapter raises, the outbox marks it unconfirmed
        p.send("+252611000004", "x", "k")
    assert e.value.delivery_state == "POSSIBLY_SENT" and str(e.value).startswith("POSSIBLY_SENT: transport error (")
    dead = hm.HormuudProvider({**BEARER, "INCIDENT_SMS_HORMUUD_AUTH": "basic"}, transport=tr.HttpsTransport(ssl_context=client_ctx(pki.cert), connect_to=("127.0.0.1", 9), limits=tr.Limits(connect_timeout_s=1)))
    res = dead.send("+252611000004", "x", "k")
    assert (res.status, res.delivery_state, res.provider_level, res.error_code) == ("retry", "NOT_SENT", True, "net")  # nothing left, so it can safely be tried again


def test_the_four_states_reach_the_outbox_record(w, monkeypatch):
    from test_incident_sms_outbox import play, rows
    from test_incident_sms_providers import resume, yard_fault
    from test_sms_hormuud import FixtureTransport, fx as fx2
    from sqlalchemy import select
    from app import db as dbm
    from app.db import Officer
    t = FixtureTransport({"api/SendSMS": [sp.NotSentFailure("dns", "x"), sp.PossiblySentFailure("timeout", "x")], "token": (200, fx2("token_response.json"))})
    sp.register("hormuud_fixture", lambda env: hm.HormuudProvider(env, transport=t), test_only=True)
    try:
        monkeypatch.setattr(outbox, "provider", outbox._DEFAULT_PROVIDER)
        for k, v in BEARER.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
        monkeypatch.setattr(settings, "incident_sms_provider", "hormuud_fixture")
        monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
        from test_incident_sms_outbox import NUMBERS
        monkeypatch.setattr(settings, "incident_sms_test_number", NUMBERS[w.ids["Y1"]])
        with dbm.session_factory(org_id=1) as sess:
            for o in sess.scalars(select(Officer)):
                o.sms_consent = True
            sess.commit()
        resume(1)
        yard_fault(w)
        [r] = rows()
        assert r.status == "queued" and "[NOT_SENT]" in r.reason and r.attempts == 1  # verified unsent: queued for another try
        w.rig.now += 40
        w.box.process()
        [r] = rows()
        assert r.status == "unconfirmed" and "POSSIBLY_SENT" in r.reason and "not re-sent" in r.reason
        w.rig.now += 9000
        w.box.process()
        assert [p for p in t.paths() if p == "api/SendSMS"] == ["api/SendSMS", "api/SendSMS"]  # the possibly-sent one was never repeated
    finally:
        sp.unregister("hormuud_fixture")


# ================================================================ activation: locked in this stage, fail closed in every combination
def test_the_network_lock_is_closed_in_the_program_itself():
    assert tr.NETWORK_ACTIVATION_APPROVED is False
    src = inspect.getsource(tr)
    assert "NETWORK_ACTIVATION_APPROVED = False" in src  # a source-level guard: flipping it is a visible, deliberate edit made only by the approved live-test step


@pytest.mark.parametrize("env", [{}, {"INCIDENT_SMS_NETWORK": "enabled"}, {"INCIDENT_SMS_NETWORK": "true"}, {"INCIDENT_SMS_NETWORK": "ENABLED "}, {"INCIDENT_SMS_NETWORK": "1"}])
@pytest.mark.parametrize("mode", ["off", "dry_run", "live_test", "live", "banana"])
def test_the_real_transport_is_never_installed_in_this_stage_whatever_the_settings(env, mode):
    t, problems = tr.build_transport(env, mode)
    assert type(t) is sp.NoTransport and t.available is False and problems
    assert any("locked in the program itself" in p for p in problems)


def test_each_lock_is_independent_and_opening_them_all_creates_the_transport_without_touching_the_network(monkeypatch):
    monkeypatch.setattr(sp, "testing", lambda: False)
    env = {"INCIDENT_SMS_NETWORK": "enabled"}
    t, problems = tr.build_transport(env, "live_test")
    assert type(t) is sp.NoTransport and problems == ["the network transport is locked in the program itself (it is activated only by a separately approved step)"]
    monkeypatch.setattr(tr, "NETWORK_ACTIVATION_APPROVED", True)
    assert tr.build_transport({}, "live_test")[1] == ["INCIDENT_SMS_NETWORK is not set to enabled"]
    assert tr.build_transport(env, "dry_run")[1] == ["the requested mode is not live_test or live"]
    monkeypatch.setattr(sp, "testing", lambda: True)
    assert tr.build_transport(env, "live_test")[1] == ["the network transport is never installed while the tests run"]
    monkeypatch.setattr(sp, "testing", lambda: False)

    def no_io(*a, **k):
        raise AssertionError("creating the transport must not touch the network")
    monkeypatch.setattr(socket, "create_connection", no_io)
    monkeypatch.setattr(socket, "getaddrinfo", no_io)
    t, problems = tr.build_transport(env, "live_test")
    assert isinstance(t, tr.HttpsTransport) and problems == [] and (t.host, t.port) == ("smsapi.hormuud.com", 443)  # all locks open: built, and still not connected


def test_a_tls_context_that_cannot_be_created_is_a_configuration_problem_found_before_any_send(monkeypatch):
    monkeypatch.setattr(sp, "testing", lambda: False)
    monkeypatch.setattr(tr, "NETWORK_ACTIVATION_APPROVED", True)

    def refused(*a, **k):
        raise PermissionError("antivirus filter said no")
    monkeypatch.setattr(tr.ssl, "create_default_context", refused)
    t, problems = tr.build_transport({"INCIDENT_SMS_NETWORK": "enabled"}, "live_test")
    assert type(t) is sp.NoTransport and problems == ["TLS could not be initialised (permission); check antivirus or firewall software on this computer"]
    assert "antivirus filter" not in " ".join(problems)


def test_the_registered_hormuud_provider_gets_the_placeholder_and_reports_why(monkeypatch):
    monkeypatch.setattr(sp, "testing", lambda: False)
    for k, v in {**BEARER, "INCIDENT_SMS_NETWORK": "enabled"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(settings, "sms_incidents_mode", "live_test")
    monkeypatch.setattr(settings, "incident_sms_provider", "hormuud")
    monkeypatch.setattr(settings, "incident_sms_test_number", "+252611000004")
    prov = sp.build("hormuud", {**BEARER, "INCIDENT_SMS_NETWORK": "enabled"})
    assert type(prov.transport) is sp.NoTransport
    problems = prov.validate_config({**BEARER, "INCIDENT_SMS_NETWORK": "enabled"})
    assert any("no network transport" in p for p in problems) and any("locked in the program itself" in p for p in problems)
    r = sp.evaluate(settings)
    assert r.effective == "dry_run" and r.can_send_real is False and outbox.mode() == "dry_run"
    assert "p@ss" not in json.dumps(r.public())


# ================================================================ what the module is allowed to contain
def test_the_transport_module_is_small_standard_library_only_and_silent():
    src = inspect.getsource(tr)
    imports = {l.split()[1].split(".")[0] if l.startswith("import ") else l.split()[1].split(".")[0] for l in src.splitlines() if l.startswith(("import ", "from "))}
    assert imports <= {"http", "re", "socket", "ssl", "time", "dataclasses", "typing", ""} | {"smsprovider"} | {"__future__"} and "urllib" not in imports and "requests" not in imports
    for banned in ("os.environ", "getenv", "logging", "print(", "urllib", "requests", "httpx", "ProxyHandler", "getproxies", "HTTP_PROXY", "HTTPS_PROXY", "verify=False", "CERT_NONE",
                   "check_hostname = False", "_create_unverified_context", "follow_redirects", "allow_redirects"):
        assert banned not in src, banned
    assert "ssl.create_default_context()" in src and "minimum_version" in src
    assert {"http.client", "socket", "ssl"} <= {l.split()[1] for l in src.splitlines() if l.startswith("import ")}
    for module in (hm, outbox):
        for banned in ("import socket", "import ssl", "http.client", "urlopen", "create_connection"):
            assert banned not in inspect.getsource(module), (module.__name__, banned)


def test_the_activation_variable_is_not_a_secret_and_the_placeholder_still_refuses():
    assert "INCIDENT_SMS_NETWORK" in hm.HormuudProvider.optional_env
    assert "enabled" not in sp.secret_values({"INCIDENT_SMS_NETWORK": "enabled"})
    with pytest.raises(sp.NotSentFailure, match="no network transport"):
        sp.NoTransport()(req())
