"""Strict JARVIS-DIST/1.0 wire framing, schema validation, replay protection & detached MAC helper."""

from __future__ import annotations

import hmac
import hashlib
import json
import os
import re
import struct
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Callable, Dict, Optional, Set, Tuple

from jarvis.distributed.exceptions import (
    FramingError,
    OversizedFrameError,
    ProtocolError,
    ProtocolVersionError,
    ReplayDetectedError,
)
from jarvis.distributed.identity.models import (
    CURRENT_PROTOCOL_VERSION,
    is_valid_device_uuid,
    parse_protocol_version,
)
from jarvis.security.secret_detection import detect_secret_in_text

PROTOCOL_NAME = "JARVIS-DIST"
HEADER_STRUCT = struct.Struct("!I")
MAX_FRAME_BYTES = 262_144  # 256 KiB strict wire cap
DEFAULT_CLOCK_SKEW_SECONDS = 30.0
DEFAULT_MESSAGE_TTL_SECONDS = 30.0
MAX_ENVELOPE_ID_CHARS = 64
MAX_STRING_VALUE_CHARS = 4096
MAX_PAYLOAD_DEPTH = 6
MAX_PAYLOAD_KEYS = 64
MAX_LIST_ITEMS = 128
MAX_REPLAY_ENTRIES_PER_PEER = 4096
MAX_TRACKED_PEERS = 64

_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_NONCE_HEX_RE = re.compile(r"^[0-9a-f]{24,64}$")

FORBIDDEN_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "shell_command",
        "raw_command",
        "powershell_script",
        "python_code",
        "eval_code",
        "exec_code",
        "arbitrary_script",
        "os_command",
    }
)

_FORBIDDEN_CODE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:powershell(?:\.exe)?|pwsh)\s+-(?:e|enc|encodedcommand)\b", re.IGNORECASE),
    re.compile(r"\b(?:__import__|eval|exec)\s*\(", re.IGNORECASE),
    re.compile(r"\b(?:subprocess\.(?:run|Popen|call)|os\.system)\s*\(", re.IGNORECASE),
)

REQUIRED_ENVELOPE_FIELDS: Tuple[str, ...] = (
    "protocol_version",
    "message_id",
    "correlation_id",
    "message_type",
    "sender_node_id",
    "recipient_node_id",
    "timestamp_utc",
    "expires_at_utc",
    "nonce",
    "sequence_no",
    "payload",
)


class MessageType(str, Enum):
    """Supported JARVIS-DIST/1.0 message types (Gate 3 establishes session/liveness/control subset)."""

    HELLO = "HELLO"
    HELLO_ACK = "HELLO_ACK"
    HEARTBEAT = "HEARTBEAT"
    HEARTBEAT_ACK = "HEARTBEAT_ACK"
    PING = "PING"
    PONG = "PONG"
    CAPABILITY_ADVERTISE = "CAPABILITY_ADVERTISE"
    ERROR_NOTICE = "ERROR_NOTICE"
    REVOCATION_NOTICE = "REVOCATION_NOTICE"
    CLOSE_NOTIFY = "CLOSE_NOTIFY"
    # Phase T15 Gate 5: Distributed Authorization, Leases & EmergencyStop Propagation
    AUTH_REQUEST = "AUTH_REQUEST"
    AUTH_DECISION = "AUTH_DECISION"
    TOKEN_DELIVERY = "TOKEN_DELIVERY"
    TOKEN_STATUS = "TOKEN_STATUS"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    EMERGENCY_STOP_ACK = "EMERGENCY_STOP_ACK"
    WORKER_LEASE_ISSUE = "WORKER_LEASE_ISSUE"
    WORKER_LEASE_SYNC = "WORKER_LEASE_SYNC"
    # Phase T15 Gate 6: Controlled Remote Worker Execution
    TASK_SUBMIT = "TASK_SUBMIT"
    TASK_RECEIPT = "TASK_RECEIPT"
    TASK_CANCEL = "TASK_CANCEL"
    TASK_STATUS_QUERY = "TASK_STATUS_QUERY"
    TASK_STATUS_RESPONSE = "TASK_STATUS_RESPONSE"
    # Phase T15 Gate 7: Selective Distributed State & Memory Synchronization
    SYNC_REQUEST = "SYNC_REQUEST"
    SYNC_BATCH = "SYNC_BATCH"
    SYNC_ACK = "SYNC_ACK"
    SYNC_CONFLICT = "SYNC_CONFLICT"
    SYNC_STATUS_QUERY = "SYNC_STATUS_QUERY"
    SYNC_STATUS_RESPONSE = "SYNC_STATUS_RESPONSE"
    SYNC_POLICY_UPDATE = "SYNC_POLICY_UPDATE"
    # Phase T15 Gate 8: Distributed Scheduling & Multi-Device Task Coordination
    SCHEDULE_DISPATCH = "SCHEDULE_DISPATCH"
    SCHEDULE_RECEIPT = "SCHEDULE_RECEIPT"
    SCHEDULE_STATUS_QUERY = "SCHEDULE_STATUS_QUERY"
    SCHEDULE_STATUS_RESPONSE = "SCHEDULE_STATUS_RESPONSE"
    SCHEDULE_CANCEL = "SCHEDULE_CANCEL"
    SCHEDULE_CANCEL_ACK = "SCHEDULE_CANCEL_ACK"


