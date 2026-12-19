# Selective Synchronization Security & EmergencyStop Guarantees

## 1. Mandatory 13-Point Validation Order (`SyncSecurityValidator.validate_incoming_batch`)

1. `SyncConfig.enabled` must be `True`.
2. Protocol version equals `1.0` and batch timestamp not expired.
3. Authenticated sender node ID == authoritative `hub_id`.
4. Target device ID == local `worker_node_id`.
5. `DeviceRegistry` confirms device is `TRUSTED` and not revoked.
6. Batch record count <= `max_batch_size` and encoded payload bytes <= `max_payload_bytes`.
7. Unique `batch_id` verified against seen replay set.
8. `WorkerSecurityBoundary.emergency_stop_state == "CLEAR"` (`STOPPED` and `UNKNOWN` fail closed).
9. Active, unrevoked, unexpired `WorkerLease` present on worker boundary.
10. Hub `SyncPolicyEngine` confirms device enabled, not revoked, category allowed, and `envelope.policy_version >= policy_version`.
11. Gate 5 `DistributedApprovalToken` verified via Hub Ed25519 signature, worker identity/cert binding, `sync.<category>` capability binding, `emergency_stop_generation`, and canonical `batch_arguments_summary()` digest.
12. Each `SyncRecord` passes `validate_structure()` (schema version `1`, SHA-256 `content_digest`).
13. Each `SyncRecord` passes `validate_record_privacy_and_eligibility()` and `WorkerSecurityBoundary.authorize_incoming_operation()` before touching SQLite.

## 2. EmergencyStop Precedence & Limitations

- Activating `EmergencyStop` blocks new sync starts, aborts pending retries, and halts mid-batch record application cleanly without advancing acknowledgement cursors incorrectly.
- Workers cannot modify `SyncPolicyEngine` (`WORKER_SELF_GRANT_FORBIDDEN`).
- **Remaining Limitation:** Live multi-machine LAN testing and hardware Win32 Credential Manager verification remain untested on a second physical Windows host.
