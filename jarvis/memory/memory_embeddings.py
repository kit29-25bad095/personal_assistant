"""Local-first semantic embedding provider via Ollama with deterministic fallback."""

from __future__ import annotations

import logging
import math
import struct
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

import requests

logger = logging.getLogger("jarvis.memory.embeddings")

PREFERRED_EMBEDDING_MODELS = (
    "nomic-embed-text",
    "mxbai-embed-large",
    "all-minilm",
    "bge-m3",
    "snowflake-arctic-embed",
)


@dataclass
class EmbeddingDiagnostics:
    """Status snapshot of local semantic embedding availability."""

    enabled: bool
    available: bool
    model_name: str = ""
    embed_version: str = "v1"
    dimension: int = 0
    reason: str = ""


def encode_vector(vec: Sequence[float]) -> bytes:
    """Pack float vector compactly into little-endian float32 bytes for SQLite BLOB storage."""
    if not vec:
        return b""
    return struct.pack(f"<{len(vec)}f", *(float(x) for x in vec))


def decode_vector(blob: bytes) -> List[float]:
    """Unpack little-endian float32 BLOB back into float list."""
    if not blob:
        return []
    count = len(blob) // 4
    if count == 0 or count * 4 != len(blob):
        return []
    return list(struct.unpack(f"<{count}f", blob))


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute bounded cosine similarity in [0.0, 1.0] without external dependencies."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    sim = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    # Clamp cosine [-1, 1] -> [0, 1] for hybrid scoring
    return max(0.0, min(1.0, (sim + 1.0) / 2.0 if sim < 0 else sim))


class LocalEmbeddingProvider:
    """Local-only Ollama embedding client with graceful unavailability fallback."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model_name: Optional[str] = None,
        enabled: bool = True,
        timeout_seconds: float = 4.0,
        embed_version: str = "v1",
        custom_embed_fn: Optional[Callable[[str], Optional[List[float]]]] = None,
        max_input_chars: int = 2000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.configured_model = (model_name or "").strip()
        self.enabled = bool(enabled)
        self.timeout_seconds = float(timeout_seconds)
        self.embed_version = embed_version
        self._custom_embed_fn = custom_embed_fn
        self.max_input_chars = max_input_chars
        self._resolved_model: str = self.configured_model
        self._last_error: str = ""
        self._last_dim: int = 0
        self._mem_cache: Dict[str, List[float]] = {}
        self._max_mem_cache = 256

    def probe_availability(self) -> EmbeddingDiagnostics:
        """Detect local embedding capability without external cloud network traffic."""
        if not self.enabled:
            return EmbeddingDiagnostics(
                enabled=False,
                available=False,
                model_name="",
                embed_version=self.embed_version,
                reason="Semantic embeddings disabled by configuration; lexical/FTS5 active.",
            )

        if self._custom_embed_fn is not None:
            return EmbeddingDiagnostics(
                enabled=True,
                available=True,
                model_name=self.configured_model or "local-injected-embedder",
                embed_version=self.embed_version,
                dimension=self._last_dim,
                reason="Custom local embedding provider active.",
            )

        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=1.5)
            if resp.status_code != 200:
                self._last_error = f"Ollama returned HTTP {resp.status_code}"
                return EmbeddingDiagnostics(
                    enabled=True,
                    available=False,
                    embed_version=self.embed_version,
                    reason=f"Local Ollama unreachable ({self._last_error}); lexical fallback active.",
                )

            models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
            if not models:
                return EmbeddingDiagnostics(
                    enabled=True,
                    available=False,
                    embed_version=self.embed_version,
                    reason="No local Ollama models installed; lexical fallback active.",
                )

            chosen = ""
            if self.configured_model:
                for m in models:
                    if m == self.configured_model or m.startswith(f"{self.configured_model}:"):
                        chosen = m
                        break

            if not chosen:
                for preferred in PREFERRED_EMBEDDING_MODELS:
                    for m in models:
                        if m == preferred or m.startswith(f"{preferred}:"):
                            chosen = m
                            break
                    if chosen:
                        break

            if not chosen:
                # Avoid forcing unrelated chat-only models if an explicit embedding model was expected,
                # unless user configured none and no dedicated embedder exists -> report fallback clearly.
                return EmbeddingDiagnostics(
                    enabled=True,
                    available=False,
                    embed_version=self.embed_version,
                    reason=(
                        "No dedicated local Ollama embedding model (e.g. nomic-embed-text) detected; "
                        "lexical/FTS5 retrieval active."
                    ),
                )

            self._resolved_model = chosen
            return EmbeddingDiagnostics(
                enabled=True,
                available=True,
                model_name=chosen,
                embed_version=self.embed_version,
                dimension=self._last_dim,
                reason="Local Ollama embedding model ready.",
            )
        except Exception as exc:
            self._last_error = str(exc)
            return EmbeddingDiagnostics(
                enabled=True,
                available=False,
                embed_version=self.embed_version,
                reason=f"Local Ollama probe failed ({exc}); lexical fallback active.",
            )

    def embed_text(self, text: str) -> Optional[List[float]]:
        """Compute local embedding vector for bounded text; returns None cleanly on fallback."""
        if not self.enabled:
            return None

        clean = (text or "").strip()[: self.max_input_chars]
        if not clean:
            return None

        if clean in self._mem_cache:
            return list(self._mem_cache[clean])

        if self._custom_embed_fn is not None:
            try:
                vec = self._custom_embed_fn(clean)
                if vec:
                    floats = [float(x) for x in vec]
                    self._last_dim = len(floats)
                    self._cache_put(clean, floats)
                    return floats
            except Exception as exc:
                self._last_error = str(exc)
                logger.debug(f"Custom embedder error: {exc}")
            return None

        diag = self.probe_availability()
        if not diag.available or not diag.model_name:
            return None

        model = diag.model_name
        # Support both Ollama /api/embed (newer) and /api/embeddings (legacy)
        try:
            resp = requests.post(
                f"{self.base_url}/api/embed",
                json={"model": model, "input": clean},
                timeout=self.timeout_seconds,
            )
            if resp.status_code == 200:
                data = resp.json()
                embs = data.get("embeddings") or []
                if embs and isinstance(embs[0], list) and embs[0]:
                    floats = [float(x) for x in embs[0]]
                    self._last_dim = len(floats)
                    self._cache_put(clean, floats)
                    return floats
        except Exception as exc:
            self._last_error = str(exc)

        try:
            resp = requests.post(
                f"{self.base_url}/api/embeddings",
                json={"model": model, "prompt": clean},
                timeout=self.timeout_seconds,
            )
            if resp.status_code == 200:
                emb = resp.json().get("embedding")
                if emb and isinstance(emb, list):
                    floats = [float(x) for x in emb]
                    self._last_dim = len(floats)
                    self._cache_put(clean, floats)
                    return floats
        except Exception as exc:
            self._last_error = str(exc)
            logger.debug(f"Local Ollama embedding unavailable: {exc}")

        return None

    def embed_batch(self, texts: Sequence[str], max_batch: int = 16) -> List[Optional[List[float]]]:
        """Bounded batch embedding generation."""
        bounded = list(texts)[: max(0, max_batch)]
        return [self.embed_text(t) for t in bounded]

    def _cache_put(self, key: str, vec: List[float]) -> None:
        if len(self._mem_cache) >= self._max_mem_cache:
            # FIFO eviction for bounded memory
            oldest_key = next(iter(self._mem_cache))
            self._mem_cache.pop(oldest_key, None)
        self._mem_cache[key] = list(vec)

    def clear_cache(self) -> None:
        self._mem_cache.clear()