def parse_utc_iso(ts_str: str) -> datetime:
    if not isinstance(ts_str, str) or not ts_str.strip():
        raise ProtocolError("Timestamp field must be a non-empty ISO-8601 UTC string.")
    clean = ts_str.strip()
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(clean)
    except ValueError as exc:
        raise ProtocolError(f"Malformed ISO-8601 timestamp '{ts_str}'.") from exc
    if dt.tzinfo is None:
        raise ProtocolError("Protocol timestamp must include explicit UTC timezone offset.")
    return dt.astimezone(timezone.utc)


def _validate_payload_node(
    obj: Any,
    *,
    depth: int = 0,
    key_name: str = "payload",
) -> None:
    if depth > MAX_PAYLOAD_DEPTH:
        raise ProtocolError(f"Payload nesting depth exceeds maximum allowed ({MAX_PAYLOAD_DEPTH}).")

    if obj is None or isinstance(obj, (bool, int, float)):
        return
    if isinstance(obj, str):
        if len(obj) > MAX_STRING_VALUE_CHARS:
            raise ProtocolError(
                f"Payload string at '{key_name}' exceeds {MAX_STRING_VALUE_CHARS} chars."
            )
        if any(ord(ch) < 32 and ch not in ("\n", "\r", "\t") for ch in obj):
            raise ProtocolError(f"Payload string at '{key_name}' contains control characters.")
        for pat in _FORBIDDEN_CODE_PATTERNS:
            if pat.search(obj):
                raise ProtocolError(
                    f"Prohibited executable content pattern detected in '{key_name}'."
                )
        secret_hit = detect_secret_in_text(obj)
        if secret_hit:
            raise ProtocolError(
                f"Refusing to transmit secret material ({secret_hit}) in protocol payload '{key_name}'."
            )
        return
    if isinstance(obj, list):
        if len(obj) > MAX_LIST_ITEMS:
            raise ProtocolError(f"Payload list at '{key_name}' exceeds {MAX_LIST_ITEMS} items.")
        for idx, item in enumerate(obj):
            _validate_payload_node(item, depth=depth + 1, key_name=f"{key_name}[{idx}]")
        return
    if isinstance(obj, dict):
        if len(obj) > MAX_PAYLOAD_KEYS:
            raise ProtocolError(f"Payload dict at '{key_name}' exceeds {MAX_PAYLOAD_KEYS} keys.")
        for k, v in obj.items():
            if not isinstance(k, str) or not k or len(k) > 64:
                raise ProtocolError("Payload dictionary keys must be non-empty strings <= 64 chars.")
            kl = k.strip().lower()
            if kl in FORBIDDEN_PAYLOAD_KEYS:
                raise ProtocolError(f"Prohibited payload key '{k}' rejected.")
            _validate_payload_node(v, depth=depth + 1, key_name=f"{key_name}.{k}")
        return
    raise ProtocolError(f"Unsupported JSON type '{type(obj).__name__}' in payload '{key_name}'.")


