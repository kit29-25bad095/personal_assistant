"""Unified lifecycle management, correlation IDs, single-instance locking, and system diagnostics."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Deque, Dict, Iterator, List, Optional

logger = logging.getLogger("jarvis.core.lifecycle")

_CORRELATION_LOCAL = threading.local()


class LifecycleState(str, Enum):
    """Canonical lifecycle state machine for JarvisAssistant."""

    INITIALIZING = "INITIALIZING"
    READY = "READY"
    DEGRADED = "DEGRADED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"


_ALLOWED_TRANSITIONS: Dict[LifecycleState, set[LifecycleState]] = {
    LifecycleState.INITIALIZING: {
        LifecycleState.READY,
        LifecycleState.DEGRADED,
        LifecycleState.STOPPING,
        LifecycleState.STOPPED,
    },
    LifecycleState.READY: {
        LifecycleState.DEGRADED,
        LifecycleState.STOPPING,
        LifecycleState.STOPPED,
    },
    LifecycleState.DEGRADED: {
        LifecycleState.READY,
        LifecycleState.STOPPING,
        LifecycleState.STOPPED,
    },
    LifecycleState.STOPPING: {
        LifecycleState.STOPPED,
    },
    LifecycleState.STOPPED: {
        LifecycleState.STOPPED,
    },
}


def new_correlation_id(prefix: str = "corr") -> str:
    """Generate a compact traceable correlation identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_current_correlation_id() -> Optional[str]:
    """Return the active thread-local correlation ID if set."""
    return getattr(_CORRELATION_LOCAL, "value", None)


@contextmanager
def correlation_scope(correlation_id: Optional[str] = None, prefix: str = "req") -> Iterator[str]:
    """Bind a correlation ID to the current thread execution scope cleanly."""
    prev = get_current_correlation_id()
    cid = correlation_id or new_correlation_id(prefix=prefix)
    _CORRELATION_LOCAL.value = cid
    try:
        yield cid
    finally:
        _CORRELATION_LOCAL.value = prev


class SingleInstanceGuard:
    """OS-level advisory lock preventing conflicting simultaneous desktop GUI instances."""

    def __init__(self, lock_path: str | Path = "data/jarvis.instance.lock") -> None:
        self.lock_path = Path(lock_path)
        self._fh: Optional[Any] = None
        self._acquired = False
        self._lock = threading.Lock()

    @property
    def is_acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Attempt non-blocking exclusive acquisition of the instance lock."""
        with self._lock:
            if self._acquired:
                return True
            try:
                self.lock_path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(self.lock_path, "a+", encoding="utf-8")
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt

                    # Guarantee at least 1 byte exists for Windows byte-range lock
                    if fh.read(1) == "":
                        fh.write("1")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fh.seek(0)
                    fh.truncate()
                    fh.write(f"{os.getpid()}\n")
                    fh.flush()
                self._fh = fh
                self._acquired = True
                return True
            except OSError:
                try:
                    fh.close()  # type: ignore[possibly-undefined]
                except Exception:
                    pass
                return False
            except Exception as exc:
                logger.warning(f"SingleInstanceGuard non-fatal acquire error: {exc}")
                return False

    def release(self) -> None:
        """Release the instance lock cleanly and idempotently."""
        with self._lock:
            if not self._acquired or self._fh is None:
                self._acquired = False
                return
            try:
                if os.name == "nt":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
            self._acquired = False

    def __enter__(self) -> "SingleInstanceGuard":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


class LifecycleTracker:
    """Thread-safe coordinator tracking lifecycle transitions and recent normalized errors."""

    def __init__(self, max_errors: int = 25) -> None:
        self._state = LifecycleState.INITIALIZING
        self._started_at = datetime.now(timezone.utc)
        self._lock = threading.Lock()
        self._errors: Deque[Dict[str, Any]] = deque(maxlen=max_errors)

    @property
    def state(self) -> LifecycleState:
        with self._lock:
            return self._state

    @property
    def started_at(self) -> datetime:
        return self._started_at

    def transition(self, target: LifecycleState) -> bool:
        """Transition lifecycle state if allowed; returns True if state changed or matched."""
        with self._lock:
            if self._state == target:
                return True
            if target in _ALLOWED_TRANSITIONS.get(self._state, set()):
                self._state = target
                return True
            logger.debug(f"Ignored invalid lifecycle transition {self._state.value} -> {target.value}")
            return False

    def is_accepting_work(self) -> bool:
        """Return True when assistant can safely accept interactive or background requests."""
        with self._lock:
            return self._state in (LifecycleState.READY, LifecycleState.DEGRADED)

    def record_error(
        self,
        subsystem: str,
        message: str,
        code: str = "INTERNAL_ERROR",
        correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store a normalized error record without leaking raw tracebacks."""
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "subsystem": subsystem,
            "code": code,
            "message": str(message)[:400],
            "correlation_id": correlation_id or get_current_correlation_id() or "none",
        }
        with self._lock:
            self._errors.append(entry)
        return entry

    def recent_errors(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._errors)


