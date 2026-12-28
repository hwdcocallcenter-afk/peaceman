"""SQLAlchemy models, session handling and fictional seed data."""
from datetime import datetime, timedelta, timezone
from typing import Iterator, Optional

from sqlalchemy import (CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, create_engine, event, text,
                        func, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker, validates

from .config import settings


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite has no tz support); serialised with a trailing Z."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class TenantMixin:
    """Marks a tenant-owned table. Every select/update/delete on it is scoped to the session's organization and every
    insert is stamped with it (app/tenancy.py); on Postgres, row-level security repeats the rule in the database."""
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)


class Branch(TenantMixin, Base):
    __tablename__ = "branches"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    city: Mapped[str] = mapped_column(String(80), default="")
    active: Mapped[bool] = mapped_column(default=True)


class Student(TenantMixin, Base):
    __tablename__ = "students"
    __table_args__ = (UniqueConstraint("organization_id", "student_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    student_code: Mapped[str] = mapped_column(String(32))
    full_name: Mapped[str] = mapped_column(String(120))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | inactive
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- registry: why/under what authority this person is monitored ---
    monitoring_reason: Mapped[str] = mapped_column(Text, default="")
    authorization_ref: Mapped[str] = mapped_column(String(120), default="")
    review_status: Mapped[str] = mapped_column(String(16), default="approved")  # pending | approved | rejected
    valid_from: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    applicable_branch_ids: Mapped[str] = mapped_column(String(120), default="")  # csv; empty = all sites
    # Optional label set by an administrator: the district the person is registered in. Never inferred.
    registered_district: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    # --- consent record: a person is only matched while consent is 'granted' ---
    consent_status: Mapped[str] = mapped_column(String(16), default="unrecorded")  # unrecorded | granted | withdrawn
    consent_recorded_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    consent_recorded_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    branch: Mapped[Branch] = relationship()
    templates: Mapped[list["FaceTemplate"]] = relationship(cascade="all, delete-orphan", back_populates="student")
    photos: Mapped[list["ReferencePhoto"]] = relationship(cascade="all, delete-orphan")
    rules: Mapped[list["WatchRule"]] = relationship(cascade="all, delete-orphan")


class FaceTemplate(TenantMixin, Base):
    """A face embedding (biometric template), Fernet-encrypted. Never logged or sent to any external service."""
    __tablename__ = "face_templates"
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"))
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # encrypt(float32[128], L2-normalised)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    student: Mapped[Student] = relationship(back_populates="templates")


class ReferencePhoto(TenantMixin, Base):
    """Enrollment reference photo, Fernet-encrypted JPEG."""
    __tablename__ = "reference_photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"))
    image: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CameraHealth(TenantMixin, Base):
    """Last observed health facts per camera, written by the camera workers / webcam heartbeats (never synthesised)."""
    __tablename__ = "camera_health"
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True)
    last_frame_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_connected_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_disconnected_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)  # consecutive failed (re)connect attempts now
    total_failures: Mapped[int] = mapped_column(Integer, default=0)
    total_reconnects: Mapped[int] = mapped_column(Integer, default=0)  # successful recoveries after a loss


class CameraHealthBucket(TenantMixin, Base):
    """Hourly observed/up seconds, used for uptime. Only time the monitor actually observed is counted."""
    __tablename__ = "camera_health_buckets"
    id: Mapped[int] = mapped_column(primary_key=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"), index=True)
    hour_start: Mapped[datetime] = mapped_column(DateTime)
    observed_s: Mapped[float] = mapped_column(Float, default=0.0)
    up_s: Mapped[float] = mapped_column(Float, default=0.0)


class AuditLog(TenantMixin, Base):
    """Who did what. Never contains images, embeddings or note text. organization_id is NULL only for platform-level
    entries (e.g. a login attempt that matched no account); tenants never see those."""
    __tablename__ = "audit_log"
    organization_id: Mapped[Optional[int]] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"),
                                                           index=True, nullable=True)
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16), default="")
    action: Mapped[str] = mapped_column(String(200))
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")


