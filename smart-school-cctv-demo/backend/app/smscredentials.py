"""Protected storage for the incident-SMS provider credentials (Phase 2b-3b): Windows DPAPI, user scope, outside the project and every synchronised folder.

THE REAL STORE IS NOT CREATED BY ANY CODE PATH OF THE SERVER OR OF THE TESTS. It is created once, by the deployment team, with scripts/store_incident_sms_credentials.py, running AS
THE ACCOUNT THAT WILL RUN THE SERVER. See docs/HORMUUD_CREDENTIAL_STORE.md.

What it guarantees (each point has tests, all with canary secrets):
  * Protection: the payload is encrypted with DPAPI (CryptProtectData, user scope, an application-specific entropy value, no UI). Only the Windows account that stored it, on
    the same computer, can decrypt it; a copy of the file on another account, another computer or in a cloud folder is unreadable. Tampering makes decryption fail.
  * No fixed identity: nothing here names a Windows account. The default folder is derived from the CURRENT account's own %LOCALAPPDATA%, so whichever account runs the script
    (the final, least-privilege service account) gets its own store. `created_by` in the envelope is information only and is never checked.
  * Location: refused if inside the project, inside any folder synchronised by Dropbox (read from Dropbox's own info.json), OneDrive, Google Drive, iCloud, Box and similar, on a
    network drive or UNC path, or reached through a junction or symbolic link into such a place.
  * Access: the folder is created with inherited rights removed and granted only to the running account and SYSTEM; every load checks (by SID, so any Windows language) that no
    broad group (Everyone, Users, Authenticated Users, Interactive, Network, Guests, Anonymous) has been granted access and that inheritance is still off.
  * No fallback: credentials in the process environment or in any .env file are REJECTED, never used. The store is the only source for a real provider.
  * Never shown: errors, reports, logs, audit records and API answers carry categories and field NAMES, never a value; every decrypted value is registered with the redaction layer.
  * Rotation and removal are explicit, typed-confirmation operations in the script; rotation replaces the file atomically and keeps the old store if anything fails; removal
    overwrites the file before deleting it.
"""
import base64
import ctypes
import getpass
import json
import os
import re
import secrets as _secrets
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Optional

from . import smsprovider as sp

FORMAT = 1
FILE_NAME = "incident_sms_hormuud.dpapi"
LOG_NAME = "store.log"                       # append-only: when the store was created, rotated or removed, and by which account. No value ever.
PROVIDER = "hormuud"
APP_DIR = "SoydenCCTV"
ENTROPY = b"SoydenCCTV/incident-sms/hormuud/v1"   # binds the protected data to this application; not a secret
DIR_ENV = "INCIDENT_SMS_CREDENTIALS_DIR"     # a PATH, not a secret: lets the deployment team choose another non-synchronised folder (still subject to every guard)
ALLOWED_KEYS = ("INCIDENT_SMS_HORMUUD_AUTH", "INCIDENT_SMS_HORMUUD_USERNAME", "INCIDENT_SMS_HORMUUD_PASSWORD", "INCIDENT_SMS_HORMUUD_SENDER_ID", "INCIDENT_SMS_TEST_NUMBER")
REQUIRED_KEYS = ALLOWED_KEYS[:4]
SECRET_KEYS = ("INCIDENT_SMS_HORMUUD_USERNAME", "INCIDENT_SMS_HORMUUD_PASSWORD", "INCIDENT_SMS_TEST_NUMBER")   # the others are not secrets but are protected together
CREDENTIAL_ENV_NAMES = ALLOWED_KEYS          # none of these may come from the environment or from .env
ACL_RECHECK_S = 300.0
WINDOWS = os.name == "nt" and hasattr(ctypes, "windll")

BROAD_SIDS = {"WD", "BU", "AU", "IU", "NU", "BG", "AN", "S-1-1-0", "S-1-5-32-545", "S-1-5-11", "S-1-5-4", "S-1-5-2", "S-1-5-32-546", "S-1-5-7", "S-1-5-32-547", "S-1-5-32-558"}
SYNC_NAMES = ("dropbox", "onedrive", "google drive", "googledrive", "icloud", "iclouddrive", "box sync", "box", "pcloud", "pcloudsync", "mega", "megasync", "sync.com", "nextcloud")


