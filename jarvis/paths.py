"""Windows-safe directory resolution separating binaries from mutable user data."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from jarvis.__version__ import APP_NAME, is_frozen_build

VALID_ENVIRONMENTS = frozenset({"development", "test", "production"})


def detect_environment(explicit_env: Optional[str] = None) -> str:
    """Determine active runtime environment ('development', 'test', or 'production')."""
    raw = (explicit_env or os.getenv("JARVIS_ENV", "")).strip().lower()
    if raw in VALID_ENVIRONMENTS:
        return raw
    if is_frozen_build():
        return "production"
    return "development"


def get_resource_root() -> Path:
    """Return read-only application bundle/resource root (supports PyInstaller _MEIPASS and source)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    return Path(__file__).resolve().parent.parent


def get_default_user_base_dir(environment: str) -> Path:
    """Resolve mutable user-data base directory without writing into Program Files or _MEIPASS."""
    override = os.getenv("JARVIS_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()

    if environment == "production" or is_frozen_build():
        local_app = os.getenv("LOCALAPPDATA", "").strip()
        if local_app:
            return (Path(local_app) / APP_NAME).resolve()
        return (Path.home() / "AppData" / "Local" / APP_NAME).resolve()

    return (Path.cwd() / "data").resolve()


@dataclass(frozen=True)
class AppPaths:
    """Resolved, separated directory layout for configuration, DB, logs, backups, and temp assets."""

    environment: str
    resource_root: Path
    base_dir: Path
    config_dir: Path
    data_dir: Path
    logs_dir: Path
    backups_dir: Path
    temp_dir: Path
    models_dir: Path
    db_path: Path
    log_file: Path
    lock_file: Path

    def ensure_directories(self) -> None:
        """Safely create all mutable user-data subdirectories with clear errors if blocked."""
        for folder in (
            self.base_dir,
            self.config_dir,
            self.data_dir,
            self.logs_dir,
            self.backups_dir,
            self.temp_dir,
            self.models_dir,
            self.db_path.parent,
            self.log_file.parent,
            self.lock_file.parent,
        ):
            folder.mkdir(parents=True, exist_ok=True)


def resolve_app_paths(
    *,
    environment: Optional[str] = None,
    base_dir: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
) -> AppPaths:
    """Build deterministic AppPaths supporting spaces, Unicode user dirs, and packaged builds."""
    env = detect_environment(environment)
    res_root = get_resource_root()

    if base_dir is not None:
        base = Path(base_dir).expanduser().resolve()
    else:
        base = get_default_user_base_dir(env)

    if env == "production" or is_frozen_build() or base.name.lower() != "data":
        config_dir = base / "config"
        data_dir = base / "data"
        logs_dir = base / "logs"
        backups_dir = base / "backups"
        temp_dir = base / "tmp"
        models_dir = base / "models"
    else:
        config_dir = base / "config"
        data_dir = base
        logs_dir = base / "logs"
        backups_dir = base / "backups"
        temp_dir = base / "tmp"
        models_dir = res_root / "models"

    if db_path is not None:
        resolved_db = Path(db_path).expanduser()
        if not resolved_db.is_absolute():
            resolved_db = (Path.cwd() / resolved_db).resolve()
        else:
            resolved_db = resolved_db.resolve()
    else:
        resolved_db = data_dir / "jarvis.db"

    return AppPaths(
        environment=env,
        resource_root=res_root,
        base_dir=base,
        config_dir=config_dir,
        data_dir=data_dir,
        logs_dir=logs_dir,
        backups_dir=backups_dir,
        temp_dir=temp_dir,
        models_dir=models_dir,
        db_path=resolved_db,
        log_file=logs_dir / "jarvis.log",
        lock_file=data_dir / "jarvis.instance.lock",
    )
