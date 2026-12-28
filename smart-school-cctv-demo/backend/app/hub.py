"""In-process publish/subscribe used to push live events to dashboards (Server-Sent Events).

Messages carry event metadata only: never images, embeddings or templates. Every subscription belongs to one
organization and every message is published for one organization; a subscriber never receives another's messages.
"""
import threading
from typing import Callable

_subs: dict[Callable[[dict], None], int] = {}
_lock = threading.Lock()


def subscribe(fn: Callable[[dict], None], org_id: int) -> Callable[[], None]:
    with _lock:
        _subs[fn] = org_id

    def unsubscribe() -> None:
        with _lock:
            _subs.pop(fn, None)

    return unsubscribe


def publish(msg: dict, org_id: int) -> None:
    with _lock:
        subs = [fn for fn, org in _subs.items() if org == org_id]
    for fn in subs:
        try:
            fn(msg)
        except Exception:  # noqa: BLE001 - a dead subscriber must never break detection
            pass
