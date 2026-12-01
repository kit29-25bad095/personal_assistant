"""Sustained threshold evaluation, observation windows, hysteresis, and recovery detection."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from jarvis.monitoring.models import (
    ConditionOperator,
    MetricSample,
    MonitorDefinition,
    MonitorState,
)

logger = logging.getLogger("jarvis.monitoring.evaluator")


@dataclass
class EvaluationOutcome:
    """Result of evaluating a MetricSample against a MonitorDefinition."""
    should_trigger: bool = False
    should_recover: bool = False
    is_available: bool = True
    is_breaching_now: bool = False
    observed_display: str = ""
    reason: str = ""


class ConditionEvaluator:
    """Evaluates raw metric samples with sustained duration windows and hysteresis."""

    def __init__(self) -> None:
        self._breach_started_at: Dict[str, Optional[float]] = {}

    def restore_state(self, monitor_id: str, breached_since: Optional[float] = None) -> None:
        """Restore persisted breach tracking timestamp upon startup recovery."""
        self._breach_started_at[monitor_id] = breached_since

    def clear_state(self, monitor_id: str) -> None:
        self._breach_started_at.pop(monitor_id, None)

    def evaluate(
        self,
        monitor: MonitorDefinition,
        sample: MetricSample,
        now_ts: float,
    ) -> EvaluationOutcome:
        """Evaluate sample against monitor rule, duration window, and hysteresis."""
        if not sample.available or sample.value is None:
            # Unavailable metric is explicitly distinct from healthy data (never triggers false alarm)
            self._breach_started_at[monitor.monitor_id] = None
            return EvaluationOutcome(
                should_trigger=False,
                should_recover=False,
                is_available=False,
                observed_display=f"UNAVAILABLE ({sample.error or 'no data'})",
                reason=sample.error or "Metric unavailable",
            )

        val_str = f"{sample.value}{sample.unit}" if sample.unit and sample.unit != "bool" else str(sample.value)
        is_currently_triggered = monitor.state == MonitorState.TRIGGERED

        breached = self._check_operator(
            operator=monitor.operator,
            value=sample.value,
            threshold=monitor.threshold,
            hysteresis=0.0,
        )

        # Hysteresis recovery check when already TRIGGERED
        if is_currently_triggered:
            still_in_band = self._check_operator(
                operator=monitor.operator,
                value=sample.value,
                threshold=monitor.threshold,
                hysteresis=monitor.hysteresis,
                recovery_check=True,
            )
            if not still_in_band:
                self._breach_started_at[monitor.monitor_id] = None
                return EvaluationOutcome(
                    should_trigger=False,
                    should_recover=True,
                    is_available=True,
                    is_breaching_now=False,
                    observed_display=val_str,
                    reason=f"Metric '{monitor.metric}' ({val_str}) returned inside healthy hysteresis band.",
                )
            return EvaluationOutcome(
                should_trigger=False,
                should_recover=False,
                is_available=True,
                is_breaching_now=True,
                observed_display=val_str,
                reason="Condition remains sustained.",
            )

        # Currently ACTIVE (not yet triggered)
        if not breached:
            self._breach_started_at[monitor.monitor_id] = None
            return EvaluationOutcome(
                should_trigger=False,
                should_recover=False,
                is_available=True,
                is_breaching_now=False,
                observed_display=val_str,
                reason="Healthy",
            )

        # Condition is breaching; check sustained duration window
        start_ts = self._breach_started_at.get(monitor.monitor_id)
        if start_ts is None:
            start_ts = now_ts
            self._breach_started_at[monitor.monitor_id] = start_ts

        elapsed = now_ts - start_ts
        if elapsed >= monitor.duration_seconds:
            return EvaluationOutcome(
                should_trigger=True,
                should_recover=False,
                is_available=True,
                is_breaching_now=True,
                observed_display=val_str,
                reason=(
                    f"Condition {monitor.metric} {monitor.operator.value} {monitor.threshold} "
                    f"sustained for {elapsed:.1f}s (observed={val_str})."
                ),
            )

        return EvaluationOutcome(
            should_trigger=False,
            should_recover=False,
            is_available=True,
            is_breaching_now=True,
            observed_display=val_str,
            reason=f"Condition breaching ({elapsed:.1f}s / {monitor.duration_seconds:.1f}s window).",
        )

    @staticmethod
    def _check_operator(
        operator: ConditionOperator,
        value: Any,
        threshold: Optional[float],
        hysteresis: float = 0.0,
        recovery_check: bool = False,
    ) -> bool:
        """Evaluate operator, incorporating hysteresis band during recovery checks."""
        if operator == ConditionOperator.ABSENT:
            return bool(value == 0 or value is False)
        if operator == ConditionOperator.UNRESPONSIVE:
            return bool(value == 0 or value is False)
        if operator == ConditionOperator.FAILED:
            return bool(value == 1 or value is True)

        try:
            num_val = float(value)
        except (TypeError, ValueError):
            return False

        if threshold is None:
            return False

        h = hysteresis if recovery_check else 0.0

        if operator == ConditionOperator.GT:
            return num_val > (threshold - h) if recovery_check else num_val > threshold
        if operator == ConditionOperator.GTE:
            return num_val >= (threshold - h) if recovery_check else num_val >= threshold
        if operator == ConditionOperator.LT:
            return num_val < (threshold + h) if recovery_check else num_val < threshold
        if operator == ConditionOperator.LTE:
            return num_val <= (threshold + h) if recovery_check else num_val <= threshold
        if operator == ConditionOperator.EQ:
            return abs(num_val - threshold) <= 1e-6
        if operator == ConditionOperator.NEQ:
            return abs(num_val - threshold) > 1e-6

        return False
