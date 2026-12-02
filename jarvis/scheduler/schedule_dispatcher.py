"""Secure dispatcher linking validated scheduled occurrences to T5 Planner and T6 Execution."""

from __future__ import annotations

import copy
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_models import TaskExecutionRecord, TaskState
from jarvis.planner.models import (
    ParsedObjective,
    PlanDependencyGraph,
    PlanRiskSummary,
    PlanStatus,
    PlanStep,
    StepRiskLevel,
    TaskPlan,
)
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler.exceptions import DispatchError, SchedulePolicyViolationError
from jarvis.scheduler.models import (
    OccurrenceState,
    ScheduleOccurrence,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleState,
)
from jarvis.scheduler.occurrence_manager import OccurrenceManager
from jarvis.scheduler.schedule_events import ScheduleEventEmitter, ScheduleEventType
from jarvis.scheduler.schedule_policy import SchedulePolicy

logger = logging.getLogger("jarvis.scheduler.dispatcher")


@dataclass
class DispatchOutcome:
    """Result of dispatching a claimed occurrence."""
    success: bool
    occurrence_state: OccurrenceState
    t6_task_id: Optional[str] = None
    t6_task_state: Optional[TaskState] = None
    approval_required: bool = False
    approval_token: Optional[str] = None
    message: str = ""
    error: Optional[str] = None


