# -*- mode: python ; coding: utf-8 -*-
r"""Reproducible PyInstaller packaging specification for Personal J.A.R.V.I.S. (Windows 11 --onedir).

NOTE: Deliberately excludes mutable user data (`data/`, `.env`, `*.db`, `logs/`) and large
external AI model weights (`models/`). Persistent runtime files resolve into `%LOCALAPPDATA%\PersonalJARVIS`.
"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
block_cipher = None
JARVIS_HIDDEN = collect_submodules("jarvis")

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        (str(ROOT / ".env.example"), "."),
        (str(ROOT / "README.md"), "."),
        (str(ROOT / "LICENSE"), "."),
    ],
    hiddenimports=JARVIS_HIDDEN
    + [
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "pyttsx3.drivers",
        "pyttsx3.drivers.sapi5",
        "sqlite3",
        "yaml",
        "win32api",
        "win32con",
        "win32gui",
        "comtypes",
        "cryptography",
        "OpenSSL",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "unittest", "tests"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PersonalJARVIS",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PersonalJARVIS",
)
