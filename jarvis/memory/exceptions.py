"""Domain exceptions for the JARVIS Persistent Memory subsystem."""

from __future__ import annotations


class JarvisMemoryError(Exception):
    """Base exception for structured persistent memory operations."""


class InvalidMemoryError(JarvisMemoryError):
    """Raised when memory input parameters or state violate validation rules."""


class MemoryNotFoundError(JarvisMemoryError):
    """Raised when a referenced memory record or conflict does not exist."""


class MemoryPolicyViolationError(JarvisMemoryError):
    """Raised when an operation violates memory privacy, safety, or resource limits."""


class SecretDetectedError(MemoryPolicyViolationError):
    """Raised when plaintext secrets, API keys, tokens, or credentials are detected."""


class MemoryStateError(JarvisMemoryError):
    """Raised when an illegal memory status or confirmation transition is attempted."""


class MemoryConflictError(JarvisMemoryError):
    """Raised when a memory mutation collides with a confirmed fact requiring resolution."""
