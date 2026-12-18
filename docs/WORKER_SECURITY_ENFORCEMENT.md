# Worker-Side Security Enforcement (`WorkerSecurityBoundary`)

## 1. Zero-Trust Boundary on Workers

Implemented in `jarvis/distributed/security/worker_enforcement.py` (`WorkerSecurityBoundary`), every J.A.R.V.I.S. worker evaluates incoming remote operations independently before any future execution engine can touch local OS resources.

A worker treats all remote inputs as untrusted and never skips checks because an mTLS peer is the Hub or because a Hub payload asserts `"allowed": true`.

## 2. Fail-Closed Ordered Verification Pipeline (`authorize_incoming_operation`)

| Step | Check | Failure Code |
| --- | --- | --- |
| 1 | Local policy & `SecurityGate` & Hub public key available | `FAIL_CLOSED_POLICY_UNAVAILABLE` |
| 2 | Authenticated `sender_node_id == hub_id` and Hub cert fingerprint match (constant-time `hmac.compare_digest`) | `INVALID_HUB_IDENTITY` / `INVALID_HUB_CERT` |
| 3 | Request `worker_node_id == self.worker_node_id` & request not expired | `RECIPIENT_MISMATCH` / `REQUEST_EXPIRED` |
| 4 | Worker `emergency_stop_state == "CLEAR"` (`"UNKNOWN"` or `"STOPPED"` both fail closed!) | `EMERGENCY_STOP_BLOCKED` |
| 5 | Active, unrevoked, unexpired `WorkerLease` | `LEASE_MISSING_OR_EXPIRED` |
| 6 | Present `DistributedApprovalToken` with valid Ed25519 signature under Hub public key | `MISSING_OR_MALFORMED_TOKEN` / `INVALID_TOKEN_SIGNATURE` |
| 7 | Token unexpired, `token.emergency_stop_generation > _last_stop_generation`, not in local `_consumed_tokens` | `TOKEN_EXPIRED` / `TOKEN_INVALIDATED_BY_STOP` / `TOKEN_REPLAY` |
| 8 | Token `hub_id`, `worker_node_id`, `worker_cert_fingerprint`, `operation_id`, `operation_type`, `approved_capability`, `resource_scope`, and `args_digest` match request exactly | `TOKEN_*_MISMATCH` / `TOKEN_ARGS_TAMPERED` |
| 9 | Capability not in `FORBIDDEN_REMOTE_CAPABILITY_NAMES` and in worker `allowed_capabilities`; `app.*` args verified against `SecurityGate.is_app_allowed()`; resource verified against `allowed_resource_prefixes` | `LOCAL_CAPABILITY_DENIED` / `LOCAL_SECURITY_GATE_DENIED` / `LOCAL_RESOURCE_DENIED` |
| 10 | Record token ID in `_consumed_tokens` if `max_uses == 1` | `AUTHORIZED` |

## 3. Initial Boot & Bounded Lease Behavior

- On startup, `WorkerSecurityBoundary` initializes with `_emergency_stop_state = "UNKNOWN"` and `_lease = None`.
- Protected remote operations cannot run until the worker verifies a Hub-signed `WorkerLease` (`apply_worker_lease`), which carries strictly increasing `lease_version`, current `emergency_stop_generation`, and bounded expiration (`DEFAULT_LEASE_TTL_SECONDS = 60s`).
- If connectivity to the Hub drops, the worker automatically ceases accepting protected remote operations as soon as its bounded lease expires (`LEASE_MISSING_OR_EXPIRED`), guaranteeing bounded exposure even during network partitions.
