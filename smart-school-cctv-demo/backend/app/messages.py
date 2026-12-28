"""Alert wording in Somali (default) with an English fallback.

Everything is built from the stored event: the registered person's name, the camera number/name and its CONFIGURED district,
the sites, and the review state. Nothing is hard-coded about people or places. A match is always a candidate until a person
confirms it, and an unidentified face is described neutrally: it is never called suspicious.
The wording avoids gendered pronouns because the system does not know anyone's gender.
"""
import re
from datetime import timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .config import settings

STATUS_LABEL = {
    "pending": {"so": "sugaya xaqiijin", "en": "awaiting verification"},
    "confirmed": {"so": "la xaqiijiyey", "en": "confirmed"},
    "rejected": {"so": "la diiday", "en": "rejected"},
    "none": {"so": "lama aqoonsan", "en": "not identified"},
}

EVIDENCE_LABEL = {
    "live": {"so": "Sawir dhab ah oo laga qabtay kaamirada (LIVE)", "en": "Real snapshot captured from the camera (LIVE)"},
    "demo": {"so": "Sawir ka yimid muuqaal tijaabo (VIDEO DEMO); ma aha kaamiro dhab ah",
             "en": "Snapshot from demo footage (VIDEO DEMO); not a real camera"},
    "manual": {"so": "Sawir tijaabo oo gacanta lagu soo gudbiyey; ma aha sawir kaamiro",
               "en": "Manually submitted test image; not a camera snapshot"},
}
MISSING = {"so": "Sawir lama helin", "en": "No snapshot available"}
MISSING_REASON = {
    "disabled": {"so": "kaydinka sawirada dhacdooyinka waa la damiyey", "en": "snapshot storage is switched off"},
    "unknown_face": {"so": "sawirada weji aan la aqoonsan lama kaydiyo (ilaalinta khaaska)",
                     "en": "snapshots of unidentified faces are not stored (privacy)"},
    "capture_failed": {"so": "sawirka lama qaban karin ama lama kaydin karin", "en": "the frame could not be captured or stored"},
    None: {"so": "sawir lama kaydin dhacdadan", "en": "no snapshot was stored for this event"},
}


def tz_name() -> str:
    """The configured display zone if it is a real IANA zone, else UTC."""
    try:
        ZoneInfo(settings.display_timezone)
        return settings.display_timezone
    except Exception:  # noqa: BLE001
        return "UTC"


def local_time(ts) -> str:
    """The stored UTC instant written as a wall-clock time in the display zone (YYYY-MM-DD HH:MM:SS)."""
    return ts.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name())).strftime("%Y-%m-%d %H:%M:%S")


def camera_number(code: str) -> str:
    m = re.search(r"(\d+)\s*$", code or "")
    return str(int(m.group(1))) if m else (code or "")


def state_of(e, alert_status: Optional[str]) -> str:
    if e.outcome == "technical":
        return "technical"
    if e.student is None:
        return "unknown"
    if alert_status == "confirmed":
        return "confirmed"
    if alert_status in ("dismissed", "false_positive"):
        return "rejected"
    return "pending"


def match_status(e, alert_status: Optional[str]) -> dict:
    s = state_of(e, alert_status)
    code = {"technical": "none", "unknown": "none"}.get(s, s)
    return {"code": code, **STATUS_LABEL[code]}


