# Phase T15.3 — Local Certificate Authority & Device Certificate Lifecycle

**Date:** 2026-12-18  
**Module:** [certificates.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/transport/certificates.py)

---

## 1. Local Hub Root CA (`LocalCertificateAuthority`)

- **Zero Cloud Dependencies:** Operates 100% locally offline on the primary Windows Hub.
- **Root CA Profile:** Self-issued `Ed25519` X.509 v3 certificate, `BasicConstraints(ca=True, path_length=0)` (critical), `KeyUsage(key_cert_sign=True, crl_sign=True, digital_signature=True)` (critical), `SubjectKeyIdentifier`, default `1825`-day lifetime, CN `JARVIS-Hub-CA-{hub_id[:8]}`.
- **Protected Key Storage:** CA private key stored exclusively via `DistributedCredentialStore` (`secret_kind="hub_ca_key"`). Reload verifies key-to-public-cert match fail-closed.
- **CA Rotation Planning (`rotate_ca`):** Generates a new Hub Root CA keypair and certificate, optionally retains `previous_ca_fingerprint` in an active overlap `trusted_ca_bundle` during worker re-issuance (`CARotationPlan`), and appends a HIGH-risk `ca.rotate` record to T11 `SecurityRepository`.

---

## 2. Device Certificate Lifecycle (Integrated with `DeviceRegistry`)

- **Mandatory Pre-Issuance Gate:** `issue_device_certificate(node_id)` calls `DeviceRegistry.verify_registration(node_id, require_trusted=True)`. Calling with an unregistered, `UNTRUSTED`, `PAIRING_PENDING`, or `REVOKED` UUID is **denied** and audited (`cert.issue -> DENY`).
- **Certificate Profile:**
  - `BasicConstraints(ca=False)` (critical), `KeyUsage(digital_signature=True)` (critical).
  - `ExtendedKeyUsage`: strictly `SERVER_AUTH` for `NodeRole.HUB` and `CLIENT_AUTH` for `NodeRole.WORKER`.
  - **Identity Binding:** Subject `COMMON_NAME == node_id` AND `SubjectAlternativeName` URI `urn:jarvis:node:{node_id}` (plus allowed server SANs such as `localhost` / `127.0.0.1`).
  - Default leaf lifetime: `90` days (`expires_at` recorded in SQLite `v4` `node_credentials_metadata`).
- **Renewal & Superseding (`renew_device_certificate`):** Issues a new keypair/serial/fingerprint while marking previous active `mtls_device_cert` rows revoked in SQLite metadata and in the active revocation fingerprint set.
- **Revocation (`revoke_device_certificate`):** Records all certificate fingerprints in `_revoked_fingerprints`, deletes public cached cert files, delegates to `DeviceRegistry.revoke_device()` (which sets `trust_state=REVOKED`, `node_credentials_metadata.revoked=1`, and purges secrets from `DistributedCredentialStore`).
- **7-Step Certificate Verification (`verify_device_certificate`):** Rejects revoked fingerprints -> non-leaf `ca=True` -> expired/not-yet-valid certs -> unknown CA / tampered signature -> CN/SAN `node_id` mismatch -> `DeviceRegistry.verify_registration(require_trusted=True)` failure -> wrong `ExtendedKeyUsage` -> missing/revoked fingerprint in `node_credentials_metadata`.
