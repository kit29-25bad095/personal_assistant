# Phase T15 Gate 5: Distributed Authorization Architecture

## 1. Objective & Design Principles

Gate 5 establishes a fail-closed, centrally governed distributed authorization architecture on top of T11 (`CentralAuthorizationService`, `SecurityPolicyEngine`, `SecurityGate`, `EmergencyStop`), Gate 2 (`DeviceRegistry`), Gate 3 (`LocalCertificateAuthority`, `MtlsTransportServer`), and Gate 4 (`PairingService`).

Core security invariants enforced across the cluster:

1. **Hub Authority:** The primary Windows 11 J.A.R.V.I.S. Hub is the sole authority for device trust, distributed authorization decisions, approval token minting, bounded worker authorization leases, and `EmergencyStop` state.
2. **mTLS != Authorization:** A valid mutual TLS 1.3 connection authenticates node transport identity only; every remote operation requires both a signed `DistributedApprovalToken` and independent worker-side policy verification.
3. **Zero Implicit Privileges:** `DeviceRegistry` registration, discovery, capability declarations, or reconnect never elevate privileges or bypass T11 `SecurityPolicyEngine`.
4. **No Untrusted Remote Execution:** Remote capabilities named `remote_shell`, `powershell`, `pwsh`, `arbitrary_exec`, `arbitrary_python`, `shell_exec`, or containing `shell`/`powershell`/`pwsh`/`arbitrary_exec` are permanently rejected (`FORBIDDEN_CAPABILITY` on Hub and `LOCAL_CAPABILITY_DENIED` on Worker).
5. **AI Output Is Never Authorization:** Prompts or AI-proposed operations (`requested_by_ai=True`) and voice-only commands (`is_voice=True`) cannot authorize `MEDIUM`, `HIGH`, or `CRITICAL` distributed actions without explicit interactive Hub owner approval (`interactive_confirmed=True` + valid T11 `UnifiedApprovalToken`).
6. **Fail-Closed Everywhere:** Unavailable T11 authorization, expired/revoked devices, missing local `SecurityGate` policy metadata, expired worker leases, or `UNKNOWN` worker `EmergencyStop` states block operations deterministically.

## 2. Architecture Components

| Component | Module | Responsibility |
| --- | --- | --- |
| Canonical Security Models | `jarvis/distributed/security/models.py` | `RemoteOperationRequest`, `DistributedApprovalToken`, `DistributedAuthorizationResult`, `EmergencyStopEvent`, `EmergencyStopAck`, `WorkerLease`, `DistributedAuditRecord`, Ed25519 canonical signing (`JARVIS-DIST-AUTH-TOKEN/1.0`, `JARVIS-DIST-EMERGENCY-STOP/1.0`, `JARVIS-DIST-WORKER-LEASE/1.0`). |
| Hub Authorization Engine | `jarvis/distributed/security/hub_authorization.py` | `HubDistributedAuthorizationService`: verifies T11 engine availability, Hub `EmergencyStop`, worker trust/revocation/cert/capability floor, delegates to `CentralAuthorizationService.authorize()`, mints durable single-use bound tokens, issues `WorkerLease`s, and propagates signed `EmergencyStopEvent`s. |
| Worker Security Boundary | `jarvis/distributed/security/worker_enforcement.py` | `WorkerSecurityBoundary`: independently validates Hub identity/cert, target worker ID/fingerprint, request/token expiry, Ed25519 signatures, single-use replay set, bounded `WorkerLease`, `EmergencyStop` generation, local `SecurityGate`, capability allowlist, and resource prefixes. |
| Distributed Audit Repository | `jarvis/distributed/security/audit_repository.py` | `DistributedAuditRepository`: appends SHA-256 hash-chained records to SQLite `distributed_audit_chain`, redacts secrets with `jarvis.security.secret_detection.redact_text`, and mirrors events into T11 `SecurityRepository`. |
| Lifecycle & Diagnostics | `jarvis/core/assistant.py`, `jarvis/core/lifecycle.py` | Exposes `assistant.distributed_audit` & `assistant.distributed_authorization`; validates `distributed_audit_chain_intact` in `collect_system_diagnostics()`. |

## 3. SQLite Schema v5 -> v6 Additions

`DatabaseManager._apply_v6_migration_unlocked()` atomically adds four tables while preserving all existing T0–T15 Gate 4 tables and rows (creating `.pre_migration_v*.bak` automatically):

1. `distributed_emergency_stop_state` (`hub_id`, `generation`, `state`, `reason`, `activated_by`, `activated_at`, `updated_at`)
2. `distributed_auth_tokens` (`token_id`, `t11_approval_ref`, `hub_id`, `worker_node_id`, `worker_cert_fingerprint`, `operation_id`, `operation_type`, `approved_capability`, `resource_scope`, `args_digest`, `risk_level`, `issuing_authority`, `emergency_stop_generation`, `signature_digest_sha256`, `created_at`, `expires_at`, `max_uses`, `use_count`, `status`, `revoked_reason`, `updated_at`) + indexes `idx_dist_tokens_worker_status`, `idx_dist_tokens_op`
3. `worker_leases` (`worker_node_id` FK -> `distributed_nodes`, `hub_id`, `lease_id`, `lease_version`, `emergency_stop_generation`, `emergency_stop_state`, `issued_at`, `expires_at`, `last_ack_at`, `revoked`)
4. `distributed_audit_chain` (`seq`, `event_id`, `timestamp_utc`, `hub_id`, `node_id`, `operation_id`, `event_type`, `decision`, `reason_code`, `details`, `correlation_id`, `prev_hash`, `entry_hash`) + indexes `idx_dist_audit_time`, `idx_dist_audit_node`

## 4. Scope Boundary (Gate 5 vs. Gate 6)

Gate 5 completes centralized authorization, bound approval tokens, worker-side local enforcement, monotonic `EmergencyStop` propagation/recovery, and hash-chained auditing. Actual distributed task scheduling and remote execution dispatch remain intentionally deferred to Gate 6.
