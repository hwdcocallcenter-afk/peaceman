"""Runtime configuration, read from environment variables / the project .env file."""
import os
import secrets
from dataclasses import dataclass, field, fields
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
load_dotenv(ROOT / ".env")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


@dataclass
class Settings:
    """Application settings. repr() / str() never show a secret: see _SECRET_PARTS. Use safe_dict() instead of dataclasses.asdict(), which would."""
    database_path: Path = field(default_factory=lambda: Path(os.getenv("DATABASE_PATH") or BACKEND / "data" / "demo.db"))
    # Empty = the local SQLite file above (unchanged default). A SQLAlchemy URL (e.g. postgresql+psycopg://...) selects Postgres.
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "").strip())
    # Organization that the environment-configured admin/reviewer accounts belong to (replaced by real users later).
    default_org_id: int = field(default_factory=lambda: int(_f("DEFAULT_ORG_ID", 1)))
    models_dir: Path = field(default_factory=lambda: Path(os.getenv("MODELS_DIR") or BACKEND / "models"))
    admin_username: str = field(default_factory=lambda: os.getenv("ADMIN_USERNAME", "admin"))
    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    # Optional second, lower-privilege account: may view and review alerts, nothing else.
    reviewer_username: str = field(default_factory=lambda: os.getenv("REVIEWER_USERNAME", "reviewer"))
    reviewer_password: str = field(default_factory=lambda: os.getenv("REVIEWER_PASSWORD", ""))
    # A person unseen for this long counts as having left; their return raises a new alert.
    presence_gap_seconds: float = field(default_factory=lambda: _f("PRESENCE_GAP_SECONDS", 10))
    session_secret: str = field(default_factory=lambda: os.getenv("SESSION_SECRET") or secrets.token_hex(32))
    session_hours: float = field(default_factory=lambda: _f("SESSION_HOURS", 8))  # absolute session lifetime
    session_idle_minutes: float = field(default_factory=lambda: _f("SESSION_IDLE_MINUTES", 60))
    login_max_failures: int = field(default_factory=lambda: int(_f("LOGIN_MAX_FAILURES", 5)))  # then the account locks
    lockout_minutes: float = field(default_factory=lambda: _f("LOCKOUT_MINUTES", 15))
    login_attempts_per_minute: int = field(default_factory=lambda: int(_f("LOGIN_ATTEMPTS_PER_MINUTE", 10)))  # per client address
    mfa_challenge_minutes: float = field(default_factory=lambda: _f("MFA_CHALLENGE_MINUTES", 5))
    mfa_issuer: str = field(default_factory=lambda: os.getenv("MFA_ISSUER", "Smart CCTV Camera"))
    # SFace's published cosine-similarity operating point is 0.363.
    similarity_threshold: float = field(default_factory=lambda: _f("SIMILARITY_THRESHOLD", 0.363))
    match_margin: float = field(default_factory=lambda: _f("MATCH_MARGIN", 0.03))
    cooldown_seconds: float = field(default_factory=lambda: _f("EVENT_COOLDOWN_SECONDS", 30))
    retention_days: int = field(default_factory=lambda: int(_f("EVENT_RETENTION_DAYS", 30)))
    min_face_px: int = field(default_factory=lambda: int(_f("MIN_FACE_PX", 80)))
    # Far faces. A camera frame is shrunk to DETECT_MAX_SIDE before the detector looks at it (bigger = smaller/farther faces are found, at more CPU).
    # EMBED_FROM_ORIGINAL makes the identity embedding come from the face's pixels in the FULL-size frame instead of the shrunk one, so a distant face keeps its detail.
    detect_max_side: int = field(default_factory=lambda: int(_f("DETECT_MAX_SIDE", 960)))
    embed_from_original: bool = field(default_factory=lambda: os.getenv("EMBED_FROM_ORIGINAL", "false").lower() == "true")
    # FAR-FACE PASS (never replaces the normal pass): the frame is first analysed exactly as before. Only when that finds NO usable face, a second look is taken at a larger detection size
    # with the identity cut from the full-size frame and a smaller minimum face. So everything the normal pass recognises is recognised exactly as before; the second look only adds.
    far_face_pass: bool = field(default_factory=lambda: os.getenv("FAR_FACE_PASS", "false").lower() == "true")
    far_detect_max_side: int = field(default_factory=lambda: int(_f("FAR_DETECT_MAX_SIDE", 1600)))
    far_min_face_px: int = field(default_factory=lambda: int(_f("FAR_MIN_FACE_PX", 40)))
    min_det_score: float = field(default_factory=lambda: _f("MIN_DETECTION_SCORE", 0.85))
    min_sharpness: float = field(default_factory=lambda: _f("MIN_SHARPNESS", 20))
    max_templates_per_student: int = field(default_factory=lambda: int(_f("MAX_TEMPLATES_PER_STUDENT", 5)))
    key_file: Path = field(default_factory=lambda: Path(os.getenv("TEMPLATE_KEY_FILE") or BACKEND / "secrets" / "template.key"))
    encryption_key: str = field(default_factory=lambda: os.getenv("TEMPLATE_ENCRYPTION_KEY", "").strip())
    demo_media_dir: Path = field(default_factory=lambda: Path(os.getenv("DEMO_MEDIA_DIR") or BACKEND / "demo_media"))
    # Live frames analysed per second per camera. 4 gives a person walking through the view several chances to be seen
    # (measured ~26 ms per 1280x720 frame on this CPU); a frame still being analysed is never queued behind another.
    process_fps: float = field(default_factory=lambda: _f("PROCESS_FPS", 4))
    camera_rtsp_transport: str = field(default_factory=lambda: os.getenv("CAMERA_RTSP_TRANSPORT", "auto").strip().lower())  # auto | tcp | udp
    seed_camera_profile: str = field(default_factory=lambda: os.getenv("SEED_CAMERA_PROFILE", "real").lower())  # "real": five unconfigured channels; "demo": simulated footage
    camera_test_timeout_s: float = field(default_factory=lambda: _f("CAMERA_TEST_TIMEOUT_S", 12))
    live_max_concurrent: int = field(default_factory=lambda: int(_f("LIVE_MAX_CONCURRENT", 2)))  # camera frames recognised at the same time, across all cameras
    live_read_timeout_s: float = field(default_factory=lambda: _f("LIVE_READ_TIMEOUT_S", 20))  # a camera read blocked longer than this is reported stalled and replaced
    live_supervise_s: float = field(default_factory=lambda: _f("LIVE_SUPERVISE_S", 5))
    live_retry_max_s: float = field(default_factory=lambda: _f("LIVE_RETRY_MAX_S", 60))  # longest wait between reconnect attempts (they start at health.RETRY_EVERY_S and double)
    live_config_fail_limit: int = field(default_factory=lambda: int(_f("LIVE_CONFIG_FAIL_LIMIT", 3)))  # refused logins / wrong paths in a row before retrying stops (a recorder locks an account)
    live_stable_s: float = field(default_factory=lambda: _f("LIVE_STABLE_S", 30))  # frames this long in a row count as recovered: the retry delay starts over
    live_preview_max_width: int = field(default_factory=lambda: int(_f("LIVE_PREVIEW_MAX_WIDTH", 1280)))  # the preview picture is built at most this wide (recognition still sees the full frame)
    allow_demo_reset: bool = field(default_factory=lambda: os.getenv("ALLOW_DEMO_RESET", "false").lower() == "true")  # the wipe-and-reseed endpoint is off unless a demo machine turns it on
    # Real-time video. A recorder's main stream (2560x1440, H.265) costs far more to decode than one computer can do for many cameras. LIVE_SUBSTREAM (off by default, because it LOWERS the
    # detail recognition sees; see the permanent rule that recognition is never traded for smoothness) would open the recorder's SUB stream (subtype=1) except for the cameras in LIVE_MAIN_STREAM_CAMERAS.
    # Only the address used to OPEN the stream changes: the saved camera address, login and mapping are never touched.
    live_substream: bool = field(default_factory=lambda: os.getenv("LIVE_SUBSTREAM", "false").lower() == "true")  # OFF unless chosen: the reduced stream lowers recognition detail
    live_substream_index: int = field(default_factory=lambda: int(_f("LIVE_SUBSTREAM_INDEX", 1)))
    live_main_stream_cameras: str = field(default_factory=lambda: os.getenv("LIVE_MAIN_STREAM_CAMERAS", ""))  # camera codes, comma separated, that keep the main stream (e.g. CAM-01,CAM-02)
    live_max_lag_s: float = field(default_factory=lambda: _f("LIVE_MAX_LAG_S", 4))  # a stream this far behind real time is reopened, which drops the backlog
    live_lag_reopen_min_s: float = field(default_factory=lambda: _f("LIVE_LAG_REOPEN_MIN_S", 60))  # at most one such reopen per camera in this time (a recorder locks an account that logs in too often)
    # Hardware video decoding (the graphics chip does the decoding, the pictures are identical): off | any | d3d11. If the chip cannot open a stream, the stream is opened in software
    # as before and hardware is not tried again for LIVE_HW_RETRY_S.
    live_low_latency: bool = field(default_factory=lambda: os.getenv("LIVE_LOW_LATENCY", "false").lower() == "true")  # OFF: with these decoder options (fflags nobuffer, low_delay, max_delay) the decoder opened TWO RTSP sessions per camera
    live_hw_decode: str = field(default_factory=lambda: os.getenv("LIVE_HW_DECODE", "off").strip().lower())
    live_hw_retry_s: float = field(default_factory=lambda: _f("LIVE_HW_RETRY_S", 300))
    live_workers_enabled: bool = field(default_factory=lambda: os.getenv("LIVE_WORKERS_ENABLED", "true").lower() == "true")
    evidence_enabled: bool = field(default_factory=lambda: os.getenv("EVIDENCE_FRAMES_ENABLED", "true").lower() == "true")
    # Snapshots of faces that were NOT matched to a registered person are not kept unless an administrator turns this on.
    evidence_unknown_faces: bool = field(default_factory=lambda: os.getenv("EVIDENCE_UNKNOWN_FACES", "false").lower() == "true")
    display_language: str = field(default_factory=lambda: os.getenv("DISPLAY_LANGUAGE", "so").strip().lower() if os.getenv("DISPLAY_LANGUAGE", "so").strip().lower() in ("so", "en") else "so")
    store_reference_photos: bool = field(default_factory=lambda: os.getenv("STORE_REFERENCE_PHOTOS", "true").lower() == "true")
    registry_expired_purge_days: int = field(default_factory=lambda: int(_f("REGISTRY_EXPIRED_PURGE_DAYS", 30)))
    # Uploaded photos. File size: MAX_UPLOAD_MB (default 20). Dimensions are read from the header BEFORE any pixel is decoded and refused when the picture would
    # need more than MAX_IMAGE_MEGAPIXELS (decompression-bomb guard) or is longer than MAX_IMAGE_PX on a side. A valid photo is then decoded with bounded memory
    # (JPEGs at 1/2, 1/4 or 1/8 size when much larger than needed) and shrunk so its long side is at most ENROLL_MAX_SIDE; the upright result is what is analysed.
    max_upload_mb: int = field(default_factory=lambda: max(1, int(_f("MAX_UPLOAD_MB", 20))))
    min_image_px: int = field(default_factory=lambda: int(_f("MIN_IMAGE_PX", 200)))
    max_image_px: int = field(default_factory=lambda: int(_f("MAX_IMAGE_PX", 16384)))
    max_image_megapixels: float = field(default_factory=lambda: _f("MAX_IMAGE_MEGAPIXELS", 50))
    enroll_max_side: int = field(default_factory=lambda: int(_f("ENROLL_MAX_SIDE", 4096)))
    enroll_try_rotations: bool = field(default_factory=lambda: os.getenv("ENROLL_TRY_ROTATIONS", "true").lower() == "true")  # try 90/180/270 degrees when no face is found
    max_photos_per_student: int = field(default_factory=lambda: int(_f("MAX_PHOTOS_PER_STUDENT", 10)))
    health_window_hours: float = field(default_factory=lambda: _f("HEALTH_WINDOW_HOURS", 24))
    health_stale_seconds: float = field(default_factory=lambda: _f("HEALTH_STALE_SECONDS", 20))
    # Camera health incident engine (observe-only: it records incidents and sends nothing). OFF unless HEALTH_INCIDENTS_ENABLED=true is set on purpose
    # (nothing starts on a restart by itself). All times are seconds.
    incidents_enabled: bool = field(default_factory=lambda: os.getenv("HEALTH_INCIDENTS_ENABLED", "false").strip().lower() == "true")
    incident_poll_s: float = field(default_factory=lambda: _f("HEALTH_INCIDENT_POLL_S", 5))
    incident_warmup_s: float = field(default_factory=lambda: _f("HEALTH_INCIDENT_WARMUP_S", 60))        # after a start nothing is judged yet: workers are still connecting
    incident_down_grace_s: float = field(default_factory=lambda: _f("HEALTH_DOWN_GRACE_S", 30))         # down this long without a break before an incident opens
    incident_recover_stable_s: float = field(default_factory=lambda: _f("HEALTH_RECOVER_STABLE_S", 20)) # healthy this long before it counts as recovered
    incident_close_hold_s: float = field(default_factory=lambda: _f("HEALTH_CLOSE_HOLD_S", 120))        # recovered and still healthy this long before it is closed
    incident_flap_count: int = field(default_factory=lambda: int(_f("HEALTH_FLAP_COUNT", 3)))           # this many reconnects ...
    incident_flap_window_s: float = field(default_factory=lambda: _f("HEALTH_FLAP_WINDOW_S", 600))      # ... within this window = unstable
    incident_nvr_check_s: float = field(default_factory=lambda: _f("HEALTH_NVR_CHECK_S", 30))           # recorder reachability check (a TCP connect, no login)
    incident_nvr_down_grace_s: float = field(default_factory=lambda: _f("HEALTH_NVR_DOWN_GRACE_S", 90))
    # Live recorder status (recorder_monitor.py, approved 2026-11-06): a TCP probe of each enabled recorder, no login, results in memory only.
    recorder_probe_interval_s: float = field(default_factory=lambda: _f("RECORDER_PROBE_INTERVAL_S", 60))
    recorder_probe_timeout_s: float = field(default_factory=lambda: _f("RECORDER_PROBE_TIMEOUT_S", 3))
    recorder_down_after: int = field(default_factory=lambda: int(_f("RECORDER_DOWN_AFTER", 2)))      # consecutive failed checks before "unreachable"
    recorder_stale_after_s: float = field(default_factory=lambda: _f("RECORDER_STALE_AFTER_S", 180))  # older than this = "unknown"
    # A camera incident is attributed to a recorder outage only if it opened no earlier than this long before the recorder incident: a camera that was already down for its
    # own reasons long before the recorder failed stays an independent incident.
    incident_correlation_window_s: float = field(default_factory=lambda: _f("HEALTH_CORRELATION_WINDOW_S", 180))
    # Incident SMS (Phases 2a/2b-1). Every variable here starts with INCIDENT_SMS_ and is separate from SMS_PROVIDER / TWILIO_*, which belong to the identity-alert path only.
    # INCIDENT_SMS_MODE: off (default) | dry_run | live_test | live. dry_run plans, queues, limits and records messages but sends NOTHING. live_test and live can send only if
    # EVERY requirement is met (see smsprovider.evaluate); otherwise the effective mode falls back to dry_run. There is no real provider in this version, so they cannot send.
    sms_incidents_mode: str = field(default_factory=lambda: os.getenv("INCIDENT_SMS_MODE", "off").strip().lower())
    incident_sms_provider: str = field(default_factory=lambda: os.getenv("INCIDENT_SMS_PROVIDER", "").strip().lower())
    incident_sms_test_number: str = field(default_factory=lambda: os.getenv("INCIDENT_SMS_TEST_NUMBER", "").strip())      # live_test: exactly ONE number
    incident_sms_live_confirm: str = field(default_factory=lambda: os.getenv("INCIDENT_SMS_LIVE_CONFIRM", "").strip())    # live: the second key
    incident_sms_org_id: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_ORG_ID", 0)))                         # the one organisation the credentials belong to
    incident_sms_test_max_per_day: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_TEST_MAX_PER_DAY", 10)))
    incident_sms_call_timeout_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_CALL_TIMEOUT_S", 20))             # hard deadline around every provider call
    incident_sms_breaker_failures: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_BREAKER_FAILURES", 5)))      # consecutive provider failures that pause sending
    incident_sms_receipt_timeout_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_RECEIPT_TIMEOUT_S", 86400))   # no delivery report after this long = "no receipt"
    incident_sms_status_delays_s: tuple = field(default_factory=lambda: (30.0, 60.0, 120.0, 300.0, 600.0))               # waits between delivery-status checks (the last repeats)
    sms_hold_max_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_HOLD_MAX_S", 150))                      # a camera message on a suspect recorder waits at most this long
    sms_escalate_after_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_ESCALATE_AFTER_S", 900))          # the Senior Officer is told once when an incident is still open after this long
    sms_max_per_recipient_hour: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_MAX_PER_RECIPIENT_HOUR", 6)))
    sms_max_per_hour: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_MAX_PER_HOUR", 30)))                # per organisation
    sms_max_per_day: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_MAX_PER_DAY", 100)))                 # per organisation
    sms_rate_limit_expiry_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_RATE_LIMIT_EXPIRY_S", 7200))   # a message still blocked by a limit this long after planning is dropped
    sms_max_attempts: int = field(default_factory=lambda: int(_f("INCIDENT_SMS_MAX_ATTEMPTS", 4)))                 # attempts in all (the first one included)
    sms_retry_delays_s: tuple = field(default_factory=lambda: (30.0, 120.0, 600.0))                                # waits before the 2nd, 3rd, 4th attempt
    sms_poll_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_POLL_S", 5))
    sms_unconfirmed_after_s: float = field(default_factory=lambda: _f("INCIDENT_SMS_UNCONFIRMED_AFTER_S", 600))    # a message still "sending" this long (and not in flight) is marked unconfirmed, never re-sent
    # Unidentified faces: kept as a minimal operational event only; no alert, no notification, no suspicion label.
    unknown_face_alerts: bool = field(default_factory=lambda: os.getenv("UNKNOWN_FACE_ALERTS", "false").lower() == "true")
    unknown_event_retention_days: int = field(default_factory=lambda: int(_f("UNKNOWN_EVENT_RETENTION_DAYS", 7)))
    # Investigation notifications and evidence access need a legal approval that is NOT given: until INVESTIGATION_LEGAL_APPROVED=true the API refuses to switch those
    # officer permissions on and the recipient lookup returns nobody for them. This is a switch for the institution's decision, not a convenience flag.
    investigation_legal_approval: bool = field(default_factory=lambda: os.getenv("INVESTIGATION_LEGAL_APPROVED", "false").lower() == "true")
    # SMS (optional). Nothing is sent unless fully configured; delivery is always reported truthfully.
    sms_provider: str = field(default_factory=lambda: os.getenv("SMS_PROVIDER", "").strip().lower())
    twilio_account_sid: str = field(default_factory=lambda: os.getenv("TWILIO_ACCOUNT_SID", "").strip())
    twilio_auth_token: str = field(default_factory=lambda: os.getenv("TWILIO_AUTH_TOKEN", "").strip())
    twilio_from: str = field(default_factory=lambda: os.getenv("TWILIO_FROM_NUMBER", "").strip())
    notify_include_name: bool = field(default_factory=lambda: os.getenv("NOTIFY_INCLUDE_NAME", "true").lower() == "true")
    # Recognition-alert routing to camera-group officers (alert_router.py, Phase A, approved 2026-11-06). OFF by default. Only "off" and "dry_run" exist: a dry run records who WOULD be
    # told and sends nothing; there is no live mode (live delivery waits for legal review and a separate approval), so any other value means off.
    alert_routing_mode: str = field(default_factory=lambda: os.getenv("ALERT_ROUTING_MODE", "off").strip().lower())
    alert_legacy_policy: str = field(default_factory=lambda: os.getenv("ALERT_LEGACY_POLICY", "legacy_only").strip().lower())  # only legacy_only is implemented: the existing recipients are untouched
    # Escalation (Phase C, NOT implemented in Phase A): approved starting values, disabled until a separate approval.
    alert_escalation_enabled: bool = field(default_factory=lambda: os.getenv("ALERT_ESCALATION_ENABLED", "false").strip().lower() == "true")
    alert_escalate_leader_s: float = field(default_factory=lambda: _f("ALERT_ESCALATE_LEADER_S", 300))
    alert_escalate_senior_s: float = field(default_factory=lambda: _f("ALERT_ESCALATE_SENIOR_S", 900))
    # Email alerts through Gmail SMTP. Read from the environment only; never stored, logged or returned by the API.
    # GMAIL_APP_PASSWORD is a 16-character Google "app password" (not the account password); spaces are ignored.
    gmail_address: str = field(default_factory=lambda: os.getenv("GMAIL_ADDRESS", "").strip())
    gmail_app_password: str = field(default_factory=lambda: "".join(os.getenv("GMAIL_APP_PASSWORD", "").split()))
    alert_recipient_email: str = field(default_factory=lambda: os.getenv("ALERT_RECIPIENT_EMAIL", "").strip())
    # Gmail API over HTTPS (port 443): used instead of SMTP when security software blocks Gmail's mail ports. The OAuth client
    # comes from Google Cloud (Desktop app); the refresh token is created once by scripts/gmail_authorize.py and stored ENCRYPTED
    # with the app's key in GMAIL_TOKEN_FILE. EMAIL_TRANSPORT: auto (Gmail API once authorised, else SMTP) | gmail_api | smtp.
    email_transport: str = field(default_factory=lambda: os.getenv("EMAIL_TRANSPORT", "auto").strip().lower() or "auto")
    gmail_oauth_client_id: str = field(default_factory=lambda: os.getenv("GMAIL_OAUTH_CLIENT_ID", "").strip())
    gmail_oauth_client_secret: str = field(default_factory=lambda: os.getenv("GMAIL_OAUTH_CLIENT_SECRET", "").strip())
    gmail_token_file: Path = field(default_factory=lambda: Path(os.getenv("GMAIL_TOKEN_FILE") or BACKEND / "secrets" / "gmail_token.enc"))
    # Video Investigation (recorded CCTV analysed on THIS computer only). During development, videos are kept in the shared
    # project workspace (investigation_videos/, next to backend/ and NOT in the database folder) so they can be reached from
    # every computer that syncs it. They are never moved elsewhere automatically. Set INVESTIGATION_DIR to use another folder,
    # and INVESTIGATION_REQUIRE_LOCAL=true to refuse any cloud-synced folder (recommended for real school footage).
    # Extracted frames and face images are never written to disk.
    # Times inside a recorder's RTSP playback address: "local" = the recorder's own clock, "utc". Not confirmed on a real recorder: change here if playback starts at the wrong time.
    nvr_playback_rtsp_time: str = field(default_factory=lambda: os.getenv("NVR_PLAYBACK_RTSP_TIME", "local").strip().lower())
    playback_max_sessions: int = field(default_factory=lambda: int(_f("PLAYBACK_MAX_SESSIONS", 6)))  # recorders limit how many streams they serve at once
    playback_idle_s: float = field(default_factory=lambda: _f("PLAYBACK_IDLE_SECONDS", 20))  # a player nobody polls is closed after this long
    # --- automatic recording discovery (app/recording_scan.py). A recorder is only scanned when its own switch (scan_enabled) is on. ---
    recording_scan_enabled: bool = field(default_factory=lambda: os.getenv("RECORDING_SCAN_ENABLED", "true").lower() == "true")  # master switch for the scanner thread
    recording_scan_interval_s: float = field(default_factory=lambda: _f("RECORDING_SCAN_INTERVAL_S", 600))  # how often today is re-read
    recording_backfill_days: int = field(default_factory=lambda: int(_f("RECORDING_BACKFILL_DAYS", 30)))   # first scan reaches back this far
    recording_scan_gap_s: float = field(default_factory=lambda: _f("RECORDING_SCAN_GAP_S", 20))            # pause between two day-searches of one recorder (request budget)
    recording_manual_scan_gap_s: float = field(default_factory=lambda: _f("RECORDING_MANUAL_SCAN_GAP_S", 30))  # the Refresh button is accepted at most this often per recorder
    recorder_timezone: str = field(default_factory=lambda: os.getenv("RECORDER_TIMEZONE", "").strip())  # the recorders' own clock zone; blank = the display zone
    investigation_dir: Path = field(default_factory=lambda: Path(os.getenv("INVESTIGATION_DIR") or (ROOT / "investigation_videos")))
    video_require_local: bool = field(default_factory=lambda: os.getenv("INVESTIGATION_REQUIRE_LOCAL", "false").lower() == "true")
    # The shared SQLite file may be synced to several computers; only ONE server may use it at a time (see serverlock.py).
    server_lock_enabled: bool = field(default_factory=lambda: os.getenv("SERVER_LOCK", "true").lower() == "true")
    server_lock_stale_s: float = field(default_factory=lambda: _f("SERVER_LOCK_STALE_SECONDS", 300))  # generous: syncing is slow
    server_lock_force: bool = field(default_factory=lambda: os.getenv("SERVER_LOCK_FORCE", "false").lower() == "true")
    video_max_bytes: int = field(default_factory=lambda: int(_f("VIDEO_MAX_BYTES", 2 * 1024 ** 3)))
    video_max_seconds: float = field(default_factory=lambda: _f("VIDEO_MAX_SECONDS", 604800))  # 168 hours (7 days)
    video_default_interval: float = field(default_factory=lambda: _f("VIDEO_SAMPLE_INTERVAL", 0.5))
    # Long recordings: how much work one job may ask for, and how the machine is protected while it runs.
    video_import_max_bytes: int = field(default_factory=lambda: int(_f("VIDEO_IMPORT_MAX_BYTES", 2 * 1024 ** 4)))  # a file placed in the inbox: no HTTP upload involved
    video_max_samples: int = field(default_factory=lambda: int(_f("VIDEO_MAX_SAMPLES", 2_000_000)))  # frames one job may analyse (duration / interval)
    video_min_free_bytes: int = field(default_factory=lambda: int(_f("VIDEO_MIN_FREE_BYTES", 5 * 1024 ** 3)))  # free disk space that must remain
    video_checkpoint_s: float = field(default_factory=lambda: _f("VIDEO_CHECKPOINT_SECONDS", 30))  # how often a running analysis saves its position
    video_resume_attempts: int = field(default_factory=lambda: int(_f("VIDEO_RESUME_ATTEMPTS", 3)))  # automatic resumes after a crash, per job
    video_auto_resume: bool = field(default_factory=lambda: os.getenv("VIDEO_AUTO_RESUME", "true").lower() == "true")  # resume interrupted jobs at server start
    video_est_ms_per_sample: float = field(default_factory=lambda: _f("VIDEO_EST_MS_PER_SAMPLE", 60))  # for the estimate shown before a job has a measured speed
    video_max_active: int = field(default_factory=lambda: int(_f("VIDEO_MAX_ACTIVE_JOBS", 4)))  # one running + the rest waiting
    video_duty: float = field(default_factory=lambda: min(1.0, max(0.1, _f("VIDEO_ANALYSIS_DUTY", 0.5))))  # share of time spent analysing
    video_retention_days: int = field(default_factory=lambda: int(_f("VIDEO_RETENTION_DAYS", 14)))  # videos; findings follow EVENT_RETENTION_DAYS
    video_restrict_acl: bool = field(default_factory=lambda: os.getenv("INVESTIGATION_RESTRICT_ACL", "true").lower() == "true")
    video_jobs_enabled: bool = field(default_factory=lambda: os.getenv("VIDEO_JOBS_ENABLED", "true").lower() == "true")
    # Safe recognition diagnostics in the server log: counts, reasons and similarity scores only.
    recognition_diagnostics: bool = field(default_factory=lambda: os.getenv("RECOGNITION_DIAGNOSTICS", "true").lower() == "true")
    # IANA zone used to DISPLAY times (e.g. Africa/Mogadishu). Stored timestamps are always UTC and shown with their zone.
    display_timezone: str = field(default_factory=lambda: os.getenv("DISPLAY_TIMEZONE", "Africa/Mogadishu").strip() or "Africa/Mogadishu")
    # A live match must be seen in this many CONSECUTIVE frames before an event/alert is raised (1 = every match counts at once).
    # Applies to live camera frames only; a manual single-photo test is never delayed.
    match_confirm_frames: int = field(default_factory=lambda: max(1, int(_f("MATCH_CONFIRM_FRAMES", 2))))
    anthropic_api_key: str = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", "").strip())
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"))
    cookie_secure: bool = field(default_factory=lambda: os.getenv("COOKIE_SECURE", "false").lower() == "true")

    @property
    def ai_configured(self) -> bool:
        key = self.anthropic_api_key
        return bool(key) and not key.lower().startswith(("your-", "sk-ant-xxx", "placeholder"))

    # -- safe representation: a secret never appears in repr(), str(), a log line or an error message built from the settings
    _SECRET_PARTS = ("password", "token", "secret", "api_key", "encryption_key", "live_confirm", "twilio_account_sid")

    def safe_dict(self) -> dict:
        """Every setting, with the value of anything secret replaced by *** (use this, never dataclasses.asdict, to show or log settings)."""
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            out[f.name] = ("***" if v else "") if any(part in f.name for part in self._SECRET_PARTS) else v
        return out

    def __repr__(self) -> str:
        return "Settings(" + ", ".join(f"{k}={v!r}" for k, v in self.safe_dict().items()) + ")"

    __str__ = __repr__


settings = Settings()
