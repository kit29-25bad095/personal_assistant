"""Restart recovery and deduplication/cooldown state restoration for Monitoring."""

from __future__ import annotations

import logging
from typing import List

from jarvis.monitoring.cooldown_manager import CooldownManager
from jarvis.monitoring.models import MonitorState
from jarvis.monitoring.monitor_repository import MonitorRepository
from jarvis.monitoring.monitoring_events import MonitorEventEmitter, MonitorEventType

logger = logging.getLogger("jarvis.monitoring.recovery")


class MonitoringRecoveryManager:
    """Restores persisted deduplication keys, cooldowns, and active monitor states cleanly on startup."""

    def __init__(
        self,
        repository: MonitorRepository,
        cooldown_manager: CooldownManager,
        events: MonitorEventEmitter,
    ) -> None:
        self.repository = repository
        self.cooldown = cooldown_manager
        self.events = events

    def recover_state(self) -> int:
        """Restore unresolved dedup states and cooldowns without creating duplicate alerts on restart."""
        active_dedups = self.repository.list_active_dedup_states()
        for row in active_dedups:
            mon_id = row["monitor_id"]
            last_notif = row.get("last_notified_at")
            if last_notif:
                self.cooldown.restore_cooldown(mon_id, float(last_notif))

        # Recover any monitors stuck in RECOVERING or transient ERROR cleanly
        monitors = self.repository.list_monitors(limit=200)
        restored = 0
        for mon in monitors:
            if mon.enabled and mon.state == MonitorState.RECOVERING:
                mon.state = MonitorState.ACTIVE
                self.repository.save_monitor(mon)
                restored += 1

        self.events.emit(
            MonitorEventType.RECOVERY_RESTORED,
            monitor_id="SYSTEM",
            outcome="RESTORED",
            metadata={
                "restored_dedup_count": len(active_dedups),
                "reconciled_monitors": restored,
            },
        )
        return len(active_dedups)