@dataclass(frozen=True)
class ProtocolEnvelope:
    """Validated canonical JARVIS-DIST/1.0 wire envelope."""

    protocol_version: str
    message_id: str
    correlation_id: str
    message_type: MessageType
    sender_node_id: str
    recipient_node_id: str
    timestamp_utc: str
    expires_at_utc: str
    nonce: str
    sequence_no: int
    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        message_type: MessageType | str,
        sender_node_id: str,
        recipient_node_id: str,
        sequence_no: int,
        payload: Optional[Dict[str, Any]] = None,
        correlation_id: Optional[str] = None,
        ttl_seconds: float = DEFAULT_MESSAGE_TTL_SECONDS,
        now: Optional[datetime] = None,
        protocol_version: str = CURRENT_PROTOCOL_VERSION,
    ) -> "ProtocolEnvelope":
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        exp = cur + timedelta(seconds=max(1.0, float(ttl_seconds)))
        msg_type = message_type if isinstance(message_type, MessageType) else MessageType(str(message_type))
        env = cls(
            protocol_version=protocol_version,
            message_id=f"msg_{uuid.uuid4().hex[:16]}",
            correlation_id=correlation_id or f"corr_{uuid.uuid4().hex[:12]}",
            message_type=msg_type,
            sender_node_id=sender_node_id,
            recipient_node_id=recipient_node_id,
            timestamp_utc=cur.isoformat(),
            expires_at_utc=exp.isoformat(),
            nonce=os.urandom(16).hex(),
            sequence_no=int(sequence_no),
            payload=dict(payload or {}),
        )
        env.validate(now=cur)
        return env

    def to_dict(self) -> Dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "message_id": self.message_id,
            "correlation_id": self.correlation_id,
            "message_type": self.message_type.value,
            "sender_node_id": self.sender_node_id,
            "recipient_node_id": self.recipient_node_id,
            "timestamp_utc": self.timestamp_utc,
            "expires_at_utc": self.expires_at_utc,
            "nonce": self.nonce,
            "sequence_no": self.sequence_no,
            "payload": self.payload,
        }

    def encode_json_bytes(self) -> bytes:
        self.validate(check_expiry=False)
        encoded = json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        if len(encoded) > MAX_FRAME_BYTES:
            raise OversizedFrameError(
                f"Encoded envelope ({len(encoded)} bytes) exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})."
            )
        return encoded

    def encode_frame(self) -> bytes:
        body = self.encode_json_bytes()
        return HEADER_STRUCT.pack(len(body)) + body

    def validate(
        self,
        *,
        expected_recipient: Optional[str] = None,
        expected_sender: Optional[str] = None,
        now: Optional[datetime] = None,
        clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS,
        check_expiry: bool = True,
    ) -> None:
        if not isinstance(self.protocol_version, str):
            raise ProtocolVersionError("protocol_version must be a string.")
        try:
            maj, _minor = parse_protocol_version(self.protocol_version)
        except Exception as exc:
            raise ProtocolVersionError(str(exc)) from exc
        supported_maj, _ = parse_protocol_version(CURRENT_PROTOCOL_VERSION)
        if maj != supported_maj:
            raise ProtocolVersionError(
                f"Unsupported JARVIS-DIST major version '{self.protocol_version}'; expected '{supported_maj}.x'."
            )

        for fname, val in (("message_id", self.message_id), ("correlation_id", self.correlation_id)):
            if not isinstance(val, str) or not _ID_RE.fullmatch(val):
                raise ProtocolError(f"Invalid or oversized '{fname}'.")

        if not isinstance(self.message_type, MessageType):
            raise ProtocolError(f"Unsupported message_type '{self.message_type}'.")

        if not is_valid_device_uuid(self.sender_node_id):
            raise ProtocolError(f"Invalid sender_node_id '{self.sender_node_id}'.")
        if not is_valid_device_uuid(self.recipient_node_id):
            raise ProtocolError(f"Invalid recipient_node_id '{self.recipient_node_id}'.")

        if expected_sender is not None and self.sender_node_id != expected_sender:
            raise ProtocolError(
                f"Sender mismatch: frame sender='{self.sender_node_id}', authenticated peer='{expected_sender}'."
            )
        if expected_recipient is not None and self.recipient_node_id != expected_recipient:
            raise ProtocolError(
                f"Recipient mismatch: frame recipient='{self.recipient_node_id}', local node='{expected_recipient}'."
            )

        ts = parse_utc_iso(self.timestamp_utc)
        exp = parse_utc_iso(self.expires_at_utc)
        if exp <= ts:
            raise ProtocolError("expires_at_utc must be strictly later than timestamp_utc.")

        if check_expiry:
            cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            skew = timedelta(seconds=max(0.0, float(clock_skew_seconds)))
            if ts > cur + skew:
                raise ProtocolError("Message timestamp is too far in the future.")
            if cur > exp + skew:
                raise ProtocolError("Message expired before processing.")

        if not isinstance(self.nonce, str) or not _NONCE_HEX_RE.fullmatch(self.nonce):
            raise ProtocolError("nonce must be 24..64 lowercase hexadecimal chars.")

        if isinstance(self.sequence_no, bool) or not isinstance(self.sequence_no, int) or self.sequence_no < 1:
            raise ProtocolError("sequence_no must be an integer >= 1.")

        if not isinstance(self.payload, dict):
            raise ProtocolError("payload must be a JSON object.")
        _validate_payload_node(self.payload)

    @classmethod
    def decode_json_bytes(
        cls,
        raw_bytes: bytes,
        *,
        expected_recipient: Optional[str] = None,
        expected_sender: Optional[str] = None,
        now: Optional[datetime] = None,
        clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS,
    ) -> "ProtocolEnvelope":
        if len(raw_bytes) > MAX_FRAME_BYTES:
            raise OversizedFrameError(
                f"Frame body ({len(raw_bytes)} bytes) exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})."
            )
        if not raw_bytes:
            raise FramingError("Empty frame body.")
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FramingError("Invalid UTF-8 bytes in protocol frame.") from exc

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"Invalid JSON in protocol frame: {exc.msg}") from exc

        if not isinstance(data, dict):
            raise ProtocolError("Decoded protocol frame must be a JSON object.")

        missing = [f for f in REQUIRED_ENVELOPE_FIELDS if f not in data]
        if missing:
            raise ProtocolError(f"Envelope missing required fields: {', '.join(missing)}.")

        unknown = set(data.keys()) - set(REQUIRED_ENVELOPE_FIELDS)
        if unknown:
            raise ProtocolError(f"Unexpected envelope fields rejected: {', '.join(sorted(unknown))}.")

        raw_type = data["message_type"]
        try:
            msg_type = MessageType(str(raw_type))
        except ValueError as exc:
            raise ProtocolError(f"Unsupported message_type '{raw_type}'.") from exc

        env = cls(
            protocol_version=data["protocol_version"],
            message_id=data["message_id"],
            correlation_id=data["correlation_id"],
            message_type=msg_type,
            sender_node_id=data["sender_node_id"],
            recipient_node_id=data["recipient_node_id"],
            timestamp_utc=data["timestamp_utc"],
            expires_at_utc=data["expires_at_utc"],
            nonce=data["nonce"],
            sequence_no=data["sequence_no"],
            payload=data["payload"],
        )
        env.validate(
            expected_recipient=expected_recipient,
            expected_sender=expected_sender,
            now=now,
            clock_skew_seconds=clock_skew_seconds,
            check_expiry=True,
        )
        return env


