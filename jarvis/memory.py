"""Backwards-compatibility re-export for jarvis.memory."""

from jarvis.memory.database import DatabaseManager
from jarvis.memory.repository import MemoryRepository

# Legacy alias
JarvisMemory = MemoryRepository

__all__ = ["DatabaseManager", "MemoryRepository", "JarvisMemory"]
