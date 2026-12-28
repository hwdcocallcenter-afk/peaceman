"""Measurements of the computer that runs this server, for the Dashboard's System Resources panel. Read only; nothing is stored.
Numbers come from the operating system (psutil). When a figure cannot be measured it is None and the screen says so: nothing is estimated."""
import threading
import time
from typing import Optional

try:
    import psutil
except ImportError:  # the Dashboard then reports "not measured"
    psutil = None

_lock = threading.Lock()
_net: dict = {"t": None, "rx": 0, "tx": 0, "rx_bps": None, "tx_bps": None}
MIN_NET_WINDOW_S = 1.0  # two readings closer than this reuse the last rate: a rate over a few milliseconds is noise


def _r(v: Optional[float], n: int = 1) -> Optional[float]:
    return None if v is None else round(v, n)


def _network(now: float) -> dict:
    """Bytes per second in and out, summed over the physical interfaces, between this call and the previous one."""
    try:
        c = psutil.net_io_counters()
    except Exception:  # noqa: BLE001 - a missing counter is "not measured", never an error page
        return {"rx_bps": None, "tx_bps": None, "total_bps": None}
    with _lock:
        if _net["t"] is not None and now - _net["t"] >= MIN_NET_WINDOW_S:
            dt = now - _net["t"]
            _net["rx_bps"] = max(0.0, (c.bytes_recv - _net["rx"]) / dt)
            _net["tx_bps"] = max(0.0, (c.bytes_sent - _net["tx"]) / dt)
            _net["t"], _net["rx"], _net["tx"] = now, c.bytes_recv, c.bytes_sent
        elif _net["t"] is None:
            _net["t"], _net["rx"], _net["tx"] = now, c.bytes_recv, c.bytes_sent
        rx, tx = _net["rx_bps"], _net["tx_bps"]
    total = None if rx is None or tx is None else rx + tx
    return {"rx_bps": _r(rx, 0), "tx_bps": _r(tx, 0), "total_bps": _r(total, 0)}


def resources() -> dict:
    """CPU and memory of this computer (all programs, not only this server) and its network traffic rate. The first network call has no rate yet."""
    if psutil is None:
        return {"available": False, "reason": "The measurement library (psutil) is not installed on the server.", "cpu_percent": None, "ram_percent": None,
                "ram_used_bytes": None, "ram_total_bytes": None, "network": {"rx_bps": None, "tx_bps": None, "total_bps": None}, "measured_at": time.time()}
    now = time.time()
    try:
        cpu = psutil.cpu_percent(interval=None)  # since the previous call; the first ever call returns 0.0, so it is primed at import by `prime()`
        vm = psutil.virtual_memory()
        ram = {"ram_percent": _r(vm.percent), "ram_used_bytes": int(vm.total - vm.available), "ram_total_bytes": int(vm.total)}
    except Exception:  # noqa: BLE001
        cpu, ram = None, {"ram_percent": None, "ram_used_bytes": None, "ram_total_bytes": None}
    return {"available": True, "reason": "", "cpu_percent": _r(cpu), **ram, "network": _network(now), "measured_at": now}


def prime() -> None:
    """Start the CPU and network meters, so the first Dashboard request already has a reading to compare with."""
    if psutil is not None:
        try:
            psutil.cpu_percent(interval=None)
            _network(time.time())
        except Exception:  # noqa: BLE001
            pass


prime()
