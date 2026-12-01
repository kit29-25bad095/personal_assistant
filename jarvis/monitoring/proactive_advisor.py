"""Grounded advisory AI explanations and T5 plan proposals (strictly non-executing)."""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from jarvis.monitoring.models import (
    AdvisorySuggestion,
    AlertRecord,
    MetricSample,
    MonitorDefinition,
)
from jarvis.monitoring.monitoring_events import MonitorEventEmitter, MonitorEventType
from jarvis.planner.models import PlanStatus, TaskPlan
from jarvis.planner.task_planner import TaskPlanner

logger = logging.getLogger("jarvis.monitoring.advisor")


class ProactiveAdvisor:
    """Generates strictly grounded, advisory-only explanations and candidate T5 plans.

    Never fabricates metrics, never modifies observed readings, and never executes actions.
    """

    def __init__(
        self,
        planner: Optional[TaskPlanner] = None,
        events: Optional[MonitorEventEmitter] = None,
    ) -> None:
        self.planner = planner
        self.events = events

    def analyze_alert(
        self,
        alert: AlertRecord,
        monitor: Optional[MonitorDefinition] = None,
        latest_metrics: Optional[Dict[str, MetricSample]] = None,
        prepare_plan: bool = False,
    ) -> AdvisorySuggestion:
        """Synthesize observed facts, conservative root-cause explanation, and safe recommendations."""
        facts: List[str] = [
            f"Alert [{alert.alert_id}] Severity={alert.severity.value}: {alert.title}",
            f"Observed Value: {alert.observed_value or 'N/A'} (Condition: {alert.expected_condition or 'N/A'})",
        ]
        if alert.related_task_id:
            facts.append(f"Linked T6 Execution Task ID: {alert.related_task_id}")
        if alert.related_schedule_id:
            facts.append(f"Linked T7 Schedule ID: {alert.related_schedule_id}")

        if latest_metrics:
            for m_key in ("cpu_percent", "memory_percent", "memory_free_gb", "disk_free_gb", "battery_percent"):
                s = latest_metrics.get(m_key)
                if s and s.available:
                    facts.append(f"Current {m_key}: {s.value}{s.unit}")

        explanation, suggestions = self._infer_advisory(alert, monitor)

        proposed_plan_id: Optional[str] = None
        proposed_plan_summary: Optional[str] = None
        requires_approval = True

        # Optionally prepare (but NEVER execute) a validated TaskPlan via T5 Planner
        if prepare_plan and self.planner and monitor and monitor.proposed_objective:
            try:
                plan: TaskPlan = self.planner.plan_objective(monitor.proposed_objective)
                if plan.status in (PlanStatus.VALID, PlanStatus.VALID_WITH_LIMITATIONS):
                    proposed_plan_id = plan.plan_id
                    proposed_plan_summary = plan.summary
                    requires_approval = True  # Proactive plans always require user review/confirmation
                    if self.events:
                        self.events.emit(
                            MonitorEventType.PLAN_PREPARED,
                            monitor_id=monitor.monitor_id,
                            alert_id=alert.alert_id,
                            outcome="ADVISORY_PLAN_READY",
                            metadata={"plan_id": plan.plan_id, "summary": plan.summary},
                        )
            except Exception as exc:
                logger.warning(f"Advisory plan preparation skipped safely: {exc}")

        suggestion = AdvisorySuggestion(
            alert_id=alert.alert_id,
            observed_facts=facts,
            inferred_explanation=explanation,
            suggested_actions=suggestions,
            proposed_plan_id=proposed_plan_id,
            proposed_plan_summary=proposed_plan_summary,
            requires_approval=requires_approval,
            is_advisory_only=True,
        )

        if self.events:
            self.events.emit(
                MonitorEventType.ADVISORY_GENERATED,
                monitor_id=alert.monitor_id,
                alert_id=alert.alert_id,
                outcome="ADVISORY_READY",
                metadata={"facts_count": len(facts)},
            )

        return suggestion

    @staticmethod
    def _infer_advisory(
        alert: AlertRecord,
        monitor: Optional[MonitorDefinition],
    ) -> tuple[str, List[str]]:
        metric = (monitor.metric if monitor else "").lower()
        title_low = alert.title.lower()

        if "memory" in metric or "memory" in title_low:
            return (
                "Inferred assessment: Sustained elevated RAM usage may indicate memory-heavy active desktop applications or background caches.",
                [
                    "Review running high-memory applications manually before closing unneeded tabs or editors.",
                    "Check system vitals trend; consider increasing threshold if normal workload requires high RAM.",
                ],
            )
        if "cpu" in metric or "cpu" in title_low:
            return (
                "Inferred assessment: Sustained CPU load indicates active compute workloads, indexing, or background local AI inference.",
                [
                    "Inspect top CPU consumers via Task Manager.",
                    "Avoid starting heavy background plans until CPU load subsides.",
                ],
            )
        if "disk" in metric or "disk" in title_low:
            return (
                "Inferred assessment: Available storage space dropped below safe threshold, which can impair system updates and SQLite WAL writes.",
                [
                    "Review Downloads and temporary folders manually or request a user-confirmed cache cleanup plan.",
                ],
            )
        if "battery" in metric or "battery" in title_low:
            return (
                "Inferred assessment: Battery level is low while operating unplugged; abrupt power loss could interrupt active desktop workflows.",
                [
                    "Connect AC power adapter to prevent unscheduled shutdown.",
                    "Pause non-essential autonomous tasks until power stabilizes.",
                ],
            )
        if "network" in metric or "network" in title_low:
            return (
                "Inferred assessment: No active non-loopback network interface detected; cloud-dependent tools will degrade to local-only mode.",
                [
                    "Check Wi-Fi/Ethernet adapter connection.",
                    "Local Ollama, SQLite, and local voice tools remain operational offline.",
                ],
            )
        if "app_" in metric or "unresponsive" in title_low or "terminated" in title_low:
            return (
                "Inferred assessment: Monitored application stopped running or stopped responding to Windows UI messages.",
                [
                    "Verify whether you closed the application intentionally or if a crash occurred.",
                    "Restart the application manually or approve a relaunch plan.",
                ],
            )
        if alert.related_task_id or "execution" in title_low or "approval" in title_low:
            return (
                "Inferred assessment: An execution workflow encountered a failure, unknown external outcome, or awaits explicit authorization.",
                [
                    "Open Execution Monitor ('⚡ TASKS') to inspect failed step logs or approve/reject pending tokens.",
                    "Do not blindly retry tasks marked UNKNOWN_OUTCOME until verifying external desktop state.",
                ],
            )
        if alert.related_schedule_id or "schedule" in title_low:
            return (
                "Inferred assessment: A persistent schedule failed dispatch or policy validation.",
                [
                    "Open Scheduler Monitor ('📅 SCHED') to inspect missed-run or dispatch failure rationale.",
                ],
            )

        return (
            "Inferred assessment: Observed monitoring condition crossed configured threshold.",
            ["Inspect the observed value and monitor configuration in the Monitoring Dashboard."],
        )
