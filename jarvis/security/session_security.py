"""Single-user desktop session lifecycle, idle timeout, and reauthentication tracking."""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional

from jarvis.security.exceptions import SessionSecurityError
from jarvis.security.models import UserSession


class SessionSecurityManager:
    """Manages desktop user security sessions; voice STT/wake-word never grants strong authentication."""

    def __init__(self, default_idle_timeout: float = 3600.0, reauth_ttl: float = 120.0) -> None:
        self.default_idle_timeout = float(default_idle_timeout)
        self.reauth_ttl = float(reauth_ttl)
        self._lock = threading.RLock()
        self._sessions: Dict[str, UserSession] = {}
        # Initialize default interactive session
        self.create_session("default", "local_user")

    def create_session(
        self,
        session_id: str,
        user_identity: str = "local_user",
        idle_timeout_seconds: Optional[float] = None,
    ) -> UserSession:
        with self._lock:
            now = time.time()
            sess = UserSession(
                session_id=session_id,
                user_identity=user_identity,
                created_at=now,
                last_active_at=now,
                idle_timeout_seconds=float(idle_timeout_seconds or self.default_idle_timeout),
                terminated=False,
                reauth_ttl_seconds=self.reauth_ttl,
            )
            self._sessions[session_id] = sess
            return sess

    def get_session(self, session_id: str) -> Optional[UserSession]:
        with self._lock:
            return self._sessions.get(session_id)

    def ensure_active(self, session_id: str, touch: bool = True) -> UserSession:
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None:
                if session_id == "default":
                    sess = self.create_session("default", "local_user")
                else:
                    raise SessionSecurityError(f"Security session '{session_id}' does not exist.")
            if sess.terminated:
                raise SessionSecurityError(f"Security session '{session_id}' has been terminated.")
            if sess.is_expired():
                sess.terminated = True
                raise SessionSecurityError(f"Security session '{session_id}' expired due to inactivity.")
            if touch:
                sess.last_active_at = time.time()
            return sess

    def terminate_session(self, session_id: str) -> bool:
        with self._lock:
            sess = self._sessions.get(session_id)
            if not sess:
                return False
            sess.terminated = True
            sess.reauthenticated_at = None
            return True

    def mark_reauthenticated(self, session_id: str, via_voice_only: bool = False) -> UserSession:
        """Grant time-boxed step-up reauthentication ONLY for non-voice explicit UI/credential confirmation."""
        if via_voice_only:
            raise SessionSecurityError(
                "Voice recognition / wake word alone cannot satisfy CRITICAL step-up reauthentication."
            )
        sess = self.ensure_active(session_id)
        with self._lock:
            sess.reauthenticated_at = time.time()
            return sess

    def list_sessions(self) -> list[UserSession]:
        with self._lock:
            return list(self._sessions.values())
