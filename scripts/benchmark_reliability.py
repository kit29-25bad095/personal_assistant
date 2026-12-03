"""Reproducible, bounded resource & latency benchmark runner for Personal J.A.R.V.I.S. (Phase T13)."""

from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant


def run_benchmark(cycles: int = 2, requests: int = 30) -> dict:
    """Measure startup/shutdown cycles, soak RSS delta, threads, DB size, and p95 latency."""
    proc = psutil.Process(os.getpid())
    startup_times = []
    shutdown_times = []

    with tempfile.TemporaryDirectory() as tmp:
        cfg = JarvisConfig(
            db_path=Path(tmp) / "bench.db",
            llm_provider="mock",
            memory_semantic_enabled=False,
            n8n_enabled=False,
        )

        # 1. Startup/shutdown cycles
        for _ in range(max(1, cycles)):
            t0 = time.perf_counter()
            inst = JarvisAssistant(cfg)
            startup_times.append(time.perf_counter() - t0)
            t1 = time.perf_counter()
            inst.stop()
            shutdown_times.append(time.perf_counter() - t1)

        # 2. Soak workload measurement
        inst = JarvisAssistant(cfg)
        latencies_ms = []
        try:
            inst.process("what time is it")
            gc.collect()
            rss_before = proc.memory_info().rss / (1024 * 1024)
            threads_before = threading.active_count()

            for i in range(max(1, requests)):
                t0 = time.perf_counter()
                if i % 3 == 0:
                    inst.process("what time is it")
                elif i % 3 == 1:
                    inst.memory_service.remember(
                        f"Benchmark entry #{i}: target SLA under 100ms.",
                        title=f"Bench-{i}",
                        project_id="bench",
                    )
                else:
                    inst.context_builder.assemble_context(user_query=f"Bench-{i - 1}", session_id="bench")
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            gc.collect()
            rss_after = proc.memory_info().rss / (1024 * 1024)
            threads_after = threading.active_count()
        finally:
            inst.stop()

        threads_post_stop = threading.active_count()
        db_size_bytes = (Path(tmp) / "bench.db").stat().st_size

    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, max(0, int(len(sorted_lat) * 0.95) - 1))
    return {
        "cycles": cycles,
        "requests": requests,
        "startup_avg_s": round(statistics.mean(startup_times), 3),
        "shutdown_avg_s": round(statistics.mean(shutdown_times), 3),
        "rss_before_mb": round(rss_before, 2),
        "rss_after_mb": round(rss_after, 2),
        "rss_delta_mb": round(rss_after - rss_before, 2),
        "threads_before": threads_before,
        "threads_after": threads_after,
        "threads_post_stop": threads_post_stop,
        "latency_avg_ms": round(statistics.mean(latencies_ms), 2),
        "latency_p95_ms": round(sorted_lat[p95_idx], 2),
        "db_size_bytes": db_size_bytes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run JARVIS Phase T13 bounded reliability benchmark")
    parser.add_argument("--cycles", type=int, default=2, help="Startup/shutdown iterations")
    parser.add_argument("--requests", type=int, default=30, help="Soak operation iterations")
    args = parser.parse_args()
    report = run_benchmark(cycles=args.cycles, requests=args.requests)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
