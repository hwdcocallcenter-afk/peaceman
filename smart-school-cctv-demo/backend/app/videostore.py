"""Where investigation videos live on disk, and how they are handled safely.

Videos are stored OUTSIDE the project and outside any cloud-synced folder (Dropbox, OneDrive, Google Drive, iCloud), under a
random name that never comes from the user. The uploader's filename is only ever displayed (sanitised), never used as a path.
Extracted frames and face images are not stored at all (they exist in memory while a job runs).
"""
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

from . import crypto
from .config import ROOT, settings

SYNC_MARKERS = ("dropbox", "onedrive", "google drive", "googledrive", "icloud", "box sync", "mega")


def root() -> Path:
    return settings.investigation_dir


def sync_service(path: Optional[Path] = None) -> Optional[str]:
    """Which cloud-sync service a folder is inside ("dropbox", "onedrive", ...), or None."""
    p = Path(path or root()).expanduser()
    try:
        p = p.resolve()
    except OSError:
        pass
    parts = [x.lower() for x in p.parts]
    for marker in SYNC_MARKERS:
        if any(part == marker or part.startswith(marker + " ") or part.startswith(marker + "(") for part in parts):
            return marker.split()[0]
    for parent in [p, *p.parents]:  # Dropbox marks its root with a ".dropbox" file
        if (parent / ".dropbox").exists():
            return "dropbox"
    return None


def database_folder_problem(path: Optional[Path] = None) -> Optional[str]:
    """Videos never go in the folder that holds the shared SQLite database (that folder is written constantly)."""
    p = Path(path or root()).expanduser()
    dbdir = settings.database_path.parent
    try:
        p.resolve().relative_to(dbdir.resolve())
    except (ValueError, OSError):
        return None
    try:
        dbdir.resolve().relative_to(ROOT.resolve())
        shared = True
    except (ValueError, OSError):
        shared = sync_service(dbdir) is not None
    if not shared:  # only the shared, synced database folder is protected (a private test folder is not)
        return None
    return "The investigation folder is inside the database folder. Choose a different folder (INVESTIGATION_DIR)."


def storage_info() -> dict:
    """What the page shows about where videos are kept. Never silent: a synced location is always stated."""
    p = root()
    try:
        label = str(p.resolve().relative_to(ROOT.resolve())).replace("\\", "/") + "/ (project workspace)"
    except (ValueError, OSError):
        label = str(p)
    svc = sync_service(p)
    refused = database_folder_problem(p)
    if not refused and svc and settings.video_require_local:
        refused = (f"This installation requires a local, unsynced folder for videos, but the investigation folder is inside {svc.title()}. "
                   "Choose a local folder (INVESTIGATION_DIR).")
    notice = None
    if svc:
        notice = (f"Videos are stored in a {svc.title()}-synced folder ({label}), so they are copied to your other computers. This is for "
                  "development. For real school footage, choose a local folder (INVESTIGATION_DIR) and set INVESTIGATION_REQUIRE_LOCAL=true. "
                  "Videos are never moved automatically.")
    return {"label": label, "synced": bool(svc), "service": svc, "notice": notice, "refused": refused}


def synced_problem(path: Optional[Path] = None) -> Optional[str]:
    """Why uploads must be refused for this folder (None = fine). A synced folder is only refused when the installation says so."""
    return storage_info()["refused"] if path is None else (database_folder_problem(path) or (
        f"synced '{sync_service(path)}' folder" if settings.video_require_local and sync_service(path) else None))


def file_state(org_id: int, stored_name: str, expected_size: int) -> str:
    """ok | missing | incomplete. A file whose size differs from what was uploaded is still being synced (or damaged)."""
    try:
        p = video_path(org_id, stored_name)
        st = p.stat()
    except (ValueError, FileNotFoundError, OSError):
        return "missing"
    if st.st_size != expected_size:
        return "incomplete"
    return "online_only" if _online_only(st) else "ok"


