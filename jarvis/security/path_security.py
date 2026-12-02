"""Hardened Windows/cross-platform filesystem path security against traversal, ADS, and symlink escapes."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Optional

from jarvis.security.exceptions import PathSecurityError

# Reject Windows Alternate Data Streams like "report.txt:hidden" (allow single leading drive letter "C:\...")
ADS_STREAM_RE = re.compile(r":")
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def validate_approved_path(
    raw_path: str,
    approved_roots: Iterable[Path],
    *,
    max_file_bytes: Optional[int] = None,
    must_exist: bool = False,
) -> Path:
    """Resolve and validate path strictly within approved roots, blocking traversal, ADS, and symlink escapes."""
    if not raw_path or "\x00" in raw_path:
        raise PathSecurityError("Empty or null-byte containing path rejected.")

    cleaned = raw_path.strip()

    # Check Windows Alternate Data Streams on non-drive colons
    drive, tail = os.path.splitdrive(cleaned)
    if ":" in tail:
        raise PathSecurityError(f"Windows Alternate Data Stream syntax blocked in '{raw_path}'.")

    roots = [Path(r).resolve() for r in approved_roots]
    if not roots:
        raise PathSecurityError("No approved filesystem roots configured; failing closed.")

    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = roots[0] / candidate

    # Walk parent components before full resolution to detect symlinks/junctions inside or pointing out
    for part in [candidate, *candidate.parents]:
        try:
            if part.is_symlink():
                # Ensure symlink target stays within approved roots
                resolved_link = part.resolve(strict=True)
                if not _is_within_any(resolved_link, roots):
                    raise PathSecurityError(
                        f"Symlink/junction escape blocked: '{part}' points outside approved roots."
                    )
        except OSError:
            continue

    try:
        resolved = candidate.resolve(strict=False)
    except Exception as exc:
        raise PathSecurityError(f"Unable to canonicalize path '{raw_path}': {exc}") from exc

    if not _is_within_any(resolved, roots):
        raise PathSecurityError(
            f"Path access denied: '{resolved}' is outside approved directories."
        )

    stem_upper = resolved.stem.upper()
    if stem_upper in WINDOWS_RESERVED_NAMES:
        raise PathSecurityError(f"Reserved Windows device name '{resolved.name}' blocked.")

    if must_exist and not resolved.exists():
        raise PathSecurityError(f"Required path '{resolved}' does not exist.")

    if max_file_bytes is not None and resolved.exists() and resolved.is_file():
        size = resolved.stat().st_size
        if size > max_file_bytes:
            raise PathSecurityError(
                f"File size ({size} bytes) exceeds maximum limit ({max_file_bytes} bytes)."
            )

    return resolved


def _is_within_any(target: Path, roots: list[Path]) -> bool:
    for r in roots:
        try:
            target.relative_to(r)
            return True
        except ValueError:
            continue
    return False
