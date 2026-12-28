# Rollback procedure and post-restart acceptance criteria (1 Nov 2026)

Permanent rule: face recognition is never sacrificed to improve streaming. Any measured regression below = reject / roll back.

## 1. Rollback (about 2 minutes, no data is touched)

Verified backups (checked 1 Nov 23:5x):
- `.env.bak-before-main-stream-cams` : the configuration BEFORE any tuning today. Its recognition keys are the original ones (`SIMILARITY_THRESHOLD=0.363`, `MIN_FACE_PX=80`, `MIN_DETECTION_SCORE=0.85`, `MIN_SHARPNESS=20`). The current `.env` differs from it ONLY by four added lines: `FAR_FACE_PASS`, `LIVE_HW_DECODE`, `LIVE_MAIN_STREAM_CAMERAS`, `LIVE_SUBSTREAM`.
- `backend/data/backups/demo_multiorg-before-realtime-fix-20261101-130251.db` : database copy. The camera mappings, recorders, students/consent, face templates, reference photos and watch rules in the live database are byte-for-byte identical to it (row hashes compared).
- `frontend/dist-backups/dist-before-order-*` and `dist-before-vms-*` : earlier frontends.

Steps:
1. Stop the server: `Get-NetTCPConnection -State Listen -LocalPort 8010` -> the owning python process -> `Invoke-CimMethod ... -MethodName Terminate` (also its launcher parent).
2. Restore the configuration: copy `.env.bak-before-main-stream-cams` over `.env` (or just delete the four added lines).
3. Start: `powershell -File start.ps1 -Port 8010`.
4. Check `http://127.0.0.1:8010/api/health` answers `{"status":"ok"}` and the Camera health page shows the cameras connecting.

Single switches (without a full rollback), each in `.env`, take effect at the next start:
- far-face second look off: `FAR_FACE_PASS=false`
- hardware decoding off: `LIVE_HW_DECODE=off`
- decoder low-latency options off: `LIVE_LOW_LATENCY=false`
- lag reopen off: `LIVE_MAX_LAG_S=100000`

The database is NOT part of a rollback: nothing in this work changes its schema or records.

## 2. Acceptance criteria after the restart (measured, same cameras, same period)

Recognition must not regress (any miss = roll back):
- R1. `python backend/scripts/recognition_regression.py`: recall and correct-identity of the PROPOSED profile >= BASELINE in every row; false-match 0% on the same dataset.
- R2. Consented real-camera set (to be supplied by the school): 20+ passes of enrolled people at 2, 4, 6, 8 m, day and dim light. Recognised-at-first-pass rate >= the rate measured with the original `.env` on the same set; zero wrong-person matches.
- R3. Live events per camera over 30 minutes with people present: not lower than the same camera under the original `.env`.
- R4. Frame-to-result delay (Camera health page, recognition "frame to result"): median <= 1.0 s, p95 <= 2.5 s.

Streams (Camera health page + OS counters):
- S1. All 11 mapped cameras (CAM-04 expected offline: channel 4 has no camera) show LIVE within 3 minutes of the network being available.
- S2. Exactly one RTSP connection per camera: `Get-NetTCPConnection -RemoteAddress 192.168.101.52 -RemotePort 554` Established count = number of live cameras (+ at most 2 transient); never more.
- S3. Stream drift (Camera health "drift") stays < 4 s; `lag_reopens` = 0 over 30 minutes; `frames_dropped` by the recognition queue is reported and not above the original configuration's figure.
- S4. Picture age (`X-Frame-Age-Ms`) < 1.5 s for every camera; Latency check (camera pointed at a millisecond clock) median < 2 s.

Resources (sampled every 5 s for 30 minutes):
- P1. Server CPU, whole-PC CPU, RAM free (> 1 GB), pagefile use.
- P2. GPU: `\GPU Engine(pid_<server pid>*engtype_VideoDecode)\Utilization Percentage` > 0 proves hardware decoding is really used; if it stays 0 the setting is only falling back to software.
- P3. Hardware decoding must give the same recognition results as software on the same stream (R1-R3 repeated with `LIVE_HW_DECODE=off` and `any`); otherwise set it to `off`.

Recovery:
- A1. Unplug the network for 60 s: every camera reconnects by itself, with the documented back-off, one connection per camera at a time, no login lock on the recorder.
- A2. Kill one worker thread (supervisor test already automated): it is replaced within 10 s.

Untouched (verified by hashing before and after): camera assignments, recorders and their encrypted logins, consent/student records, enrolment templates, reference photos, recognition thresholds.
