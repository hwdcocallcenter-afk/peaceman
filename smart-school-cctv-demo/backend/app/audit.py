"""Audit trail. Records who did what and when; never images, embeddings, templates or free-text notes."""
from typing import Optional

from sqlalchemy.orm import Session

from .db import AuditLog


def log(db: Session, actor: str, role: str, action: str, status_code: int | None = None, detail: str = "",
        org_id: Optional[int] = None) -> None:
    """In an organization-bound session the entry belongs to that organization. ``org_id`` is only for system sessions
    (e.g. a failed login: no organization, so the entry is platform-level and invisible to tenants)."""
    db.add(AuditLog(actor=actor or "system", role=role, action=action[:200], status_code=status_code, detail=detail[:500],
                    organization_id=org_id))
    db.commit()
