# Phase T13 — Resource & Performance Benchmarks

## 1. Benchmark Methodology & Tooling

- Reproducible benchmark script: [scripts/benchmark_reliability.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/scripts/benchmark_reliability.py)
- Command run: `.\.venv\Scripts\python.exe scripts\benchmark_reliability.py --cycles 3 --requests 30`
- Environment: Isolated temporary SQLite WAL database, offline `mock` reasoning engine, `memory_semantic_enabled=False`, explicit `gc.collect()` before and after soak window to isolate live heap growth from transient uncollected objects.

---

## 2. Observed Benchmark Results

| Metric | Measured Result | Proposed Safe Threshold | Status |
| :--- | :---: | :---: | :--- |
| **Average Startup Duration (3 cycles)** | `0.373 s` (warm); `2.072 s` (cold import baseline) | `< 15.0 s` | **PASS** |
| **Average Shutdown Duration (3 cycles)** | `0.411 s` | `< 10.0 s` | **PASS** |
| **Pre-Soak Process RSS** | `102.25 MB` | — | Measured |
| **Post-Soak Process RSS (30 mixed ops)** | `104.37 MB` | — | Measured |
| **Soak RSS Delta** | **`+2.12 MB`** | `< 40.0 MB` over 30-op soak | **PASS (Bounded)** |
| **Threads Before Soak** | `4` | — | Measured |
| **Threads After Soak** | `4` (`0` thread leak) | `<= baseline + 2` | **PASS** |
| **Threads Post-Stop** | `1` (main thread only) | `1` | **PASS** |
| **Average Request Latency** | `29.85 ms` | `< 500.0 ms` | **PASS** |
| **p95 Request Latency** | `46.18 ms` | `< 500.0 ms` | **PASS** |
| **Benchmark SQLite DB File Size** | `413,696 bytes` (~404 KB) | — | Measured |

## 3. UI Dialog Open/Close Stability (`test_resource_limits.py`)

- Repeated offscreen instantiation and closing of `JarvisMainWindow` + `SecurityCenterDialog` (3 iterations) confirmed `notification_listeners` returns exactly to baseline length upon unregistration with zero growing listener lists or crashes.

> **Engineering Note:** A 30-operation soak shows a small `+2.12 MB` RSS delta largely attributable to SQLite page/FTS caching and Python allocator warm pools rather than an unbounded leak, though multi-hour production soak testing remains interactive/long-horizon scope.