class CredentialError(Exception):
    """A failure of the credential store. Carries a stable `kind` and a sentence that names no value."""

    def __init__(self, kind: str, message: str):
        self.kind = kind
        super().__init__(message)


@dataclass
class StoreStatus:
    present: bool = False
    ok: bool = False                              # present, in a safe place, safely protected and readable by THIS account
    problems: list = field(default_factory=list)
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    fields: list = field(default_factory=list)    # field NAMES that are present
    path: str = ""

    def public(self) -> dict:
        return {"present": self.present, "ok": self.ok, "problems": list(self.problems), "created_at": self.created_at, "created_by": self.created_by, "fields": list(self.fields),
                "folder": self.path}


# ---------------------------------------------------------------- DPAPI (ctypes: no extra package)
if WINDOWS:
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32, _kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _UI_FORBIDDEN = 0x1   # never show a dialog; user scope (no CRYPTPROTECT_LOCAL_MACHINE flag)


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def protect(data: bytes, entropy: bytes = ENTROPY) -> bytes:
    if not WINDOWS:
        raise CredentialError("unsupported", "protected credential storage needs Windows (DPAPI)")
    src, keep1 = _blob(data)
    ent, keep2 = _blob(entropy)
    out = _BLOB()
    if not _crypt32.CryptProtectData(ctypes.byref(src), "Soyden CCTV incident SMS credentials", ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out)):
        raise CredentialError("protect_failed", "the credentials could not be protected")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


def unprotect(blob: bytes, entropy: bytes = ENTROPY) -> bytes:
    if not WINDOWS:
        raise CredentialError("unsupported", "protected credential storage needs Windows (DPAPI)")
    src, keep1 = _blob(blob)
    ent, keep2 = _blob(entropy)
    out = _BLOB()
    if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out)):
        raise CredentialError("cannot_decrypt", "the stored credentials cannot be decrypted by this account on this computer (wrong account, another computer, or the file was altered)")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _kernel32.LocalFree(out.pbData)


# ---------------------------------------------------------------- where it lives
def account_name() -> str:
    """The Windows account running this process, for information (the envelope, messages). Never used to decide anything."""
    try:
        return f"{os.environ.get('USERDOMAIN', '')}\\{getpass.getuser()}".lstrip("\\")
    except Exception:  # noqa: BLE001
        return "unknown"


