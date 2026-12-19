"""Bounded background scheduler engine with crash recovery, missed-run handling, and clock injection."""

from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable, List, Optional

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.scheduler.idempotency import IdempotencyGuard
from jarvis.scheduler.missed_run_policy import MissedRunEvaluator
from jarvis.scheduler.models import (
    OccurrenceState,
    ScheduleOccurrence,
    ScheduleRecord,
    ScheduleState,
    ScheduleType,
)
from jarvis.scheduler.occurrence_manager import OccurrenceManager
from jarvis.scheduler.recurrence import RecurrenceEngine
from jarvis.scheduler.schedule_dispatcher import DispatchOutcome, ScheduleDispatcher
from jarvis.scheduler.schedule_events import ScheduleEventEmitter, ScheduleEventType
from jarvis.scheduler.schedule_policy import SchedulePolicy
from jarvis.scheduler.schedule_repository import ScheduleRepository
from jarvis.scheduler.schedule_state_machine import ScheduleStateMachine

logger = logging.getLogger("jarvis.scheduler.engine")


class SchedulerEngine:
    """Coordinates schedule polling, atomic occurrence claims, bounded dispatch, and recovery."""

    def __init__(
        self,
        repository: ScheduleRepository,
        recurrence: RecurrenceEngine,
        missed_run_evaluator: MissedRunEvaluator,
        idempotency: IdempotencyGuard,
        occurrence_manager: OccurrenceManager,
        dispatcher: ScheduleDispatcher,
        policy: SchedulePolicy,
        events: ScheduleEventEmitter,
        state_machine: Optional[ScheduleStateMachine] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        clock: Optional[Callable[[], datetime]] = None,
        worker_id: str = "scheduler_main",
    ) -> None:
        self.repository = repository
        self.recurrence = recurrence
        self.missed_evaluator = missed_run_evaluator
        self.idempotency = idempotency
        self.occurrence_manager = occurrence_manager
        self.dispatcher = dispatcher
        self.policy = policy
        self.events = events
        self.state_machine = state_machine or ScheduleStateMachine()
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.worker_id = worker_id

        self._stop_event = threading.Event()
        self._accepting_dispatches = False
        self._thread: Optional[threading.Thread] = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._queue: queue.Queue[tuple[ScheduleRecord, ScheduleOccurrence]] = queue.Queue(
            maxsize=max(1, self.policy.config.max_queued_occurrences)
        )
        self._lock = threading.Lock()
        self._status_listeners: List[Callable[[Dict], None]] = []
        self._tick_hooks: List[Callable[[datetime, bool], None]] = []

    def register_tick_hook(self, hook: Callable[[datetime, bool], None]) -> None:
        """Register an optional bounded tick hook (e.g. Hub distributed scheduling)."""
        with self._lock:
            if hook not in self._tick_hooks:
                self._tick_hooks.append(hook)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def register_status_listener(self, listener: Callable[[Dict], None]) -> None:
        with self._lock:
            if listener not in self._status_listeners:
                self._status_listeners.append(listener)

    def _notify_status(self, info: Dict) -> None:
        for listener in list(self._status_listeners):
            try:
                listener(info)
            except Exception as exc:
                logger.debug(f"Scheduler status listener error: {exc}")

    def start(self) -> bool:
        """Recover interrupted state, evaluate overdue schedules, and start polling thread."""
        with self._lock:
            if self.is_running:
                return True
            self._stop_event.clear()
            self._accepting_dispatches = True
            self._executor = ThreadPoolExecutor(
                max_workers=max(1, self.policy.config.max_concurrent_dispatches),
                thread_name_prefix="JarvisSchedExec",
            )
            self.recover_on_startup()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="JarvisAdvancedScheduler",
                daemon=True,
            )
            self._thread.start()
            self._notify_status({"state": "RUNNING", "timestamp": time.time()})
            logger.info("SchedulerEngine started.")
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Gracefully stop accepting dispatches, drain bounded workers, and shutdown."""
        with self._lock:
            self._accepting_dispatches = False
            self._stop_event.set()
            thread = self._thread
            executor = self._executor
            self._thread = None
            self._executor = None

        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        if executor:
            executor.shutdown(wait=True, cancel_futures=False)

        self.events.emit(
            ScheduleEventType.SCHEDULER_SHUTDOWN,
            schedule_id="SYSTEM",
            outcome="STOPPED",
            metadata={"worker_id": self.worker_id},
        )
        self._notify_status({"state": "STOPPED", "timestamp": time.time()})
        logger.info("SchedulerEngine stopped gracefully.")

    def recover_on_startup(self) -> int:
        """Reconcile interrupted occurrences and emit startup recovery audit event."""
        reconciled = self.occurrence_manager.reconcile_interrupted_occurrences()
        self.events.emit(
            ScheduleEventType.SCHEDULER_RESTART,
            schedule_id="SYSTEM",
            outcome="RECOVERED",
            metadata={"reconciled_occurrences": len(reconciled), "worker_id": self.worker_id},
        )
        return len(reconciled)

    def _poll_loop(self) -> None:
        """Non-blocking periodic check loop."""
        interval = max(0.1, self.policy.config.poll_interval_seconds)
        while not self._stop_event.is_set():
            try:
                self.tick(dispatch_async=True)
            except Exception as exc:
                logger.error(f"Error during scheduler poll tick: {exc}")

            slept = 0.0
            while slept < interval and not self._stop_event.is_set():
                step = min(0.2, interval - slept)
                time.sleep(step)
                slept += step

    def tick(
        self,
        now_utc: Optional[datetime] = None,
        dispatch_async: bool = False,
    ) -> List[DispatchOutcome]:
        """Evaluate due/overdue schedules up to now_utc, apply missed-run policies, and dispatch.

        When dispatch_async=False (e.g., deterministic testing), dispatches execute synchronously
        and their outcomes are returned immediately.
        """
        if self.emergency_stop.is_stopped():
            return []

        now = now_utc or self.clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        now_ts = now.timestamp()

        due_schedules = self.repository.get_due_schedules(now_ts)
        outcomes: List[DispatchOutcome] = []

        for schedule in due_schedules:
            if self._stop_event.is_set() or self.emergency_stop.is_stopped():
                break

            # Evaluate end_date / execution_limit expiry before dispatching
            if self._check_schedule_completion_or_expiry(schedule, now_ts):
                continue

            decision = self.missed_evaluator.evaluate(schedule, now)

            # 1. Record skipped occurrences cleanly
            for skipped_dt in decision.skipped_timestamps_utc:
                self.occurrence_manager.record_skipped_occurrence(
                    schedule=schedule,
                    scheduled_for_utc=skipped_dt,
                    reason=decision.skip_reason,
                )
                schedule.missed_count += 1
                self.events.emit(
                    ScheduleEventType.OCCURRENCE_MISSED,
                    schedule_id=schedule.schedule_id,
                    outcome="SKIPPED",
                    metadata={
                        "scheduled_for_utc": skipped_dt.isoformat(),
                        "reason": decision.skip_reason,
                    },
                )

            # 2. Advance schedule's next_run_utc BEFORE dispatching so repeated ticks cannot double-queue
            self._advance_schedule_next_run(schedule, decision.next_future_utc, now_ts)

            # 3. Claim & dispatch eligible run timestamps
            for run_dt in decision.run_timestamps_utc:
                is_missed = (now - run_dt).total_seconds() > self.policy.config.grace_window_seconds
                occ = self.occurrence_manager.build_occurrence(
                    schedule=schedule,
                    scheduled_for_utc=run_dt,
                    is_missed=is_missed,
                    missed_reason=decision.skip_reason if is_missed else None,
                )

                # Atomic idempotency claim
                if not self.idempotency.try_claim(occ, self.worker_id):
                    continue

                if dispatch_async and self._executor is not None and self._accepting_dispatches:
                    try:
                        self._queue.put_nowait((schedule, occ))
                        self._executor.submit(self._dispatch_worker_task)
                    except queue.Full:
                        logger.warning(
                            f"Bounded scheduler queue full ({self._queue.maxsize}); skipping enqueue for '{occ.occurrence_id}'."
                        )
                        self.occurrence_manager.mark_failed(
                            occ, "Scheduler dispatch queue full; execution deferred/rejected."
                        )
                else:
                    outcome = self._execute_claimed_occurrence(schedule, occ)
                    outcomes.append(outcome)

        for hook in list(self._tick_hooks):
            if self._stop_event.is_set() or self.emergency_stop.is_stopped():
                break
            try:
                hook(now, dispatch_async)
            except Exception as exc:
                logger.error(f"Scheduler tick hook error: {exc}")

        return outcomes

    def _dispatch_worker_task(self) -> None:
        """Worker entrypoint consuming one bounded queued occurrence."""
        try:
            schedule, occ = self._queue.get_nowait()
        except queue.Empty:
            return
        try:
            if not self._accepting_dispatches or self.emergency_stop.is_stopped():
                self.occurrence_manager.mark_failed(
                    occ, "Scheduler shutting down or EmergencyStop active before dispatch."
                )
                return
            self._execute_claimed_occurrence(schedule, occ)
        finally:
            self._queue.task_done()

    def _execute_claimed_occurrence(
        self,
        schedule: ScheduleRecord,
        occ: ScheduleOccurrence,
    ) -> DispatchOutcome:
        """Dispatch occurrence via ScheduleDispatcher and update schedule metrics."""
        # Re-read fresh schedule from repository to ensure edits/pause/disable since queue time are honored!
        fresh_schedule = self.repository.get_schedule(schedule.schedule_id)
        if not fresh_schedule:
            msg = f"Schedule '{schedule.schedule_id}' was deleted prior to dispatch."
            self.occurrence_manager.mark_failed(occ, msg)
            return DispatchOutcome(success=False, occurrence_state=occ.state, error=msg, message=msg)

        outcome = self.dispatcher.dispatch_occurrence(fresh_schedule, occ)

        # Update runtime counters cleanly on fresh schedule record
        fresh_schedule.last_run_utc = occ.dispatched_at or time.time()
        fresh_schedule.last_occurrence_id = occ.occurrence_id
        if outcome.t6_task_id:
            fresh_schedule.last_execution_id = outcome.t6_task_id
        fresh_schedule.execution_count += 1
        fresh_schedule.updated_at = time.time()

        if not outcome.success:
            fresh_schedule.failure_count += 1
            fresh_schedule.last_error = outcome.error
        else:
            fresh_schedule.last_error = None

        # Check completion if ONE_TIME or execution limit reached
        if fresh_schedule.schedule_type == ScheduleType.ONE_TIME:
            if fresh_schedule.status == ScheduleState.ACTIVE:
                fresh_schedule.status = self.state_machine.transition_schedule(
                    fresh_schedule.status, ScheduleState.COMPLETED, fresh_schedule.schedule_id
                )
                fresh_schedule.next_run_utc = None
                self.events.emit(
                    ScheduleEventType.SCHEDULE_COMPLETED,
                    schedule_id=fresh_schedule.schedule_id,
                    occurrence_id=occ.occurrence_id,
                    outcome="COMPLETED",
                )
        elif (
            fresh_schedule.execution_limit is not None
            and fresh_schedule.execution_count >= fresh_schedule.execution_limit
        ):
            if fresh_schedule.status == ScheduleState.ACTIVE:
                fresh_schedule.status = self.state_machine.transition_schedule(
                    fresh_schedule.status, ScheduleState.COMPLETED, fresh_schedule.schedule_id
                )
                fresh_schedule.next_run_utc = None
                self.events.emit(
                    ScheduleEventType.SCHEDULE_COMPLETED,
                    schedule_id=fresh_schedule.schedule_id,
                    occurrence_id=occ.occurrence_id,
                    outcome="LIMIT_REACHED",
                )

        self.repository.save_schedule(fresh_schedule)
        self._notify_status({"schedule_id": fresh_schedule.schedule_id, "outcome": outcome.occurrence_state.value})
        return outcome

    def _advance_schedule_next_run(
        self,
        schedule: ScheduleRecord,
        next_future_utc: Optional[datetime],
        now_ts: float,
    ) -> None:
        if schedule.schedule_type == ScheduleType.ONE_TIME:
            schedule.next_run_utc = None
        else:
            if next_future_utc is None:
                schedule.next_run_utc = None
                if schedule.status == ScheduleState.ACTIVE:
                    schedule.status = self.state_machine.transition_schedule(
                        schedule.status, ScheduleState.EXPIRED, schedule.schedule_id
                    )
                    self.events.emit(
                        ScheduleEventType.SCHEDULE_EXPIRED,
                        schedule_id=schedule.schedule_id,
                        outcome="EXPIRED",
                    )
            else:
                schedule.next_run_utc = next_future_utc.timestamp()

        schedule.updated_at = now_ts
        self.repository.save_schedule(schedule)

    def _check_schedule_completion_or_expiry(self, schedule: ScheduleRecord, now_ts: float) -> bool:
        """Expire schedule if end_date passed or execution_limit exhausted before due occurrence."""
        if schedule.end_date_utc is not None and now_ts > schedule.end_date_utc:
            schedule.status = self.state_machine.transition_schedule(
                schedule.status, ScheduleState.EXPIRED, schedule.schedule_id
            )
            schedule.next_run_utc = None
            schedule.updated_at = now_ts
            self.repository.save_schedule(schedule)
            self.events.emit(
                ScheduleEventType.SCHEDULE_EXPIRED,
                schedule_id=schedule.schedule_id,
                outcome="END_DATE_PASSED",
            )
            return True

        if schedule.execution_limit is not None and schedule.execution_count >= schedule.execution_limit:
            schedule.status = self.state_machine.transition_schedule(
                schedule.status, ScheduleState.COMPLETED, schedule.schedule_id
            )
            schedule.next_run_utc = None
            schedule.updated_at = now_ts
            self.repository.save_schedule(schedule)
            self.events.emit(
                ScheduleEventType.SCHEDULE_COMPLETED,
                schedule_id=schedule.schedule_id,
                outcome="LIMIT_REACHED",
            )
            return True

        return False
