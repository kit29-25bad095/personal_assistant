# Distributed Authorization Protocol (`JARVIS-DIST/1.0` Gate 5 Extensions)

## 1. Protocol Message Types (`jarvis/distributed/transport/protocol.py`)

Gate 5 extends `MessageType` inside the authenticated, length-prefixed `JARVIS-DIST/1.0` `ProtocolEnvelope` over TLS 1.3 mutual TLS:

| MessageType | Direction | Purpose |
| --- | --- | --- |
| `AUTH_REQUEST` | Hub / Internal / Coordinator -> Hub Auth | Proposed `RemoteOperationRequest` metadata. |
| `AUTH_DECISION` | Hub -> Caller / Audit | `DistributedAuthorizationResult` (`ALLOW`, `DENY`, `REQUIRE_APPROVAL`, `EMERGENCY_STOP`). |
| `TOKEN_DELIVERY` | Hub -> Worker | Signed `DistributedApprovalToken` wire payload accompanying an authorized operation. |
| `TOKEN_STATUS` | Hub <-> Worker | Token revocation / consumption status notification. |
| `EMERGENCY_STOP` | Hub -> Worker | Signed monotonic `EmergencyStopEvent` (`STOPPED` or authorized `CLEAR`). |
| `EMERGENCY_STOP_ACK` | Worker -> Hub | `EmergencyStopAck` confirming enforced worker generation and state. |
| `WORKER_LEASE_ISSUE` | Hub -> Worker | Signed bounded `WorkerLease` granting time-limited permission eligibility. |
| `WORKER_LEASE_SYNC` | Worker <-> Hub | Lease refresh / disconnect fail-closed state sync. |

All Gate 5 payloads pass existing `ProtocolEnvelope` depth, size (`MAX_FRAME_BYTES`), JSON, expiry, replay (`BoundedReplayProtector`), and forbidden dangerous-pattern validation.

## 2. Canonical Signed Structures

All signed payloads use deterministic UTF-8 canonical JSON (`json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`) with domain separation tags and Ed25519 signatures verified using the Hub CA-issued Ed25519 signing identity:

### 2.1 `DistributedApprovalToken` (`domain = "JARVIS-DIST-AUTH-TOKEN/1.0"`)

Bound fields covered by `signature_b64`:
- `token_id`, `t11_approval_ref`, `hub_id`
- `worker_node_id`, `worker_cert_fingerprint` (SHA-256 hex)
- `operation_id`, `operation_type`
- `approved_capability`, `resource_scope`, `args_digest` (`canonical_args_digest(arguments)`)
- `risk_level` (`READ_ONLY | LOW | MEDIUM | HIGH | CRITICAL`)
- `issuing_authority` (`HubDistributedAuthorizationService`)
- `emergency_stop_generation` (monotonically coupled to cluster stop state)
- `created_at_utc`, `expires_at_utc`, `max_uses` (default `1`), `signing_cert_fingerprint`

Only a non-secret SHA-256 token digest (`signature_digest_sha256`) and status lifecycle (`ACTIVE`, `CONSUMED`, `REVOKED`, `EXPIRED`) are stored in SQLite `distributed_auth_tokens`. Post-restart replay against Hub `consume_token()` rejects any previously `CONSUMED` or `REVOKED` token.

### 2.2 `WorkerLease` (`domain = "JARVIS-DIST-WORKER-LEASE/1.0"`)

Bound fields: `lease_id`, `hub_id`, `worker_node_id`, `worker_cert_fingerprint`, `lease_version` (strictly increasing), `emergency_stop_generation`, `emergency_stop_state`, `issued_at_utc`, `expires_at_utc`.

### 2.3 `EmergencyStopEvent` (`domain = "JARVIS-DIST-EMERGENCY-STOP/1.0"`)

Bound fields: `protocol_version`, `hub_id`, `event_id`, `generation`, `state` (`STOPPED` or `CLEAR`), `issued_at_utc`, `expires_at_utc`, `issued_by`, `reason`, `recovery_authorized`, `signer_cert_fingerprint`.

## 3. End-to-End Authorization Sequence

1. Caller constructs `RemoteOperationRequest` with `operation_id`, `worker_node_id`, `capability`, `resource`, `arguments`, `requested_by`, `requested_by_ai`, `is_voice`, `expires_at_utc`.
2. Hub verifies T11 `CentralAuthorizationService` is present and enabled (`AUTH_SERVICE_UNAVAILABLE` otherwise).
3. Hub checks persistent `distributed_emergency_stop_state` and local `EmergencyStop.is_stopped()`.
4. Hub verifies `DeviceRegistry` trust (`TRUSTED`, not revoked), active mTLS certificate metadata + CA verification, and declared capability.
5. Hub enforces `effective_floor = max(DeviceCapability.risk_tier, request.declared_risk)` through `UnifiedRiskClassifier.classify(...)`; clients cannot downgrade capability risk.
6. For `MEDIUM` / `HIGH` / `CRITICAL` risk, Hub requires `not request.is_voice`, `interactive_confirmed=True`, and valid `t11_approval_token`.
7. Hub calls `CentralAuthorizationService.authorize(...)`.
8. Only on `ALLOW`, Hub signs & persists `DistributedApprovalToken` bound to that exact worker cert, operation, capability, resource, arguments digest, and current `emergency_stop_generation`.
