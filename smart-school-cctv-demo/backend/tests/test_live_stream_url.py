"""Real-time video: the address a camera is opened with, the main-stream fallback, and the capture options. Nothing here contacts a camera or recorder."""
import os
from types import SimpleNamespace

from app import camerasetup, live
from app.config import settings

MAIN = "rtsp://admin:pw-test@192.168.101.52:554/cam/realmonitor?channel=3&subtype=0"


def cfg(**kw):
    base = dict(live_substream=True, live_substream_index=1, live_main_stream_cameras="")
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_recorder_main_stream_address_is_opened_as_its_sub_stream_and_nothing_else_changes():
    assert live.stream_url(MAIN, "CAM-02", cfg()) == MAIN.replace("subtype=0", "subtype=1")
    assert live.stream_url(MAIN.replace("channel=3&subtype=0", "subtype=0&channel=3"), "CAM-02", cfg()).endswith("subtype=1&channel=3")
    assert live.stream_url(MAIN, "CAM-02", cfg(live_substream_index=2)).endswith("subtype=2")
    already = MAIN.replace("subtype=0", "subtype=1")
    assert live.stream_url(already, "CAM-02", cfg()) == already
    for other in ("rtsp://u:p@10.0.0.5:554/stream1", "http://10.0.0.5/video.mjpg", "0", "rtsp://u:p@10.0.0.5/cam/realmonitor?channel=1&subtype=00"):
        assert live.stream_url(other, "CAM-01", cfg()) == other, "only a Dahua channel address with subtype=0 is rewritten"


def test_it_can_be_switched_off_and_chosen_cameras_keep_the_main_stream():
    assert live.stream_url(MAIN, "CAM-02", cfg(live_substream=False)) == MAIN
    keep = cfg(live_main_stream_cameras=" cam-02 , CAM-09 ")
    assert live.stream_url(MAIN, "CAM-02", keep) == MAIN and live.stream_url(MAIN, "CAM-09", keep) == MAIN
    assert live.stream_url(MAIN, "CAM-03", keep).endswith("subtype=1")
    assert live.stream_url(MAIN, "", cfg(live_main_stream_cameras="CAM-02")).endswith("subtype=1"), "a camera with no code is not matched by accident"


def test_the_saved_address_is_never_changed_only_the_one_used_to_open(monkeypatch):
    monkeypatch.setattr(settings, "live_main_stream_cameras", "")  # the real .env may keep some cameras on the main stream
    monkeypatch.setattr(settings, "live_substream", True)
    w = live.Worker(1, "ip", MAIN)
    w.code = "CAM-02"
    assert w.source == MAIN and w._url().endswith("subtype=1")
    w.use_main = True
    assert w._url() == MAIN


def test_a_channel_without_a_sub_stream_falls_back_to_its_main_stream(monkeypatch):
    monkeypatch.setattr(settings, "live_main_stream_cameras", "")
    monkeypatch.setattr(settings, "live_substream", True)
    seen = []

    def diag(kind, url):
        seen.append(url)
        return {"ok": False, "stage": "path", "message": "no stream", "codecs": []} if url.endswith("subtype=1") else {"ok": True, "stage": None, "message": "", "codecs": ["H265"]}

    monkeypatch.setattr(camerasetup, "diagnose", diag)
    monkeypatch.setattr(live.Worker, "_open", lambda self: SimpleNamespace(isOpened=lambda: True, release=lambda: None))
    w = live.Worker(1, "ip", MAIN)
    cap, stage, reason = w._connect()
    assert cap is not None and stage is None
    assert seen[0].endswith("subtype=1") and seen[1] == MAIN and w.use_main is True
    assert w._diag_codecs == ["H265"]


def test_a_refused_login_on_the_sub_stream_is_reported_and_does_not_fall_back(monkeypatch):
    monkeypatch.setattr(settings, "live_main_stream_cameras", "")
    monkeypatch.setattr(settings, "live_substream", True)
    monkeypatch.setattr(camerasetup, "diagnose", lambda k, u: {"ok": False, "stage": "auth", "message": "The camera refused the login.", "codecs": []})
    w = live.Worker(1, "ip", MAIN)
    cap, stage, reason = w._connect()
    assert cap is None and stage == "auth" and w.use_main is False


def test_decoder_options_are_off_by_default_so_the_decoder_negotiates_exactly_as_before():
    assert settings.live_low_latency is False
    assert "fflags" not in os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS", ""), "with the low-latency options the decoder opened two RTSP sessions per camera"


def test_the_lag_limits_are_set_and_a_stream_far_behind_is_reopened_rarely():
    assert settings.live_max_lag_s > 0 and settings.live_lag_reopen_min_s >= 30, "reopening often would lock a recorder account"
    assert settings.live_substream_index == 1




def test_hardware_decoding_asks_the_chip_only_when_switched_on(monkeypatch):
    monkeypatch.setattr(settings, "live_hw_decode", "off")
    assert live.hw_params() == []
    assert live.hw_params("any") == [live.cv2.CAP_PROP_HW_ACCELERATION, live.cv2.VIDEO_ACCELERATION_ANY]
    assert live.hw_params("d3d11")[1] == live.cv2.VIDEO_ACCELERATION_D3D11


def test_one_attempt_is_one_connection_even_when_the_hardware_path_fails(monkeypatch):
    calls = []

    class Cap:
        def isOpened(self): return False
        def release(self): pass

    monkeypatch.setattr(live.cv2, "VideoCapture", lambda source, api=None, params=None: calls.append(params) or Cap())
    monkeypatch.setattr(settings, "live_hw_decode", "any")
    live.open_stream("rtsp://u:p@10.0.0.5/x")
    assert len(calls) == 1, "open_stream never retries by itself: a recorder must not see two sessions from one attempt"
    assert live.cv2.CAP_PROP_HW_ACCELERATION in calls[0]
    calls.clear()
    live.open_stream("rtsp://u:p@10.0.0.5/x", hw=False)
    assert len(calls) == 1 and live.cv2.CAP_PROP_HW_ACCELERATION not in calls[0]


def test_a_worker_uses_software_from_its_next_attempt_only_when_the_recorder_answered_but_the_decoder_could_not_open(monkeypatch):
    opened = []

    class Cap:
        def __init__(self, ok): self.ok = ok
        def isOpened(self): return self.ok
        def release(self): pass

    monkeypatch.setattr(settings, "live_hw_decode", "any")
    monkeypatch.setattr(settings, "live_substream", False)
    monkeypatch.setattr(camerasetup, "diagnose", lambda k, u: {"ok": True, "stage": None, "message": "", "codecs": ["H265"]})
    monkeypatch.setattr(live, "open_stream", lambda url, hw=True: opened.append(hw) or Cap(not hw))  # hardware fails, software works
    w = live.Worker(1, "ip", MAIN)
    cap, stage, reason = w._connect()
    assert cap is None and stage == "decoder" and w.hw_off is True and opened == [True]
    cap, stage, reason = w._connect()
    assert cap is not None and opened == [True, False], "the next attempt (after the normal back-off) opens in software, once"
    monkeypatch.setattr(camerasetup, "diagnose", lambda k, u: {"ok": False, "stage": "network", "message": "unreachable", "codecs": []})
    w2 = live.Worker(2, "ip", MAIN)
    assert w2._connect()[0] is None and w2.hw_off is False, "a recorder that did not answer is not blamed on the hardware"
