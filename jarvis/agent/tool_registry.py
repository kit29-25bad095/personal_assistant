"""Structured Tool Registry with Typed Schemas, Risk Tiers, and Verification for JARVIS."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("jarvis.agent.tool_registry")


class RiskLevel(str, Enum):
    """Categorization of tool actions by operational impact and risk."""

    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    EXTERNAL_NETWORK = "external_network"
    FILE_DELETION = "file_deletion"
    SYSTEM_CONFIG = "system_config"
    CRITICAL = "critical"


@dataclass
class ToolResult:
    """Standardized outcome from tool execution."""

    success: bool
    output: Any
    error: Optional[str] = None
    execution_time_seconds: float = 0.0
    is_verified: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "output": self.output,
            "error": self.error,
            "execution_time_seconds": round(self.execution_time_seconds, 4),
            "is_verified": self.is_verified,
            "metadata": self.metadata,
        }


@dataclass
class ToolDefinition:
    """Formal specification of an executable agent tool."""

    name: str
    description: str
    input_schema: Dict[str, Any]  # e.g., {"query": {"type": "str", "required": True}}
    output_schema: Dict[str, Any]
    risk_level: RiskLevel = RiskLevel.READ_ONLY
    permission_required: bool = False
    timeout_seconds: float = 10.0
    is_read_only: bool = True
    is_reversible: bool = True
    handler: Optional[Callable[[Dict[str, Any]], ToolResult]] = None
    verifier: Optional[Callable[[Dict[str, Any], ToolResult], bool]] = None


class ToolRegistry:
    """Central repository managing tool registration, schema validation, and execution."""

    def __init__(self, authorization_service: Optional[Any] = None) -> None:
        self._tools: Dict[str, ToolDefinition] = {}
        self._authorization_service: Optional[Any] = authorization_service
        self._lock = threading.RLock()

    def attach_authorization_service(self, authorization_service: Any) -> None:
        """Bind the central Phase T11 authorization service for fail-closed tool enforcement."""
        self._authorization_service = authorization_service

    def register(self, tool: ToolDefinition) -> None:
        """Register a new tool specification."""
        clean_name = tool.name.strip().lower()
        if not clean_name:
            raise ValueError("Tool name cannot be empty.")
        with self._lock:
            self._tools[clean_name] = tool
        logger.debug(f"Registered tool '{clean_name}' (Risk: {tool.risk_level.value})")

    def unregister(self, name: str) -> bool:
        """Remove a tool from the registry."""
        clean_name = name.strip().lower()
        with self._lock:
            return self._tools.pop(clean_name, None) is not None

    def get(self, name: str) -> Optional[ToolDefinition]:
        """Fetch tool definition by name."""
        with self._lock:
            return self._tools.get(name.strip().lower())

    def list_tools(self) -> List[ToolDefinition]:
        """Return list of all registered tool definitions."""
        with self._lock:
            return list(self._tools.values())

    def list_tool_names(self) -> List[str]:
        """Return all registered tool names."""
        with self._lock:
            return list(self._tools.keys())

    def get_tool_catalog_for_prompt(self) -> str:
        """Format registered tools as structured text for LLM reasoning."""
        with self._lock:
            tools_snapshot = list(self._tools.values())
        lines = []
        for tool in tools_snapshot:
            params = []
            for p_name, p_meta in tool.input_schema.items():
                req = "required" if p_meta.get("required", False) else "optional"
                p_type = p_meta.get("type", "string")
                params.append(f"{p_name}: {p_type} ({req})")
            param_str = ", ".join(params) if params else "none"
            lines.append(
                f"- {tool.name}: {tool.description} | Params: [{param_str}] | Risk: {tool.risk_level.value}"
            )
        return "\n".join(lines)

    def validate_arguments(self, tool_name: str, arguments: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Validate argument dictionary against tool's input schema."""
        tool = self.get(tool_name)
        if not tool:
            return False, f"Unknown tool '{tool_name}'."

        for param_name, meta in tool.input_schema.items():
            is_req = meta.get("required", False)
            expected_type = meta.get("type", "string").lower()

            if is_req and param_name not in arguments:
                return False, f"Missing required parameter '{param_name}' for tool '{tool_name}'."

            if param_name in arguments:
                val = arguments[param_name]
                if expected_type in ("str", "string") and not isinstance(val, str):
                    return False, f"Parameter '{param_name}' must be a string, got {type(val).__name__}."
                elif expected_type in ("int", "integer") and not isinstance(val, int):
                    return False, f"Parameter '{param_name}' must be an integer, got {type(val).__name__}."
                elif expected_type in ("float", "number") and not isinstance(val, (int, float)):
                    return False, f"Parameter '{param_name}' must be a number, got {type(val).__name__}."
                elif expected_type in ("bool", "boolean") and not isinstance(val, bool):
                    return False, f"Parameter '{param_name}' must be a boolean, got {type(val).__name__}."
                elif expected_type in ("dict", "object") and not isinstance(val, dict):
                    return False, f"Parameter '{param_name}' must be a dictionary, got {type(val).__name__}."
                elif expected_type in ("list", "array") and not isinstance(val, list):
                    return False, f"Parameter '{param_name}' must be a list, got {type(val).__name__}."

        return True, None

    def execute(self, tool_name: str, arguments: Dict[str, Any]) -> ToolResult:
        """Validate, centrally authorize, and execute a tool with timing and observation verification."""
        raw_args = dict(arguments or {})
        auth_token = raw_args.pop("_approval_token", None)
        session_id = str(raw_args.pop("_session_id", "default") or "default")
        subject_type = str(raw_args.pop("_subject_type", "user_interactive") or "user_interactive")
        is_voice = bool(raw_args.pop("_is_voice", False))
        reauthenticated = bool(raw_args.pop("_reauthenticated", False))
        task_id = str(raw_args.pop("_task_id", "") or "")
        plan_id = str(raw_args.pop("_plan_id", "") or "")
        plan_version = int(raw_args.pop("_plan_version", 1) or 1)
        is_background = bool(raw_args.pop("_is_background", False))
        integration_id = str(raw_args.pop("_integration_id", "") or "")

        tool = self.get(tool_name)

        # Central fail-closed Phase T11 Authorization Gate (even unknown tools are evaluated & audited)
        if self._authorization_service is not None:
            from jarvis.security.authorization_service import map_tool_risk_to_unified
            from jarvis.security.models import AuthorizationRequest, SubjectContext

            subj = SubjectContext(
                session_id=session_id,
                subject_id="local_user" if not is_background else subject_type,
                subject_type=subject_type,
                is_voice=is_voice,
                plan_id=plan_id,
                plan_version=plan_version,
                task_id=task_id,
            )
            req = AuthorizationRequest(
                action=tool_name,
                tool_name=tool_name,
                integration_id=integration_id,
                resource=str(raw_args.get("path") or raw_args.get("app") or raw_args.get("target") or ""),
                arguments=raw_args,
                declared_risk=(
                    map_tool_risk_to_unified(tool.risk_level, tool.permission_required)
                    if tool
                    else None
                ),
                is_background=is_background,
                requested_by_ai=(subject_type == "ai_model"),
                approval_token=auth_token,
                reauthenticated=reauthenticated,
                unknown_operation=(tool is None),
                metadata={
                    "permission_required": bool(tool.permission_required) if tool else True,
                },
            )
            try:
                decision = self._authorization_service.authorize(subj, req)
            except Exception as exc:
                logger.error(f"Central authorization service failure for '{tool_name}': {exc}")
                return ToolResult(
                    success=False,
                    output=None,
                    error=f"Authorization service error; execution denied (fail-closed): {exc}",
                    is_verified=False,
                    metadata={
                        "decision": "DENY",
                        "policy_rule": "AUTH_SERVICE_UNAVAILABLE",
                    },
                )
            if not decision.allowed:
                return ToolResult(
                    success=False,
                    output=None,
                    error=decision.prompt_text or decision.reason,
                    is_verified=False,
                    metadata={
                        "decision": decision.decision.value,
                        "decision_id": decision.decision_id,
                        "policy_rule": decision.policy_rule,
                    },
                )

        if not tool:
            return ToolResult(
                success=False,
                output=None,
                error=f"Tool '{tool_name}' is not registered in the tool registry.",
            )

        if not tool.handler:
            return ToolResult(
                success=False,
                output=None,
                error=f"Tool '{tool_name}' has no registered execution handler.",
            )

        # Validate arguments against schema
        is_valid, validation_err = self.validate_arguments(tool_name, raw_args)
        if not is_valid:
            return ToolResult(
                success=False,
                output=None,
                error=validation_err,
            )

        t0 = time.time()
        try:
            result = tool.handler(raw_args)
            elapsed = time.time() - t0
            result.execution_time_seconds = elapsed

            # Post-execution state verification
            if tool.verifier and result.success:
                try:
                    result.is_verified = tool.verifier(raw_args, result)
                except Exception as v_exc:
                    logger.warning(f"Verifier failed for tool '{tool_name}': {v_exc}")
                    result.is_verified = False
            else:
                result.is_verified = result.success

            return result
        except Exception as exc:
            elapsed = time.time() - t0
            logger.error(f"Execution failure in tool '{tool_name}': {exc}", exc_info=True)
            return ToolResult(
                success=False,
                output=None,
                error=f"Execution error in tool '{tool_name}': {exc}",
                execution_time_seconds=elapsed,
                is_verified=False,
            )
