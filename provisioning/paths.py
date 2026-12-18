"""Where the app finds its own files and where it writes its data.

Run from source (python main.py, run.bat), everything stays in the project folder, as before.

Run as the packaged exe (PyInstaller), the files are split in two:
- read-only resources that ship with the app (remote/ playbooks, esptool wheels, the default
  config/profile.yaml) are found next to the exe (sys._MEIPASS),
- everything the app writes (.env, config/, logs/, generated/, downloads/) goes to
  %LOCALAPPDATA%\\PiManager, because the install folder (Program Files) is read-only.

A file named portable.txt next to the exe keeps the data next to the exe instead (USB stick use).
The environment variable PIMANAGER_HOME overrides the data folder in both modes.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "PiManager"
FROZEN = bool(getattr(sys, "frozen", False))
SOURCE_DIR = Path(__file__).resolve().parent.parent

if FROZEN:
    EXE_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", EXE_DIR)).resolve()
else:
    EXE_DIR = SOURCE_DIR
    RESOURCE_DIR = SOURCE_DIR


def _data_dir() -> Path:
    override = os.environ.get("PIMANAGER_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if not FROZEN:
        return SOURCE_DIR
    if (EXE_DIR / "portable.txt").is_file():
        return EXE_DIR
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


DATA_DIR = _data_dir()

# Read-only, shipped with the app.
REMOTE_DIR = RESOURCE_DIR / "remote"
DEFAULT_PROFILE = RESOURCE_DIR / "config" / "profile.yaml"

# Written by the app.
ENV_PATH = DATA_DIR / ".env"
CONFIG_DIR = DATA_DIR / "config"
LOG_DIR = DATA_DIR / "logs"
GENERATED_DIR = DATA_DIR / "generated"
DOWNLOAD_DIR = DATA_DIR / "downloads"
PROFILE_PATH = CONFIG_DIR / "profile.yaml"
UI_PATH = CONFIG_DIR / "ui.json"


def prepare_data_dir() -> None:
    """Create the data folders and copy the shipped package list on the first start."""
    for folder in (DATA_DIR, CONFIG_DIR, LOG_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    if not PROFILE_PATH.is_file() and DEFAULT_PROFILE.is_file() and DEFAULT_PROFILE != PROFILE_PATH:
        try:
            shutil.copyfile(DEFAULT_PROFILE, PROFILE_PATH)
        except OSError:
            pass   # ensure_profile() writes the built-in default later
