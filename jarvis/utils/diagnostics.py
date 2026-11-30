"""Hardware telemetry and subsystem health diagnostics."""

from __future__ import annotations

import logging
import platform
import shutil
from datetime import datetime
from typing import Any, Dict, List

logger = logging.getLogger("jarvis.diagnostics")


def get_audio_devices() -> Dict[str, List[Dict[str, Any]]]:
    """Inspect and list input and output audio hardware."""
    devices = {"inputs": [], "outputs": []}
    try:
        import sounddevice as sd
        all_devs = sd.query_devices()
        for idx, dev in enumerate(all_devs):
            info = {
                "id": idx,
                "name": dev.get("name", f"Device #{idx}"),
                "channels": dev.get("max_input_channels", 0) or dev.get("max_output_channels", 0),
                "default_samplerate": dev.get("default_samplerate", 44100),
            }
            if dev.get("max_input_channels", 0) > 0:
                devices["inputs"].append(info)
            if dev.get("max_output_channels", 0) > 0:
                devices["outputs"].append(info)
    except Exception as exc:
        logger.debug(f"Audio device query failed: {exc}")
    return devices


def get_system_vitals() -> Dict[str, Any]:
    """Retrieve system CPU, memory, and disk telemetry."""
    vitals: Dict[str, Any] = {
        "os": f"Windows {platform.release()} ({platform.architecture()[0]})",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu_percent": 0.0,
        "memory_percent": 0.0,
        "memory_free_gb": 0.0,
        "memory_total_gb": 0.0,
        "disk_free_gb": 0.0,
        "disk_total_gb": 0.0,
    }
    try:
        import psutil
        vitals["cpu_percent"] = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        vitals["memory_percent"] = mem.percent
        vitals["memory_free_gb"] = round(mem.available / (1024 ** 3), 1)
        vitals["memory_total_gb"] = round(mem.total / (1024 ** 3), 1)
        disk = psutil.disk_usage("C:\\")
        vitals["disk_free_gb"] = round(disk.free / (1024 ** 3), 1)
        vitals["disk_total_gb"] = round(disk.total / (1024 ** 3), 1)
    except Exception:
        try:
            usage = shutil.disk_usage("C:\\")
            vitals["disk_free_gb"] = round(usage.free / (1024 ** 3), 1)
            vitals["disk_total_gb"] = round(usage.total / (1024 ** 3), 1)
        except Exception:
            pass
    return vitals
