"""OS-backed Credential Storage (Windows Credential Manager) & Secret Redaction."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from jarvis.integrations.exceptions import CredentialStoreError, CredentialStoreUnavailableError

logger = logging.getLogger("jarvis.integrations.credential_store")

SENSITIVE_KEY_WORDS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "authorization",
    "client_secret",
    "credential",
    "private_key",
    "code_verifier",
)

HEADER_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]+", re.IGNORECASE)


def redact_secrets_recursive(obj: Any) -> Any:
    """Recursively scrub credentials, tokens, and Authorization headers from logs/audits."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(w in kl for w in SENSITIVE_KEY_WORDS):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_secrets_recursive(v)
        return out
    if isinstance(obj, list):
        return [redact_secrets_recursive(x) for x in obj]
    if isinstance(obj, str):
        return HEADER_TOKEN_RE.sub(r"\1[REDACTED]", obj)
    return obj


def mask_credential_preview(value: str) -> str:
    """Return a heavily masked non-secret preview (never full token)."""
    if not value:
        return "<unset>"
    if len(value) <= 6:
        return "******"
    return f"{value[:2]}****{value[-2:]} (len={len(value)})"


class CredentialBackend(ABC):
    """Abstract secure backend for integration secrets."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        ...

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def write_secret(self, target: str, secret_value: str) -> None:
        ...

    @abstractmethod
    def read_secret(self, target: str) -> Optional[str]:
        ...

    @abstractmethod
    def delete_secret(self, target: str) -> bool:
        ...


class WindowsCredentialManagerBackend(CredentialBackend):
    """Native Win32 Windows Credential Manager via advapi32.dll (zero external packages)."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self._advapi = None
        if os.name == "nt":
            try:
                self._advapi = ctypes.WinDLL("advapi32.dll", use_last_error=True)
            except Exception as exc:
                logger.debug(f"Could not load advapi32.dll: {exc}")

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager"

    def is_available(self) -> bool:
        return os.name == "nt" and self._advapi is not None

    def _ensure_structs(self):
        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIAL_ATTRIBUTE(ctypes.Structure):
            _fields_ = [
                ("Keyword", wintypes.LPWSTR),
                ("Flags", wintypes.DWORD),
                ("ValueSize", wintypes.DWORD),
                ("Value", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.POINTER(CREDENTIAL_ATTRIBUTE)),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        return CREDENTIALW

    def write_secret(self, target: str, secret_value: str) -> None:
        if not self.is_available():
            raise CredentialStoreUnavailableError(
                "Windows Credential Manager (advapi32) is unavailable on this platform."
            )
        CREDENTIALW = self._ensure_structs()
        blob_bytes = secret_value.encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(blob_bytes))(*blob_bytes)
        cred = CREDENTIALW()
        cred.Flags = 0
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = "JARVIS Integration Credential"
        cred.CredentialBlobSize = len(blob_bytes)
        cred.CredentialBlob = buf
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "jarvis"

        self._advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        self._advapi.CredWriteW.restype = wintypes.BOOL
        ok = self._advapi.CredWriteW(ctypes.byref(cred), 0)
        if not ok:
            err = ctypes.get_last_error()
            raise CredentialStoreError(f"CredWriteW failed for '{target}' with Win32 error {err}.")

    def read_secret(self, target: str) -> Optional[str]:
        if not self.is_available():
            raise CredentialStoreUnavailableError("Windows Credential Manager is unavailable.")
        CREDENTIALW = self._ensure_structs()
        p_cred = ctypes.POINTER(CREDENTIALW)()
        self._advapi.CredReadW.argtypes = [
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
        ]
        self._advapi.CredReadW.restype = wintypes.BOOL
        self._advapi.CredFree.argtypes = [ctypes.c_void_p]

        ok = self._advapi.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(p_cred))
        if not ok:
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return None
            raise CredentialStoreError(f"CredReadW failed for '{target}' with Win32 error {err}.")
        try:
            size = p_cred.contents.CredentialBlobSize
            raw = ctypes.string_at(p_cred.contents.CredentialBlob, size)
            return raw.decode("utf-16-le")
        finally:
            self._advapi.CredFree(p_cred)

    def delete_secret(self, target: str) -> bool:
        if not self.is_available():
            raise CredentialStoreUnavailableError("Windows Credential Manager is unavailable.")
        self._advapi.CredDeleteW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        self._advapi.CredDeleteW.restype = wintypes.BOOL
        ok = self._advapi.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0)
        if not ok:
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return False
            raise CredentialStoreError(f"CredDeleteW failed for '{target}' with Win32 error {err}.")
        return True


class UnavailableCredentialBackend(CredentialBackend):
    """Fail-safe backend used to test/handle missing OS credential storage without leaking to plaintext."""

    @property
    def backend_name(self) -> str:
        return "Unavailable"

    def is_available(self) -> bool:
        return False

    def write_secret(self, target: str, secret_value: str) -> None:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")

    def read_secret(self, target: str) -> Optional[str]:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")

    def delete_secret(self, target: str) -> bool:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")


class EphemeralTestCredentialBackend(CredentialBackend):
    """In-memory-only backend strictly for isolated automated tests (never written to disk)."""

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "EphemeralMemoryTestOnly"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._store[target] = secret_value

    def read_secret(self, target: str) -> Optional[str]:
        return self._store.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._store.pop(target, None) is not None


class CredentialManager:
    """High-level scoped credential store ensuring secrets stay outside configs, logs, and AI prompts."""

    TARGET_PREFIX = "JARVIS_INTEGRATION"

    def __init__(self, backend: Optional[CredentialBackend] = None) -> None:
        self.backend = backend or WindowsCredentialManagerBackend()

    def _target(self, integration_id: str, key: str) -> str:
        return f"{self.TARGET_PREFIX}:{integration_id}:{key}"

    @property
    def is_secure_store_available(self) -> bool:
        return self.backend.is_available()

    def store_credential(self, integration_id: str, key: str, value: str) -> None:
        if not value or not value.strip():
            raise CredentialStoreError("Credential value cannot be empty.")
        self.backend.write_secret(self._target(integration_id, key), value.strip())
        logger.info(f"Stored credential '{key}' for integration '{integration_id}' via {self.backend.backend_name}.")

    def get_credential(self, integration_id: str, key: str) -> Optional[str]:
        return self.backend.read_secret(self._target(integration_id, key))

    def has_credential(self, integration_id: str, key: str) -> bool:
        try:
            return self.get_credential(integration_id, key) is not None
        except CredentialStoreError:
            return False

    def rotate_credential(self, integration_id: str, key: str, new_value: str) -> None:
        self.store_credential(integration_id, key, new_value)
        logger.info(f"Rotated credential '{key}' for integration '{integration_id}'.")

    def delete_credential(self, integration_id: str, key: str) -> bool:
        deleted = self.backend.delete_secret(self._target(integration_id, key))
        if deleted:
            logger.info(f"Deleted credential '{key}' for integration '{integration_id}'.")
        return deleted

    def store_oauth_bundle(self, integration_id: str, token_payload: Dict[str, Any]) -> None:
        serialized = json.dumps(token_payload, ensure_ascii=False)
        self.store_credential(integration_id, "oauth_bundle", serialized)

    def get_oauth_bundle(self, integration_id: str) -> Optional[Dict[str, Any]]:
        raw = self.get_credential(integration_id, "oauth_bundle")
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def clear_all_for_integration(self, integration_id: str) -> None:
        for key in ("api_key", "oauth_bundle", "webhook_secret", "client_secret"):
            try:
                self.delete_credential(integration_id, key)
            except CredentialStoreError:
                pass
