import os

from .config import settings as _settings  # noqa: E402  (config imports no OpenCV, so this still runs before the decoder is loaded)

# Cap OpenCV's decoder (default is ~1 gigapixel) so a tiny file cannot expand into gigabytes of memory: MAX_IMAGE_MEGAPIXELS (default 50).
# Low-latency network capture: do not let the demuxer buffer frames (nobuffer) and bound its re-order delay (max_delay, microseconds). An option the start script already
# set (such as rtsp_transport) is kept; these are only added to it.
_cap = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS", "")
for _opt in (("fflags;nobuffer", "flags;low_delay", "max_delay;500000") if _settings.live_low_latency else ()):
    if _opt.split(";")[0] not in {o.split(";")[0] for o in _cap.split("|") if o}:
        _cap = f"{_cap}|{_opt}" if _cap else _opt
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = _cap
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(int(_settings.max_image_megapixels * 1_000_000)))
