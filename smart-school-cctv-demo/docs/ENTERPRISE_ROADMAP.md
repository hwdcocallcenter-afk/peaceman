# Enterprise Advanced Security & Surveillance Platform: roadmap

Status: planning document. Nothing in section 3 onward is implemented. Written 2026-11-01.

## 1. Permanent rules (apply to every stage)

- **SmartPSS / SmartPSS Lite is the mandatory design and workflow reference** for every screen. Study the official screen first; report the reference, what was reproduced, the differences with technical reasons, and browser evidence. No invented layouts. If there is no SmartPSS equivalent, propose and explain before building.
- Work in small stages, report changed files / results / limitations, and stop for approval between stages.
- No restart, rebuild or deploy of the live system without explicit approval. Back up the database before any schema change. Never delete or reset users, camera mappings, NVR credentials, consent records, templates, events, recordings or audit logs.
- Mock tests prove software logic only. **Nothing that depends on a recorder is production-ready until it has been verified on the real Dahua NVR.**
- Biometric data stays local. Unknown persons never raise identity-based alerts. Consent is enforced.

## 2. Stages

| Stage | Scope | State |
|---|---|---|
| 1 | NVR Playback (search, calendar, timeline, play / pause / seek / speed, in-step multi-camera, clip export with SHA-256) | Built and mock-verified. Real-NVR verification pending. |
| 2 | Recording Management **plus R-01 Automatic Recording Discovery** (one shared recorder scanner; approved to combine 2026-11-01) | **Step 1 built and mock-verified** (index, scanner, schedule/storage/retention status, Playback status line). Recording Management screen: design proposed in section 4, awaiting approval. Real-NVR verification pending. |
| 3 | Event Center (schedules, escalation), User / Role management, site-scope enforcement | Planned |
| 4 | Live View (main/sub stream, saved views per user, tours, PTZ) | Planned |
| 5 | Device health, ONVIF / multi-vendor adapters | Planned |
| 6 | E-Map and Video Wall | Planned |

## 3. R-01 Automatic Recording Discovery (official requirement)

When a recorder is registered or reconnects, the platform discovers the recordings already stored on it and keeps that knowledge fresh.

1. Discover recordings across all channels of every registered recorder.
2. Keep date, start, end and type of each recorded period.
3. Fill the Playback calendar automatically.
4. Draw accurate recorded periods on the timeline.
5. Search and play historical recordings with no video file uploaded.
6. Refresh automatically when new recordings appear.
7. Support several recorders and their channels.
8. Handle disconnected recorders, empty channels, missing recordings and unsupported APIs with clear messages.
9. Respect organization and site permissions.
10. Keep credentials secure; discover without excessive requests to the recorder.

Technical rules: the recorder stays the source of video; **metadata first, stream on selection**; never download historical recordings to the server; never invent availability or present mock data as real; vendor differences live in the adapter; verify on a real Dahua NVR before calling it production-ready.

### 3.1 Where the code stands today (read from the code, not run on a real recorder)

| Finding | Evidence |
|---|---|
| The calendar is computed **on every view** by a live recorder search over the whole month (finder create, find, paging, close, destroy; each call is two HTTP requests with Digest login). Nothing is stored. | `playback.calendar`, `recorders.DahuaAdapter.search` |
| A search stops after **500 files with no "truncated" flag**. A recorder that stores one file per hour has about 720 files a month, so the later days of a month can silently be missing from the calendar. | `recorders.MAX_RESULTS = 500`, loop at `recorders.py:164` |
| Discovery of channels runs only when an administrator presses the button; there is no scheduler for recordings. | `main.py` lifespan starts live / video / notify workers only |
| No persistence of what the recorder holds, so nothing survives a restart and nothing shows "last updated". | no recording table in `db.py` |
| Site permissions are not enforced: `Membership.site_scope` is never read. Playback routes are administrator-only. | grep of `app/` |
| The base for the permission mapping exists: channel to camera to branch. | `nvr._cameras_on`, `Camera.branch_id` |

### 3.2 Architecture

```
 Dahua NVR (source of video)              Smart School CCTV server
 ----------------------------             ------------------------------------------------------------
  mediaFileFind (metadata)  <--- paced -- RecordingScanner (one background thread, one recorder at a time)
  RTSP playback (video)     <--- on click   |  reads Adapter.search(channel, range)  (vendor adapter)
                                            |  merges files into periods, replaces the scanned day atomically
                                            v
                                  recording_index  +  recording_scan_state   (tenant tables, RLS)
                                            ^
   Playback page  --- calendar / timeline / search read the INDEX (no recorder request) ---
                      "Search" on a day not yet covered = one bounded live query (then indexed)
                      play / export = existing playback sessions (stream from the NVR)
```

**Data model** (migration 0017, additive; backup first):
- `recording_index`: organization, nvr_id, channel, start, end (UTC), kind (continuous / motion / alarm / unknown), size_bytes (sum, optional), day (recorder-local date), scanned_at. Merged periods, not files (one row per stretch; tens of rows per channel per day).
- `recording_scan_state`: organization, nvr_id, channel, `covered_from`, `covered_to`, `last_scan_at`, `last_ok_at`, `status` (see 3.4), `message`, `partial_days` (days where the cap was hit and could not be split further), `clock_offset_s`.
- `nvr_devices.scan_enabled` (new column, **default off**): scanning is switched on per recorder until the real NVR has been verified.

