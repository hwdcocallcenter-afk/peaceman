"""A fake recorder for AUTOMATED TESTS ONLY. It is never registered by the application. A test that uses it proves the software around it works;
it says nothing about any real recorder."""
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from .recorders import Adapter, Export, Recording, NoCamera, RecorderError, cap, check_range, dahua_playback_address, MAX_EXPORT_SECONDS


class MockAdapter(Adapter):
    vendor = "mock"
    # class-level script so a test can shape the "recorder": channel -> [(start, end, kind)] (naive UTC), plus failure switches
    recordings: dict = {}
    total = 4 * 1024 ** 4
    used = 1 * 1024 ** 4
    fail_login = False
    unsupported: set = set()
    no_camera: set = set()  # channels the "recorder" refuses to list because nothing is connected (a real Dahua answers HTTP 400)
    calls: list = []

    @classmethod
    def reset(cls):
        cls.recordings, cls.fail_login, cls.unsupported, cls.calls, cls.clock_skew_s, cls.no_camera = {}, False, set(), [], 0, set()

    def capabilities(self) -> dict:
        n = "MOCK recorder (automated tests only)."
        return {k: cap(k not in self.unsupported, n) for k in ("search", "calendar", "export", "storage", "recording_schedule", "synchronized_playback", "browser_playback")}

    def playback_url(self, channel, start, end, rtsp_port=554):
        return dahua_playback_address("mock-recorder", rtsp_port, channel, start, end)  # same address rules as the real adapter, so tests exercise them

    clock_skew_s = 0

    def clock(self):
        self._login()
        return datetime.utcnow() + timedelta(seconds=type(self).clock_skew_s)

    def schedule(self, channel):
        self._login()
        full = [{"start": "00:00:00", "end": "23:59:59", "kinds": ["continuous"]}]
        return {"channel": channel, "mode": "automatic", "always": True, "days": {d: full for d in range(7)}}

    def _login(self):
        if self.fail_login:
            raise RecorderError("The recorder refused the login.")

    def search(self, channel, start, end):
        self._login()
        type(self).calls.append(("search", channel))
        if channel in type(self).no_camera:
            raise NoCamera(f"The recorder has no camera on channel {channel}: it refuses to list recordings for it.")
        check_range(start, end)
        return [Recording(channel, max(s, start), min(e, end), k) for s, e, k in self.recordings.get(channel, []) if e > start and s < end]

    def storage(self):
        self._login()
        return {"disks": 2, "total_bytes": self.total, "used_bytes": self.used, "free_bytes": self.total - self.used}

    def export(self, channel, start, end, dest_dir: Path, name: str):
        self._login()
        check_range(start, end, MAX_EXPORT_SECONDS)
        if not any(e > start and s < end for s, e, _k in self.recordings.get(channel, [])):
            raise RecorderError("The recorder returned no data for that period (nothing recorded).")
        dest = dest_dir / (name + ".mp4")
        w = cv2.VideoWriter(str(dest), cv2.VideoWriter_fourcc(*"mp4v"), 5, (160, 120))
        for i in range(10):
            w.write(np.full((120, 160, 3), (i * 20) % 255, np.uint8))
        w.release()
        data = dest.read_bytes()
        return Export(dest, len(data), hashlib.sha256(data).hexdigest(), ".mp4", True)
