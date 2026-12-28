"""Make a short looping VIDEO DEMO clip from a still photo (e.g. a consenting test participant).

Usage: python scripts/make_demo_video.py <photo.jpg> [out.avi]
Output goes to backend/demo_media/ by default. The clip is prerecorded-style footage, not a live feed.
"""
import sys
from pathlib import Path

import cv2


def make(photo: Path, out: Path, seconds: int = 6, fps: int = 10) -> None:
    img = cv2.imread(str(photo))
    if img is None:
        raise SystemExit(f"Cannot read {photo}")
    h, w = img.shape[:2]
    out.parent.mkdir(parents=True, exist_ok=True)
    vw = cv2.VideoWriter(str(out), cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))
    for i in range(seconds * fps):
        z = 1.0 + 0.03 * (i % 20) / 20  # gentle zoom so frames differ
        M = cv2.getRotationMatrix2D((w / 2, h / 2), 0, z)
        vw.write(cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REPLICATE))
    vw.release()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    dest = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parents[1] / "demo_media" / "face_demo.avi"
    make(Path(sys.argv[1]), dest)
    print(f"wrote {dest}")
