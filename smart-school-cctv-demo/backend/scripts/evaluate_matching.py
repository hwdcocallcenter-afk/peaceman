"""Measure how well face matching separates people, using YOUR consented test photos. Runs fully locally.

    python scripts/evaluate_matching.py <folder> [--augment] [--min-face-px N]

<folder> holds one sub-folder per person (JPG/PNG), e.g. photos/person_a/1.jpg, photos/person_b/1.jpg.
Same-folder pairs are "genuine", cross-folder pairs are "impostor". --augment also makes edited copies of every photo
(scale, brightness, JPEG quality, small rotation, blur, mirror) as extra genuine samples; these are weaker evidence than
real second photos. Nothing is stored and nothing leaves the machine. Results describe only the photos you supplied.
"""
import argparse
import itertools
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import face  # noqa: E402
from app.config import settings  # noqa: E402

THRESHOLDS = [0.25, 0.30, 0.35, 0.363, 0.40, 0.45, 0.50, 0.60]


def variants(img):
    h, w = img.shape[:2]
    yield "scaled 0.8", cv2.resize(img, None, fx=0.8, fy=0.8)
    yield "darker", cv2.convertScaleAbs(img, alpha=0.7, beta=0)
    yield "brighter", cv2.convertScaleAbs(img, alpha=1.2, beta=20)
    yield "jpeg q30", cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 30])[1], 1)
    yield "rotated 8deg", cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), 8, 1.0), (w, h), borderMode=cv2.BORDER_REPLICATE)
    yield "slight blur", cv2.GaussianBlur(img, (0, 0), 1.2)
    yield "mirrored", cv2.flip(img, 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--augment", action="store_true")
    ap.add_argument("--min-face-px", type=int, default=None)
    a = ap.parse_args()
    if a.min_face_px is not None:
        settings.min_face_px = a.min_face_px
    eng = face.FaceEngine()
    if not eng.available:
        print(f"Face models unavailable: {eng.error}")
        return 1
    people: dict[str, list[tuple[str, np.ndarray]]] = {}
    rejected = []
    for d in sorted(p for p in Path(a.folder).iterdir() if p.is_dir()):
        for f in sorted(d.iterdir()):
            if f.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            img = cv2.imread(str(f))
            samples = [(f.name, img)] + ([(f"{f.name} [{n}]", v) for n, v in variants(img)] if a.augment and img is not None else [])
            for name, im in samples:
                r = eng.analyze(im, require_single=True) if im is not None else None
                if r is None or not r.ok:
                    rejected.append((d.name, name, r.reason if r else "unreadable"))
                    continue
                people.setdefault(d.name, []).append((name, r.feature))
    genuine = [face.cosine(x[1], y[1]) for embs in people.values() for x, y in itertools.combinations(embs, 2)]
    impostor = [face.cosine(x[1], y[1]) for p, q in itertools.combinations(people, 2) for x in people[p] for y in people[q]]
    print(f"People: {len(people)}  usable samples: {sum(len(v) for v in people.values())}  rejected by quality checks: {len(rejected)}")
    for r in rejected:
        print(f"  rejected  {r[0]}/{r[1]}: {r[2]}")
    for label, xs in (("genuine (same person)", genuine), ("impostor (different people)", impostor)):
        if xs:
            print(f"{label}: {len(xs)} pairs, similarity min {min(xs):.3f} / mean {np.mean(xs):.3f} / max {max(xs):.3f}")
        else:
            print(f"{label}: no pairs (need more photos)")
    print(f"\nThreshold  missed matches (genuine below)   false matches (impostor at/above)   [current = {settings.similarity_threshold}]")
    for t in sorted(set(THRESHOLDS + [settings.similarity_threshold])):
        fn = sum(s < t for s in genuine)
        fp = sum(s >= t for s in impostor)
        print(f"  {t:.3f}    {fn:4d} / {len(genuine):<4d}                      {fp:4d} / {len(impostor):<4d}")
    if len(people) < 5 or len(impostor) < 50:
        print("\nWARNING: far too few people/pairs to validate a threshold. Collect several consented photos of many people.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
