# Phase T15.1 — Distributed Execution & Multi-Device Intelligence Architecture

**Baseline Anchor:** Commit `b0e8311` (`main`), `PersonalJARVIS v1.0.0`, SQLite Schema `v3` -> planned `v4` (`v4` distributed schema upon Gate 2–5 rollout)  
**Scope:** Gate 1 Design Specification (Architecture, Topology, Protocol v1.0, Authority/Failure Boundaries, Resource Ceilings, and Threat Model).  
**Status:** Design specification complete ahead of Gate 2+ code implementation.

---

## 1. Architectural Vision & Topology

Personal J.A.R.V.I.S. extends its single-node local-first architecture (`T0–T14.1`) into a **centrally governed, locally resilient hub-and-worker distributed topology**:

```
                 +-----------------------------------------------+
                 |        PRIMARY WINDOWS 11 HUB NODE            |
                 |  - JarvisAssistant / LifecycleTracker (T12)   |
                 |  - CentralAuthorizationService / Policy (T11) |
                 |  - EmergencyStop Authority (T4/T6/T11/T15)    |
                 |  - TaskPlanner (T5) & ExecutionManager (T6)   |
                 |  - SchedulerService (T7) & MemoryService (T9) |
                 |  - DistributedHubCoordinator & DeviceRegistry |
                 |  - SQLite WAL (v4) + Windows CredMgr (Keys)   |
                 +-------+-------------------------------+-------+
                         |                               |
          mTLS 1.3 +     |                               |  mTLS 1.3 +
          Signed Frames  |                               |  Signed Frames
          (LAN/Loopback) |                               |  (LAN/Loopback)
                         v                               v
        +-------------------------------+   +-------------------------------+
        |     TRUSTED WORKER NODE A     |   |     TRUSTED WORKER NODE B     |
        |  - Device Identity + Keys     |   |  - Device Identity + Keys     |
        |  - Declared Capability Set    |   |  - Declared Capability Set    |
        |  - Local Policy Enforcement   |   |  - Local Policy Enforcement   |
        |  - Restricted Remote Executor |   |  - Restricted Remote Executor |
        |  - Local Health / Heartbeat   |   |  - Local Health / Heartbeat   |
        +-------------------------------+   +-------------------------------+
```

### Authority & Ownership Separation

| Concern | Authoritative Owner | Non-Delegable Constraint |
| :--- | :--- | :--- |
| Device Trust Registry & Pairing Approval | **Primary Hub** | Workers cannot self-approve or approve peer workers |
| Global Policy & User Approvals (`T11`) | **Primary Hub** | No HIGH/CRITICAL voice-only approvals; approvals bound to `node_id` + `task_id` + `args_digest` |
| Worker Local Security Policy | **Each Worker Locally** | Hub grants **cannot** weaken or bypass a worker's local `SecurityGate`, T4 safety policy, or T10 root jail |
| Task Assignment & Authoritative State | **Primary Hub** | Monotonic `state_version` rejects stale or out-of-order worker snapshots |
| Local Execution & Health Reporting | **Assigned Worker** | Restricted strictly to registered, capability-declared tools (`UNKNOWN_OPERATION` -> DENY) |
| EmergencyStop & Revocation | **Primary Hub** (plus independent worker lease expiry) | Hub blocks new work & sends STOP; disconnected workers expire authorization lease & refuse new tasks |
| Offline Primary Operation | **Primary Hub** | Hub remains 100% functional locally (`GUI`, `CLI`, `T1–T14.1`) when `0` workers are connected or offline |

---

## 2. Node Taxonomy, Lifecycle, Capabilities & Trust States

### 2.1 Node Lifecycle States
`DISCOVERED` -> `PAIRING_PENDING` -> `REGISTERED` -> `CONNECTED` <-> `DEGRADED` -> `DISCONNECTED` -> (`REVOKED` | `REMOVED`)

### 2.2 Trust States (`NodeTrustState`)
- `UNTRUSTED`: Newly seen or failed authentication; **zero** task/memory access.
- `PAIRING_PENDING`: Short-lived challenge active; awaiting explicit interactive Hub user consent.
- `TRUSTED`: Verified device identity, active mTLS/key binding, permitted per assigned scopes.
- `DEGRADED`: Reachable with high latency, partial capability failure, or stale heartbeat.
- `INCOMPATIBLE`: Protocol major/minor mismatch outside supported negotiation window.
- `REVOKED`: Explicitly terminated by Hub user; rejected at TLS/auth handshake and denied reconnection until explicit re-registration.

