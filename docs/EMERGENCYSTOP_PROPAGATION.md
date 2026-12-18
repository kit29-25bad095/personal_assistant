# Monotonic EmergencyStop Propagation & Authorized Recovery

## 1. Authoritative State & Persistence

Hub `EmergencyStop` state is stored in SQLite table `distributed_emergency_stop_state` (`generation >= 1`, `state IN ('CLEAR', 'STOPPED')`) and synchronized with T11's local `EmergencyStop` (`jarvis/computer/emergency_stop.py`).

Note on Gate 5 fix: Inspection of `jarvis/computer/emergency_stop.py` showed `EmergencyStop` exposes `.is_stopped()` rather than `.is_triggered`. Gate 5 updated `DeviceRegistry`, `PairingService`, and `HubDistributedAuthorizationService` to check both `("is_stopped", "is_triggered")` consistently.

## 2. Immediate Stop Propagation (`activate_emergency_stop`)

When triggered on the Hub:

1. T11 local `EmergencyStop.trigger(reason)` is invoked immediately.
2. Within an immediate SQLite transaction (`BEGIN IMMEDIATE`):
   - `distributed_emergency_stop_state.generation` increments monotonically (`gen + 1`) and `state` becomes `'STOPPED'`.
   - All `ACTIVE` tokens in `distributed_auth_tokens` transition to `'REVOKED'`.
   - All rows in `worker_leases` are marked `revoked = 1` with `emergency_stop_state = 'STOPPED'`.
3. `broadcast_emergency_stop_over_transport(server)` builds a signed `EmergencyStopEvent` (`generation`, `state="STOPPED"`) and delivers a `MessageType.EMERGENCY_STOP` frame to each connected mTLS session with bounded per-send timeout (`1.5s`), auditing both `emergency_stop.delivered` and `emergency_stop.delivery_failed` cleanly without infinite retries.
4. Connected workers verify the Hub Ed25519 signature, validate `event.generation >= _current_generation`, transition `_emergency_stop_state = "STOPPED"`, clear any active `_lease`, record `_last_stop_generation`, and return `EmergencyStopAck` (`MessageType.EMERGENCY_STOP_ACK`).

## 3. Unreachable Workers & Reconnect Safety

- **Unreachable Workers:** If a worker is temporarily disconnected during `broadcast_emergency_stop_over_transport()`, delivery failure is audited immediately without blocking the Hub; the worker fails closed autonomously once its bounded `WorkerLease` expires (`LEASE_MISSING_OR_EXPIRED`).
- **Stale Lease Sync Protection:** On worker reconnect, `WorkerSecurityBoundary.apply_worker_lease()` refuses any `"CLEAR"` lease whose `emergency_stop_generation <= _last_stop_generation` (`EmergencyStopStateError`). A reconnect can never silently un-stop a halted worker.

## 4. Explicit Authorized Recovery (`authorize_emergency_stop_recovery`)

Recovery from `'STOPPED'` to `'CLEAR'`:
- Requires `workflow_confirmed=True`, non-empty `confirmation_ref`, `is_voice_only=False`, and non-worker `actor`.
- Increments `generation` monotonically again (`last_stop_gen + 1`), persists `'CLEAR'` to SQLite, resets T11 `EmergencyStop.reset()`, and issues a signed `EmergencyStopEvent(state='CLEAR', recovery_authorized=True)`.
- Workers reject replayed recovery events (`_seen_event_ids`), forged signatures, lower generations, and unauthorized recovery flags.
- Any `DistributedApprovalToken` minted at or before `_last_stop_generation` remains permanently invalid even after recovery (`TOKEN_INVALIDATED_BY_STOP`).
