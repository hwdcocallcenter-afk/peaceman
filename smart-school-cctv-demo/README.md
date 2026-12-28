# Smart School CCTV Management - Demo V1

A locally runnable demonstration: five-camera dashboard, student registration, **real face recognition**
(OpenCV YuNet detector + SFace embedding model), cross-branch detection, an alert review queue, and optional
Anthropic-written summaries. **Demo software with fictional data - not a production security system.**

| Layer | Tech |
|---|---|
| Frontend | React 18 + Vite 5 + TypeScript |
| Backend | Python 3.10-3.13, FastAPI, SQLAlchemy, SQLite |
| Vision | OpenCV (`FaceDetectorYN` YuNet, `FaceRecognizerSF` SFace, cosine similarity) |
| AI | Official `anthropic` SDK, backend only |

## Quick start (Windows PowerShell)

Prerequisites: Python 3.10-3.13 (or [uv](https://docs.astral.sh/uv/)), Node.js 18+, internet access for the first run.

```powershell
.\setup.ps1     # one time: venv, deps, face models (~39 MB), .env, frontend build
.\start.ps1     # serves everything on http://127.0.0.1:8000
```

macOS/Linux: `./setup.sh` then `./start.sh`.

`setup` creates `.env` from `.env.example` with a **randomly generated admin password** printed once
(also stored in `.env`). Sign in as `admin` with that password.

Frontend hot-reload development (optional): run `start.ps1` for the API, then in `frontend/` run `npm run dev`
and open http://localhost:5173 (proxies `/api` to port 8000).

### Model downloads
`backend/scripts/download_models.py` (run by setup) fetches two ONNX files from the
[OpenCV Zoo](https://github.com/opencv/opencv_zoo) into `backend/models/`:
`face_detection_yunet_2023mar.onnx` (~0.2 MB) and `face_recognition_sface_2021dec.onnx` (~39 MB).
If the download is blocked, fetch them manually into that folder; without them the app still runs, shows a
warning, and every recognition attempt is recorded as a *technical* event (never as a fabricated identity).

## Demonstration script
1. **Cameras**: four tiles show generated, clearly labelled *simulated* footage; CAM-05 is your webcam (Start webcam, allow permission).
2. **Students -> Enroll face** on e.g. `DEMO-1001` (Riverside Campus). Capture 2-3 frames or upload photos. Only enroll people who consent.
3. **Recognition Lab**: choose CAM-01 (Riverside) and *Capture & identify* -> **Normal** event.
4. Choose CAM-02 (Hillcrest) and capture again -> **Cross-branch warning** + alert. (Alternatively reassign CAM-05's branch on the Cameras page and use *Identify now*.)
5. Have a different, un-enrolled person capture -> **Unrecognized** (no identity assigned).
6. **Alerts**: open an alert, add notes, Confirm / Dismiss / Escalate; try *Summarize incident*.
7. **Dashboard / Reports**: KPIs, filters, daily summary and report drafts.

Repeat detections of the same person on the same camera within `EVENT_COOLDOWN_SECONDS` (default 30) are
de-duplicated (the UI says so). Auto-scan on the webcam tile only runs while its checkbox is ticked and shows a visible notice.

## How recognition works
1. Frame is received (webcam or upload) and held in memory only.
2. YuNet detects faces; quality gates reject unsuitable captures (no face, >1 face when enrolling, too small, low detection score, bad lighting, blurry, not frontal). Rejections create **no** event.
3. SFace produces a 128-d embedding, compared by cosine similarity with all templates of *active* students.
4. An identity is assigned only if the best similarity >= `SIMILARITY_THRESHOLD` and is not ambiguous with a second student (`MATCH_MARGIN`). Otherwise: *unrecognized*.
5. Registered branch vs camera branch -> `normal` or `cross_branch`; unrecognized and cross-branch create alerts.
6. Offline camera, undecodable frame, missing models or processing errors -> `technical` event, no identity.

The score shown is a **cosine similarity, not a probability or accuracy percentage**. All identity results are labelled
provisional until an administrator reviews them. Enrollment refuses a face that already matches a different student.

## Privacy and security
- Fictional seed data (3 branches, 9 students, 5 cameras). Seeded history rows are tagged `sample` in the UI.
- Registration, enrollment, recognition and alert review require the demo admin login (HMAC-signed, HttpOnly, SameSite=Strict cookie; failed-login throttle).
- Webcam/camera frames are never written to disk or the database unless EVIDENCE_FRAMES_ENABLED=true (off by default; then an encrypted frame is kept with identity-related events and purged with them). Embeddings are stored encrypted in SQLite. Face templates, reference photos, evidence frames and IP-camera URLs are **Fernet-encrypted at rest**; the key is not in the database (see Live monitoring).
- Logs contain no images or embeddings. Delete controls: per-student face templates, **all** templates, student (cascades templates, events, alerts), all events, full reset.
- `EVENT_RETENTION_DAYS` (default 30; 0 disables) purges old events on startup; also runnable via `POST /api/admin/retention-run`.
- A purple DEMO MODE banner is always visible. Recognition happens only on explicit action (button press or an opt-in auto-scan checkbox).
- Anthropic: `ANTHROPIC_API_KEY` stays in `.env`, used only in `backend/app/llm.py`. Only whitelisted metadata is sent (student ID code, branch/camera names, timestamps, outcome, score, status, aggregate counts). **No images, embeddings or student names.** The system prompt forbids identity determination and disciplinary recommendations. Without a key, or on any API error, a deterministic template summary is shown and labelled "Template fallback".

## Configuration
See `.env.example` (admin credentials, API key/model, threshold, margin, cooldown, retention, quality gates).

## Tests and build
```powershell
cd backend;  .\.venv\Scripts\python.exe -m pytest      # 97 tests, real face models
cd frontend; npm run build                              # tsc type-check + production build
```

### Postgres and migrations (optional, Stage 1 of docs/CLOUD_ARCHITECTURE.md)
SQLite remains the default. To run against Postgres set `DATABASE_URL` (e.g. `postgresql+psycopg://user@host/db`);
to run the test suite on Postgres set `TEST_DATABASE_URL` to a **throwaway** database whose name contains `test`
(the suite empties it before each test and refuses any other name).
```powershell
cd backend
alembic upgrade head      # create the schema in an empty database
alembic stamp head        # mark an existing SQLite file the app has already opened (it holds all tables) as current; changes no data
alembic downgrade base    # test on a copy only
```
Never run migrations against a database holding real data without a verified copy.

### Multi-organization data (Stage 2 step 1)
Every tenant table carries `organization_id`; the organization comes only from the signed session. The app **refuses to
open** a pre-multi-organization SQLite file (it leaves it untouched). To use existing demo data, make an upgraded copy
(the source is only read) and point `DATABASE_PATH` at it:
```powershell
cd backend
.\.venv\Scripts\python.exe scripts\upgrade_legacy_db.py data\demo.db data\demo_multiorg.db
```
Sessions issued by older versions are invalid: sign in again.

## Limitations (read before presenting)
- **Camera feeds are simulated.** The four generated feeds are synthetic animations (faceless silhouettes) watermarked "SIMULATED - NOT REAL CCTV". They contain no faces, so recognition is **not** run on them automatically. Recognition runs on webcam frames or uploaded photos; the Recognition Lab lets you present a frame *as if* seen by any camera (events tagged `lab-test`) to demonstrate branch logic.
- **No real CCTV integration.** Connecting IP cameras (RTSP/ONVIF), NVRs, multi-person tracking, continuous frame sampling and GPU throughput are out of scope. A real deployment would add an RTSP ingest worker feeding the same `service.recognize` function.
- SFace is a lightweight model; accuracy drops with poor lighting, angles, masks, low resolution and children's changing faces, and it has known demographic performance differences. Threshold 0.363 is the model authors' general operating point, not tuned for your population. No liveness/anti-spoofing: a photo of a face can be accepted.
- Single admin account, SQLite, no HTTPS: local demo only. Real student biometrics trigger legal obligations (consent, data-protection law, retention) this demo does not address.
- Timestamps are stored in UTC; "today" and date filters use UTC days.

## Layout
`backend/app` (config, db + seed, face, service, simulated, llm, main) - `backend/tests` - `frontend/src` (pages, components) - `setup.*`, `start.*`.

---

## Live monitoring upgrade (V2)

The app now monitors cameras **continuously and automatically**: no "Capture & identify" click is needed.

**Camera sources (five tiles, configurable under each tile's *Source settings*)**

| Tile tag | Source | Where recognition runs |
|---|---|---|
| `LIVE` | Browser webcam (CAM-05 by default) | Browser posts a frame every `1/PROCESS_FPS` s after you press *Start webcam* (that click is the consent; a red RECOGNITION ACTIVE tag shows). Only while the Cameras page is open. |
| `LIVE` | IP camera (`rtsp://`, `http(s)://` MJPEG) | Backend worker thread, continuous, auto-reconnect. URL stored encrypted, never returned to the browser (only host shown). |
| `VIDEO DEMO` | Prerecorded file from `backend/demo_media/` | Backend worker (looping). Make one from a consenting participant's photo: `python backend/scripts/make_demo_video.py photo.jpg` -> `face_demo.avi`, then choose *Video demo file* + `face_demo.avi`. |
| `VIDEO DEMO` | Generated simulated footage (CAM-01..04 defaults) | None: it contains no faces. |

**Registry (the *Registry* page)** - per person: ID, home site, documented reason, authorization reference, review status (pending/approved/rejected), valid-from/expiry, sites where identification is allowed, enable/disable, encrypted reference photos, encrypted face templates. Only **approved, enabled, in-date** records at **applicable sites** are matched; anything else behaves like an unknown face. Records whose authorisation expired more than `REGISTRY_EXPIRED_PURGE_DAYS` ago have their biometrics purged (`POST /api/admin/retention-run`, also at startup).

**Person-specific rules** - per person: *cross-site* (alert when seen outside the home site, with exempt sites) and *watch-site* (alert when seen at a site/camera), each with priority, validity dates and enable flag. No rules => default cross-site check. A registry entry never labels anyone dangerous; rules only decide when a provisional match deserves human attention.

**Matching** - all faces in a frame are processed, each with its own quality gates (size, detection score, lighting, sharpness, frontal pose). Poor frames are skipped without events; ambiguous or sub-threshold faces stay `unrecognized`. Cooldown de-duplication applies per camera + person.

**Push & alerts** - events and alert updates are pushed to the dashboard via Server-Sent Events (`/api/stream/events`, metadata only) with toasts and a live feed. Alert actions: acknowledge, review, confirm, dismiss, escalate, resolve; confirm/escalate/resolve require written notes (human verification before any consequential step).

**Encryption** - templates, reference photos, evidence frames and camera URLs are Fernet-encrypted. Key: `TEMPLATE_ENCRYPTION_KEY` or an auto-created `backend/secrets/template.key` (separate from `backend/data/`). **Back the key up separately; losing it makes stored biometrics unreadable.** Existing V1 plaintext templates and databases are upgraded automatically on startup.

**Not implemented / cautions**
- **No liveness detection / anti-spoofing**: a photo or screen shown to the camera can be matched. (`/api/config` reports `liveness_detection: false`.)
- Similarity is a model score, not proof of identity; every alert needs human review.
- IP/RTSP support uses OpenCV's FFmpeg backend; an unreachable RTSP host can take ~30 s to be reported as disconnected. Not tested against a real IP camera.
- Browser webcams are processed only while the Cameras page is open; for unattended monitoring use an IP camera source.
- SSE and MJPEG tiles use long-lived connections; `start.ps1` sets a 3 s graceful-shutdown limit so Ctrl-C works with tabs open.
- Restart the server after upgrading; an old V1 server process left running cannot read upgraded (encrypted) templates.

---

## V3: registered-person recognition alerts

- **Every recognition of a registered person raises a real-time dashboard alert** (kind *Registered person recognised*), even when no security rule is violated. It shows name, ID, camera, site, time, similarity score and (only if `EVIDENCE_FRAMES_ENABLED=true`) the encrypted evidence frame. Unknown faces stay unidentified.
- **Photo upload** (registry -> *Enroll face* -> *Upload photo*): JPG/JPEG/PNG only, checked by file signature (renamed GIF/WebP/PDF are refused with HTTP 415). Exactly one clear, front-facing, well-lit face is required; blurry, dark, tiny or multi-face images are rejected and nothing is stored.
- **Consent record**: each person has `consent_status` (unrecorded / granted / withdrawn) with who/when. Enrollment and matching require **granted**; withdrawing consent erases that person's face templates and photos. **Existing records from earlier versions are `unrecorded`** (consent cannot be assumed): open *Registry -> Edit* and set consent for people who actually consented. Seeded fictional students are marked granted.
- **Visit tracking and de-duplication**: while a person stays in view of a camera (gaps shorter than `PRESENCE_GAP_SECONDS`, default 10) only one event is created. When they leave and return, a **new alert** is raised even inside the cooldown. Unknown faces are tracked in memory by embedding similarity so different unknown people are not merged. `EVENT_COOLDOWN_SECONDS` still guards untracked first sightings (e.g. after a restart).
- **Camera status** is `LIVE` (real webcam/IP source), `OFFLINE`, or `VIDEO DEMO` (simulated or prerecorded; never shown as live).
- **History** page: searchable by person ID/name, camera, outcome, review status, site and date.
- **Alert handling**: acknowledge, reviewed, confirm, dismiss, escalate, resolve and **false positive** (confirm/escalate/resolve/false positive need written notes).
- **Roles**: `admin` (everything) and optional `reviewer` (`REVIEWER_PASSWORD` in `.env`): can view dashboard, cameras, history and evidence and review alerts; cannot touch the registry, biometrics, photos, rules, cameras, data controls or the audit log (HTTP 403).
- **Audit log** (admin page *Audit log*): sign-ins (incl. failures), every state-changing API call, alert reviews, and views of reference photos/evidence. No biometric data or note text is stored in it. It is not covered by event retention.

Limits unchanged: no liveness detection; similarity is a score, not proof; real webcam and real IP cameras were not exercised by the automated tests (synthetic video files and a synthetic browser stream were).

---

## Phase 2: photo upload preview and safe replacement

- **Upload Photo** is available from *Registry -> Enroll face* and from *Registry -> Edit -> Upload / replace photo...* (consent must be "granted").
- **Preview before saving**: choosing or capturing a photo runs a dry-run validation (`POST /api/students/{id}/photo/validate`) that stores nothing. You then **Confirm**, **Replace image** or **Cancel**.
- **Validation** (backend, authoritative): JPG/PNG by file signature, 5 MB max, 200-4096 px (`MIN_IMAGE_PX`/`MAX_IMAGE_PX`, read from the header *before* decoding, so decompression bombs are refused without allocating pixels; OpenCV's own pixel cap is also lowered), real decode, exactly one face, size/lighting/sharpness/pose gates, duplicate-face refusal (records are never merged). The same recognition engine and encrypted storage are used.
- **Replacement** (`PUT /api/students/{id}/photo`, admin only): the new image is fully validated and encrypted first; the swap of template + photo is a single transaction, so on any failure the old template and photo stay. Audited as `photo replaced for person N` (counts only) or `photo replacement rejected`.
- **Consent changes** are audited with old->new state. **Withdrawing consent** stops matching and erases the person's templates, reference photos **and stored evidence frames**; `PRAGMA secure_delete=ON` makes SQLite overwrite freed pages (data deleted before this version may still sit in old free pages until the database is rebuilt).

---

## Phase 3: camera health monitoring

*Camera health* page (all roles) and `GET /api/cameras/health`. Per camera: LIVE / OFFLINE / VIDEO DEMO, health state (healthy, no recent frames, reconnecting, offline, not monitored, demo), last frame and last connection time, reconnection state (attempts since loss, successful recoveries, total failures), uptime over `HEALTH_WINDOW_HOURS` (default 24), last error and the latest technical alert.

- **Measured, not assumed**: server workers (IP / video file) record every frame, connect, drop and retry; the browser webcam reports through its frames and start/stop. Uptime = connected seconds / observed seconds; time when nothing was monitoring (server stopped, browser page closed) counts as neither. Facts are flushed to SQLite every 30 s and on every state change (`camera_health`, `camera_health_buckets`).
- **Failures and recovery** raise a technical event (camera alert toast, dashboard feed, history) with the reason, and a "reconnected" event when the stream returns. They never carry an identity.
- Simulated footage has no connection, so it reports no metrics. Changing a camera's source resets its health history, which described the previous source.
- `HEALTH_STALE_SECONDS` (default 20): a connected camera with no frame for longer than this shows "No recent frames".
- Limits: an IP camera is labelled LIVE by its source type; the app cannot tell whether an IP URL really points at a physical camera (the automated reconnection test uses a local synthetic MJPEG server). An unreachable RTSP host can take ~30 s to be detected. Observation gaps longer than 30 s (15 s for the webcam) are not counted.

---

## Local face recognition alerts and notifications

- **Models (local, offline):** YuNet face detector (MIT licence) and SFace face-embedding model (Apache-2.0), both from the OpenCV Zoo, run with OpenCV (Apache-2.0). No photo, frame or embedding is sent to any external service. No model is trained.
- **Reliable match** (cosine similarity at or above `SIMILARITY_THRESHOLD`, not ambiguous between people, person approved, enabled, in date and consented): an alert is created with name, ID, camera, site, time and score, shown on the dashboard, and sent to enabled recipients (*Notifications* page, admin only) for that site.
- **No match or uncertain match:** recorded only as a minimal "Unidentified face (no match)" event, with no score, no evidence frame, no alert, no notification and no suspicion label. These records are deleted after `UNKNOWN_EVENT_RETENTION_DAYS` (default 7).
- **SMS:** optional (Twilio; see `.env.example`). If not configured, every delivery is logged as **unavailable**, never "sent". Each alert shows what was actually done. Messages say a match is a candidate that needs human verification.
- **Checking the threshold on your own consented photos:** `python scripts/evaluate_matching.py <folder> [--augment]`, with one sub-folder per person. It reports missed and false matches per threshold.

---

## Camera districts and person sighting history

- **District labels** are a field on each camera (`cameras.district`), editable by administrators (*Cameras → Settings*) and audited (old -> new). Initial labels: CAM-01 Hodan, CAM-02 Cabdicasiis, CAM-03 Wadajir, CAM-04 Yaaqshiid, CAM-05 Heliwaa, applied once to cameras that have none (migration `0007`, and at startup for existing SQLite files). They are **configured labels; the physical location is not verified**. They are not sites and never affect site permissions, tenant isolation or cross-site warnings.
- Shown on the camera wall, camera health, alerts, event history, dashboard, SMS text, person history, and in the AI summary inputs (aggregate counts per district).
- **Person history** (*Person history*, administrators only; reviewers get 403): chronological sightings of registered people from stored **live** recognition events. Only people who are currently consented, approved, active and in date have a history; manual tests, seeded samples, unknown faces and technical events never appear. Filters: person, district, camera, site, date range. Each entry is a provisional match candidate (provisional / confirmed / rejected follows the human review of its alert). Evidence is linked only if a frame was really stored.
- **Withdrawing consent** stops matching at once and erases the person's templates, photos, evidence frames and sighting records; the audit log keeps counts only.
- **Every history search** is audited (filters and result count, never names or search text). Evidence views are audited.
- **Video:** no camera recordings are kept or analysed, so searching past footage is **not supported**. The page says so.

---

## Camera source states, local USB webcams, alert filters

- **Source states** (shown on the camera wall, dashboard and health page): `LIVE` (a real source is delivering frames), `VIDEO DEMO` (simulated or prerecorded; never live), `DISCONNECTED` (a real source is configured but not delivering; reconnects automatically), `UNCONFIGURED` (no source; nothing is monitored). CAM-01..CAM-04 stay `VIDEO DEMO` until a real source is set.
- **USB webcams on this computer** (*Cameras -> Settings -> USB webcam on this computer*): enter the camera index (0-9) and use *Detect cameras* to see which indices really open. Each camera runs in its own worker thread; a missing, unplugged or busy device only affects that camera and is retried. One USB device can serve only one camera channel (refused with HTTP 409; also enforced when workers start). Devices are released when a camera is reconfigured or the app stops. Command line check: `python scripts/probe_local_cameras.py`.
- **Alerts page** filters: camera, district, registered person, alert type, status, site, dates; they combine and stay inside your organization.
- **Time zone:** timestamps are stored in UTC and shown in `DISPLAY_TIMEZONE` (default UTC) with the zone name; the UTC value is shown in alert and person-history details.
- Frontend checks: `npm run build` (type-check + production build) and `npm test` (time-format and camera-state display rules).

---

## Identity versus location, repeat sightings, multi-frame tracking

- **Alert detail** separates *Registered person* (full name, registry ID, registered site, optional **registered district** set by an admin in Registry -> Edit, never inferred) from *Where it was seen* (camera ID and name, configured camera district, site, time). Times are shown in `DISPLAY_TIMEZONE`, **default `Africa/Mogadishu`** (stored values stay UTC). A match is always **provisional / pending human review**, including cross-site ones, until a reviewer confirms it with a written reason.
- **Repeat sightings:** while a person stays in view (gaps shorter than `PRESENCE_GAP_SECONDS`) one event exists; after they have been out of view for longer than that, the next detection is a **new, separate event and alert**, even within the cooldown and even if the earlier alert was reviewed. Every sighting keeps its own evidence frame (if enabled) behind the existing access controls.
- **Multi-frame tracking:** a live match must hold in `MATCH_CONFIRM_FRAMES` consecutive frames (default 2) before it is named or alerted. Until then the result is "pending", with no name, no event and no alert; a different face in between, or a gap, restarts the count. Unidentified faces are tracked by appearance in memory only; a weak resemblance to an earlier face is recorded separately and the record says it could not be reliably associated.
- Unknown faces and anyone not consented/approved/in date/allowed at the site are never named, never alerted and never notified.

---

## Somali alerts and camera snapshots

- **Somali by default** (`DISPLAY_LANGUAGE=so`, switchable to English in the menu). The sentences are built by the server from the stored event: the registry name, camera number/name, the camera's configured district, sites, review state and the Africa/Mogadishu time. Nothing about people or places is hard-coded. States: pending (*sugaya xaqiijin*), confirmed (*la xaqiijiyey*), rejected (*la diiday*), unidentified face (neutral, never "suspicious"), and cross-site (identity pending; the person's registered location and the camera's location are shown separately). Pronouns are avoided because the system does not know anyone's gender, so the pending wording is "Qofkan waxaa loo malaynayaa magaca ...".
- **Snapshots:** when a matched event is created, the camera frame that produced it is stored once, encrypted, with capture time, source and camera. Source labels: **LIVE** (real camera frame), **VIDEO DEMO** (simulated/prerecorded; "ma aha kaamiro dhab ah"), **manual** (an image submitted by hand on the Manual Test page; not camera evidence). If none is kept the event says **"Sawir lama helin"** with the reason (storage off, unidentified face, capture failed). Only one snapshot per event, never per frame; deleted with the event under the retention policy. Unidentified faces are not photographed unless `EVIDENCE_UNKNOWN_FACES=true`. Viewing or downloading (`?download=true`) needs a login and is audited; other organizations get 404. Registry profile photos and live camera pictures are separate and are never used as evidence.
- **Camera wall:** each camera has a *Dhacdooyinkii u dambeeyey* section (latest events, with the genuine snapshot or the missing-snapshot reason).
- **Alerts:** Somali message, registered person (name, registry ID, site, district) apart from camera location, Mogadishu time, snapshot with its label, match status, and *Xaqiiji* (confirm) / *Diid* (reject), both requiring a written reason.

---

## Kaydka Sawirrada (Snapshot Archive)

Sidebar page for viewing and searching the snapshots already captured with camera events (`GET /api/snapshots`, thumbnails at `/api/events/{id}/evidence/thumb`, full image and `?download=true` at `/api/events/{id}/evidence`). **Read-only: opening it never captures anything.**

- Gallery cards show a thumbnail, the capture time in Africa/Mogadishu, camera ID/name, configured district, site, event ID, review status (*sugaya xaqiijin / la xaqiijiyey / la diiday / lama aqoonsan*) and a **LIVE / VIDEO DEMO / MANUAL** label; only LIVE is a real camera frame.
- Filters (combinable, paginated 24 per page): dates, camera, district, site, review status, source, snapshots saved / missing / all, and registered person (name or registry ID; administrators only).
- Clicking a card opens the larger image with the Somali message, timestamp, camera location, status and event ID, plus download. Events with no saved snapshot show **"Sawir lama helin"** and the recorded reason, never a profile photo.
- Not listed: seeded samples, camera-failure events, and events of people who are no longer eligible (consent withdrawn, expired, not approved...). Other organizations' snapshots are never visible (404).
- Audit: each archive search is logged with its filters and the event IDs shown (no names); each full-image view and download is logged individually. Gallery thumbnails are covered by the search entry rather than one row each.
- Retention and deletion are the existing ones: when an event is deleted, its snapshot disappears from the archive.

---

## Event date and time

- **Automatic.** An event's time is set by the server's own clock at the moment the detection event is created (`events.ts`). No page or API accepts a date or time for an event (a test scans every route and body schema), so nobody can type or alter it.
- **UTC in storage, Mogadishu on screen.** Stored and returned as UTC (`2026-10-25T11:15:14Z`); every page shows it in `DISPLAY_TIMEZONE` (default `Africa/Mogadishu`, UTC+3 with no daylight saving) with the zone name, and the UTC value is shown in alert and person-history details. Camera Wall, Alerts, Person History, Kaydka Sawirrada, Dashboard and History all use the same formatter.
- **Kept together.** The event row holds its time, camera ID, site and the encrypted snapshot with its own capture time. The camera name and district are read from the camera record, so a corrected district label shows on past events too (the site is stored per event). Retention deletes the row, time and snapshot together.
- **Leave and return.** One event while the person stays in view; a return after the presence gap is a new event with its own, later time.
- **Registration date is separate.** A person's registration date is shown as "Registration date" in the alert; it is never used as a detection time. Seeded sample rows (fictional times) are labelled "sample data" and are never shown as a camera's latest detection.

## Registration date and authorisation (Taariikhda Diiwaangelinta)

- Each person has exactly one registration date, set automatically by the server when they are first registered (`Student.created_at`, UTC) and shown in Africa/Mogadishu time. It cannot be entered or changed through the API, and editing details, enrolling a face, or changing status never alters it.
- The Registry form no longer has "Authorised from / expires" inputs. Matching still requires consent granted, review approved, an active record and (if an older record has one) an in-date authorisation period; people with no period are open-ended. Records that already have a period keep it; an admin can clear it with "Clear authorisation dates (no expiry)", which is written to the audit log as `valid_from/expires_at old -> new`. No dates are ever invented.
- Camera Wall: a browser webcam (CAM-05) shows LIVE only while frames actually reach the server (15 s grace after Start webcam); otherwise it shows DISCONNECTED with steps to start or reconnect it.

## Recorder playback (Stage 1 of the enterprise roadmap)

Reference: Dahua SmartPSS playback/export workflows (functions only, not appearance).

**What exists**
- `backend/app/recorders.py`: vendor-neutral adapter interface (`capabilities`, `search`, `storage`, `export`) plus a Dahua adapter written from Dahua's documented HTTP API (`mediaFileFind.cgi`, `storageDevice.cgi`, `loadfile.cgi`). New vendors (ONVIF, Hikvision...) add an adapter and `recorders.register()`.
- `backend/app/playback.py` + `/api/nvr/devices/{id}/{capabilities,recordings,calendar,storage,exports}` and `/api/nvr/exports[/{id}/download]`. Administrators only (recordings are evidence).
- Export history (`recording_exports`, migration 0016, additive): recorder, channel, UTC period, who, when, size, SHA-256. Failed attempts are kept. A stored clip whose hash no longer matches is refused on download. Every export and download is in the audit log.
- Page **Recorder playback**: recorder/channel pickers, month calendar of days with footage, 24 h timeline of recording periods (continuous/motion/alarm), clip range, export, export history, storage meter, a "what this recorder supports" table, and a player with 0.5x-8x speed for clips whose format a browser can play.
- Times: recorders use their own clock; set `RECORDER_TIMEZONE` (default = `DISPLAY_TIMEZONE`). Everything stored/transferred is UTC.

**Honest status**
- Verified only with a mock adapter and an HTTP server imitating Dahua's documented answers. Every capability is reported `verified_on_hardware: false` until run on a real recorder.
- Dahua clips are the recorder's own `.dav` container: downloadable, not browser-playable. Browser playback of recorder streams (and synchronized multi-camera playback) needs a server-side converter and real-device testing; not built.
- Not yet implemented: recording schedule/configuration, retention reporting, and the later roadmap stages (event center escalation, live view tours/PTZ, device health, e-map, video wall).
- Real-device checklist (when the PC is on the NVR network): register the recorder, confirm `search` returns the periods the recorder's own UI shows, confirm the day boundaries match (clock/zone), export a short clip and compare it with the recorder's export, check `storage` against the recorder's disk page.