**Scan strategy (the request budget):**
- Triggers: recorder registered / edited / re-enabled / status turns online; periodic tick; "Refresh" button (rate-limited); on demand for a day outside the covered range.
- First scan (backfill): newest day first, `RECORDING_BACKFILL_DAYS` (default 30), **one day-query per channel every few seconds**, spread over minutes, never in parallel to the same recorder.
- Steady state: today is re-read every `RECORDING_SCAN_INTERVAL_S` (default 600) using only `[covered_to - overlap, now]`; yesterday once after midnight; older days are re-checked weekly so recordings the recorder has overwritten disappear.
- Estimate (to be measured on the real NVR): a day-query is about 5 calls; with Digest login each call is 2 requests, so about 10 requests. A 30-day backfill of 8 channels is about 2,400 requests, paced at 30 per minute (about 80 minutes, in the background). Reusing the Digest nonce across calls halves this. Steady state is about 80 requests per 10 minutes for all 8 channels.
- Per-recorder budget (`RECORDING_SCAN_MAX_REQ_PER_MIN`, default 30), single flight per recorder, and the existing login block: one refused login stops scanning that recorder for 120 s; **no retry loops**.
- Truncation is never silent: when a query hits the page cap the day is split into hours; anything still capped is stored as a **partial day** and shown as such.