class WatchRule(TenantMixin, Base):
    """Person-specific alert rule configured by an administrator."""
    __tablename__ = "watch_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16))  # cross_site | watch_site
    branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id"), nullable=True)  # watch_site: site
    camera_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cameras.id"), nullable=True)  # only this camera
    exempt_branch_ids: Mapped[str] = mapped_column(String(120), default="")  # cross_site exceptions (csv)
    priority: Mapped[str] = mapped_column(String(8), default="normal")  # normal | high
    enabled: Mapped[bool] = mapped_column(default=True)
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class Camera(TenantMixin, Base):
    __tablename__ = "cameras"
    __table_args__ = (UniqueConstraint("organization_id", "code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(80))
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    source_type: Mapped[str] = mapped_column(String(16))  # simulated | video_file | ip | webcam
    status: Mapped[str] = mapped_column(String(16), default="demo")  # online | offline | demo
    source_url_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # encrypted; never sent to clients
    # Configured location label (e.g. a Mogadishu district). A label only: not verified, and never an authorisation.
    district: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    # An administrator's explicit confirmation that `district` is the real district of this camera. Never set automatically (the seeded default
    # labels are guesses); any change of `district` clears it. The spoken alert uses the district only while it is confirmed.
    district_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    district_verified_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    branch: Mapped[Branch] = relationship()


class NvrDevice(TenantMixin, Base):
    """A recorder registered once: its address and login are entered here and reused for discovering and streaming its channels. The password is
    stored encrypted (password_enc) and never sent to a browser, a log or an audit entry. channels_json is the result of the last discovery."""
    __tablename__ = "nvr_devices"
    __table_args__ = (UniqueConstraint("organization_id", "host", "port"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    vendor: Mapped[str] = mapped_column(String(16), default="dahua")
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(default=554)          # RTSP
    http_port: Mapped[int] = mapped_column(default=80)      # the device's web API (channel list and states)
    username: Mapped[str] = mapped_column(String(100))
    password_enc: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(default=True)     # "disconnected" devices are not checked or discovered
    status: Mapped[str] = mapped_column(String(16), default="unknown")  # unknown | online | login_refused | unreachable | error | disabled
    status_message: Mapped[str] = mapped_column(String(300), default="")
    channel_count: Mapped[Optional[int]] = mapped_column(nullable=True)  # as reported by the device; None until known
    channels_json: Mapped[str] = mapped_column(Text, default="[]")
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    scan_enabled: Mapped[bool] = mapped_column(default=False)  # automatic recording discovery (R-01): off until verified on the real recorder


class RecordingIndex(TenantMixin, Base):
    """What a recorder says it holds, as recorded stretches (metadata only: no video is ever copied). One row = one merged stretch of one channel inside one
    recorder-local day (a stretch that crosses midnight is cut at midnight, so a day can be replaced on its own). Rebuilt by app/recording_scan.py."""
    __tablename__ = "recording_index"
    __table_args__ = (Index("ix_recording_index_lookup", "nvr_id", "channel", "day"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    nvr_id: Mapped[int] = mapped_column(ForeignKey("nvr_devices.id", ondelete="CASCADE"))
    channel: Mapped[int] = mapped_column(Integer)
    start_at: Mapped[datetime] = mapped_column(DateTime)   # UTC
    end_at: Mapped[datetime] = mapped_column(DateTime)     # UTC
    kind: Mapped[str] = mapped_column(String(12), default="continuous")  # continuous | motion | alarm | unknown
    size_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    day: Mapped[str] = mapped_column(String(10))           # YYYY-MM-DD on the recorder's clock
    scanned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RecordingScanState(TenantMixin, Base):
    """How far the index of one recorder channel can be trusted: what was scanned, when, and the honest reason when it could not be."""
    __tablename__ = "recording_scan_state"
    __table_args__ = (UniqueConstraint("nvr_id", "channel"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    nvr_id: Mapped[int] = mapped_column(ForeignKey("nvr_devices.id", ondelete="CASCADE"))
    channel: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="never_scanned")  # ok | unreachable | login_refused | unsupported_api | channel_empty | error
    message: Mapped[str] = mapped_column(String(300), default="")
    covered_from: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # UTC start of the oldest scanned recorder-local day
    covered_to: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)    # UTC moment the newest scan finished
    last_scan_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_ok_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    partial_days: Mapped[str] = mapped_column(String(400), default="")  # comma-separated days whose listing was still capped after splitting
    clock_offset_s: Mapped[Optional[int]] = mapped_column(nullable=True)  # recorder clock minus server clock


class RecordingExport(TenantMixin, Base):
    """One clip exported from a recorder: who asked, when, which recorder/channel/period (UTC), and the SHA-256 of the file as stored, so the copy
    can later be shown to be unchanged. nvr_name is a snapshot, so the history survives the recorder being renamed or removed. Failed attempts
    are kept too: an attempt is part of the record."""
    __tablename__ = "recording_exports"
    id: Mapped[int] = mapped_column(primary_key=True)
    nvr_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    nvr_name: Mapped[str] = mapped_column(String(80), default="")
    channel: Mapped[int] = mapped_column(Integer)
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    requested_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(12), default="done")   # done | failed
    message: Mapped[str] = mapped_column(String(300), default="")
    stored_name: Mapped[str] = mapped_column(String(80), default="")
    extension: Mapped[str] = mapped_column(String(8), default="")
    size_bytes: Mapped[Optional[int]] = mapped_column(nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    browser_playable: Mapped[bool] = mapped_column(default=False)


class Event(TenantMixin, Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id"))
    observed_branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))
    student_id: Mapped[Optional[int]] = mapped_column(ForeignKey("students.id", ondelete="SET NULL"), nullable=True)
    registered_branch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("branches.id"), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16))  # normal | cross_branch | rule_match | unrecognized | technical
    rule_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    priority: Mapped[str] = mapped_column(String(8), default="normal")
    evidence: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)  # encrypted JPEG snapshot of the camera frame
    evidence_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # when the frame was captured (UTC)
    evidence_source: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # live | demo | manual
    evidence_reason: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # why there is no snapshot
    similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    input_source: Mapped[str] = mapped_column(String(16), default="live")  # live | lab-test | sample
    detail: Mapped[str] = mapped_column(Text, default="")
    camera: Mapped[Camera] = relationship()
    student: Mapped[Optional[Student]] = relationship()
    observed_branch: Mapped[Branch] = relationship(foreign_keys=[observed_branch_id])
    registered_branch: Mapped[Optional[Branch]] = relationship(foreign_keys=[registered_branch_id])


class Alert(TenantMixin, Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # cross_branch | rule_match | unrecognized
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # pending | acknowledged | reviewed | confirmed | dismissed | escalated | resolved
    reviewer: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    event: Mapped[Event] = relationship()


# --- Multi-organization foundations (Stage 1): created but NOT used by any route yet (see docs/CLOUD_ARCHITECTURE.md) ---
class NotificationRecipient(TenantMixin, Base):
    """Who is told about identity-match alerts. The destination (phone number) is encrypted at rest."""
    __tablename__ = "notification_recipients"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    channel: Mapped[str] = mapped_column(String(16), default="sms")
    destination_enc: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(default=True)
    branch_ids: Mapped[str] = mapped_column(String(120), default="")  # csv; empty = alerts from every site
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotificationLog(TenantMixin, Base):
    """Truthful delivery record: sent / failed / unavailable (channel not configured) / skipped. An email is claimed with
    status "sending" before it is sent; the unique index below lets only one sender ever claim a given alert."""
    __tablename__ = "notification_log"
    __table_args__ = (Index("uq_notification_email_once", "alert_id", unique=True,
                            sqlite_where=text("channel = 'email'"), postgresql_where=text("channel = 'email'")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    recipient_id: Mapped[Optional[int]] = mapped_column(ForeignKey("notification_recipients.id", ondelete="SET NULL"), nullable=True)
    recipient_name: Mapped[str] = mapped_column(String(120), default="")
    channel: Mapped[str] = mapped_column(String(16), default="sms")
    status: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str] = mapped_column(String(300), default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class VideoJob(TenantMixin, Base):
    """A recorded video uploaded for investigation. Deliberately NOT an Event or Alert: analysing history never raises alerts,
    emails or SMS. Holds text only (names, times, counts); the video itself is a file outside the project and outside any
    cloud-synced folder, and no frame, face image or embedding is ever stored."""
    __tablename__ = "video_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64))
    original_name: Mapped[str] = mapped_column(String(120))  # display only; the stored file has a random name
    stored_name: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"))  # the site the footage is from ("authorised at this site")
    purpose: Mapped[str] = mapped_column(String(200))
    recorded_start: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # as ENTERED by the uploader (UTC); unverified
    interval_s: Mapped[float] = mapped_column(Float, default=0.5)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    # queued | running | done | failed | cancelled | interrupted
    progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    fps: Mapped[float] = mapped_column(Float, default=0.0)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    frames_done: Mapped[int] = mapped_column(Integer, default=0)
    faces_seen: Mapped[int] = mapped_column(Integer, default=0)
    brief_ignored: Mapped[int] = mapped_column(Integer, default=0)  # one-frame detections too brief to report
    error: Mapped[str] = mapped_column(String(300), default="")
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    hold: Mapped[bool] = mapped_column(default=False)  # legal hold: automatic deletion is blocked
    video_deleted: Mapped[bool] = mapped_column(default=False)
    video_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    codec: Mapped[str] = mapped_column(String(12), default="")  # the video's codec as read by the decoder (e.g. h264, hevc): explains playback problems
    # Creating missing face boxes and thumbnails for an ALREADY finished analysis. It reads the original video again but never changes
    # the findings themselves (identity, times, scores, reviews); the job's own status stays "done".
    thumbs_state: Mapped[str] = mapped_column(String(10), default="")  # "" | queued | running | failed
    thumbs_note: Mapped[str] = mapped_column(String(300), default="")
    thumbs_progress: Mapped[float] = mapped_column(Float, default=0.0)
    # Long recordings: the analysis saves its position so an interruption never means starting again.
    resume_frame: Mapped[int] = mapped_column(Integer, default=0)  # last frame of the newest checkpoint (0 = none)
    resumed: Mapped[int] = mapped_column(Integer, default=0)  # how many times it was resumed after an interruption
    checkpoint_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    scope: Mapped[str] = mapped_column(String(10), default="all")  # all | registered: whether unknown/uncertain faces are stored
    unknown_seen: Mapped[int] = mapped_column(Integer, default=0)  # faces seen but not stored (scope=registered)
    uncertain_seen: Mapped[int] = mapped_column(Integer, default=0)
    speed_fps: Mapped[float] = mapped_column(Float, default=0.0)  # measured analysed frames per second (wall clock), for the estimate
    source: Mapped[str] = mapped_column(String(8), default="upload")  # upload | import (a file placed in the inbox folder)
    findings: Mapped[list["VideoFinding"]] = relationship(cascade="all, delete-orphan", order_by="VideoFinding.start_s")
    branch: Mapped[Branch] = relationship()


class VideoFinding(TenantMixin, Base):
    """One face followed through a video. Always a provisional model finding until a person has reviewed it."""
    __tablename__ = "video_findings"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("video_jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # confirmed | uncertain | unknown
    student_id: Mapped[Optional[int]] = mapped_column(ForeignKey("students.id", ondelete="SET NULL"), nullable=True)  # confirmed only
    start_s: Mapped[float] = mapped_column(Float)
    end_s: Mapped[float] = mapped_column(Float)
    frames: Mapped[int] = mapped_column(Integer, default=0)  # frames in which this face was detected
    usable_frames: Mapped[int] = mapped_column(Integer, default=0)  # of those, frames good enough to compare
    matched_frames: Mapped[int] = mapped_column(Integer, default=0)  # frames agreeing on the confirmed person
    best_similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # confirmed only
    note: Mapped[str] = mapped_column(String(200), default="")  # why uncertain / what limited the evidence (fixed wording)
    review_status: Mapped[str] = mapped_column(String(12), default="unreviewed")  # unreviewed | confirmed | rejected
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    review_reason: Mapped[str] = mapped_column(String(300), default="")
    boxes: Mapped[str] = mapped_column(Text, default="")  # JSON [[t, x, y, w, h], ...]: where the face was, as fractions of the frame (no pixels)
    has_thumb: Mapped[bool] = mapped_column(default=False)  # an encrypted face thumbnail file exists in the investigation folder
    student: Mapped[Optional[Student]] = relationship()


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("organization_id", "email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[Optional[int]] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True)
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # Argon2id in a later stage
    status: Mapped[str] = mapped_column(String(16), default="active")
    mfa_secret_enc: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)  # Fernet-encrypted TOTP secret
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # --- authentication state (Stage 2 step 2) ---
    source: Mapped[str] = mapped_column(String(16), default="local")  # env = bootstrapped from ADMIN_*/REVIEWER_* settings
    mfa_enabled: Mapped[bool] = mapped_column(default=False)
    mfa_last_step: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # newest accepted TOTP time step (replay guard)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AuthSession(Base):
    """Server-side session or short-lived MFA challenge. Only the SHA-256 of the cookie token is stored."""
    __tablename__ = "auth_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="session")  # session | mfa_challenge
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)  # absolute
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # failed MFA attempts on a challenge
    ip: Mapped[str] = mapped_column(String(64), default="")


class RateLimit(Base):
    """Fixed-window counters, updated with one atomic upsert so concurrent processes cannot undercount."""
    __tablename__ = "rate_limits"
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    window_start: Mapped[float] = mapped_column(Float)
    count: Mapped[int] = mapped_column(Integer, default=0)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "organization_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # org_admin | site_admin | reviewer | viewer
    site_scope: Mapped[str] = mapped_column(String(120), default="")  # csv of branch ids; empty = all sites
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --- Camera groups and officers (Phase 1A). Organisation of cameras and of the people responsible for them; nothing here sends a message.
def group_name_key(name: str) -> str:
    """The form two group names are compared in: spaces collapsed, case folded ("Main  Gate" and "main gate" are the same group)."""
    return " ".join((name or "").split()).casefold()


class CameraGroup(TenantMixin, Base):
    """A named set of cameras. A group is never deleted, only deactivated (its history and its officers' assignments stay readable).
    `name` keeps the spelling the administrator typed; `name_key` is set from it automatically and is unique per organisation, so names are unique ignoring case."""
    __tablename__ = "camera_groups"
    __table_args__ = (UniqueConstraint("organization_id", "name"), UniqueConstraint("organization_id", "name_key", name="uq_camera_groups_org_name_key"))
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    name_key: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(default=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    @validates("name")
    def _set_name_key(self, _key, value):
        self.name_key = group_name_key(value)
        return value


class CameraGroupMember(TenantMixin, Base):
    """Which group a camera belongs to. ONE CAMERA = ONE GROUP: the unique constraint on camera_id makes a second assignment impossible at the database level,
    whatever the application does. The camera row itself (id, code, source, recorder channel) is never touched."""
    __tablename__ = "camera_group_members"
    __table_args__ = (UniqueConstraint("camera_id", name="uq_camera_group_members_camera"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("camera_groups.id", ondelete="CASCADE"), index=True)
    camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    assigned_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Officer(TenantMixin, Base):
    """An authorised officer. The mobile number is encrypted at rest (like notification recipients) and masked everywhere it is shown.
    `mobile_hash` is a keyed hash (HMAC, key derived from the encryption key) of the normalised number: it lets the database refuse the same number twice in one
    organisation without storing the number in readable form."""
    __tablename__ = "officers"
    __table_args__ = (UniqueConstraint("user_id", name="uq_officers_user"), UniqueConstraint("organization_id", "mobile_hash", name="uq_officers_org_mobile"))
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(120))
    designation: Mapped[str] = mapped_column(String(120))
    mobile_enc: Mapped[str] = mapped_column(Text)
    mobile_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    active: Mapped[bool] = mapped_column(default=True)  # an inactive officer is never notified
    is_senior: Mapped[bool] = mapped_column(default=False)   # organisation-level role: told of recorder outages and of anything unresolved for too long (Phase 2a)
    is_it_team: Mapped[bool] = mapped_column(default=False)  # organisation-level role: told of recorder outages and unstable connections (Phase 2a)
    # Consent to receive SMS (Phase 2b-1). NEVER assumed: false for everyone until an administrator records it. Real sending checks it; a dry run does not.
    sms_consent: Mapped[bool] = mapped_column(default=False)
    sms_consent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    sms_consent_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)  # optional link to a login
    created_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class OfficerAssignment(TenantMixin, Base):
    """An officer's place in a group, with that officer's own permissions for that group. The investigation permissions stay off until legal approval."""
    __tablename__ = "officer_assignments"
    __table_args__ = (UniqueConstraint("officer_id", "group_id", name="uq_officer_assignments_officer_group"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    officer_id: Mapped[int] = mapped_column(ForeignKey("officers.id", ondelete="CASCADE"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("camera_groups.id", ondelete="CASCADE"), index=True)
    receive_fault: Mapped[bool] = mapped_column(default=False)
    receive_investigation: Mapped[bool] = mapped_column(default=False)
    view_evidence: Mapped[bool] = mapped_column(default=False)
    receive_recognition: Mapped[bool] = mapped_column(default=False)  # told of recognition alerts from this group's cameras (alert routing, Phase A). Separate from investigations.
    is_leader: Mapped[bool] = mapped_column(default=False)            # the group's designated leader: at most ONE per group (unique partial index); escalation target (Phase C)
    assigned_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# --- Camera health incidents (Phase 1B, observe-only). What the incident engine saw; it contacts nobody and changes no camera, recorder or health record.
class HealthIncident(TenantMixin, Base):
    """One fault of one camera or recorder, from the moment it was confirmed (after the grace period) until it recovered and stayed recovered.
    ONE open incident per subject and fault type: the partial unique index makes a duplicate impossible at the database level. A fault that comes back
    while the incident is still "recovering" re-opens the SAME incident (flap_count + 1) instead of creating a new one."""
    __tablename__ = "health_incidents"
    __table_args__ = (Index("uq_health_incident_open", "organization_id", "subject_key", "kind", unique=True,
                            sqlite_where=text("closed_at IS NULL"), postgresql_where=text("closed_at IS NULL")),
                      CheckConstraint("parent_incident_id IS NULL OR parent_incident_id <> id", name="ck_health_incident_not_own_parent"))
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))          # camera_disconnected | camera_unstable | nvr_unreachable
    subject_key: Mapped[str] = mapped_column(String(32))   # "camera:<id>" | "nvr:<id>"; kept when the camera or recorder row is later removed
    camera_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"), nullable=True, index=True)
    nvr_id: Mapped[Optional[int]] = mapped_column(ForeignKey("nvr_devices.id", ondelete="SET NULL"), nullable=True)
    subject_label: Mapped[str] = mapped_column(String(120), default="")
    state: Mapped[str] = mapped_column(String(12), default="open")  # open | recovering | closed
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_bad_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    recovered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    flap_count: Mapped[int] = mapped_column(Integer, default=0)  # times it came back and failed again before closing
    summary: Mapped[str] = mapped_column(String(300), default="")
    mode: Mapped[str] = mapped_column(String(16), default="observe_only")
    would_notify_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # dry run: when a notification WOULD have been due (once per incident). Nothing is sent.
    would_notify_count: Mapped[int] = mapped_column(Integer, default=0)  # how many eligible officers it would have gone to (a number only, never a contact)
    # Root cause (recorder -> camera). A camera incident caused by a recorder outage points at that recorder incident. Both keep their own full lifecycle; the link is only
    # how they are counted and shown. One parent at most, same organisation, parent is a recorder incident (enforced by the engine; a row can never be its own parent).
    parent_incident_id: Mapped[Optional[int]] = mapped_column(ForeignKey("health_incidents.id", ondelete="SET NULL"), nullable=True, index=True)


class HealthIncidentEvent(TenantMixin, Base):
    """The incident's own log: opened, updated, recovered, re-opened, closed. Never edited or removed."""
    __tablename__ = "health_incident_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("health_incidents.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    event: Mapped[str] = mapped_column(String(16))  # opened | updated | recovered | reopened | closed
    detail: Mapped[str] = mapped_column(String(300), default="")


# --- Incident SMS outbox (Phase 2a, DRY RUN). What would be sent, to whom, and what happened to it. In this phase nothing leaves the machine.
class NotificationOutbox(TenantMixin, Base):
    """One planned message to one officer about one health incident. The row is the whole story: planned (queued / held / suppressed), then dry_run or sent, or failed /
    cancelled / rate_limited / unconfirmed, with the reason. The message text never contains a phone number and the table never stores one: the number is read from the
    officer record, decrypted, only at the moment of sending. The unique key makes a second identical message impossible, whatever restarts or retries happen."""
    __tablename__ = "notification_outbox"
    __table_args__ = (UniqueConstraint("organization_id", "dedupe_key", name="uq_outbox_dedupe"), Index("ix_outbox_status_due", "status", "next_attempt_at"),
                      Index("ix_outbox_receipt_due", "status", "next_status_check_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[Optional[int]] = mapped_column(ForeignKey("health_incidents.id", ondelete="SET NULL"), nullable=True, index=True)
    alert_id: Mapped[Optional[int]] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True, index=True)  # set for a recognition-alert delivery (alert_router.py); incident_id is then empty
    group_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # the camera group responsible when the delivery was planned (a snapshot: later group changes do not rewrite it)
    officer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("officers.id", ondelete="SET NULL"), nullable=True, index=True)
    recipient_label: Mapped[str] = mapped_column(String(120), default="")  # the officer's name at planning time (never a number)
    role: Mapped[str] = mapped_column(String(12), default="group")          # group | it | senior
    kind: Mapped[str] = mapped_column(String(12))                           # down | recovery | escalation
    dedupe_key: Mapped[str] = mapped_column(String(80))                     # "<incident>:<kind>:<officer>"
    body: Mapped[str] = mapped_column(Text, default="")                     # Somali + English, local (Mogadishu) times
    segments: Mapped[int] = mapped_column(Integer, default=1)               # SMS parts this text would cost
    status: Mapped[str] = mapped_column(String(14), default="queued")       # queued held suppressed sending dry_run sent delivered failed cancelled rate_limited unconfirmed
    reason: Mapped[str] = mapped_column(String(300), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    hold_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    provider: Mapped[str] = mapped_column(String(16), default="")           # which provider handled it: "dry_run" in this phase
    provider_message_id: Mapped[str] = mapped_column(String(80), default="")
    provider_status: Mapped[str] = mapped_column(String(40), default="")        # the provider's own word for where the message is, as reported
    provider_error_code: Mapped[str] = mapped_column(String(40), default="")
    billed_segments: Mapped[int] = mapped_column(Integer, default=0)            # SMS parts the provider says it charged for (0 = not reported)
    status_checks: Mapped[int] = mapped_column(Integer, default=0)              # delivery-status lookups made so far
    next_status_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AlertRouting(TenantMixin, Base):
    """The responsibility outcome of ONE alert (alert_router.py). Every alert gets exactly one row, so no alert is ever silently lost: it is routed to officers, or it records
    WHY not (no group, group inactive, no eligible officer, routing switched off, or not an alert that notifies anyone). The unique alert_id makes a second row impossible.
    The accountability columns (acknowledged / accepted / completed / action / escalation) are filled by later phases; the append-only history is alert_responses."""
    __tablename__ = "alert_routing"
    __table_args__ = (UniqueConstraint("alert_id", name="uq_alert_routing_alert"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"))
    camera_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)           # the camera that generated the alert (snapshot)
    group_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)            # the responsible group when routed (snapshot; null = no group)
    outcome: Mapped[str] = mapped_column(String(32))  # routed | unassigned_no_group | blocked_group_inactive | unassigned_no_eligible_officer | disabled | not_applicable
    mode: Mapped[str] = mapped_column(String(10), default="off")                      # off | dry_run: the routing mode in force when it was decided
    reason: Mapped[str] = mapped_column(String(300), default="")
    planned_count: Mapped[int] = mapped_column(Integer, default=0)                     # officers a delivery was planned for
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    # accountability (Phase C fills these; Phase A only defines them)
    acknowledged_by_officer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    accepted_by_officer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    action_taken: Mapped[str] = mapped_column(String(500), default="")
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)                  # 0 none, 1 group leader, 2 senior officer
    escalated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class AlertResponse(TenantMixin, Base):
    """Append-only history of what officers did about an alert: acknowledged, accepted responsibility, declined, took an action, completed. Rows are never updated or
    deleted. Nothing writes here in Phase A (the response workflow is Phase C); the table exists so the accountability design is complete."""
    __tablename__ = "alert_responses"
    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    officer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("officers.id", ondelete="SET NULL"), nullable=True)
    response: Mapped[str] = mapped_column(String(16))  # acknowledged | accepted | declined | action | completed
    note: Mapped[str] = mapped_column(String(500), default="")
    by_user: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)           # the signed-in account that recorded it
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotificationSwitch(TenantMixin, Base):
    """The runtime sending switch, one row per organisation. NO ROW MEANS PAUSED. While paused, real sending (live_test / live) does not happen: messages wait in the outbox.
    Resuming is an explicit administrator action; the circuit breaker pauses by itself and only an administrator resumes. It survives restarts because it is stored."""
    __tablename__ = "notification_switch"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_switch_org"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    paused: Mapped[bool] = mapped_column(default=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    changed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


_engine = None
_Session: Optional[sessionmaker] = None


def init_engine(path=None):
    """Open the database: Postgres when DATABASE_URL is set, otherwise the local SQLite file (default, unchanged)."""
    global _engine, _Session
    if _engine is not None:
        _engine.dispose()
    if settings.database_url and path is None:
        _engine = create_engine(settings.database_url, pool_pre_ping=True)
    else:
        path = path or settings.database_path
        path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

        @event.listens_for(_engine, "connect")
        def _fk(dbapi_conn, _):
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
            dbapi_conn.execute("PRAGMA secure_delete=ON")  # deleted biometric rows are overwritten, not just unlinked

    from . import tenancy
    _refuse_legacy_single_tenant(_engine)  # read-only check, before create_all can write anything to the file
    tenancy.install()
    _Session = sessionmaker(_engine, expire_on_commit=False)
    Base.metadata.create_all(_engine)
    ensure_indexes(_engine)
    if _engine.dialect.name == "sqlite":
        _add_missing_columns(_engine)  # ad-hoc upgrade of pre-migration SQLite files; Postgres uses Alembic
        _ensure_alert_routing_indexes(_engine)
        _add_group_officer_keys(_engine)
        _ensure_incident_guards(_engine)
    else:
        tenancy.apply_rls(_engine)
    return _engine


class LegacySchemaError(RuntimeError):
    pass


def _refuse_legacy_single_tenant(engine) -> None:
    """A pre-multi-tenant database has no organization_id. It is never upgraded in place: make an upgraded COPY first."""
    from sqlalchemy import inspect
    insp = inspect(engine)
    if insp.has_table("students") and "organization_id" not in {c["name"] for c in insp.get_columns("students")}:
        raise LegacySchemaError(
            "This database predates multi-organization support and was NOT opened or changed. Create an upgraded copy with "
            "'python scripts/upgrade_legacy_db.py <source.db> <new_copy.db>' (the source is only read), then point "
            "DATABASE_PATH at the copy.")


# Columns added after V1; existing demo databases are upgraded in place (no data loss).
_NEW_COLUMNS = {
    "students": [("monitoring_reason", "TEXT DEFAULT ''"), ("authorization_ref", "VARCHAR(120) DEFAULT ''"),
                 ("review_status", "VARCHAR(16) DEFAULT 'approved'"), ("valid_from", "DATETIME"),
                 ("expires_at", "DATETIME"), ("applicable_branch_ids", "VARCHAR(120) DEFAULT ''"),
                 ("consent_status", "VARCHAR(16) DEFAULT 'unrecorded'"), ("consent_recorded_at", "DATETIME"),
                 ("consent_recorded_by", "VARCHAR(64)"), ("registered_district", "VARCHAR(80)")],
    "nvr_devices": [("scan_enabled", "BOOLEAN DEFAULT 0")],
    "cameras": [("source_url_enc", "TEXT"), ("district", "VARCHAR(80)"), ("district_verified_at", "DATETIME"), ("district_verified_by", "VARCHAR(64)")],
    "users": [("source", "VARCHAR(16) DEFAULT 'local'"), ("mfa_enabled", "BOOLEAN DEFAULT 0"), ("mfa_last_step", "INTEGER"),
              ("last_login_at", "DATETIME")],
    "video_findings": [("boxes", "TEXT DEFAULT ''"), ("has_thumb", "BOOLEAN DEFAULT 0")],
    "video_jobs": [("codec", "VARCHAR(12) DEFAULT ''"), ("thumbs_state", "VARCHAR(10) DEFAULT ''"), ("thumbs_note", "VARCHAR(300) DEFAULT ''"),
                   ("thumbs_progress", "FLOAT DEFAULT 0"), ("resume_frame", "INTEGER DEFAULT 0"), ("resumed", "INTEGER DEFAULT 0"),
                   ("checkpoint_at", "DATETIME"), ("scope", "VARCHAR(10) DEFAULT 'all'"), ("unknown_seen", "INTEGER DEFAULT 0"),
                   ("uncertain_seen", "INTEGER DEFAULT 0"), ("speed_fps", "FLOAT DEFAULT 0"), ("source", "VARCHAR(8) DEFAULT 'upload'")],
    "health_incidents": [("parent_incident_id", "INTEGER")],
    "officers": [("is_senior", "BOOLEAN DEFAULT 0"), ("is_it_team", "BOOLEAN DEFAULT 0"), ("sms_consent", "BOOLEAN DEFAULT 0"), ("sms_consent_at", "DATETIME"),
                 ("sms_consent_by", "VARCHAR(64)")],
    "officer_assignments": [("receive_recognition", "BOOLEAN DEFAULT 0"), ("is_leader", "BOOLEAN DEFAULT 0")],
    "notification_outbox": [("alert_id", "INTEGER"), ("group_id", "INTEGER"), ("provider_status", "VARCHAR(40) DEFAULT ''"), ("provider_error_code", "VARCHAR(40) DEFAULT ''"), ("billed_segments", "INTEGER DEFAULT 0"),
                            ("status_checks", "INTEGER DEFAULT 0"), ("next_status_check_at", "DATETIME"), ("delivered_at", "DATETIME")],
    "events": [("rule_name", "VARCHAR(120)"), ("priority", "VARCHAR(8) DEFAULT 'normal'"), ("evidence", "BLOB"),
               ("evidence_at", "DATETIME"), ("evidence_source", "VARCHAR(16)"), ("evidence_reason", "VARCHAR(32)")],
}


def ensure_indexes(engine) -> None:
    """create_all does not add indexes to tables that already exist; this is idempotent and identical to the model/migration 0006."""
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_email_once ON notification_log (alert_id) WHERE channel = 'email'")


def _add_missing_columns(engine) -> None:
    with engine.begin() as conn:
        for table, cols in _NEW_COLUMNS.items():
            have = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            for name, ddl in cols:
                if name not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        if {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(health_incidents)")} >= {"parent_incident_id"}:  # same index as the model / migration 0021
            conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_health_incidents_parent_incident_id ON health_incidents (parent_incident_id)")


def _ensure_alert_routing_indexes(engine) -> None:
    """Alert routing (Phase A), after the new columns exist: ONE leader per group (a unique partial index) and the lookup index on the outbox's alert link. Idempotent; the same
    objects as migration 0025. No row is read or changed."""
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_officer_assignments_one_leader ON officer_assignments (group_id) WHERE is_leader")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_notification_outbox_alert_id ON notification_outbox (alert_id)")


def _add_group_officer_keys(engine) -> None:
    """SQLite files whose camera group / officer tables were created before name_key and mobile_hash existed: add the columns, fill name_key, add the
    unique indexes (the same rules as migration 0019). An officer without mobile_hash is still checked by decrypting, and gets the hash when next saved."""
    with engine.begin() as conn:
        have = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(camera_groups)")}
        if have and "name_key" not in have:
            conn.exec_driver_sql("ALTER TABLE camera_groups ADD COLUMN name_key VARCHAR(80)")
            for gid, name in conn.exec_driver_sql("SELECT id, name FROM camera_groups").fetchall():
                conn.exec_driver_sql("UPDATE camera_groups SET name_key = ? WHERE id = ?", (group_name_key(name), gid))
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_camera_groups_org_name_key ON camera_groups (organization_id, name_key)")
        have = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(officers)")}
        if have and "mobile_hash" not in have:
            conn.exec_driver_sql("ALTER TABLE officers ADD COLUMN mobile_hash VARCHAR(64)")
            conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS uq_officers_org_mobile ON officers (organization_id, mobile_hash)")


# A row can never be its own parent. PostgreSQL and new SQLite tables have a CHECK for it; SQLite files built by Alembic or upgraded in place cannot get a CHECK without a table
# rebuild, so the same rule is a pair of triggers that can be added to any file without touching a row (migration 0022 creates the very same ones).
_INCIDENT_GUARDS = (
    ("CREATE TRIGGER IF NOT EXISTS trg_health_incident_no_self_parent_ins AFTER INSERT ON health_incidents "
     "WHEN NEW.parent_incident_id IS NOT NULL AND NEW.parent_incident_id = NEW.id "
     "BEGIN SELECT RAISE(ABORT, 'a health incident cannot be its own parent'); END"),
    ("CREATE TRIGGER IF NOT EXISTS trg_health_incident_no_self_parent_upd AFTER UPDATE ON health_incidents "
     "WHEN NEW.parent_incident_id IS NOT NULL AND NEW.parent_incident_id = NEW.id "
     "BEGIN SELECT RAISE(ABORT, 'a health incident cannot be its own parent'); END"),
)


def _ensure_incident_guards(engine) -> None:
    with engine.begin() as conn:
        if "parent_incident_id" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(health_incidents)")}:
            for sql in _INCIDENT_GUARDS:
                conn.exec_driver_sql(sql)


def session_factory(org_id: Optional[int] = None, system: bool = False) -> Session:
    """A session bound to one organization (all queries scoped to it) or, for maintenance/worker code only, system
    scope. A session with neither refuses to touch tenant tables (default-deny)."""
    assert _Session is not None, "init_engine() not called"
    s = _Session()
    s.info["org_id"], s.info["system"] = org_id, system
    return s


def ensure_default_org() -> int:
    """The organization that the two environment-configured accounts belong to until real users exist (Stage 2 step 2)."""
    with session_factory(system=True) as s:
        org = s.get(Organization, settings.default_org_id)
        if not org:
            org = Organization(id=settings.default_org_id, name="Default organization")
            s.add(org)
            s.commit()
        return org.id


BRANCHES = [("Riverside Campus", "Northvale"), ("Hillcrest Campus", "Eastbrook"), ("Lakeview Campus", "Westmere")]
CAMERAS = [
    ("CAM-01", "Main Gate", 0, "simulated"),
    ("CAM-02", "East Corridor", 1, "simulated"),
    ("CAM-03", "Library Entrance", 2, "simulated"),
    ("CAM-04", "Sports Field", 0, "simulated"),
    ("CAM-05", "Local Webcam (Demo)", 0, "webcam"),
]
# Initial district labels (configured, not verified). Applied only to cameras that have no label yet; admins can edit them.
REAL_CAMERAS = [  # a fresh installation: the five channels exist but have no source, so each shows "ready to connect"
    ("CAM-01", "Main Gate", 0, "none"),
    ("CAM-02", "East Corridor", 1, "none"),
    ("CAM-03", "Library Entrance", 2, "none"),
    ("CAM-04", "Classroom Block", 0, "none"),
    ("CAM-05", "Cafeteria", 0, "none"),
]
DEFAULT_DISTRICTS = {"CAM-01": "Hodan", "CAM-02": "Cabdicasiis", "CAM-03": "Wadajir", "CAM-04": "Yaaqshiid", "CAM-05": "Heliwaa"}
STUDENTS = [
    ("DEMO-1001", "Ava Thornton", 0), ("DEMO-1002", "Liam Okafor", 0), ("DEMO-1003", "Mia Castellano", 0),
    ("DEMO-2001", "Noah Lindqvist", 1), ("DEMO-2002", "Zara Mehta", 1), ("DEMO-2003", "Ethan Park", 1),
    ("DEMO-3001", "Lena Fischer", 2), ("DEMO-3002", "Omar Haddad", 2), ("DEMO-3003", "Isla Brennan", 2),
]


def seed(db: Session) -> None:
    """Fictional data only. Sample history events are labelled input_source='sample'."""
    if db.scalar(select(func.count(Branch.id))):
        return
    branches = [Branch(name=n, city=c) for n, c in BRANCHES]
    db.add_all(branches)
    db.flush()
    students = [Student(student_code=c, full_name=n, branch_id=branches[b].id, consent_status="granted",
                        consent_recorded_at=utcnow(), consent_recorded_by="seed (fictional demo data)",
                        monitoring_reason="Fictional demo participant") for c, n, b in STUDENTS]
    layout = CAMERAS if settings.seed_camera_profile == "demo" else REAL_CAMERAS
    cams = [Camera(code=c, name=n, branch_id=branches[b].id, source_type=t, district=DEFAULT_DISTRICTS.get(c),
                   status="demo" if t == "simulated" else "offline") for c, n, b, t in layout]
    db.add_all(students + cams)
    db.flush()
    now = utcnow()
    samples = [  # (camera idx, student idx, outcome, similarity, minutes ago)
        (0, 0, "normal", 0.71, 190), (1, 3, "normal", 0.66, 150), (2, 6, "normal", 0.69, 120),
        (1, 1, "cross_branch", 0.58, 95), (2, 4, "cross_branch", 0.61, 40), (0, None, "unrecognized", 0.21, 25),
    ]
    for ci, si, outcome, sim, mins in samples:
        st = students[si] if si is not None else None
        ev = Event(ts=now - timedelta(minutes=mins), camera_id=cams[ci].id, observed_branch_id=cams[ci].branch_id,
                   student_id=st.id if st else None, registered_branch_id=st.branch_id if st else None,
                   outcome=outcome, similarity=sim, input_source="sample",
                   detail="Sample history record for demonstration; not a real detection.")
        db.add(ev)
        db.flush()
        if outcome != "normal":
            db.add(Alert(event_id=ev.id, kind=outcome, created_at=ev.ts))
    db.commit()






