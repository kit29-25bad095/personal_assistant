# Phase T13 — Stress, Concurrency, Resilience & Recovery Test Plan

## 1. Test Engineering Principles

- All stress, fault-injection, database corruption, and concurrency tests run strictly against temporary directories (`tempfile.TemporaryDirectory`), isolated SQLite databases, deterministic mocks, and local loopback sockets.
- Zero tests mutate `data/jarvis.db`, user workspace files, Windows registry, or real desktop sessions.
- Every thread pool, executor, and assistant instance is deterministically drained and stopped inside `try ... finally` / `tearDown`.
- All loops and soak runs are bounded by explicit iteration counts and wall-clock timeouts.

## 2. Planned Test Modules (`tests/reliability/`)

| Module | Coverage Scope |
| :--- | :--- |
| `test_lifecycle_reliability.py` | Startup/shutdown cycles, shutdown during active request/TTS/STT/execution/scheduler/monitoring, repeated `stop()`, partial-init rollback & cleanup, DB/optional init failure, single-instance conflict & stale lock recovery |
| `test_concurrency_reliability.py` | Concurrent queries, concurrent memory read/write, concurrent task submit/cancel, concurrent scheduler ticks & monitoring alerts, tool registry mutation under load, live permission revocation, concurrent `EmergencyStop`, duplicate events, correlation ID uniqueness |
| `test_database_reliability.py` | SQLite WAL concurrent readers/writers, rollback on mid-transaction failure, lock contention, schema migration idempotency, hot backup & restore verification, corrupted DB & invalid file handling, FTS index consistency on delete, audit hash-chain tamper detection |
| `test_execution_recovery.py` | Max-step plans (`25` steps), DAG dependencies, step timeouts, cancellation before/during execution/approval, approval expiry/replay/arg-tamper, interrupted `RUNNING` task recovery, `UNKNOWN_OUTCOME` non-replay |
| `test_scheduler_reliability.py` | Near-ceiling stored schedules, simultaneous due occurrences, timezone & DST transitions, duplicate idempotency suppression, missed-run policies, worker saturation, background denial, DB unavailable during tick |
| `test_monitoring_reliability.py` | Ceiling `40` monitors, min `2.0s` interval enforcement, sensor error/exception resilience, sustained threshold + hysteresis + cooldown + dedup, alert history bounds (`500`), restart recovery, advisory-only medium/high blocking |
| `test_voice_resilience.py` | Missing/disconnected mic, speaker/TTS error, STT timeout, empty/invalid transcript, duplicate recognition/wake-word false positive, voice abort & TTS barge-in, multilingual Tamil/Tanglish/Hindi/Hinglish preservation |
| `test_provider_resilience.py` | Local HTTP fault server covering connection refused, timeout, HTTP 400/401/403/429/500, malformed JSON, empty/slow response, circuit breaker OPEN/HALF_OPEN, Ollama unreachable/timeout/bad JSON + no unauthorized cloud fallback |
| `test_resource_limits.py` | Reproducible benchmark script & unit assertions measuring startup, shutdown, RSS deltas across soak iterations, thread count delta, listener set stability, bounded queues, and GUI responsiveness |
| `test_security_stress.py` | Concurrent `EmergencyStop`, concurrent approval token race/replay, argument tampering, live permission revocation, session expiry, prompt injection inside memory & tool output, secret redaction in audit exports, path/symlink traversal |
| `test_fault_injection.py` | Full 14-row boundary fault-injection matrix across Ollama, STT, TTS, DB, Scheduler, Monitoring, Integration timeout, Credentials, AuthService, EmergencyStop, GUI close, Crash recovery, Disk write fail, Malformed tool output |