def decode_frame_header(header_bytes: bytes, *, max_frame_bytes: int = MAX_FRAME_BYTES) -> int:
    """Decode and strictly bound-check the 4-byte length prefix BEFORE body allocation."""
    if len(header_bytes) != HEADER_STRUCT.size:
        raise FramingError(f"Expected 4-byte frame header, got {len(header_bytes)} bytes.")
    (length,) = HEADER_STRUCT.unpack(header_bytes)
    if length == 0:
        raise FramingError("Zero-length frame header rejected.")
    if length > max_frame_bytes:
        raise OversizedFrameError(
            f"Declared frame size {length} exceeds maximum allowed {max_frame_bytes} bytes."
        )
    return int(length)


def read_framed_envelope(
    read_exact: Callable[[int], bytes],
    *,
    max_frame_bytes: int = MAX_FRAME_BYTES,
    expected_recipient: Optional[str] = None,
    expected_sender: Optional[str] = None,
    now: Optional[datetime] = None,
    clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS,
) -> ProtocolEnvelope:
    """Read header, enforce length ceiling before payload allocation, and decode strictly."""
    header = read_exact(HEADER_STRUCT.size)
    length = decode_frame_header(header, max_frame_bytes=max_frame_bytes)
    body = read_exact(length)
    if len(body) != length:
        raise FramingError(f"Truncated frame: expected {length} bytes, received {len(body)}.")
    return ProtocolEnvelope.decode_json_bytes(
        body,
        expected_recipient=expected_recipient,
        expected_sender=expected_sender,
        now=now,
        clock_skew_seconds=clock_skew_seconds,
    )