def account_default_dir() -> Path:
    """The default folder, derived from the CURRENT account's own local application-data folder (so it differs per account and is never bound to a named one)."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return Path(base) / APP_DIR / "secrets"


def store_dir(directory: Optional[os.PathLike] = None) -> Path:
    if directory:
        return Path(directory)
    override = (os.environ.get(DIR_ENV) or "").strip()
    return Path(override) if override else account_default_dir()


def store_file(directory: Optional[os.PathLike] = None) -> Path:
    return store_dir(directory) / FILE_NAME


def sync_roots() -> list[Path]:
    """Every folder this computer synchronises to a cloud service that can be found: Dropbox's own list, and OneDrive's variables."""
    roots: list[Path] = []
    for var in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if not base:
            continue
        info = Path(base) / "Dropbox" / "info.json"
        try:
            data = json.loads(info.read_text(encoding="utf-8"))
            for v in data.values():
                if isinstance(v, dict) and v.get("path"):
                    roots.append(Path(v["path"]))
        except (OSError, ValueError):
            pass
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(var):
            roots.append(Path(os.environ[var]))
    return roots


def _inside(path: Path, root: Path) -> bool:
    try:
        a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
    except OSError:
        return True   # cannot tell: refuse
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def project_root() -> Path:
    from .config import ROOT
    return ROOT


def location_problems(directory: Path) -> list[str]:
    out = []
    raw = str(directory)
    if raw.startswith("\\\\") or raw.startswith("//"):
        out.append("the credential folder is on a network path")
    if WINDOWS and re.match(r"^[A-Za-z]:", raw):
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(raw[:3]) == 4:   # DRIVE_REMOTE
                out.append("the credential folder is on a network drive")
        except Exception:  # noqa: BLE001
            pass
    try:
        real = Path(os.path.realpath(directory))
    except OSError:
        return out + ["the credential folder could not be resolved"]
    for candidate in (directory, real):
        parts = [p.lower() for p in candidate.parts]
        if any(p in SYNC_NAMES or p.startswith(("onedrive", "dropbox")) for p in parts):
            out.append("the credential folder is inside a folder that looks cloud-synchronised")
            break
    if _inside(directory, project_root()):
        out.append("the credential folder is inside the project")
    for root in sync_roots():
        if _inside(directory, root):
            out.append("the credential folder is inside a synchronised folder")
            break
    if real != directory and os.path.normcase(str(real)) != os.path.normcase(str(directory)):
        # reached through a link: the REAL place was checked above, so a junction into Dropbox is refused
        pass
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- who may read the folder
def _current_sid() -> str:
    r = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=20)
    m = re.search(r"(S-1-[0-9\-]+)", r.stdout or "")
    if r.returncode != 0 or not m:
        raise CredentialError("acl", "the identity of the running account could not be determined")
    return m.group(1)


def restrict_folder(directory: Path) -> None:
    """Remove inherited rights and grant the folder to the running account and SYSTEM only."""
    sid = _current_sid()
    r = subprocess.run(["icacls", str(directory), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F", "/grant:r", "*S-1-5-18:(OI)(CI)F"], capture_output=True, timeout=30)
    if r.returncode != 0:
        raise CredentialError("acl", "the access rights of the credential folder could not be restricted")


def acl_problems(directory: Path) -> list[str]:
    """Checked by SID (so it works on any Windows language): no broad group may have been granted access, and the folder must not inherit rights from its parent."""
    if not WINDOWS:
        return []
    tmp = Path(tempfile.gettempdir()) / f"sms-acl-{os.getpid()}-{time.time_ns()}.txt"
    try:
        r = subprocess.run(["icacls", str(directory), "/save", str(tmp)], capture_output=True, timeout=30)
        if r.returncode != 0 or not tmp.exists():
            return ["the access rights of the credential folder could not be checked"]
        raw = tmp.read_bytes()
    except (OSError, subprocess.SubprocessError):
        return ["the access rights of the credential folder could not be checked"]
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    # icacls writes UTF-16 little-endian, with or without a byte-order mark
    text = raw.decode("utf-16", errors="ignore") if (raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:8]) else raw.decode("utf-8", errors="ignore")
    m = re.search(r"D:([A-Z]*)((?:\([^)]*\))+)", text)
    if not m:
        return ["the access rights of the credential folder could not be read"]
    out = []
    if "P" not in m.group(1):
        out.append("the credential folder inherits access rights from its parent folder")
    for ace in re.findall(r"\(([^()]*)\)", m.group(2)):
        parts = ace.split(";")
        if len(parts) >= 6 and parts[0] in ("A", "OA") and parts[5] in BROAD_SIDS:
            out.append("the credential folder grants access to a broad group (everyone, all users or similar)")
            break
    return out


# ---------------------------------------------------------------- the file
def validate_values(values: Mapping[str, str]) -> list[str]:
    """Offline checks of what is about to be stored. Names only in the messages."""
    out = []
    for k in values:
        if k not in ALLOWED_KEYS:
            out.append(f"{k} is not a field of the credential store")
    for k in REQUIRED_KEYS:
        if not str(values.get(k, "")).strip():
            out.append(f"{k} is empty")
    for k in ("INCIDENT_SMS_HORMUUD_USERNAME", "INCIDENT_SMS_HORMUUD_PASSWORD"):
        v = str(values.get(k, ""))
        if v and (re.search(r"[\x00-\x1f\x7f]", v) or len(v) > 256):
            out.append(f"{k} has control characters or is too long")
    if values.get("INCIDENT_SMS_HORMUUD_AUTH") and str(values["INCIDENT_SMS_HORMUUD_AUTH"]).strip().lower() not in ("bearer", "basic"):
        out.append("INCIDENT_SMS_HORMUUD_AUTH must be bearer or basic")
    sender = str(values.get("INCIDENT_SMS_HORMUUD_SENDER_ID", ""))
    if sender and (sender != sender.strip() or any(ord(c) < 32 or ord(c) > 126 for c in sender)):
        out.append("INCIDENT_SMS_HORMUUD_SENDER_ID has spaces around it or characters that are not plain printable ASCII")
    number = str(values.get("INCIDENT_SMS_TEST_NUMBER", ""))
    if number and not sp.PHONE_OK.match(sp.normalize_number(number)):
        out.append("INCIDENT_SMS_TEST_NUMBER is not a valid international number")
    return out


def _log(directory: Path, event: str) -> None:
    try:
        with open(directory / LOG_NAME, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}\t{event}\t{account_name()}\n")
    except OSError:
        pass


_CACHE: dict = {}      # (path, mtime_ns, size) -> (values, acl_checked_at)


def _forget(path: Optional[Path] = None) -> None:
    for k in [k for k in _CACHE if path is None or k[0] == str(path)]:
        _CACHE.pop(k, None)


def _register(values: Mapping[str, str]) -> None:
    for k, v in values.items():
        if k in SECRET_KEYS and v:
            sp.register_secret(v)
            if k == "INCIDENT_SMS_TEST_NUMBER":
                sp.register_secret(sp.normalize_number(v))


def _read(path: Path) -> tuple[dict, dict]:
    try:
        env = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(env, dict) or env.get("format") != FORMAT or env.get("provider") != PROVIDER or not isinstance(env.get("blob"), str):
            raise ValueError
        blob = base64.b64decode(env["blob"], validate=True)
    except (OSError, ValueError):
        raise CredentialError("bad_format", "the credential file is not in the expected format") from None
    values = json.loads(unprotect(blob).decode("utf-8"))
    if not isinstance(values, dict) or not set(values) <= set(ALLOWED_KEYS) or not all(isinstance(v, str) for v in values.values()):
        raise CredentialError("bad_format", "the protected credential content is not in the expected format")
    return env, values


def status(directory: Optional[os.PathLike] = None) -> StoreStatus:
    """The state of the store, WITHOUT any value and without creating anything. `ok` means a real provider may use it."""
    d = store_dir(directory)
    st = StoreStatus(path=str(d))
    if not WINDOWS:
        st.problems.append("protected credential storage needs Windows (DPAPI)")
        return st
    st.problems += location_problems(d)
    f = d / FILE_NAME
    st.present = f.exists()
    if not st.present:
        st.problems.append("the protected credential store has not been initialised (the deployment team creates it with scripts/store_incident_sms_credentials.py)")
        return st
    st.problems += acl_problems(d)
    if st.problems:
        return st
    try:
        env, values = _read(f)
    except CredentialError as e:
        st.problems.append(str(e))
        return st
    st.created_at, st.created_by, st.fields = env.get("created_at"), env.get("created_by"), sorted(values)
    st.problems += [f"{k} is missing from the credential store" for k in REQUIRED_KEYS if not values.get(k)]
    st.ok = not st.problems
    return st


def load(directory: Optional[os.PathLike] = None) -> dict:
    """The decrypted fields, or CredentialError. Every guard is applied (location, access rights), results are cached for as long as the file is unchanged, and every secret is
    registered with the redaction layer. Never creates anything."""
    d = store_dir(directory)
    f = d / FILE_NAME
    if not WINDOWS:
        raise CredentialError("unsupported", "protected credential storage needs Windows (DPAPI)")
    probs = location_problems(d)
    if probs:
        raise CredentialError("location", probs[0])
    try:
        stt = f.stat()
    except OSError:
        raise CredentialError("missing", "the protected credential store has not been initialised") from None
    key = (str(f), stt.st_mtime_ns, stt.st_size)
    hit = _CACHE.get(key)
    now = time.monotonic()
    if hit and now - hit[1] < ACL_RECHECK_S:
        return dict(hit[0])
    probs = acl_problems(d)
    if probs:
        _forget(f)
        raise CredentialError("acl", probs[0])
    _env, values = _read(f)
    _forget(f)
    _CACHE[key] = (dict(values), now)
    _register(values)
    return dict(values)


def save(values: Mapping[str, str], directory: Optional[os.PathLike] = None, rotate: bool = False) -> StoreStatus:
    """Create (rotate=False) or atomically replace (rotate=True) the store. Rotation needs the existing store to be readable by this account (that is the proof of authority) and
    leaves it untouched if anything fails. Never keeps an old copy."""
    d = store_dir(directory)
    f = d / FILE_NAME
    if not WINDOWS:
        raise CredentialError("unsupported", "protected credential storage needs Windows (DPAPI)")
    problems = validate_values(values)
    if problems:
        raise CredentialError("invalid", "; ".join(problems))
    bad = location_problems(d)
    if bad:
        raise CredentialError("location", bad[0])
    if f.exists() and not rotate:
        raise CredentialError("exists", "a credential store already exists; use rotate to replace it")
    if rotate:
        if not f.exists():
            raise CredentialError("missing", "there is no credential store to rotate")
        load(d)  # proves this account may read (and so replace) the existing store; raises if it cannot
    d.mkdir(parents=True, exist_ok=True)
    restrict_folder(d)
    bad = acl_problems(d)
    if bad:
        raise CredentialError("acl", bad[0])
    envelope = {"format": FORMAT, "provider": PROVIDER, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "created_by": account_name(),
                "blob": base64.b64encode(protect(json.dumps(dict(values), separators=(",", ":")).encode("utf-8"))).decode("ascii")}
    tmp = d / f".tmp-{_secrets.token_hex(6)}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(envelope, fh)
            fh.flush()
            os.fsync(fh.fileno())
        back = json.loads(unprotect(base64.b64decode(json.loads(tmp.read_text(encoding="utf-8"))["blob"])).decode("utf-8"))
        if back != dict(values):
            raise CredentialError("verify_failed", "the protected copy did not read back correctly; nothing was changed")
        os.replace(tmp, f)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    _forget(f)
    _log(d, "rotated" if rotate else "created")
    _register(values)
    return status(d)


def remove(directory: Optional[os.PathLike] = None) -> bool:
    """Overwrite the file with random bytes, delete it, and drop every cached or registered secret. (Overwriting is best effort on SSDs and journaled disks; the DPAPI protection and
    the rotation of the provider-side password are what actually end the credential's usefulness.)"""
    d = store_dir(directory)
    f = d / FILE_NAME
    if not f.exists():
        return False
    try:
        size = f.stat().st_size
        with open(f, "r+b") as fh:
            fh.write(_secrets.token_bytes(max(size, 64)))
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    f.unlink()
    _forget(f)
    sp.clear_secrets()
    _log(d, "removed")
    return True


# ---------------------------------------------------------------- credentials must come from the store only
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?(" + "|".join(CREDENTIAL_ENV_NAMES) + r")\s*=\s*(\S.*)$")


def env_problems(environ: Optional[Mapping[str, str]] = None, root: Optional[Path] = None) -> list[str]:
    """Credentials in the process environment or in any .env file are REJECTED (never used): they would sit in plain text, inside the synchronised project and its .env.bak copies."""
    environ = os.environ if environ is None else environ
    out = []
    present = [k for k in CREDENTIAL_ENV_NAMES if (environ.get(k) or "").strip()]
    if present:
        out.append(f"credentials are set in the environment ({', '.join(present)}); they are rejected and ignored: use the protected store")
    base = root if root is not None else project_root()
    try:
        files = sorted(p for p in Path(base).glob(".env*") if p.is_file() and p.name != ".env.example")
    except OSError:
        files = []
    for p in files:
        try:
            names = {m.group(1) for line in p.read_text(encoding="utf-8", errors="ignore").splitlines() if (m := _ENV_LINE.match(line)) and not line.lstrip().startswith("#")}
        except OSError:
            continue
        if names:
            out.append(f"credentials are set in {p.name} ({', '.join(sorted(names))}); that file is synchronised and copied into backups: remove them and use the protected store")
    return out