**Adapter contract** (`recorders.Adapter`, additive): `search(channel, start, end)` (exists); new `search_page` / `truncated` flag; `clock()` (the recorder's own time, to detect a wrong clock or zone); `request_budget` hint. A new vendor (ONVIF Profile G, Hikvision) implements the same methods; an adapter that cannot list recordings reports `unsupported` with the reason and the scanner marks that recorder `unsupported_api`.

**API** (administrator now; permission filter in 3.5):
- `GET /api/nvr/devices/{id}/availability?channel=&year=&month=`: days from the index plus `as_of`, `status`, `partial_days` (no recorder request).
- `GET /api/nvr/devices/{id}/recordings` (exists): reads the index; falls back to one live query when the day is not covered; response says `source: index | recorder` and `as_of`.
- `POST /api/nvr/devices/{id}/scan` {channel?}: queue a scan (rate-limited, audited). `GET .../scan-status`: per-channel state.

### 3.3 SmartPSS design reference
SmartPSS Lite's Playback shows days with recordings as dots in the calendar and recorded periods as green bars after **Search**; it queries the device on demand. Our layout, calendar, timeline and control bar stay exactly as in the Stage 1 page. Documented differences, each with a technical reason: (a) the calendar and timeline fill from the index so they appear without waiting; (b) a small line "Recordings updated 3 min ago" with a refresh icon in the left panel (SmartPSS has no cache, so it has no such line); (c) a distinct "partial" day marker and distinct status messages (3.4).

### 3.4 States shown to the user (never an empty calendar standing in for "unknown")
`never_scanned` ("Not scanned yet"), `scanning` ("Reading the recorder..."), `ok` (as of time), `stale` (older than three intervals), `unreachable`, `login_refused` (scanning paused), `unsupported_api` (with reason), `channel_empty` (recorder reports no camera), `no_recordings` (scan succeeded, nothing found), `partial` (some days incomplete), `clock_mismatch` (recorder clock differs from the server by more than 120 s).

### 3.5 Permissions and security
- All new tables are tenant tables (organization_id, row-level security like 0015 / 0016); the scanner writes with the recorder's own organization.
- Credentials are read from the encrypted recorder record inside the scanner only; no login in logs, audit, API or index. Audit entries: scan started / failed (counts and status, never credentials).
- Site permissions: a channel is visible to a user only if the camera mapped to it belongs to one of the user's sites (`Membership.site_scope`); an unmapped channel is visible to organization administrators only. This needs the role / site-scope enforcement of Stage 3; until then Playback stays administrator-only.

### 3.6 Required changes
| Area | Change |
|---|---|
| `db.py`, migration 0017 | `RecordingIndex`, `RecordingScanState`, `NvrDevice.scan_enabled`; backup first; additive |
| `recorders.py` | truncation flag and hour-splitting; `clock()`; paging helper; Digest nonce reuse in `nvr.http_get` |
| new `recording_scan.py` | scanner thread, budget, triggers, state machine; started in `main.py` lifespan, stopped on shutdown |
| `playback.py`, `main.py` | calendar / search read the index; new availability, scan, scan-status routes; audit |
| `config.py` | `RECORDING_SCAN_INTERVAL_S`, `RECORDING_BACKFILL_DAYS`, `RECORDING_SCAN_MAX_REQ_PER_MIN`, `RECORDING_SCAN_ENABLED` (default false) |
| `Playback.tsx` | status line, refresh icon, partial / state messages; layout unchanged |
| `nvr.py` | scan trigger after a successful `check_device` / enable |

### 3.7 Dependencies and risks
- **Real Dahua NVR** for: search field names and paging, 1-based channels, the recorder's clock and zone, whether the recorder limits concurrent API sessions, the actual cost of a scan, and whether `mediaFileFind` file boundaries merge cleanly (all unverified; no official HTTP API PDF was available).
- Recorder load: a scan must never make the NVR's own UI or recording slower (to be measured).
- Stage 3 role / site-scope enforcement for requirement 9.
- A recorder that overwrites old footage: handled by weekly re-checks, to be proven on the real NVR.

### 3.8 Acceptance tests
**A. Automated (mock recorder; proves software logic only):**
1. First scan after registration fills the index; opening the calendar then makes **zero** recorder requests (asserted by a call counter).
2. A scan after the first reads only the range after `covered_to` (minus overlap).
3. A day re-scan replaces the day: a recording removed on the recorder disappears from the index.
4. A page-cap hit is split into hours; a day that is still capped is flagged `partial`, never silently short.
5. One scan at a time per recorder; the request budget holds; after a refused login nothing is retried for 120 s.
6. Each state in 3.4 produces its own message (unreachable, refused, unsupported, empty channel, no recordings, never scanned, partial, stale).
7. A new recording added on the mock appears after the next tick.
8. The index survives a restart and the scanner resumes without a full rescan.
9. `scan_enabled` defaults off; a disabled recorder is never contacted.
10. Two recorders and two organizations stay separate; a foreign organization gets 404.
11. No credential in responses, logs, audit or the index.
12. Browser review against the SmartPSS Lite Playback reference with a mock recorder: calendar dots and timeline bars fill automatically, status line and error text, evidence screenshots.

**B. Real Dahua NVR (required before "production-ready"):**
1. For three days on every channel, the index periods match the NVR's own web interface / SmartPSS within 2 seconds.
2. Channel numbering, time basis and clock offset confirmed (a recording at a known time lands at that time).
3. Measured request count during backfill stays within the budget; the NVR's web interface stays responsive during a scan.
4. A new recording appears within one interval; footage the NVR has overwritten disappears within a week.
5. A period picked from the index plays from the NVR at that time with a real picture.
6. Behaviour verified when the NVR is unplugged, the login is wrong, and a channel has no camera.

### 3.9 Delivery
R1 index, scanner, API (default off) + mock tests; R2 Playback UI status / refresh; R3 site permissions with Stage 3; R4 real-NVR verification, then turn the default on.

## 4. Stage 2, step 1: what was built (2026-11-01) and what is proposed next

Built, all verified with a MOCK recorder only (nothing here has run against a real recorder):
- Migration 0017: `recording_index`, `recording_scan_state`, `nvr_devices.scan_enabled` (default OFF). Single migration head.
- `recording_scan.py`: scanner thread (one recorder at a time, one day-search per `RECORDING_SCAN_GAP_S`, newest days first, today re-read each interval, yesterday once after midnight, one older day re-checked per day, login block, no retry loop), day-replace semantics, states, recorder clock check. Started with the server; reads only recorders whose switch is on.
- Adapter: `search_checked` (hour-splitting, `truncated` flag instead of a silent 500-file cap), `clock()`, read-only `schedule()/schedules()`.
- Playback: calendar / timeline read the index when it covers the period (month partly covered = index plus one live search for the earlier days); every answer says `source` and `as_of`; a truncated live listing is flagged.
- Routes: `PUT /api/nvr/devices/{id}` `scan_enabled`, `POST .../scan` (rate-limited), `GET .../scan-status`, `GET .../recording-status` (disks with warning levels at 85% / 95%, schedules, availability from the index; each part reports its own failure).
- Playback page: "Recordings" status line, refresh icon, "Discover recordings automatically" switch, partial-day dot in the calendar. SmartPSS layout unchanged.

Not built / not verified: real-recorder behaviour of every item in 3.8 B; site permissions (needs Stage 3); schedule WRITING (read-only by decision).

### 4.1 Proposal: Recording Management screen (no SmartPSS Lite equivalent: proposal before building)
Reference studied: SmartPSS Lite Device Manager (list of devices with status; edit device) and the Live View right-click menu item **Device Configuration**, which opens the device's own web page (Lite Monitor manual, Table 2-2). SmartPSS Lite has no recording-schedule or storage screen of its own; it hands that to the device's web page.
Proposed design, following that pattern: in the Live View > Devices panel, the recorder row gets a **Details** button that opens a dialog with three tabs: **Storage** (each disk, used / total bar, warning at 85%, critical at 95%), **Schedule** (read-only 7-day grid per channel; recording mode), **Recordings** (per channel: oldest and newest recording, days available, index status and age, refresh) plus a button **Configure on the recorder** that opens the recorder's web page (SmartPSS "Device Configuration"). Reason for read-only: writing a recording schedule to a recorder cannot be verified without the real device, and a wrong write can stop recording; SmartPSS itself leaves configuration to the device's page.
Awaiting approval before any UI is built.
