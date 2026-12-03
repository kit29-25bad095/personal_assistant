"""Backward-compatible re-export of top-level jarvis.paths."""

from jarvis.paths import (
    VALID_ENVIRONMENTS,
    AppPaths,
    detect_environment,
    get_default_user_base_dir,
    get_resource_root,
    resolve_app_paths,
)

__all__ = [
    "VALID_ENVIRONMENTS",
    "AppPaths",
    "detect_environment",
    "get_default_user_base_dir",
    "get_resource_root",
    "resolve_app_paths",
]