def collect_system_diagnostics(assistant: Any, *, probe_providers: bool = False) -> Dict[str, Any]:
    """Build a unified, read-only diagnostics snapshot across all T0-T11 subsystems."""
    now = datetime.now(timezone.utc)
    tracker: Optional[LifecycleTracker] = getattr(assistant, "_lifecycle", None)
    state = tracker.state.value if tracker else "UNKNOWN"
    started = tracker.started_at if tracker else now
    uptime = round(max(0.0, (now - started).total_seconds()), 2)

    degraded_reasons: List[str] = []

    # Database check
    db_status = "UNAVAILABLE"
    db_path = ""
    try:
        if getattr(assistant, "db", None) is not None:
            db_path = str(assistant.db.db_path)
            conn = assistant.db.get_connection()
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
            db_status = "OK"
    except Exception as exc:
        db_status = f"ERROR: {exc}"
        degraded_reasons.append("database_error")

    # Voice subsystems
    stt_ok = bool(getattr(getattr(assistant, "recognizer", None), "is_available", False))
    tts_engine = str(getattr(getattr(assistant, "config", None), "tts_engine", "unknown"))
    voice_state_val = "UNKNOWN"
    vs = getattr(assistant, "voice_state", None)
    if vs is not None:
        raw_vs = getattr(vs, "current_state", getattr(vs, "state", None))
        voice_state_val = getattr(raw_vs, "value", str(raw_vs or "UNKNOWN"))
    wake_listening = bool(getattr(getattr(assistant, "wake_service", None), "is_listening", False))
    if not stt_ok:
        degraded_reasons.append("stt_fallback_mode")

    # AI Provider & Offline mode check
    active_provider = "mock"
    if probe_providers and hasattr(assistant, "get_active_provider_name"):
        try:
            active_provider = assistant.get_active_provider_name()
        except Exception:
            active_provider = "mock"
    elif getattr(assistant, "config", None) is not None:
        active_provider = str(getattr(assistant.config, "llm_provider", "mock"))
    offline_mode = active_provider == "mock"
    if offline_mode:
        degraded_reasons.append("offline_rule_based_ai")

    # Planner & Execution
    tool_count = len(assistant.tool_registry.list_tools()) if getattr(assistant, "tool_registry", None) else 0
    exec_mgr = getattr(assistant, "execution_manager", None)
    active_exec_threads = len(getattr(exec_mgr, "_active_threads", {})) if exec_mgr else 0
    total_tasks = len(exec_mgr.list_tasks(limit=200)) if exec_mgr else 0

    # Scheduler (T7)
    sched_svc = getattr(assistant, "scheduler_service", None)
    sched_engine = getattr(sched_svc, "engine", None)
    sched_running = (
        bool(
            getattr(sched_engine, "is_running", False)
            or getattr(sched_engine, "_accepting_dispatches", False)
        )
        if sched_svc
        else False
    )

    # Monitoring (T8)
    mon_svc = getattr(assistant, "monitoring_service", None)
    mon_engine = getattr(mon_svc, "engine", None)
    mon_thread = getattr(mon_engine, "_thread", None) if mon_engine else None
    mon_running = (
        bool(
            getattr(mon_engine, "is_running", False)
            or getattr(mon_engine, "_accepting_work", False)
            or (mon_thread is not None and mon_thread.is_alive())
        )
        if mon_svc
        else False
    )
    alerts_count = 0
    try:
        if mon_svc and hasattr(mon_svc, "list_alerts"):
            alerts_count = len(mon_svc.list_alerts(limit=50))
    except Exception:
        alerts_count = 0

    # Memory (T9)
    mem_svc = getattr(assistant, "memory_service", None)
    mem_count = 0
    try:
        if mem_svc and hasattr(mem_svc, "repository"):
            mem_count = len(mem_svc.repository.list_memories(limit=200))
    except Exception:
        mem_count = 0

    # Integrations (T10)
    intg_svc = getattr(assistant, "integration_service", None)
    intg_total = 0
    intg_enabled = 0
    try:
        if intg_svc and hasattr(intg_svc, "list_integrations"):
            items = intg_svc.list_integrations()
            intg_total = len(items)
            intg_enabled = sum(1 for it in items if getattr(it, "enabled", False))
    except Exception:
        pass

    # Security (T11)
    auth_svc = getattr(assistant, "authorization_service", None)
    sec_overview: Dict[str, Any] = {}
    if auth_svc and hasattr(auth_svc, "get_security_overview"):
        try:
            sec_overview = auth_svc.get_security_overview("default")
        except Exception as exc:
            degraded_reasons.append(f"security_overview_error: {exc}")

    # Distributed Transport / Registry (T15 Gates 2-3)
    reg = getattr(assistant, "device_registry", None)
    reg_total = 0
    reg_trusted = 0
    if reg is not None:
        try:
            devs = reg.list_devices(include_revoked=True)
            reg_total = len(devs)
            reg_trusted = sum(1 for d in devs if getattr(d, "is_trusted", False))
        except Exception:
            pass
    dts = getattr(assistant, "distributed_transport_server", None)
    dts_diag = dts.diagnostics() if dts is not None else {
        "enabled": bool(getattr(getattr(assistant, "config", None), "distributed_transport_enabled", False)),
        "running": False,
        "active_sessions": 0,
    }
    pairing_svc = getattr(assistant, "pairing_service", None)
    pending_pairing_count = 0
    if pairing_svc is not None:
        try:
            pending_pairing_count = len(pairing_svc.list_awaiting_approval())
        except Exception:
            pass
    disc_svc = getattr(assistant, "discovery_service", None)
    disc_running = bool(disc_svc is not None and getattr(disc_svc, "is_running", False))
    dist_audit = getattr(assistant, "distributed_audit", None)
    dist_chain_ok = False
    if dist_audit is not None:
        try:
            dist_chain_ok, _ = dist_audit.verify_audit_chain()
        except Exception:
            pass

    return {
        "lifecycle_state": state,
        "started_at": started.isoformat(),
        "uptime_seconds": uptime,
        "correlation_id": get_current_correlation_id() or "system",
        "offline_mode": offline_mode,
        "degraded_reasons": degraded_reasons,
        "subsystems": {
            "database": {
                "status": db_status,
                "path": db_path,
            },
            "voice": {
                "stt_available": stt_ok,
                "tts_engine": tts_engine,
                "voice_state": voice_state_val,
                "wake_listening": wake_listening,
            },
            "ai_provider": {
                "active": active_provider,
                "configured": list(getattr(assistant, "providers", {}).keys()),
                "offline_fallback_active": offline_mode,
            },
            "planner": {
                "status": "READY" if getattr(assistant, "planner", None) else "UNAVAILABLE",
                "tool_count": tool_count,
            },
            "execution": {
                "status": "READY" if exec_mgr else "UNAVAILABLE",
                "active_threads": active_exec_threads,
                "tracked_tasks": total_tasks,
            },
            "scheduler": {
                "status": "RUNNING" if sched_running else "STOPPED",
                "running": sched_running,
            },
            "monitoring": {
                "status": "RUNNING" if mon_running else "STOPPED",
                "running": mon_running,
                "recent_alerts": alerts_count,
            },
            "memory": {
                "status": "READY" if mem_svc else "UNAVAILABLE",
                "structured_memories": mem_count,
            },
            "integrations": {
                "status": "READY" if intg_svc else "UNAVAILABLE",
                "registered": intg_total,
                "enabled": intg_enabled,
            },
            "security": {
                "policy_enforcing": bool(sec_overview.get("policy_engine_enabled", False)),
                "emergency_stopped": bool(sec_overview.get("emergency_stopped", False)),
                "audit_chain_intact": bool(sec_overview.get("audit_chain_intact", False)),
                "pending_approvals": int(sec_overview.get("pending_approvals_count", 0)),
                "active_grants": int(sec_overview.get("active_grants_count", 0)),
                "recent_denials": int(sec_overview.get("recent_denials_count", 0)),
            },
            "distributed": {
                "registered_devices": reg_total,
                "trusted_devices": reg_trusted,
                "transport_enabled": bool(dts_diag.get("enabled", False)),
                "transport_running": bool(dts_diag.get("running", False)),
                "active_sessions": int(dts_diag.get("active_sessions", 0)),
                "pending_pairing_approvals": pending_pairing_count,
                "discovery_running": disc_running,
                "distributed_audit_chain_intact": dist_chain_ok,
                "remote_execution_enabled": bool(
                    getattr(getattr(assistant, "config", None), "remote_execution_enabled", False)
                ),
                "distributed_sync_enabled": bool(
                    getattr(getattr(assistant, "config", None), "distributed_sync_enabled", False)
                ),
                "distributed_scheduling_enabled": bool(
                    getattr(getattr(assistant, "config", None), "distributed_scheduling_enabled", False)
                ),
            },
        },
        "recent_errors": tracker.recent_errors() if tracker else [],
    }
