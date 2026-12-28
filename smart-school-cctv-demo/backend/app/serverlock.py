"""One server at a time on a shared (Dropbox-synced) SQLite database.

The project folder, including the SQLite file, is synced between computers. Two servers writing the same database file through
a sync service corrupt it, so the server takes a lock file next to the database before it opens it, and refreshes it every
few seconds. Another computer that finds a fresh lock refuses to start and says where the server is running.

Syncing is slow and can be incomplete, so the rules are conservative:
  * a lock is only considered abandoned after SERVER_LOCK_STALE_SECONDS (default 5 minutes) without a heartbeat;
  * a lock file that cannot be read yet (a partly synced file) is respected for two minutes, never overwritten at once;
  * while running, the server re-reads the lock; if it now belongs to someone else it stops itself instead of writing on;
  * at start the database is checked (SQLite quick_check) and signs of an incomplete sync are reported (conflicted copies).
Nothing here deletes or edits the database. SERVER_LOCK_FORCE=true takes over a lock deliberately.
"""
import contextlib
import json
import logging
import os
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .config import settings

log = logging.getLogger("serverlock")
HEARTBEAT_S = 10.0
UNREADABLE_GRACE_S = 120.0


class ServerLockError(RuntimeError):
    """Another server holds the database, or the database is not safe to open. The message says what to do."""


def computer() -> str:
    return socket.gethostname()


def now() -> float:
    return datetime.now(timezone.utc).timestamp()


def lock_path() -> Optional[Path]:
    """SQLite only: Postgres is a real server and needs no lock."""
    if settings.database_url:
        return None
    p = settings.database_path
    return p.with_name(p.name + ".server.lock")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read(p: Path) -> Optional[dict]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and "computer" in d and "pid" in d and "heartbeat" in d else None
    except (OSError, ValueError):
        return None


def _write(p: Path, mine: dict, exclusive: bool = False) -> None:
    data = json.dumps(mine)
    if exclusive:
        with open(p, "x", encoding="utf-8") as f:  # fails if somebody created it first
            f.write(data)
        return
    tmp = p.with_name(p.name + ".tmp")
    for attempt in range(5):  # a sync client can hold the file for a moment
        try:
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, p)
            return
        except PermissionError:
            time.sleep(0.2 * (attempt + 1))
    p.write_text(data, encoding="utf-8")


class Lock:
    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.mine: dict = {}
        self.lost_handler: Callable[[str], None] = self._default_lost
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _default_lost(why: str) -> None:
        log.critical("SERVER LOCK LOST: %s Stopping this server so it cannot write to the shared database.", why)
        os._exit(3)

    # ---- acquire / release
    def acquire(self) -> None:
        p = lock_path()
        if p is None or not settings.server_lock_enabled:
            return
        self.path = p
        p.parent.mkdir(parents=True, exist_ok=True)
        self.mine = {"computer": computer(), "pid": os.getpid(), "started": now(), "heartbeat": now()}
        try:
            _write(p, self.mine, exclusive=True)
            return
        except FileExistsError:
            pass
        held = _read(p)
        if held is None:
            age = now() - p.stat().st_mtime
            if age < UNREADABLE_GRACE_S and not settings.server_lock_force:
                raise ServerLockError(
                    f"The server lock file ({p.name}) cannot be read yet. Dropbox may still be syncing it. Wait a minute and start the "
                    "server again. If it never clears, delete that file ONLY after making sure no server is running on any computer.")
            log.warning("Replacing an unreadable, old server lock file (%s).", p.name)
        else:
            self._check_holder(held, p)
        _write(p, self.mine)

    def _check_holder(self, held: dict, p: Path) -> None:
        age = now() - float(held.get("heartbeat", 0))
        other_pc = held.get("computer") != computer()
        who = f"{held.get('computer')} (process {held.get('pid')})"
        if settings.server_lock_force:
            log.warning("SERVER_LOCK_FORCE: taking over the lock held by %s.", who)
            return
        if not other_pc:
            if int(held["pid"]) == os.getpid():
                return
            if pid_alive(int(held["pid"])):
                raise ServerLockError(
                    f"A server is already running on this computer (process {held['pid']}) and is using this database. Stop it first "
                    "(press Ctrl+C in its window), then start this one.")
            log.warning("The previous server on this computer (process %s) ended without releasing the lock; taking over.", held["pid"])
            return
        if age < settings.server_lock_stale_s:
            raise ServerLockError(
                f"The server is running on another computer: {held.get('computer')} (seen {int(age)} seconds ago). Only one computer may "
                "run the server, because they share one database through Dropbox. Stop the server there first, wait for Dropbox to "
                "finish syncing, then start it here.")
        log.warning("The server lock held by %s has had no heartbeat for %d seconds; treating it as abandoned and taking over.", who, int(age))

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        if self.path is not None:
            held = _read(self.path)
            if held and held.get("pid") == os.getpid() and held.get("computer") == computer():
                try:
                    self.path.unlink()
                except OSError:
                    pass
        self.path = None

    # ---- while running
    def start_heartbeat(self) -> None:
        if self.path is None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, daemon=True, name="server-lock")
        self._thread.start()

    def beat_once(self) -> bool:
        """Refresh the lock if it is still ours. False (and lost_handler called) when somebody else holds it now."""
        if self.path is None:
            return True
        held = _read(self.path)
        if held is not None and (held.get("computer") != self.mine["computer"] or held.get("pid") != self.mine["pid"]):
            self.lost_handler(f"The lock now belongs to {held.get('computer')} (process {held.get('pid')}).")
            return False
        self.mine["heartbeat"] = now()
        try:
            _write(self.path, self.mine)
        except OSError as e:
            log.warning("Could not refresh the server lock (%s); will retry.", type(e).__name__)
        return True

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            self.beat_once()