def build(e, alert_status: Optional[str] = None) -> dict:
    """{'so': {...}, 'en': {...}, 'state', 'time_local', 'timezone'} for one event."""
    st = state_of(e, alert_status)
    cam, n, name = e.camera, camera_number(e.camera.code), e.camera.name
    district, site = cam.district, e.observed_branch.name
    person = e.student.full_name if e.student else None
    reg_site = e.registered_branch.name if e.registered_branch else None
    reg_district = e.student.registered_district if e.student else None
    cross = bool(e.registered_branch and e.registered_branch_id != e.observed_branch_id)
    when = local_time(e.ts)

    so_cam = f"Kaamirada {n} ({name})" + (f" ee degmada {district}" if district else f", goobta {site}")
    en_cam = f"Camera {n} ({name})" + (f" in {district} district" if district else f", site {site}")
    so_where = f"Goobta kaamirada: Kaamirada {n} ({name}), degmada {district or 'lama qeexin'}, goobta {site}."
    en_where = f"Camera location: Camera {n} ({name}), district {district or 'not set'}, site {site}."
    so = {"location": so_where, "time": f"Waqtiga ({tz_name()}): {when}"}
    en = {"location": en_where, "time": f"Time ({tz_name()}): {when}"}

    if st == "technical":
        so["headline"] = f"Kaamirada {n} ({name}) waa go'day ama lama xiriiri karo."
        en["headline"] = f"Camera {n} ({name}) is disconnected or unreachable."
    elif st == "unknown":
        so["headline"] = f"Weji aan la aqoonsan ayaa ka muuqday kaamirada {n} ({name})" + (f" ee degmada {district}." if district else f", goobta {site}.")
        en["headline"] = f"An unidentified face appeared on {en_cam}."
        so["status"] = en["status"] = ""
    else:
        seen_so = f"{person} ayaa ka muuqday {so_cam}."
        seen_en = f"{person} was seen on {en_cam}."
        so["registered"] = f"Goobta diiwaanka qofka: {reg_site or 'lama diiwaangelin'}, degmada {reg_district or 'lama diiwaangelin'}."
        en["registered"] = f"Person's registered location: {reg_site or 'not recorded'}, district {reg_district or 'not recorded'}."
        if st == "pending":
            so["headline"] = f"{seen_so} Fadlan xaqiiji aqoonsiga qofka."
            en["headline"] = f"{seen_en} Please verify the person's identity."
            so["status"] = f"Qofkan waxaa loo malaynayaa magaca {person}. Fadlan xaqiiji aqoonsiga."
            en["status"] = f"This person is presumed to be named {person}. Please verify the identity."
            if cross:
                so["cross_site"] = ("Aqoonsigu wuu sugayaa xaqiijin: qofka waxaa laga arkay goob ka duwan tan diiwaanka "
                                    f"(diiwaanka: {reg_site}; kaamirada: {site}). Ma aha aqoonsi la xaqiijiyey.")
                en["cross_site"] = ("Identity is pending review: the person was seen at a different site from the registered one "
                                    f"(registered: {reg_site}; camera: {site}). This is not a confirmed identity.")
        elif st == "confirmed":
            so["headline"] = so["status"] = f"Aqoonsiga {person} waa la xaqiijiyey."
            en["headline"] = en["status"] = f"The identity of {person} has been confirmed."
        else:
            so["headline"] = so["status"] = "Aqoonsigii waa la diiday; qofka lama xaqiijin."
            en["headline"] = en["status"] = "The identification was rejected; the person was not confirmed."
    return {"so": so, "en": en, "state": st, "time_local": when, "timezone": tz_name(),
            "default_language": settings.display_language}


def evidence_info(e) -> dict:
    expected = e.outcome != "technical"
    has = e.evidence is not None
    info = {"available": has, "expected": expected, "captured_at": None, "source": e.evidence_source if has else None,
            "camera_id": e.camera_id, "camera_code": e.camera.code, "camera_name": e.camera.name,
            "camera_district": e.camera.district, "label": None, "reason_code": None, "reason": None}
    if has:
        info["captured_at"] = (e.evidence_at or e.ts).isoformat() + "Z"
        info["label"] = EVIDENCE_LABEL.get(e.evidence_source or "live", EVIDENCE_LABEL["live"])
    elif expected:
        info["label"] = MISSING
        info["reason_code"] = e.evidence_reason
        info["reason"] = MISSING_REASON.get(e.evidence_reason, MISSING_REASON[None])
    return info

