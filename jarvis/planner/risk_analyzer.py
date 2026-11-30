"""Performs risk evaluation and authorization requirement analysis for plan steps."""

from __future__ import annotations

import logging
from typing import List, Optional

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry
from jarvis.planner.models import PlanRiskSummary, PlanStep, StepRiskLevel

logger = logging.getLogger("jarvis.planner.risk_analyzer")


class RiskAnalyzer:
    """Evaluates individual step and aggregate plan risk against SecurityGate policies."""

    def __init__(self, tool_registry: Optional[ToolRegistry] = None) -> None:
        self.tool_registry = tool_registry

    def analyze_step_risk(self, step: PlanStep, tool_def: Optional[ToolDefinition] = None) -> StepRiskLevel:
        """Classify operational risk for a discrete step."""
        # 1. Base classification from ToolDefinition if available
        if tool_def:
            if tool_def.risk_level in (RiskLevel.CRITICAL, RiskLevel.SYSTEM_CONFIG):
                step.requires_approval = True
                step.approval_reason = f"Tool '{tool_def.name}' modifies system configuration or has critical impact."
                step.is_reversible = False
                return StepRiskLevel.HIGH
            elif tool_def.risk_level == RiskLevel.FILE_DELETION:
                step.requires_approval = True
                step.approval_reason = f"Tool '{tool_def.name}' performs permanent data deletion."
                step.is_reversible = False
                return StepRiskLevel.HIGH
            elif tool_def.risk_level in (RiskLevel.REVERSIBLE, RiskLevel.EXTERNAL_NETWORK):
                return StepRiskLevel.MEDIUM
            elif tool_def.risk_level == RiskLevel.READ_ONLY:
                return StepRiskLevel.LOW

        # 2. Heuristic evaluation of step action objective
        desc = (step.action_objective or "").lower()
        if any(k in desc for k in ("delete", "purge", "rmdir", "format", "reboot", "shutdown", "purchase", "send email")):
            step.requires_approval = True
            step.approval_reason = f"Action objective '{step.action_objective}' involves consequential or irreversible operations."
            step.is_reversible = False
            return StepRiskLevel.HIGH

        if any(k in desc for k in ("type", "click", "save", "write", "focus")):
            return StepRiskLevel.MEDIUM

        return StepRiskLevel.LOW

    def summarize_plan_risk(self, steps: List[PlanStep]) -> PlanRiskSummary:
        """Calculate the composite risk tier and approval requirements for the entire plan."""
        high_risk_count = 0
        requires_approval_count = 0
        irreversible_count = 0
        external_count = 0
        approval_reasons: List[str] = []

        for s in steps:
            if s.risk_level in (StepRiskLevel.HIGH, StepRiskLevel.CRITICAL):
                high_risk_count += 1
            if s.requires_approval:
                requires_approval_count += 1
                if s.approval_reason and s.approval_reason not in approval_reasons:
                    approval_reasons.append(s.approval_reason)
            if not s.is_reversible:
                irreversible_count += 1
            if s.has_external_effects:
                external_count += 1

        if high_risk_count > 0:
            overall = StepRiskLevel.HIGH
        elif any(s.risk_level == StepRiskLevel.MEDIUM for s in steps):
            overall = StepRiskLevel.MEDIUM
        else:
            overall = StepRiskLevel.LOW

        return PlanRiskSummary(
            overall_risk=overall,
            high_risk_step_count=high_risk_count,
            requires_approval_step_count=requires_approval_count,
            approval_required=(requires_approval_count > 0),
            approval_reasons=approval_reasons,
            irreversible_step_count=irreversible_count,
            external_effect_count=external_count,
        )
