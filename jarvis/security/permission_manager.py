"""Scoped session, temporary, and explicit background permission management."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Dict, List, Optional

from jarvis.security.models import PermissionGrantRecord


class SecurityPermissionManager:
    """Manages least-privilege scopes; blocks silent background inheritance of interactive permissions."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._grants: Dict[str, PermissionGrantRecord] = {}

    def grant_permission(
        self,
        *,
        session_id: str,
        scope: str,
        resource_pattern: str = "*",
        allow_background: bool = False,
        ttl_seconds: Optional[float] = None,
    ) -> PermissionGrantRecord:
        now = time.time()
        exp = (now + float(ttl_seconds)) if (ttl_seconds is not None and ttl_seconds > 0) else None
        rec = PermissionGrantRecord(
            grant_id=f"perm_{secrets.token_hex(8)}",
            session_id=session_id,
            scope=scope.strip(),
            resource_pattern=resource_pattern or "*",
            allow_background=bool(allow_background),
            granted_at=now,
            expires_at=exp,
        )
        with self._lock:
            self._grants[rec.grant_id] = rec
        return rec

    def revoke_grant(self, grant_id: str, reason: str = "Revoked by user") -> bool:
        with self._lock:
            g = self._grants.get(grant_id)
            if not g:
                return False
            g.revoked = True
            g.revoked_reason = reason
            return True

    def revoke_scope(self, scope: str, session_id: Optional[str] = None, reason: str = "Revoked") -> int:
        count = 0
        with self._lock:
            for g in self._grants.values():
                if g.scope == scope and (session_id is None or g.session_id == session_id) and not g.revoked:
                    g.revoked = True
                    g.revoked_reason = reason
                    count += 1
        return count

    def has_permission(
        self,
        *,
        session_id: str,
        scope: str,
        resource: str = "*",
        is_background: bool = False,
    ) -> bool:
        now = time.time()
        with self._lock:
            for g in self._grants.values():
                if g.session_id != session_id:
                    continue
                if not g.is_active(now):
                    continue
                if g.scope != scope and g.scope != "*":
                    continue
                # Background/scheduled jobs CANNOT inherit interactive-only grants!
                if is_background and not g.allow_background:
                    continue
                if g.resource_pattern == "*" or not resource or resource.startswith(g.resource_pattern):
                    return True
        return False

    def list_grants(self, session_id: Optional[str] = None, include_inactive: bool = False) -> List[PermissionGrantRecord]:
        now = time.time()
        with self._lock:
            out: List[PermissionGrantRecord] = []
            for g in self._grants.values():
                if session_id is not None and g.session_id != session_id:
                    continue
                if not include_inactive and not g.is_active(now):
                    continue
                out.append(g)
            return out