class ScheduleDispatcher:
    """Validates, authorizes, plans (T5), and dispatches (T6) scheduled occurrences."""

    def __init__(
        self,
        planner: TaskPlanner,
        execution_manager: ExecutionManager,
        policy: SchedulePolicy,
        occurrence_manager: OccurrenceManager,
        events: ScheduleEventEmitter,
        emergency_stop: Optional[EmergencyStop] = None,
        on_reminder_due: Optional[Callable[[Dict[str, Any]], None]] = None,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.planner = planner
        self.execution_manager = execution_manager
        self.policy = policy
        self.occurrence_manager = occurrence_manager
        self.events = events
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.on_reminder_due = on_reminder_due
        self.authorization_service = authorization_service

    def dispatch_occurrence(
        self,
        schedule: ScheduleRecord,
        occurrence: ScheduleOccurrence,
    ) -> DispatchOutcome:
        """Execute strict dispatch workflow for an already-claimed occurrence."""
        self.events.emit(
            ScheduleEventType.DISPATCH_ATTEMPT,
            schedule_id=schedule.schedule_id,
            occurrence_id=occurrence.occurrence_id,
            metadata={"schedule_version": schedule.version, "action_type": schedule.action_type},
        )

        # 1. EmergencyStop takes absolute precedence
        if self.emergency_stop.is_stopped():
            msg = "Dispatch aborted: EmergencyStop is active."
            self.occurrence_manager.mark_failed(occurrence, msg)
            self.events.emit(
                ScheduleEventType.POLICY_REJECTED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="ABORTED_EMERGENCY_STOP",
                metadata={"reason": msg},
            )
            return DispatchOutcome(
                success=False,
                occurrence_state=occurrence.state,
                error=msg,
                message=msg,
            )

        # 2. Revalidate latest persisted schedule status & policy at dispatch time
        fresh = self.occurrence_manager.repository.get_schedule(schedule.schedule_id)
        if fresh is not None:
            schedule = fresh
        try:
            self.policy.validate_dispatch(schedule, plan=None)
        except SchedulePolicyViolationError as exc:
            self.occurrence_manager.mark_failed(occurrence, str(exc))
            self.events.emit(
                ScheduleEventType.POLICY_REJECTED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="REJECTED",
                metadata={"reason": str(exc)},
            )
            return DispatchOutcome(
                success=False,
                occurrence_state=occurrence.state,
                error=str(exc),
                message=str(exc),
            )

        # 2.5 Re-evaluate central security policy at dispatch time (prevents background privilege creep)
        if self.authorization_service is not None and (schedule.action_type != "reminder" or schedule.tool_name):
            from jarvis.security.models import AuthorizationRequest, SecurityDecisionType, SubjectContext

            subj = SubjectContext(
                session_id="default",
                subject_id=f"schedule:{schedule.schedule_id}",
                subject_type="scheduled_job",
                task_id=occurrence.occurrence_id,
            )
            req = AuthorizationRequest(
                action=schedule.tool_name or schedule.objective,
                tool_name=schedule.tool_name or "",
                arguments=dict(schedule.tool_input or {}),
                is_background=True,
                metadata={"requires_approval": bool(schedule.requires_approval)},
            )
            dec = self.authorization_service.authorize(subj, req)
            if dec.decision in (SecurityDecisionType.DENY, SecurityDecisionType.EMERGENCY_STOP):
                self.occurrence_manager.mark_failed(occurrence, dec.reason)
                self.events.emit(
                    ScheduleEventType.POLICY_REJECTED,
                    schedule_id=schedule.schedule_id,
                    occurrence_id=occurrence.occurrence_id,
                    outcome="CENTRAL_POLICY_DENIED",
                    metadata={"reason": dec.reason},
                )
                return DispatchOutcome(
                    success=False,
                    occurrence_state=occurrence.state,
                    error=dec.reason,
                    message=dec.reason,
                )

        # 3. Direct reminder delivery (non-automation text notification) if action_type == "reminder"
        # and no explicit multi-step T5 plan is attached
        if schedule.action_type == "reminder" and not schedule.linked_plan_json and not schedule.tool_name:
            return self._dispatch_reminder(schedule, occurrence)

        # 4. Plan / Revalidate via T5 Planner
        try:
            task_plan = self._prepare_validated_plan(schedule, occurrence)
            self.policy.validate_dispatch(schedule, plan=task_plan)
        except Exception as exc:
            err_msg = f"Plan validation or policy check failed before dispatch: {exc}"
            self.occurrence_manager.mark_failed(occurrence, err_msg)
            self.events.emit(
                ScheduleEventType.POLICY_REJECTED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="PLAN_REJECTED",
                metadata={"reason": err_msg},
            )
            return DispatchOutcome(
                success=False,
                occurrence_state=occurrence.state,
                error=err_msg,
                message=err_msg,
            )

        # 5. Enforce approval requirements on HIGH risk steps / plans (never auto-bypass)
        if schedule.risk_tier == ScheduleRiskTier.HIGH or schedule.requires_approval:
            for step in task_plan.steps:
                if step.risk_level in (StepRiskLevel.HIGH, StepRiskLevel.CRITICAL) or schedule.requires_approval:
                    step.requires_approval = True
            task_plan.risk_summary.approval_required = True

        # 6. Transition occurrence to DISPATCHED before invoking T6 so crash during dispatch
        # is detectable as UNKNOWN_OUTCOME instead of blind replay
        self.occurrence_manager.mark_dispatched(
            occurrence,
            plan_id=task_plan.plan_id,
            plan_version=task_plan.version,
        )
        self.events.emit(
            ScheduleEventType.DISPATCH_SUCCESS,
            schedule_id=schedule.schedule_id,
            occurrence_id=occurrence.occurrence_id,
            outcome="DISPATCHED_TO_T6",
            metadata={"plan_id": task_plan.plan_id, "plan_version": task_plan.version},
        )

        # 7. Dispatch to existing T6 ExecutionManager
        try:
            t6_task: TaskExecutionRecord = self.execution_manager.submit_plan(
                task_plan, execute_async=False
            )
        except Exception as exc:
            err_msg = f"T6 execution dispatch failed: {exc}"
            self.occurrence_manager.mark_failed(occurrence, err_msg)
            self.events.emit(
                ScheduleEventType.EXECUTION_FAILED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="T6_EXCEPTION",
                metadata={"error": err_msg},
            )
            return DispatchOutcome(
                success=False,
                occurrence_state=occurrence.state,
                error=err_msg,
                message=err_msg,
            )

        # 8. Link T6 execution task identity to occurrence
        occurrence.t6_task_id = t6_task.task_id
        occurrence.updated_at = time.time()
        self.events.emit(
            ScheduleEventType.EXECUTION_LINKED,
            schedule_id=schedule.schedule_id,
            occurrence_id=occurrence.occurrence_id,
            t6_task_id=t6_task.task_id,
            outcome=t6_task.state.value,
        )

        # 9. Reflect T6 result onto occurrence conservatively
        if t6_task.state == TaskState.WAITING_FOR_APPROVAL:
            occurrence.approval_required = True
            occurrence.approval_token = t6_task.pending_approval_token
            occurrence.outcome_summary = "Awaiting user approval before executing sensitive step."
            self.occurrence_manager.repository.save_occurrence(occurrence)
            self.events.emit(
                ScheduleEventType.APPROVAL_REQUIRED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                t6_task_id=t6_task.task_id,
                outcome="WAITING_FOR_APPROVAL",
                metadata={"approval_token": t6_task.pending_approval_token},
            )
            return DispatchOutcome(
                success=True,
                occurrence_state=occurrence.state,
                t6_task_id=t6_task.task_id,
                t6_task_state=t6_task.state,
                approval_required=True,
                approval_token=t6_task.pending_approval_token,
                message=occurrence.outcome_summary,
            )

        if t6_task.state == TaskState.COMPLETED:
            summary = t6_task.final_outcome or "Scheduled execution completed and verified."
            self.occurrence_manager.mark_completed(
                occurrence, outcome_summary=summary, t6_task_id=t6_task.task_id
            )
            self.events.emit(
                ScheduleEventType.EXECUTION_COMPLETED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                t6_task_id=t6_task.task_id,
                outcome="COMPLETED",
                metadata={"summary": summary},
            )
            return DispatchOutcome(
                success=True,
                occurrence_state=occurrence.state,
                t6_task_id=t6_task.task_id,
                t6_task_state=t6_task.state,
                message=summary,
            )

        # Handle FAILED / CANCELLED / PAUSED / RECOVERING
        err = t6_task.error_message or f"T6 execution ended in state {t6_task.state.value}"
        self.occurrence_manager.mark_failed(occurrence, err, t6_task_id=t6_task.task_id)
        self.events.emit(
            ScheduleEventType.EXECUTION_FAILED,
            schedule_id=schedule.schedule_id,
            occurrence_id=occurrence.occurrence_id,
            t6_task_id=t6_task.task_id,
            outcome=t6_task.state.value,
            metadata={"error": err},
        )
        return DispatchOutcome(
            success=False,
            occurrence_state=occurrence.state,
            t6_task_id=t6_task.task_id,
            t6_task_state=t6_task.state,
            error=err,
            message=err,
        )

    def _dispatch_reminder(
        self,
        schedule: ScheduleRecord,
        occurrence: ScheduleOccurrence,
    ) -> DispatchOutcome:
        """Deliver a safe scheduled reminder notification."""
        self.occurrence_manager.mark_dispatched(occurrence)
        payload = {
            "id": schedule.schedule_id,
            "occurrence_id": occurrence.occurrence_id,
            "message": schedule.objective or schedule.name,
            "is_overdue": occurrence.is_missed,
            "timezone": schedule.timezone_name,
            "scheduled_local": occurrence.scheduled_local_iso,
        }
        try:
            if self.on_reminder_due:
                self.on_reminder_due(payload)
            msg = f"Reminder delivered: {payload['message']}"
            self.occurrence_manager.mark_completed(occurrence, outcome_summary=msg)
            self.events.emit(
                ScheduleEventType.EXECUTION_COMPLETED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="REMINDER_DELIVERED",
                metadata={"message": payload["message"]},
            )
            return DispatchOutcome(
                success=True,
                occurrence_state=occurrence.state,
                message=msg,
            )
        except Exception as exc:
            err = f"Failed to deliver reminder notification: {exc}"
            self.occurrence_manager.mark_failed(occurrence, err)
            self.events.emit(
                ScheduleEventType.EXECUTION_FAILED,
                schedule_id=schedule.schedule_id,
                occurrence_id=occurrence.occurrence_id,
                outcome="REMINDER_FAILED",
                metadata={"error": err},
            )
            return DispatchOutcome(
                success=False,
                occurrence_state=occurrence.state,
                error=err,
                message=err,
            )

    def _prepare_validated_plan(
        self,
        schedule: ScheduleRecord,
        occurrence: ScheduleOccurrence,
    ) -> TaskPlan:
        """Obtain and revalidate a fresh occurrence-scoped TaskPlan from T5 Planner."""
        occ_suffix = occurrence.occurrence_id.replace("occ_", "")[:8]

        # Option A: Direct vetted tool invocation wrapped as single-step validated TaskPlan
        if schedule.action_type == "tool" and schedule.tool_name:
            tool_def = self.planner.tool_registry.get(schedule.tool_name)
            if not tool_def:
                raise DispatchError(f"Scheduled tool '{schedule.tool_name}' is not in ToolRegistry.")

            step_risk = StepRiskLevel.LOW
            req_appr = schedule.requires_approval or tool_def.permission_required
            if tool_def.risk_level.value == "critical":
                step_risk = StepRiskLevel.CRITICAL
                req_appr = True
            elif tool_def.risk_level.value in ("file_deletion", "system_config"):
                step_risk = StepRiskLevel.HIGH
                req_appr = True
            elif tool_def.risk_level.value in ("external_network", "reversible"):
                step_risk = StepRiskLevel.MEDIUM

            step = PlanStep(
                step_id=f"s_{occ_suffix}_1",
                sequence=1,
                title=schedule.name or f"Run {schedule.tool_name}",
                action_objective=schedule.objective,
                tool_name=schedule.tool_name,
                tool_input=dict(schedule.tool_input),
                expected_outcome="Tool executes safely",
                risk_level=step_risk,
                permission_required=tool_def.permission_required,
                requires_approval=req_appr,
                is_reversible=tool_def.is_reversible,
                has_external_effects=not tool_def.is_read_only,
            )
            graph = PlanDependencyGraph()
            graph.add_node(step.step_id)
            plan = TaskPlan(
                plan_id=f"plan_{schedule.schedule_id}_{occ_suffix}",
                version=schedule.linked_plan_version,
                objective=ParsedObjective(
                    raw_objective=schedule.objective,
                    normalized_objective=schedule.objective,
                    detected_intent="SCHEDULED_TOOL",
                ),
                summary=schedule.name or schedule.objective,
                steps=[step],
                dependency_graph=graph,
                risk_summary=PlanRiskSummary(
                    overall_risk=step_risk,
                    high_risk_step_count=1 if step_risk in (StepRiskLevel.HIGH, StepRiskLevel.CRITICAL) else 0,
                    requires_approval_step_count=1 if req_appr else 0,
                    approval_required=req_appr,
                ),
                expected_final_outcome="Tool action verified.",
                status=PlanStatus.DRAFT,
            )
            val = self.planner.plan_validator.validate(plan)
            if not val.is_valid:
                raise DispatchError(f"Scheduled tool plan invalid: {val.violations}")
            return plan

        # Option B: Stored pre-built TaskPlan snapshot -> reconstruct & revalidate
        if schedule.linked_plan_json:
            plan = self._deserialize_and_revalidate(schedule, occ_suffix)
            return plan

        # Option C: Natural language objective -> plan & validate freshly via T5 TaskPlanner
        plan = self.planner.plan_objective(schedule.objective)
        if plan.status in (PlanStatus.INVALID, PlanStatus.UNSUPPORTED, PlanStatus.NEEDS_CLARIFICATION):
            violations = plan.validation_result.violations if plan.validation_result else []
            raise DispatchError(
                f"T5 Planner could not produce valid executable plan (status={plan.status.value}): {violations}"
            )
        # Ensure unique execution plan_id per occurrence so T6 runs a fresh durable task
        plan.plan_id = f"plan_{schedule.schedule_id}_{occ_suffix}"
        return plan

    def _deserialize_and_revalidate(self, schedule: ScheduleRecord, occ_suffix: str) -> TaskPlan:
        """Reconstruct a TaskPlan from stored JSON and run T5 PlanValidator on it."""
        data = json.loads(schedule.linked_plan_json or "{}")
        steps = []
        graph = PlanDependencyGraph()

        for s_raw in data.get("steps", []):
            risk_lvl = StepRiskLevel(s_raw.get("risk_level", "LOW"))
            tname = s_raw.get("tool_name")
            tdef = self.planner.tool_registry.get(tname) if tname else None
            is_rev = bool(s_raw.get("is_reversible", tdef.is_reversible if tdef else True))
            has_ext = bool(s_raw.get("has_external_effects", (not tdef.is_read_only) if tdef else False))
            step = PlanStep(
                step_id=s_raw["step_id"],
                sequence=int(s_raw["sequence"]),
                title=s_raw["title"],
                action_objective=s_raw["action_objective"],
                tool_name=tname,
                tool_input=dict(s_raw.get("tool_input", {})),
                expected_outcome=s_raw.get("expected_outcome", ""),
                dependencies=list(s_raw.get("dependencies", [])),
                risk_level=risk_lvl,
                requires_approval=bool(s_raw.get("requires_approval", False)),
                approval_reason=s_raw.get("approval_reason"),
                verification_strategy=s_raw.get("verification_strategy", "observation"),
                is_reversible=is_rev,
                has_external_effects=has_ext,
            )
            steps.append(step)
            graph.add_node(step.step_id)
            for dep in step.dependencies:
                graph.add_dependency(step.step_id, dep)

        overall_risk = StepRiskLevel(data.get("overall_risk", "LOW"))
        req_appr = bool(data.get("requires_approval", False)) or any(s.requires_approval for s in steps)

        plan = TaskPlan(
            plan_id=f"plan_{schedule.schedule_id}_{occ_suffix}",
            version=int(data.get("version", schedule.linked_plan_version)),
            objective=ParsedObjective(
                raw_objective=schedule.objective,
                normalized_objective=data.get("objective", schedule.objective),
                detected_intent="SCHEDULED_PLAN",
            ),
            summary=data.get("summary", schedule.name),
            steps=steps,
            dependency_graph=graph,
            risk_summary=PlanRiskSummary(
                overall_risk=overall_risk,
                high_risk_step_count=sum(1 for s in steps if s.risk_level in (StepRiskLevel.HIGH, StepRiskLevel.CRITICAL)),
                requires_approval_step_count=sum(1 for s in steps if s.requires_approval),
                approval_required=req_appr,
            ),
            expected_final_outcome=data.get("expected_outcome", ""),
            status=PlanStatus.DRAFT,
        )

        # Crucial: Always re-validate plan against current ToolRegistry and PlanValidator!
        val_res = self.planner.plan_validator.validate(plan)
        if not val_res.is_valid:
            raise DispatchError(f"Stored plan failed revalidation: {val_res.violations}")
        return plan