# Windows marks a cloud file that is not stored on this computer (e.g. Dropbox "online-only") with these attributes; reading it
# would start a download of the whole file in the middle of an analysis.
_OFFLINE, _RECALL_ON_OPEN, _RECALL_ON_DATA_ACCESS = 0x1000, 0x40000, 0x400000


def _online_only(st) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & (_OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS))


STATE_TEXT = {
    "missing": "The video file was not found in the investigation folder (it may not have synced to this computer yet).",
    "incomplete": "The video file here is not complete yet (Dropbox may still be syncing it).",
    "online_only": "The video file is online-only in Dropbox: it is not stored on this computer yet. Make it available offline (right-click, Make available offline) and wait for the download to finish.",
}


def stable(path: Path, seconds: float = 2.0) -> bool:
    """False while a file is still being written or synced: its size or modification time changes within `seconds`."""
    try:
        a = path.stat()
        time.sleep(seconds)
        b = path.stat()
    except OSError:
        return False
    return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def _restrict(path: Path) -> None:
    """Best effort: only the current Windows/Unix user may open the folder."""
    try:
        if sys.platform == "win32":
            if settings.video_restrict_acl and os.environ.get("USERNAME"):
                subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{os.environ['USERNAME']}:(OI)(CI)F"],
                               capture_output=True, timeout=15, check=False)
        else:
            os.chmod(path, 0o700)
    except Exception:  # noqa: BLE001 - hardening only; never block an upload because of it
        pass


def org_dir(org_id: int) -> Path:
    base = root()
    created = not base.exists()
    base.mkdir(parents=True, exist_ok=True)
    if created and not sync_service(base):  # a synced folder is left to its sync client's own permissions
        _restrict(base)
    d = base / f"org{int(org_id)}"
    d.mkdir(exist_ok=True)
    return d


def new_stored_name() -> str:
    return os.urandom(16).hex() + ".mp4"


_NAME_OK = re.compile(r"^[0-9a-f]{32}\.(mp4|part)$")


def video_path(org_id: int, stored_name: str) -> Path:
    """The file for a job. The stored name is generated by us; anything else is refused, and the result must stay inside the folder."""
    if not _NAME_OK.match(stored_name or ""):
        raise ValueError("invalid stored name")
    p = (org_dir(org_id) / stored_name).resolve()
    p.relative_to(org_dir(org_id).resolve())
    return p


def sanitize_name(name: str) -> str:
    """A display-only version of the uploader's filename: no folders, no control characters, bounded length."""
    base = (name or "").replace("\\", "/").split("/")[-1]
    base = "".join(ch for ch in unicodedata.normalize("NFKC", base) if ch.isprintable())
    return (base.strip().strip(".") or "video.mp4")[:120]


def free_bytes() -> int:
    base = root()
    probe = base if base.exists() else next((p for p in base.parents if p.exists()), Path.home())
    return shutil.disk_usage(probe).free


