# PHASE T10 RECOVERY & RELIABILITY POLICY
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T10 — Tool Ecosystem & Integrations  

---

## 1. Fault Tolerance & Recovery Rules
- **Offline Core Autonomy:** `local.windows_apps`, `local.filesystem`, and `local.windows_system` run 100% offline (`NetworkRequirement.OFFLINE`). Disabled or unreachable external services degrade in isolation without impacting core voice, HUD, planning, memory, or local tools.
- **Circuit Breaker (`CircuitBreakerManager`):** Opens automatically after 3 consecutive failures (`CLOSED -> OPEN`), rejects calls immediately with `PROVIDER_UNAVAILABLE` until cooldown expires (`HALF_OPEN`), and closes cleanly upon verified success.
- **Retry & Unknown Outcome Protection:** Idempotent read failures (`NETWORK_UNAVAILABLE`, `TIMEOUT`, `RATE_LIMITED`, `PROVIDER_UNAVAILABLE`) retry up to 2 times with bounded exponential backoff + jitter (honoring `Retry-After`). Non-idempotent side-effecting timeouts emit `ErrorCategory.UNKNOWN_OUTCOME` (`is_unknown_outcome=True`) and halt automatic retry.
- **Rate Limits & Clean Shutdown:** `IntegrationRateLimiter` enforces per-provider and per-tool sliding-window limits plus concurrent request caps. `IntegrationService.stop()` cleanly drains both health and execution worker pools during `JarvisAssistant.stop()`.