lock = Lock()
last_warnings: list[str] = []  # sync warnings found at the last start (shown on the Video Investigation page)


# ---------------------------------------------------------------- is the shared database safe to open?
def sync_problems() -> list[str]:
    """Signs that a synced copy of the database is incomplete or in conflict. Read-only."""
    out: list[str] = []
    if settings.database_url:
        return out
    db = settings.database_path
    if not db.parent.exists():
        return out
    for f in db.parent.iterdir():
        low = f.name.lower()
        if "conflicted copy" in low or "(conflict" in low:
            out.append(f"Dropbox made a conflicted copy: {f.name}. Two computers wrote at once at some point. Keep the right file and delete the copy.")
        elif f.name in (db.name + "-journal", db.name + "-wal") and f.stat().st_size > 0:
            out.append(f"{f.name} exists next to the database: the last server stopped in the middle of a write (it is recovered when the server opens the database), or the file is still syncing.")
    return out


def check_database() -> None:
    """Refuse to open a database that is empty or damaged (typically a half-synced file). Never modifies it."""
    if settings.database_url:
        return
    db = settings.database_path
    if not db.exists():
        return  # a new database is created normally
    if db.stat().st_size == 0:
        raise ServerLockError(f"The database file ({db.name}) is empty. Dropbox may still be syncing it. Wait for the sync to finish, then start again.")
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)) as c:  # closed: no lock is left on the file
            result = c.execute("PRAGMA quick_check").fetchone()
    except sqlite3.Error as e:
        raise ServerLockError(f"The database file ({db.name}) cannot be opened ({type(e).__name__}). Dropbox may still be syncing it. "
                              "Wait for the sync to finish, then start again. The file was not changed.") from None
    if not result or result[0] != "ok":
        raise ServerLockError(f"The database file ({db.name}) failed its integrity check. Do not run the server on it. Restore it from a "
                              "backup or wait for Dropbox to finish syncing. The file was not changed.")


def guard_startup() -> list[str]:
    """Called before the server touches the database. Raises ServerLockError (the server then does not start); returns warnings."""
    if not settings.server_lock_enabled or settings.database_url:
        return []
    lock.acquire()
    try:
        check_database()
    except ServerLockError:
        lock.release()
        raise
    lock.start_heartbeat()
    warnings = sync_problems()
    for w in warnings:
        log.warning("Shared database: %s", w)
    last_warnings[:] = warnings
    return warnings