class BoundedReplayProtector:
    """Thread-safe bounded replay cache rejecting reused nonces, duplicate message IDs & sequence rollbacks."""

    def __init__(
        self,
        *,
        max_entries_per_peer: int = MAX_REPLAY_ENTRIES_PER_PEER,
        max_peers: int = MAX_TRACKED_PEERS,
        clock_skew_seconds: float = DEFAULT_CLOCK_SKEW_SECONDS,
    ) -> None:
        self.max_entries_per_peer = max(16, int(max_entries_per_peer))
        self.max_peers = max(1, int(max_peers))
        self.clock_skew_seconds = max(0.0, float(clock_skew_seconds))
        self._lock = threading.Lock()
        self._nonces: OrderedDict[str, OrderedDict[str, float]] = OrderedDict()
        self._msg_ids: OrderedDict[str, OrderedDict[str, float]] = OrderedDict()
        self._last_seq: Dict[str, int] = {}

    def verify_and_record(
        self,
        envelope: ProtocolEnvelope,
        *,
        now_monotonic: Optional[float] = None,
        enforce_monotonic_sequence: bool = True,
    ) -> None:
        sender = envelope.sender_node_id
        now_m = now_monotonic if now_monotonic is not None else time.monotonic()

        with self._lock:
            if sender not in self._nonces:
                if len(self._nonces) >= self.max_peers:
                    evicted_peer, _ = self._nonces.popitem(last=False)
                    self._msg_ids.pop(evicted_peer, None)
                    self._last_seq.pop(evicted_peer, None)
                self._nonces[sender] = OrderedDict()
                self._msg_ids[sender] = OrderedDict()
            else:
                self._nonces.move_to_end(sender)
                self._msg_ids.move_to_end(sender)

            nonce_cache = self._nonces[sender]
            msg_cache = self._msg_ids[sender]

            if envelope.nonce in nonce_cache:
                raise ReplayDetectedError(f"Duplicate nonce replayed by peer '{sender}'.")
            if envelope.message_id in msg_cache:
                raise ReplayDetectedError(f"Duplicate message_id '{envelope.message_id}' replayed by '{sender}'.")

            if enforce_monotonic_sequence:
                last_seq = self._last_seq.get(sender, 0)
                if envelope.sequence_no <= last_seq:
                    raise ReplayDetectedError(
                        f"Non-monotonic sequence_no={envelope.sequence_no} (last={last_seq}) from '{sender}'."
                    )
                self._last_seq[sender] = envelope.sequence_no

            nonce_cache[envelope.nonce] = now_m
            while len(nonce_cache) > self.max_entries_per_peer:
                nonce_cache.popitem(last=False)

            msg_cache[envelope.message_id] = now_m
            while len(msg_cache) > self.max_entries_per_peer:
                msg_cache.popitem(last=False)

    def reset_peer_sequence(self, peer_node_id: str) -> None:
        """Reset monotonic session sequence counter when a peer starts a brand-new authenticated TLS session."""
        with self._lock:
            self._last_seq.pop(peer_node_id, None)


class SessionMessageAuthenticator:
    """Optional detached HMAC-SHA256 signer for durable signed envelopes outside TLS sockets (Part 9).

    Uses a dedicated CSPRNG symmetric key (NEVER an Ed25519 identity private key) and constant-time verify.
    """

    def __init__(self, session_hmac_key: bytes) -> None:
        if not isinstance(session_hmac_key, (bytes, bytearray)) or len(session_hmac_key) < 32:
            raise ValueError("SessionMessageAuthenticator requires a separate >= 32-byte key.")
        self._key = bytes(session_hmac_key)

    @classmethod
    def generate_ephemeral(cls) -> "SessionMessageAuthenticator":
        return cls(os.urandom(32))

    def compute_tag(self, canonical_bytes: bytes) -> str:
        return hmac.new(self._key, canonical_bytes, hashlib.sha256).hexdigest()

    def verify_tag(self, canonical_bytes: bytes, candidate_tag: str) -> bool:
        if not isinstance(candidate_tag, str) or len(candidate_tag) != 64:
            return False
        expected = self.compute_tag(canonical_bytes)
        return hmac.compare_digest(expected, candidate_tag.lower())