def delete_file(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def remove_orphans(keep: Iterable[tuple[int, str]], older_than_s: float = 3600.0, videos: bool = True) -> int:
    """Delete files that no job refers to (a crash mid-upload, a deleted job) once they are an hour old. With videos=False only
    our own unfinished uploads (.part) are removed: in a synced folder a video the database does not know about may simply
    belong to a newer copy of the database that has not synced here yet, and must never be deleted for that."""
    base = root()
    if not base.exists():
        return 0
    keep = set(keep)
    now, removed = time.time(), 0
    for d in base.glob("org*"):
        if not d.is_dir() or not d.name[3:].isdigit():
            continue
        oid = int(d.name[3:])
        for f in d.iterdir():
            if (f.is_file() and _NAME_OK.match(f.name) and (oid, f.name) not in keep and now - f.stat().st_mtime > older_than_s
                    and (videos or f.suffix == ".part")):
                removed += delete_file(f)
    return removed


# ---------------------------------------------------------------- face thumbnails (encrypted, in the same investigation folder)
def thumb_dir(org_id: int, job_id: int) -> Path:
    return org_dir(org_id) / "thumbs" / str(int(job_id))


def write_thumb(org_id: int, job_id: int, finding_id: int, jpeg: bytes) -> None:
    """A small face crop, encrypted with the application's key like every other stored face image. Written atomically."""
    d = thumb_dir(org_id, job_id)
    d.mkdir(parents=True, exist_ok=True)
    final = d / f"{int(finding_id)}.thumb"
    tmp = d / f"{int(finding_id)}.tmp"
    tmp.write_bytes(crypto.encrypt(jpeg))
    tmp.replace(final)


def read_thumb(org_id: int, job_id: int, finding_id: int) -> Optional[bytes]:
    try:
        return crypto.decrypt((thumb_dir(org_id, job_id) / f"{int(finding_id)}.thumb").read_bytes())
    except (FileNotFoundError, OSError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - a damaged or half-synced file is simply "no thumbnail"
        return None


def delete_thumbs(org_id: int, job_id: int) -> int:
    """Remove every thumbnail of one job (job deleted, re-analysed or cancelled, or its results expired)."""
    d = thumb_dir(org_id, job_id)
    n = sum(1 for f in d.glob("*") if f.is_file()) if d.exists() else 0
    shutil.rmtree(d, ignore_errors=True)
    return n


def remove_orphan_thumbs(valid: Iterable[tuple[int, int]]) -> int:
    """Thumbnails of jobs that no longer exist. Never run in a synced folder, where the database copy may simply be older."""
    base, valid, removed = root(), set(valid), 0
    if not base.exists():
        return 0
    for od in base.glob("org*"):
        if not od.is_dir() or not od.name[3:].isdigit() or not (od / "thumbs").is_dir():
            continue
        for jd in (od / "thumbs").iterdir():
            if jd.is_dir() and jd.name.isdigit() and (int(od.name[3:]), int(jd.name)) not in valid:
                removed += sum(1 for f in jd.glob("*") if f.is_file())
                shutil.rmtree(jd, ignore_errors=True)
    return removed


# ---------------------------------------------------------------- checkpoints of a running analysis (encrypted; never any embedding)
def ckpt_path(org_id: int, job_id: int) -> Path:
    return org_dir(org_id) / "checkpoints" / f"{int(job_id)}.ckpt"


def write_ckpt(org_id: int, job_id: int, data: bytes) -> None:
    p = ckpt_path(org_id, job_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(crypto.encrypt(data))
    tmp.replace(p)  # atomic: a crash leaves either the old checkpoint or the new one, never half of one


def read_ckpt(org_id: int, job_id: int) -> Optional[bytes]:
    try:
        return crypto.decrypt(ckpt_path(org_id, job_id).read_bytes())
    except Exception:  # noqa: BLE001 - missing, damaged or half-synced: "no usable checkpoint", and the analysis starts again
        return None


def delete_ckpt(org_id: int, job_id: int) -> None:
    for p in (ckpt_path(org_id, job_id), ckpt_path(org_id, job_id).with_suffix(".tmp")):
        delete_file(p)


def delete_thumb(org_id: int, job_id: int, finding_id: int) -> None:
    delete_file(thumb_dir(org_id, job_id) / f"{int(finding_id)}.thumb")


# ---------------------------------------------------------------- the inbox: where a very large recording is placed to be registered without an upload
INBOX_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,118}\.mp4$", re.IGNORECASE)


def inbox_dir() -> Path:
    d = root() / "inbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def inbox_file(name: str) -> Optional[Path]:
    """A file in the inbox by its plain name (no folders, no tricks), or None."""
    if not INBOX_NAME.match(name or ""):
        return None
    base = inbox_dir().resolve()
    p = (base / name).resolve()
    try:
        p.relative_to(base)
    except ValueError:
        return None
    return p if p.is_file() else None


def list_inbox() -> list[dict]:
    out = []
    for p in sorted(inbox_dir().glob("*")):
        if p.is_file() and INBOX_NAME.match(p.name):
            st = p.stat()
            age = time.time() - st.st_mtime
            state = "online_only" if _online_only(st) else ("unstable" if age < 20 else "ok")  # modified in the last 20 s: still being written or synced
            out.append({"name": p.name, "size_bytes": st.st_size, "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime)), "state": state})
    return out
