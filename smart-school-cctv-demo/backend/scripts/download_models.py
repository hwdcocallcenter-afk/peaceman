"""Download the OpenCV Zoo face models (YuNet detector, SFace recognizer) into backend/models."""
import sys
import urllib.request
from pathlib import Path

BASE = "https://github.com/opencv/opencv_zoo/raw/main/models"
FILES = {
    "face_detection_yunet_2023mar.onnx": f"{BASE}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{BASE}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
MIN_BYTES = {"face_detection_yunet_2023mar.onnx": 100_000, "face_recognition_sface_2021dec.onnx": 10_000_000}


def main() -> int:
    out = Path(__file__).resolve().parents[1] / "models"
    out.mkdir(exist_ok=True)
    for name, url in FILES.items():
        dest = out / name
        if dest.exists() and dest.stat().st_size >= MIN_BYTES[name]:
            print(f"ok      {name}")
            continue
        print(f"fetch   {name}")
        try:
            urllib.request.urlretrieve(url, dest)
        except Exception as e:  # noqa: BLE001
            print(f"FAILED  {name}: {e}\n  Download it manually from {url} into {out}", file=sys.stderr)
            return 1
        if dest.stat().st_size < MIN_BYTES[name]:
            print(f"FAILED  {name}: file too small, download corrupt", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