### 2.3 Worker Connectivity States (`NodeConnectionState`)
`ONLINE` | `DEGRADED` | `OFFLINE` | `UNTRUSTED` | `REVOKED` | `INCOMPATIBLE`

### 2.4 Capability Declaration Model
Workers advertise a signed capability list (`tool_name`, `version`, `risk_tier`, `requires_local_approval`, `platform_constraints`).  
Arbitrary shell execution (`cmd`, `powershell -enc`, unrestricted scripts, arbitrary file paths) is permanently excluded from valid remote capability descriptors.

---

## 3. Versioned Communication Protocol (`JARVIS-DIST/1.0`)

### 3.1 Wire Framing & Transport Security
- **Transport:** Mutual TLS 1.3 (`ssl.TLSVersion.TLSv1_3`, `ssl.CERT_REQUIRED` using per-device ECDSA/Ed25519 X.509 certificates stored outside JSON/SQLite via OS Credential Manager / protected key files) on LAN / loopback listener (default bind `127.0.0.1`; explicit user opt-in required for non-loopback LAN bind, **never** `0.0.0.0` unauthenticated).
- **Length-Prefixed Framing:** `4-byte big-endian unsigned length` + UTF-8 canonical JSON envelope (`<= MAX_MESSAGE_BYTES = 262,144` bytes / 256 KB strict cap).
- **Channel Replay & Integrity Protection:** Every envelope carries monotonic `sequence_no`, unique `message_id`, `nonce`, UTC `timestamp`, `expires_at`, and per-session HMAC-SHA256 transcript authentication tag inside the encrypted channel.

### 3.2 Canonical Message Envelope Schema
```json
{
  "protocol_version": "1.0",
  "message_id": "msg_019abc...",
  "correlation_id": "corr_7f9a...",
  "message_type": "TASK_ASSIGN",
  "sender_node_id": "hub_...",
  "target_node_id": "wrk_...",
  "timestamp_utc": "2026-12-03T08:15:00Z",
  "expires_at_utc": "2026-12-03T08:15:30Z",
  "nonce": "hex_24_bytes",
  "sequence_no": 42,
  "auth_tag": "hmac_sha256_hex",
  "payload": {}
}
```

### 3.3 Supported Message Types
1. `PAIRING_CHALLENGE` / `PAIRING_RESPONSE` / `PAIRING_RESULT`
2. `HELLO` / `HELLO_ACK` (protocol negotiation, schema/capabilities exchange, lease grant)
3. `HEARTBEAT` / `HEARTBEAT_ACK` (health metrics, queue depth, lease renewal)
4. `TASK_ELIGIBILITY_CHECK` / `TASK_ASSIGN` / `TASK_ACK`
5. `TASK_PROGRESS` / `TASK_RESULT` / `TASK_CANCEL` / `TASK_CANCEL_ACK`
6. `STATE_SYNC_REQUEST` / `STATE_SYNC_SNAPSHOT` (monotonic `state_version`)
7. `MEMORY_SYNC_OFFER` / `MEMORY_SYNC_DELTA` / `MEMORY_TOMBSTONE` (opt-in only, non-restricted categories)
8. `EMERGENCY_STOP` / `EMERGENCY_STOP_ACK` / `REVOKE_NOTICE`

### 3.4 Strict Validation Rules
- Reject mismatched `protocol_version` (major version != `1` -> `INCOMPATIBLE` disconnect + audit event).
- Reject frames > `262,144` bytes before JSON decoding.
- Reject expired messages (`now > expires_at_utc + clock_skew_tolerance_s`).
- Reject duplicate `(sender_node_id, nonce)` or non-monotonic `sequence_no` (bounded sliding replay cache).
- Reject unsigned / malformed JSON or missing required fields without throwing unhandled server exceptions.

---

## 4. Integration With Existing T0–T14.1 Subsystems

