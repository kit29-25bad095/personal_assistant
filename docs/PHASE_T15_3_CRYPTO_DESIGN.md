# Phase T15.3 — Cryptographic Architecture & Private-Key Security Design

**Date:** 2026-12-18  
**Branch / Commit Anchor:** `main` (`4d7a894` -> Gate 3)

---

## 1. Selected Cryptographic Stack & Versions

| Package | Version | Role | License |
| :--- | :---: | :--- | :--- |
| `cryptography` | `51.0.1` | Ed25519 key generation, X.509 v3 CA & leaf certificates, SHA-256 fingerprints, constant-time primitives | Apache-2.0 / BSD-3-Clause |
| `pyOpenSSL` | `26.5.1` | In-memory OpenSSL TLS 1.3 context (`SSL.Context`, `use_certificate`, `use_privatekey`) avoiding disk key files | Apache-2.0 |
| `cffi` / `pycparser` | `2.1.1` / `3.11` | Already installed in `.venv` (zero unapproved extra cryptographic suites added) | MIT / BSD-3-Clause |
| Transitive CVE fix (`filelock`) | `4.6.2` | Upgraded from pre-existing `4.2.4` (`huggingface_hub` transitive dep) resolving 30 published advisories | MIT |

Both `cryptography>=51.0.1,<52.0.0` and `pyOpenSSL>=26.5.1,<27.0.0` are pinned safely in [requirements.txt](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/requirements.txt) and declared in [jarvis.spec](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/packaging/jarvis.spec) `hiddenimports`.

---

## 2. Private-Key Security Design Spike & Proof

### Problem Statement
Python's standard `ssl.SSLContext.load_cert_chain(certfile, keyfile)` only accepts filesystem paths for private keys. Writing decrypted device/CA keys onto `%LOCALAPPDATA%` or `%TEMP%` would expose sensitive key material to filesystem leaks and temp cleanup races.

### Evaluated Options & Selected Solution
- **Selected Approach (Pure In-Memory TLS Context):** `pyOpenSSL` (`OpenSSL.SSL.Context`) natively consumes in-memory `cryptography` certificate (`x509.Certificate`) and private key (`ed25519.Ed25519PrivateKey`) objects directly via `ctx.use_certificate(...)`, `ctx.use_privatekey(...)`, and `ctx.get_cert_store().add_cert(crypto.X509.from_cryptography(ca))`.
- **Credential Lifecycle:**
  1. Keys are generated offline via `ed25519.Ed25519PrivateKey.generate()`.
  2. Keys are stored immediately as PKCS#8 strings inside `DistributedCredentialStore` (`JARVIS_DISTRIBUTED:{hub_id}:{node_id}:{hub_ca_key|mtls_client_key}`), failing closed (`CredentialStoreUnavailableError`) if no OS secure store is available.
  3. Keys never touch JSON configs, SQLite (`node_credentials_metadata` holds fingerprints & store target names only), public PEM files (`_assert_public_cert_pem` rejects `PRIVATE KEY` headers), temporary files, or logs.
- **Windows Offline Prototype Proof:** Verified locally on Windows 11 / Python 3.12 with non-blocking `select.select` TLS I/O -> negotiated **`TLSv1.3`** (`TLS_AES_256_GCM_SHA384`) mutual authentication using in-memory `Ed25519` keys with zero disk private-key writes.

---

## 3. Algorithms & Security Boundary (Part 9)

- **Asymmetric Identity & Signatures:** `Ed25519` (`RFC 8032` / TLS 1.3 native signature scheme).
- **Channel Confidentiality & Integrity:** TLS 1.3 AEAD (`TLS_AES_256_GCM_SHA384` / `TLS_CHACHA20_POLY1305_SHA256` per OpenSSL 3.0.16 TLS 1.3 ciphersuites).
- **Message Authentication Boundary:** Live socket frames rely directly on TLS 1.3 AEAD (no redundant per-frame HMAC overhead on live TLS streams). For future durable/detached envelopes outside TLS sockets, [protocol.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/transport/protocol.py) provides `SessionMessageAuthenticator` using a distinct 256-bit CSPRNG key (`os.urandom(32)`) and constant-time `hmac.compare_digest()` — **never** reusing device identity private keys.
