# Remote Execution Security & Mandatory 24-Step Validation Order

## 1. Hub vs. Worker Authority Split

- **Hub (`DistributedTaskCoordinator` + `HubDistributedAuthorizationService`):** Explicitly targets one trusted worker (zero auto-load-balancing), obtains T11 `CentralAuthorizationService` approval and binds `RemoteTaskRequest.args_digest` into a single-use Ed25519-signed `DistributedApprovalToken`.
- **Worker (`RemoteWorkerExecutor` + `WorkerSecurityBoundary` + `RemoteCapabilityRegistry`):** Never trusts Hub claims implicitly and fails closed if any local security, lease, capability, or schema guard fails.

## 2. Mandatory 24-Step Worker Execution Order

1. Validate protocol version (`1.0`) and required `RemoteTaskRequest` structure.
2. Validate input payload size (`<= max_input_bytes`) and expiration timestamp (`expires_at_utc`).
3. Verify authenticated mTLS sender matches authoritative `hub_id` (and optional `hub_cert_fingerprint`).
4. Verify `request.hub_id == self.hub_id` and `request.worker_node_id == self.worker_node_id`.
5. Verify worker device registration & `TRUSTED` / non-revoked status in `DeviceRegistry`.
6. Check `WorkerSecurityBoundary.emergency_stop_state == "CLEAR"` (rejects `"STOPPED"` and `"UNKNOWN"`).
7. Verify active, unrevoked, unexpired `WorkerLease`.
8. Validate `task_id` & `operation_id` bounds and post-auth idempotency/duplicate rules.
9. Look up `capability_id` in local `RemoteCapabilityRegistry` (must exist & be enabled locally).
10. Validate `request.capability_version == spec.version`.
11. Validate arguments strictly against `spec.input_schema` and block executable/code/script payloads.
12. Verify canonical `args_digest` matches `computed_args_digest()`.
13. Verify Ed25519 Hub signature on `DistributedApprovalToken`.
14. Verify token binding to `worker_node_id` and `worker_cert_fingerprint`.
15. Verify token binding to `operation_id` and `operation_type`.
16. Verify token binding to `approved_capability`, `resource_scope`, and `args_digest`.
17. Verify token expiry, post-`EmergencyStop` generation, and single-use consumption (`TOKEN_REPLAY`).
18. Enforce local `SecurityGate` and worker capability/resource allowlists.
19. Enforce `RemoteExecutionConfig` enabled flags and bounded pending queue limit.
20. Re-check `EmergencyStop`, lease validity, and cancellation on worker thread exit from queue, then invoke `spec.handler(arguments, ctx)` inside bounded deadline monitoring.
21. Validate output schema & byte cap (`max_output_bytes`), redact any secret patterns, and sanitize tracebacks.
22. Persist terminal state (`COMPLETED`/`FAILED`/`CANCELLED`/`TIMED_OUT`) and idempotency record in SQLite v7.
23. Append hash-chained `DistributedAuditRepository` event (mirrored to T11 `security_audit_chain`).
24. Return structured `RemoteExecutionReceipt`.

## 3. Threat Model & Residual Limitations

- **Threats Mitigated:** Prompt injection / AI forging remote ops, arbitrary shell/Python injection, cross-worker or cross-operation token replay, post-approval argument tampering, symlink/junction/ADS file escape, unbounded worker thread/queue exhaustion, silent re-execution on receipt drop, and stale reconnect leases bypassing `EmergencyStop`.
- **Residual Limitations:** Multi-machine physical LAN transport and hardware Win32 Credential Manager remain unvalidated on a second physical Windows device (`NOT TESTED`); handlers that perform blocking OS waits without polling `ctx.check_safe_to_continue()` wait until worker thread deadline before OS cleanup.