| Existing Phase | Planned Extension Point in T15 | Preserved Guarantee |
| :--- | :--- | :--- |
| **T4 Computer** | Worker calls existing `ComputerController` locally when desktop capability is permitted | Local `SafetyPolicy` + `EmergencyStop` remain enforceable independently on worker |
| **T5 Planner** | Optional step locality hint (`local_preferred`, `remote_eligible`, `target_node_id`) | Planner remains usable offline; LLM never decides security/delegation trust |
| **T6 Execution** | Remote step dispatcher wraps `RemoteTaskAssignment` while preserving `ExecutionManager` & `TaskExecutionRecord` | `UNKNOWN_OUTCOME` preserved on lost ACK/disconnect; zero blind replay of external side effects |
| **T7 Scheduler** | Extends `ScheduleDispatcher` with fire-time Hub T11 re-check for `remote_schedule` jobs | Local schedules always authoritative; offline disconnected worker skips/marks missed cleanly |
| **T8 Monitoring** | Node health & heartbeat degradation feed advisory `MonitoringService` alerts | Advisory only — never auto-triggers high-risk remediation |
| **T9 Memory** | Selective `MemorySyncManager` respects classification (`RESTRICTED` strictly excluded) | Disabled by default; per-device category allowlist + conflict log + tombstone propagation |
| **T10 Integrations** | Local worker filesystem/app tools keep `validate_approved_path` & credential store isolation | No credential objects ever cross wire to remote nodes |
| **T11 Security** | `CentralAuthorizationService` & `SecurityRepository` record `node_id` & remote decisions in SHA-256 chain | Unknown ops, tampered args, voice-CRITICAL, and revoked nodes always fail closed |
| **T12/T13 Lifecycle & Resilience** | `JarvisAssistant.stop()` cleanly drains Hub listener, worker pools & heartbeats | Idempotent shutdown, partial-init cleanup, offline primary continuity |
| **T14/T14.1 Storage & Packaging** | Migration `v3 -> v4` with pre-upgrade backup `pre_migrate_v3_to_v4.db`; device keys in Windows CredMgr | Private keys never stored in JSON configs or SQLite plaintext columns |

---

## 5. Configurable Resource & Network Ceilings (`Part F`)

| Limit Control | Default Ceiling | Justification |
| :--- | :---: | :--- |
| `max_registered_devices` | `16` | Bounds trust registry, cert management & UI table scale |
| `max_concurrent_connections` | `16` | Prevents socket / file-descriptor exhaustion |
| `max_active_remote_assignments` | `10` | Bounds total distributed work in flight across cluster |
| `max_per_node_concurrency` | `2` | Protects worker responsiveness & CPU/memory headroom |
| `max_message_bytes` | `262,144` (256 KB) | Prevents memory-exhaustion JSON DoS |
| `max_pending_network_queue` | `64` | Bounded backpressure (`QUEUE_FULL` rejection) |
| `connect_timeout_seconds` | `5.0` | Fast failure detection on dead LAN sockets |
| `request_timeout_seconds` | `10.0` | Prevents hung RPC futures |
| `heartbeat_interval_seconds` | `15.0` | Low overhead health liveness (with `45.0s` lease expiry) |
| `worker_execution_timeout_seconds` | `60.0` | Hard deadline per delegated step |
| `max_idempotent_retries` | `2` | Read-only/idempotent RPC retries only; zero retries on uncertain external mutations |
| `max_sync_batch_items` | `50` | Bounds state & memory sync frame payloads |
| `clock_skew_tolerance_seconds` | `30.0` | Tight expiry window tolerating minor LAN NTP drift |

---

## 6. Distributed SQLite Schema Plan (`v3 -> v4`, `Part E`)

