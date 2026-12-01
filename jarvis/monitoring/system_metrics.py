"""Safe, non-invasive Windows system health metric collector."""

from __future__ import annotations

import logging
import os
import socket
import time
from typing import Callable, Dict, List, Optional

from jarvis.monitoring.models import MetricSample

logger = logging.getLogger("jarvis.monitoring.system_metrics")


class SystemMetricsCollector:
    """Collects bounded OS telemetry while clearly distinguishing unavailable sensors."""

    def __init__(
        self,
        custom_sampler: Optional[Callable[[float], Dict[str, MetricSample]]] = None,
        disk_drive: str = "C:\\",
    ) -> None:
        self._custom_sampler = custom_sampler
        self.disk_drive = disk_drive
        self._last_cpu_prime = False

    def collect_all(self, now_ts: Optional[float] = None) -> Dict[str, MetricSample]:
        """Collect all supported Windows system health metrics safely."""
        ts = now_ts if now_ts is not None else time.time()
        if self._custom_sampler is not None:
            try:
                return self._custom_sampler(ts)
            except Exception as exc:
                logger.warning(f"Custom metric sampler raised exception: {exc}")
                return self._unavailable_bundle(ts, str(exc))

        samples: Dict[str, MetricSample] = {}

        try:
            import psutil
        except Exception as exc:
            return self._unavailable_bundle(ts, f"psutil unavailable: {exc}")

        # 1. CPU percent (non-blocking interval=None)
        try:
            cpu = float(psutil.cpu_percent(interval=None))
            if not self._last_cpu_prime:
                self._last_cpu_prime = True
            samples["cpu_percent"] = MetricSample("cpu_percent", round(cpu, 2), True, "%", ts)
        except Exception as exc:
            samples["cpu_percent"] = MetricSample("cpu_percent", None, False, "%", ts, error=str(exc))

        # 2. Memory utilization & availability
        try:
            mem = psutil.virtual_memory()
            free_gb = round(mem.available / (1024 ** 3), 2)
            total_gb = round(mem.total / (1024 ** 3), 2)
            samples["memory_percent"] = MetricSample(
                "memory_percent", round(float(mem.percent), 2), True, "%", ts,
                metadata={"total_gb": total_gb, "free_gb": free_gb},
            )
            samples["memory_free_gb"] = MetricSample("memory_free_gb", free_gb, True, "GB", ts)
        except Exception as exc:
            samples["memory_percent"] = MetricSample("memory_percent", None, False, "%", ts, error=str(exc))
            samples["memory_free_gb"] = MetricSample("memory_free_gb", None, False, "GB", ts, error=str(exc))

        # 3. Disk utilization, free space & basic health
        try:
            drive = self.disk_drive if os.name == "nt" else "/"
            disk = psutil.disk_usage(drive)
            free_gb = round(disk.free / (1024 ** 3), 2)
            total_gb = round(disk.total / (1024 ** 3), 2)
            samples["disk_usage_percent"] = MetricSample(
                "disk_usage_percent", round(float(disk.percent), 2), True, "%", ts,
                metadata={"drive": drive, "total_gb": total_gb, "free_gb": free_gb},
            )
            samples["disk_free_gb"] = MetricSample(
                "disk_free_gb", free_gb, True, "GB", ts,
                metadata={"drive": drive, "total_gb": total_gb},
            )
        except Exception as exc:
            samples["disk_usage_percent"] = MetricSample("disk_usage_percent", None, False, "%", ts, error=str(exc))
            samples["disk_free_gb"] = MetricSample("disk_free_gb", None, False, "GB", ts, error=str(exc))

        # 4. Battery & AC Power (explicitly unavailable if desktop has no battery sensor)
        try:
            batt = psutil.sensors_battery()
            if batt is None:
                samples["battery_percent"] = MetricSample(
                    "battery_percent", None, False, "%", ts, error="No battery sensor present"
                )
                samples["battery_charging"] = MetricSample(
                    "battery_charging", None, False, "bool", ts, error="No battery sensor present"
                )
                samples["ac_power"] = MetricSample("ac_power", True, True, "bool", ts, metadata={"assumed_desktop": True})
            else:
                samples["battery_percent"] = MetricSample(
                    "battery_percent", round(float(batt.percent), 1), True, "%", ts,
                    metadata={"power_plugged": bool(batt.power_plugged)},
                )
                samples["battery_charging"] = MetricSample(
                    "battery_charging", bool(batt.power_plugged), True, "bool", ts
                )
                samples["ac_power"] = MetricSample(
                    "ac_power", bool(batt.power_plugged), True, "bool", ts
                )
        except Exception as exc:
            samples["battery_percent"] = MetricSample("battery_percent", None, False, "%", ts, error=str(exc))
            samples["battery_charging"] = MetricSample("battery_charging", None, False, "bool", ts, error=str(exc))
            samples["ac_power"] = MetricSample("ac_power", None, False, "bool", ts, error=str(exc))

        # 5. System uptime
        try:
            boot_ts = psutil.boot_time()
            uptime_sec = max(0.0, time.time() - boot_ts)
            samples["uptime_seconds"] = MetricSample("uptime_seconds", round(uptime_sec, 1), True, "s", ts)
        except Exception as exc:
            samples["uptime_seconds"] = MetricSample("uptime_seconds", None, False, "s", ts, error=str(exc))

        # 6. Network interface availability & connectivity (no packet inspection!)
        try:
            stats = psutil.net_if_stats()
            active_ifaces: List[str] = [
                name for name, st in stats.items()
                if st.isup and not name.lower().startswith("loopback") and name.lower() != "lo"
            ]
            has_iface = len(active_ifaces) > 0
            # Passive local socket address check (no external traffic payload)
            samples["network_connected"] = MetricSample(
                "network_connected",
                1.0 if has_iface else 0.0,
                True,
                "state",
                ts,
                metadata={"active_interfaces": active_ifaces[:10]},
            )
        except Exception as exc:
            samples["network_connected"] = MetricSample(
                "network_connected", None, False, "state", ts, error=str(exc)
            )

        return samples

    @staticmethod
    def _unavailable_bundle(ts: float, error: str) -> Dict[str, MetricSample]:
        keys = [
            "cpu_percent", "memory_percent", "memory_free_gb",
            "disk_usage_percent", "disk_free_gb", "battery_percent",
            "battery_charging", "ac_power", "uptime_seconds", "network_connected",
        ]
        return {k: MetricSample(k, None, False, "", ts, error=error) for k in keys}
