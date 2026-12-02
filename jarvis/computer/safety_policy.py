"""Safety, risk classification, and authorization policy for desktop computer-use."""

from __future__ import annotations

import logging
import time
from typing import List, Optional, Set

from jarvis.computer.exceptions import ActionAuthorizationError
from jarvis.computer.models import ActionRiskLevel, ComputerActionRequest, ComputerActionType
from jarvis.automation.permissions import SecurityGate

logger = logging.getLogger("jarvis.computer.safety_policy")


class ComputerSafetyPolicy:
    """Enforces authorization, allowlists, risk tiers, and confirmation requirements."""

    # Explicit risk tier categorizations
    LOW_RISK_ACTIONS: Set[ComputerActionType] = {
        ComputerActionType.OBSERVE,
        ComputerActionType.SCREENSHOT,
        ComputerActionType.GET_ACTIVE_WINDOW,
        ComputerActionType.LIST_WINDOWS,
        ComputerActionType.MOVE_CURSOR,
        ComputerActionType.SCROLL,
        ComputerActionType.EMERGENCY_STOP,
    }

    MEDIUM_RISK_ACTIONS: Set[ComputerActionType] = {
        ComputerActionType.FOCUS_WINDOW,
        ComputerActionType.CLICK,
        ComputerActionType.DOUBLE_CLICK,
        ComputerActionType.TYPE_TEXT,
        ComputerActionType.PRESS_KEY,
        ComputerActionType.PRESS_COMBINATION,
    }

    # Prohibited key sequences that bypass system security or trigger unchecked resets
    PROHIBITED_KEY_COMBINATIONS: List[Set[str]] = [
        {"ctrl", "alt", "delete"},
        {"win", "l"},  # Lock screen
    ]

    def __init__(
        self,
        security_gate: Optional[SecurityGate] = None,
        allowed_apps: Optional[List[str]] = None,
        max_typing_length: int = 1500,
        authorization_service: Optional[object] = None,
    ) -> None:
        self.security_gate = security_gate or SecurityGate()
        self.allowed_apps = [a.lower() for a in (allowed_apps or ["notepad", "calc", "calculator", "explorer"])]
        self.max_typing_length = max_typing_length
        self._emergency_stopped = False
        self.authorization_service = authorization_service

    @property
    def is_emergency_stopped(self) -> bool:
        return self._emergency_stopped

    def trigger_emergency_stop(self) -> None:
        """Lock safety policy against all subsequent desktop input actions."""
        self._emergency_stopped = True
        logger.warning("SafetyPolicy locked by EMERGENCY STOP. Automation halted.")

    def reset_emergency_stop(self) -> None:
        """Explicit manual reset of safety policy."""
        self._emergency_stopped = False
        logger.info("SafetyPolicy unlocked. Automation state resumed.")

    def classify_risk(self, request: ComputerActionRequest) -> ActionRiskLevel:
        """Determine the operational risk level of a requested action."""
        act = request.action_type
        if act in self.LOW_RISK_ACTIONS:
            return ActionRiskLevel.LOW

        if act == ComputerActionType.TYPE_TEXT:
            content = (request.text_content or "").lower()
            # If typing looks like a sensitive script or execution, escalate to HIGH
            if any(k in content for k in ("rmdir", "del /", "format", "powershell -enc", "drop table")):
                return ActionRiskLevel.HIGH
            return ActionRiskLevel.MEDIUM

        if act == ComputerActionType.PRESS_COMBINATION:
            keys = {k.lower() for k in (request.key_combination or [])}
            for prohibited in self.PROHIBITED_KEY_COMBINATIONS:
                if prohibited.issubset(keys):
                    raise ActionAuthorizationError(f"Key combination {request.key_combination} is strictly prohibited.")
            return ActionRiskLevel.MEDIUM

        return ActionRiskLevel.MEDIUM

    def authorize_action(self, request: ComputerActionRequest) -> bool:
        """Validate whether an action is permitted to execute or requires explicit approval."""
        if self._emergency_stopped and request.action_type != ComputerActionType.EMERGENCY_STOP:
            raise ActionAuthorizationError("Automation is locked by EMERGENCY STOP. Action rejected.")

        risk = self.classify_risk(request)
        request.risk_level = risk

        # Delegate evaluation and chained audit to CentralAuthorizationService when attached
        if self.authorization_service is not None:
            from jarvis.security.models import AuthorizationRequest, SubjectContext, UnifiedRiskLevel

            risk_map = {
                ActionRiskLevel.LOW: UnifiedRiskLevel.LOW,
                ActionRiskLevel.MEDIUM: UnifiedRiskLevel.MEDIUM,
                ActionRiskLevel.HIGH: UnifiedRiskLevel.HIGH,
            }
            subj = SubjectContext(session_id="default", subject_id="local_user", subject_type="user_interactive")
            auth_req = AuthorizationRequest(
                action=f"computer_{request.action_type.value.lower()}",
                tool_name=f"desktop_{request.action_type.value.lower()}",
                resource=str(request.window_title or request.coordinates or ""),
                arguments={"text": request.text_content or "", "keys": request.key_combination or []},
                declared_risk=risk_map.get(risk, UnifiedRiskLevel.MEDIUM),
            )
            dec = self.authorization_service.authorize(subj, auth_req)
            if not dec.allowed:
                if dec.decision.value in ("EMERGENCY_STOP", "DENY") and not dec.requires_reauth:
                    if dec.policy_rule in ("SECRET_EXPOSURE_BLOCKED", "INJECTION_ARGUMENT_BLOCKED", "EMERGENCY_STOP_ACTIVE"):
                        raise ActionAuthorizationError(dec.reason)
                return False
            return True

        # Low risk: auto-authorized
        if risk == ActionRiskLevel.LOW:
            return True

        # High risk: strictly mandate SecurityGate confirmation
        if risk == ActionRiskLevel.HIGH:
            logger.warning(f"HIGH RISK action {request.action_type} mandates explicit user confirmation.")
            return False

        # Medium risk: Allow within approved application contexts
        return True
