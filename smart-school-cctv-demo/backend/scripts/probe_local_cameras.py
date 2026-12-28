"""List the USB cameras this computer can really open (nothing is stored; each opened device delivers one frame, then closes).

    python scripts/probe_local_cameras.py [max_index]
Stop the application first if it already uses a USB camera, or those indices are reported as busy by the OS.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import live  # noqa: E402

top = int(sys.argv[1]) if len(sys.argv) > 1 else 4
found = live.probe_devices(min(top, live.MAX_DEVICE_INDEX))
for d in found:
    print(f"index {d['index']}: {'AVAILABLE' if d['available'] else 'not available'} - {d['detail']}"
          + (f" ({d['width']}x{d['height']})" if d.get("width") else ""))
print(f"{sum(1 for d in found if d['available'])} usable camera(s) found. Simultaneous use of several cameras depends on this computer's USB hardware and drivers.")
