"""Fail-closed policy enforcement for explicit worker selection, mutations & dispatch readiness."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Tuple

from jarvis.distributed.exceptions import DistributedSchedulePolicyError
from jarvis.distributed.execution.models import RemoteExecutionConfig
from jarvis.distributed.identity.models import (
    FORBIDDEN_REMOTE_CAPABILITY_NAMES,
    DeviceConnectionState,
    DeviceTrustState,
    is_valid_device_uuid,
)
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.scheduling.schedule_models import (
    DistributedMisfirePolicy,
    DistributedSchedule,
    DistributedScheduleStatus,
    DistributedSchedulingConfig,
)
from jarvis.distributed.security.hub_authorization import HubDistributedAuthorizationService
from jarvis.security.models import UnifiedRiskLevel, canonical_args_digest
from jarvis.security.risk_classifier import UnifiedRiskClassifier


class DistributedSchedulePolicy:
    """Enforces Hub authority, explicit worker selection, trust, capability & EmergencyStop rules."""

    def __init__(
        self,
        *,
        hub_id: str,
        config: DistributedSchedulingConfig,
        remote_exec_config: RemoteExecutionConfig,
        registry: DeviceRegistry,
        hub_auth: HubDistributedAuthorizationService,
    ) -> None:
        self.hub_id = hub_id
        self.config = config
        self.remote_exec_config = remote_exec_config
        self.registry = registry
        self.hub_auth = hub_auth

    def validate_hub_actor(self, *, caller_role: str = "HUB", sender_node_id: Optional[str] = None) -> None:
        """Prevent workers from ever creating, modifying, pausing, resuming, or cancelling Hub schedules."""
        if (caller_role or "").strip().upper() != "HUB":
            raise DistributedSchedulePolicyError(
                "WORKER_SCHEDULE_MUTATION_FORBIDDEN: Workers cannot modify Hub-owned schedules."
            )
        if sender_node_id is not None and sender_node_id != self.hub_id:
            raise DistributedSchedulePolicyError(
                f"WORKER_SCHEDULE_MUTATION_FORBIDDEN: Non-Hub sender '{sender_node_id}' cannot mutate schedules."
            )

    def _is_emergency_stopped_or_unknown(self) -> Tuple[bool, str]:
        try:
            snap = self.hub_auth.get_emergency_stop_snapshot()
            state = str(snap.get("state", "UNKNOWN")).upper()
            if state != "CLEAR":
                return True, f"Hub EmergencyStop state is '{state}'."
            if self.hub_auth._is_local_emergency_stopped():
                return True, "Local Hub EmergencyStop is triggered."
            return False, ""
        except Exception as exc:
            return True, f"EmergencyStop state unavailable (fail-closed): {exc}"

    def validate_worker_and_capability(
        self,
        *,
        target_worker_id: str,
        capability_id: str,
        require_online: Optional[bool] = None,
    ) -> Tuple[Any, UnifiedRiskLevel]:
        """Validate explicit trusted, unrevoked worker & declared enabled capability."""
        if not is_valid_device_uuid(target_worker_id):
            raise DistributedSchedulePolicyError(
                f"Explicit valid UUIDv4 worker ID required (no auto-selection); got '{target_worker_id}'."
            )
        if target_worker_id == self.hub_id:
            raise DistributedSchedulePolicyError("Cannot target Hub ID itself as a remote worker.")

        clean_cap = (capability_id or "").strip().lower()
        if not clean_cap or clean_cap in FORBIDDEN_REMOTE_CAPABILITY_NAMES or any(
            bad in clean_cap for bad in ("shell", "powershell", "pwsh", "arbitrary_exec", "eval_code")
        ):
            raise DistributedSchedulePolicyError(f"Capability '{capability_id}' is permanently forbidden.")

        if not self.remote_exec_config.is_worker_enabled(target_worker_id):
            raise DistributedSchedulePolicyError(
                f"Worker '{target_worker_id}' is not enabled in Hub RemoteExecutionConfig."
            )
        if not self.remote_exec_config.is_capability_enabled(clean_cap):
            raise DistributedSchedulePolicyError(
                f"Capability '{clean_cap}' is not enabled in Hub RemoteExecutionConfig."
            )

        ok_reg, reg_reason = self.registry.verify_registration(target_worker_id, require_trusted=True)
        if not ok_reg:
            raise DistributedSchedulePolicyError(
                f"Target worker '{target_worker_id}' untrusted or revoked: {reg_reason}"
            )
        dev = self.registry.get_device(target_worker_id)
        if dev is None or dev.trust_state != DeviceTrustState.TRUSTED or dev.is_revoked:
            raise DistributedSchedulePolicyError(f"Target worker '{target_worker_id}' is not TRUSTED.")

        must_be_online = (
            self.config.require_worker_online_for_dispatch if require_online is None else bool(require_online)
        )
        if must_be_online and dev.connection_state not in (
            DeviceConnectionState.ONLINE,
            DeviceConnectionState.DEGRADED,
        ):
            raise DistributedSchedulePolicyError(
                f"Target worker '{target_worker_id}' connection state is '{dev.connection_state.value}' (offline)."
            )

        cap_obj = next((c for c in dev.capabilities if c.name == clean_cap), None)
        if cap_obj is None:
            raise DistributedSchedulePolicyError(
                f"Worker '{target_worker_id}' does not declare capability '{clean_cap}'."
            )
        return dev, UnifiedRiskLevel(cap_obj.risk_tier)

    def validate_schedule_creation(
        self,
        schedule: DistributedSchedule,
        *,
        current_active_count: int,
        caller_role: str = "HUB",
    ) -> UnifiedRiskLevel:
        """Validate default-deny, limits, explicit worker, capability risk floor, and EmergencyStop."""
        self.validate_hub_actor(caller_role=caller_role)
        if not self.config.enabled:
            raise DistributedSchedulePolicyError("Distributed scheduling is disabled by configuration.")
        if current_active_count >= self.config.max_active_schedules:
            raise DistributedSchedulePolicyError(
                f"Active distributed schedule limit reached ({current_active_count}/{self.config.max_active_schedules})."
            )
        stopped, reason = self._is_emergency_stopped_or_unknown()
        if stopped:
            raise DistributedSchedulePolicyError(f"Cannot create distributed schedule: {reason}")

        schedule.validate()
        # Require explicit worker registration & capability (online check deferred to dispatch by default)
        _, cap_risk = self.validate_worker_and_capability(
            target_worker_id=schedule.target_worker_id,
            capability_id=schedule.capability_id,
            require_online=False,
        )

        # Authoritative risk classification (cannot be downgraded below capability tier)
        effective_risk = UnifiedRiskClassifier.classify(
            action=schedule.capability_id,
            tool_name=schedule.capability_id,
            arguments=schedule.arguments,
            declared_risk=UnifiedRiskClassifier.max_risk(cap_risk, schedule.declared_risk),
        )
        schedule.declared_risk = effective_risk
        if effective_risk == UnifiedRiskLevel.CRITICAL:
            raise DistributedSchedulePolicyError(
                "CRITICAL risk operations are prohibited from distributed autonomous scheduling."
            )
        if effective_risk in (UnifiedRiskLevel.MEDIUM, UnifiedRiskLevel.HIGH):
            schedule.requires_approval = True
            # Safe misfire posture for non-LOW risk schedules: never auto-execute missed high-risk tasks
            if schedule.misfire_policy == DistributedMisfirePolicy.RUN_ONCE:
                schedule.misfire_policy = DistributedMisfirePolicy.SKIP
        return effective_risk

    def validate_dispatch(
        self,
        schedule: DistributedSchedule,
        *,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[bool, str, str]:
        """Fail-closed dispatch-time verification. Returns (allowed, reason_code, reason)."""
        if not self.config.enabled:
            return False, "DISTRIBUTED_SCHEDULING_DISABLED", "Distributed scheduling is disabled."

        stopped, stop_reason = self._is_emergency_stopped_or_unknown()
        if stopped:
            return False, "EMERGENCY_STOP_ACTIVE", stop_reason

        cur = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cur_ts = cur.timestamp()
        if schedule.status == DistributedScheduleStatus.CANCELLED:
            return False, "SCHEDULE_CANCELLED", f"Schedule '{schedule.schedule_id}' is CANCELLED."
        if schedule.status == DistributedScheduleStatus.PAUSED:
            return False, "SCHEDULE_PAUSED", f"Schedule '{schedule.schedule_id}' is PAUSED."
        if schedule.status == DistributedScheduleStatus.EXPIRED or (
            schedule.expires_at_utc is not None and cur_ts > float(schedule.expires_at_utc)
        ):
            return False, "SCHEDULE_EXPIRED", f"Schedule '{schedule.schedule_id}' expired."
        if schedule.execution_limit is not None and schedule.execution_count >= schedule.execution_limit:
            return False, "EXECUTION_LIMIT_REACHED", "Execution limit reached."
        if schedule.args_digest != canonical_args_digest(schedule.arguments or {}):
            return False, "ARGUMENT_TAMPER_DETECTED", "Schedule argument digest mismatch."

        try:
            self.validate_worker_and_capability(
                target_worker_id=schedule.target_worker_id,
                capability_id=schedule.capability_id,
                require_online=self.config.require_worker_online_for_dispatch,
            )
        except DistributedSchedulePolicyError as exc:
            msg = str(exc)
            code = "WORKER_OFFLINE" if "(offline)" in msg else "WORKER_OR_CAPABILITY_DENIED"
            return False, code, msg

        return True, "ALLOWED", "Dispatch policy checks passed."
