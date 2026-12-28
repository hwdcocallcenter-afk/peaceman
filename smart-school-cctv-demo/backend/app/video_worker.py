"""Entry point of the separate analysis process.

    python -m app.video_worker probe <file>            -> prints one JSON line (properties, or {"error": ...})
    python -m app.video_worker run <job_id> <org_id>   -> analyses the job, updating its row
    python -m app.video_worker thumbs <job_id> <org_id> -> creates the missing face thumbnails of a finished job (findings untouched)

Running apart from the web server means a damaged or hostile video that crashes the decoder, or a very long analysis, cannot
take down the live cameras. Nothing here makes a network connection.
"""
import json
import os
import sys


def main(argv: list[str]) -> int:
    import cv2
    cv2.setNumThreads(2)  # leave cores for the live cameras
    if len(argv) >= 3 and argv[1] == "probe":
        from .videoanalysis import ProbeError, probe_file
        try:
            print(json.dumps(probe_file(argv[2])))
            return 0
        except ProbeError as e:
            print(json.dumps({"error": str(e)}))
            return 2
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"error": f"The file could not be read as a video ({type(e).__name__})."}))
            return 2
    if len(argv) >= 4 and argv[1] == "run":
        from . import db as dbm
        from .videoanalysis import run_job
        dbm.init_engine()
        status = run_job(int(argv[2]), int(argv[3]))
        return 0 if status in ("done", "cancelled", "ignored") else 1
    if len(argv) >= 4 and argv[1] == "thumbs":
        from . import db as dbm
        from .videoanalysis import refresh_thumbs
        dbm.init_engine()
        status = refresh_thumbs(int(argv[2]), int(argv[3]))
        return 0 if status in ("done", "ignored") else 1
    print("usage: python -m app.video_worker probe <file> | run <job_id> <org_id> | thumbs <job_id> <org_id>", file=sys.stderr)
    return 64


if __name__ == "__main__":
    os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
    sys.exit(main(sys.argv))
