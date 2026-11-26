"""Read and write the package lists in config/profile.yaml (no PyYAML needed)."""
from __future__ import annotations

import re
from pathlib import Path

PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]*$")
LIST_KEYS = ("packages", "remove_packages")

DEFAULT_PROFILE = """profile: common
description: Shared baseline for all Raspberry Pi 4 devices

# Packages installed on every Pi. Installed ones are skipped, so adding a
# name here and applying it never reinstalls the existing packages.
packages:
  - python3
  - python3-venv
  - python3-pip
  - git
  - curl
  - wget
  - htop
  - nano
  - rsync

# Packages that must be removed from every Pi when the list is applied.
remove_packages: []

# Add your application repository and service after deciding what the Pis run.
git_repositories: []
services: []
"""


def ensure_profile(path: Path) -> bool:
    """Create a default profile if none exists. Return True if created."""
    if path.is_file():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_PROFILE, encoding="utf-8", newline="\n")
    return True


def _read_block(lines, key):
    items = []
    inside = False
    for raw in lines:
        if not inside:
            if raw.startswith(key + ":"):
                inside = True
                if raw[len(key) + 1:].strip().startswith("[]"):
                    return []
            continue
        stripped = raw.strip()
        if stripped.startswith("- "):
            item = stripped[2:].split(" #", 1)[0].strip().strip("'\"")
            if item:
                items.append(item)
        elif stripped == "" or stripped.startswith("#"):
            continue
        else:
            break
    return items


def load_lists(path: Path) -> dict:
    """Return {'packages': [...], 'remove_packages': [...]}."""
    lines = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    return {key: _read_block(lines, key) for key in LIST_KEYS}


def _block(key, items):
    if not items:
        return [f"{key}: []"]
    return [f"{key}:"] + [f"  - {item}" for item in items]


def save_lists(path: Path, lists: dict) -> None:
    """Rewrite the package list blocks in place. Other keys and comments stay."""
    lines = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    out, done, i = [], set(), 0
    while i < len(lines):
        raw = lines[i]
        key = next((k for k in LIST_KEYS if raw.startswith(k + ":")), None)
        if key and key in lists:
            out.extend(_block(key, lists[key]))
            done.add(key)
            i += 1
            while i < len(lines) and lines[i].lstrip().startswith("- "):
                i += 1
            continue
        out.append(raw)
        i += 1
    missing = [k for k in LIST_KEYS if k in lists and k not in done]
    if missing:
        if out and out[-1].strip():
            out.append("")
        for key in missing:
            out.extend(_block(key, lists[key]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")


def parse_names(text: str):
    """Split free text into package names. Return (names, invalid)."""
    names, invalid = [], []
    for token in re.split(r"[\s,]+", text.strip()):
        token = token.strip().lower()
        if not token:
            continue
        if not PACKAGE_RE.match(token):
            invalid.append(token)
        elif token not in names:
            names.append(token)
    return names, invalid