Upgrades safely via `DatabaseManager` transactional migration (`pre_migrate_v3_to_v4.db` created automatically):
1. `distributed_nodes` (`node_id PK`, `display_name`, `role`, `platform`, `app_version`, `trust_state`, `connection_state`, `last_seen_at`, `created_at`, `updated_at`, `revoked_at`)
2. `node_credentials_metadata` (`cred_id PK`, `node_id FK`, `cert_fingerprint_sha256`, `cred_manager_target`, `issued_at`, `expires_at`, `revoked`) — **metadata only, zero private keys in DB**
3. `node_capabilities` (`node_id FK`, `tool_name`, `risk_tier`, `requires_local_approval`, `declared_at`, `PRIMARY KEY(node_id, tool_name)`)
4. `pairing_sessions` (`pairing_id PK`, `hub_node_id`, `candidate_node_id`, `challenge_hash`, `attempts`, `max_attempts`, `status`, `expires_at`, `created_at`)
5. `node_permissions` (`perm_id PK`, `node_id FK`, `scope`, `resource_pattern`, `allowed`, `expires_at`, `revoked`)
6. `remote_assignments` (`assignment_id PK`, `task_id`, `step_id`, `plan_id`, `node_id FK`, `tool_name`, `args_digest`, `risk_level`, `approval_token_id`, `state`, `state_version`, `expires_at`, `created_at`, `updated_at`)
7. `remote_execution_events` (`event_id PK`, `assignment_id FK`, `node_id`, `sequence_no`, `event_type`, `payload_redacted_json`, `created_at`)
8. `distributed_task_versions` (`task_id PK`, `authoritative_version`, `owner_node_id`, `last_synced_at`)
9. `node_health_snapshots` (`snapshot_id PK`, `node_id FK`, `cpu_percent`, `memory_free_gb`, `queue_depth`, `active_tasks`, `latency_ms`, `recorded_at`)
10. `sync_checkpoints` (`checkpoint_id PK`, `node_id FK`, `sync_type`, `last_version`, `updated_at`)
11. `memory_sync_policies` (`node_id PK FK`, `enabled`, `allowed_categories_json`, `allow_bidirectional`, `updated_at`)
12. `distributed_audit_events` (`seq PK AUTOINCREMENT`, `event_id`, `timestamp`, `actor`, `node_id`, `task_id`, `correlation_id`, `action`, `decision`, `outcome`, `prev_hash`, `entry_hash`)

---

## 7. Distributed Security Threat Model (`T15.1`)

| Threat ID | Vector / Attack | Mitigation & Residual Boundary |
| :--- | :--- | :--- |
| **TH-DIST-01** | Rogue LAN device auto-joining or spoofing Wi-Fi identity | Disable auto-trust; require explicit interactive Hub consent + short-lived rate-limited pairing challenge (`max_attempts=5`) + cryptographic node key binding |
| **TH-DIST-02** | Stolen / replayed pairing code or past `TASK_ASSIGN` frame | Bind pairing challenge to `hub_node_id` + `candidate_node_id` + expiry; enforce one-time nonces, monotonic `sequence_no`, and `expires_at_utc` window |
| **TH-DIST-03** | Compromise / coercion of a trusted Worker attempting to seize Hub admin or read Hub secrets | Workers have zero administrative RPCs on Hub (`CentralAuthorizationService` denies non-worker-scoped requests); credentials, `.env`, and `RESTRICTED` memory never leave Hub |
| **TH-DIST-04** | Malicious or compromised Hub / MITM injecting arbitrary shell commands onto Worker | Transport uses mTLS 1.3 + signed envelopes; Workers run restricted capability allowlists only (no raw shell/PowerShell execution API) and enforce local `SecurityGate` / `ComputerSafetyPolicy` |
| **TH-DIST-05** | Argument substitution between approval and remote execution | T11 `UnifiedApprovalManager` binds `approval_token` to SHA-256 `canonical_args_digest`, `node_id`, `task_id`, and single-use consumption |
| **TH-DIST-06** | Network partition during `EmergencyStop` or remote side-effect execution | Hub blocks new assignments, broadcasts `EMERGENCY_STOP` cleanly, marks uncertain active steps `UNKNOWN_OUTCOME` (no blind replay), and workers expire authorization leases offline. **Documented Limitation:** Unreachable partitioned devices cannot receive an instantaneous stop signal until reconnection or lease expiry. |
| **TH-DIST-07** | Stale/delayed worker update rolling back completed Hub state | Hub maintains monotonic `authoritative_version`; updates with `version <= authoritative_version` or conflicting terminal states are rejected & audited |
| **TH-DIST-08** | Plaintext private key / token exfiltration from config or SQLite DB | Private keys stored via `WindowsCredentialManagerBackend` (Win32 DPAPI/CredMgr) or OS-permissioned keystore abstraction; DB stores key fingerprints only |
