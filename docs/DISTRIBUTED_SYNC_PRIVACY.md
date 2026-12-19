# Selective Synchronization Privacy & T9 Memory Governance

## 1. Strict Privacy Exclusions (Zero Full-DB Sync)

Synchronization is disabled by default (`JarvisConfig.distributed_sync_enabled = False`, `SyncConfig.enabled = False`) and defaults to **DENY** per device in `SyncPolicyEngine`.

Prohibited from synchronization under all circumstances:
- Conversation histories (`conversations`) and raw chat logs.
- `MemoryCategory.RESTRICTED` and `MemoryCategory.TEMPORARY`.
- `PrivacyClassification.SENSITIVE_RESTRICTED` or `MemoryStatus != ACTIVE` or `ConfirmationStatus != CONFIRMED`.
- Memories/records marked `local_only=True`, `sync_eligible=False`, `consent_granted=False`, or carrying tags `local_only`, `private`, `no_sync`, `secret`, `restricted`.
- Plaintext secrets, API keys, passwords, private cryptographic keys, OAuth/session tokens, forbidden configuration keys (`openai_api_key`, `password`, `private_key`, etc.), sensitive personal attributes (SSN, Aadhaar, credit card, health records via T9 `MemoryPolicy`), and prompt-injection patterns.

## 2. T9 Memory Synchronization Bridge (`SyncSecurityValidator.memory_to_sync_record`)

Preserves `memory_id`, `memory_category`, `version`, `created_at`, `updated_at`, `content_hash`, `privacy`, `confirmation_status`, and explicit `consent_state = "GRANTED"` without weakening T9 classification rules.
