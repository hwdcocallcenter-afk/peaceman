"""Recognition regression check: run it BEFORE and AFTER any change that touches video capture, resolution, detection, thresholds or sampling.

Rule (permanent): no performance change may lower recognition. This script measures, for several named settings profiles, on the same people and the same simulated camera
conditions (frame size = recorder main stream or sub stream, distance = face width in pixels, lighting, in-plane tilt):
  - detection recall      : a usable face was found
  - correct identity      : the enrolled person was matched to the right identity at the configured threshold
  - false-match rate      : an UNENROLLED person (or the wrong enrolled person) reached the threshold
  - latency               : milliseconds per frame (detection + embedding)
Only photos you place in the dataset folder are used (one sub-folder per person, 1+ photos each). Default: tests/fixtures (two public test photos). This is a SIMULATION of
distance and light: it does not replace a test on a consented dataset recorded by the real cameras, which only the school can provide. Nothing leaves this computer.

  python scripts/recognition_regression.py [--dataset DIR] [--json out.json]
"""
import argparse
import json
import zlib
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2  # noqa: E402
import numpy as np  # noqa: E402

from app import face  # noqa: E402
from app.config import settings  # noqa: E402

PROFILES = {  # name -> settings overrides
    "BASELINE  (before 1 Nov: detect 960, shrunk embed, min face 80)": dict(detect_max_side=960, embed_from_original=False, min_face_px=80, far_face_pass=False),
    "REJECTED  (global detect 1600 + full-size embed + min face 40)": dict(detect_max_side=1600, embed_from_original=True, min_face_px=40, far_face_pass=False),
    "PROPOSED  (baseline pass first, far-face pass only when it finds nothing)": dict(detect_max_side=960, embed_from_original=False, min_face_px=80, far_face_pass=True,
                                                                                     far_detect_max_side=1600, far_min_face_px=40),
}
FRAMES = {"main 2560x1440": (2560, 1440), "sub 704x576": (704, 576)}
FACE_PX = [160, 120, 90, 64, 48, 36]
LIGHT = {"normal": 1.0, "dim": 0.45, "bright": 1.5}
TILT = [0, 15, -15]


def load_people(root: Path) -> dict[str, list[np.ndarray]]:
    people: dict[str, list[np.ndarray]] = {}
    if any(p.is_dir() for p in root.iterdir()):
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            ims = [cv2.imread(str(f)) for f in sorted(d.iterdir()) if f.suffix.lower() in (".jpg", ".jpeg", ".png")]
            if ims and all(i is not None for i in ims):
                people[d.name] = ims
    else:
        for f in sorted(root.iterdir()):
            if f.suffix.lower() in (".jpg", ".jpeg", ".png"):
                im = cv2.imread(str(f))
                if im is not None:
                    people[f.stem] = [im]
    return people


def frame_with(photo: np.ndarray, box_w: float, face_w: int, size, light: float, tilt: float, rng) -> np.ndarray:
    W, H = size
    bg = cv2.GaussianBlur(rng.normal(110, 18, (H, W, 3)).clip(0, 255).astype(np.uint8), (0, 0), 3)
    k = face_w / box_w
    im = cv2.resize(photo, (max(8, int(photo.shape[1] * k)), max(8, int(photo.shape[0] * k))), interpolation=cv2.INTER_AREA)
    if tilt:
        h, w = im.shape[:2]
        M = cv2.getRotationMatrix2D((w / 2, h / 2), tilt, 1.0)
        im = cv2.warpAffine(im, M, (w, h), borderMode=cv2.BORDER_REFLECT)
    im = (im.astype(np.float32) * light).clip(0, 255).astype(np.uint8)
    h, w = im.shape[:2]
    x, y = int(W * 0.45), int(H * 0.30)
    h, w = min(h, H - y), min(w, W - x)
    bg[y:y + h, x:x + w] = im[:h, :w]
    return bg


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(Path(__file__).resolve().parents[1] / "tests" / "fixtures"))
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    eng = face.FaceEngine()
    if not eng.available:
        sys.exit("The face models are not installed.")
    people = load_people(Path(a.dataset))
    if len(people) < 2:
        sys.exit("Need at least two people in the dataset to measure false matches.")
    # reference = each person's first photo at full size (what enrolment sees); face width of that photo is the scaling reference
    settings.detect_max_side, settings.embed_from_original, settings.min_face_px, settings.far_face_pass = 960, False, 1, False
    ref, widths = {}, {}
    for n, ims in people.items():
        got = [x for x in eng.analyze_all(ims[0]) if x.ok]
        if not got:
            print(f"skipped {n}: no usable face in the reference photo")
            continue
        got.sort(key=lambda x: -(x.box[2] * x.box[3]))
        ref[n], widths[n] = got[0].feature, got[0].box[2]
    names = list(ref)
    thr = settings.similarity_threshold
    out = {}
    print(f"people {names} | similarity threshold {thr} | simulated conditions: faces {FACE_PX} px, light {list(LIGHT)}, tilt {TILT}\n")
    for pname, over in PROFILES.items():
        for k, v in over.items():
            setattr(settings, k, v)
        for fname, size in FRAMES.items():
            rows = []
            for fw in FACE_PX:
                n_probe = found = correct = wrong = 0
                lat = []
                for who in names:
                    for lname, lv in LIGHT.items():
                        for tilt in TILT:
                            fr = frame_with(people[who][0], widths[who], fw, size, lv, tilt, np.random.default_rng(zlib.crc32(repr((who, lname, tilt, fw, size)).encode())))
                            t0 = time.perf_counter()
                            res = [r for r in eng.analyze_all(fr) if r.ok]
                            lat.append((time.perf_counter() - t0) * 1000)
                            n_probe += 1
                            if not res:
                                continue
                            found += 1
                            sims = {n: float(np.dot(res[0].feature, ref[n])) for n in names}
                            best = max(sims, key=sims.get)
                            if sims[best] >= thr:
                                correct += best == who
                                wrong += best != who  # a different enrolled person reached the threshold: a FALSE MATCH
                rows.append({"face_px": fw, "probes": n_probe, "recall": found / n_probe, "correct": correct / n_probe, "false_match": wrong / n_probe,
                             "latency_ms_median": round(st.median(lat)), "latency_ms_p95": round(sorted(lat)[int(len(lat) * .95) - 1])})
            out[f"{pname} | {fname}"] = rows
            print(f"{pname}  |  frame {fname}")
            print("   face px | recall | correct | false-match | latency ms (median / p95)")
            for r in rows:
                print(f"   {r['face_px']:6d}  | {r['recall']*100:5.0f}% | {r['correct']*100:6.0f}% | {r['false_match']*100:10.0f}% | {r['latency_ms_median']:5d} / {r['latency_ms_p95']}")
            print()
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))
        print("written", a.json)


if __name__ == "__main__":
    main()
