"""Helpers for running Ansible playbooks through WSL."""
from __future__ import annotations

import json
import re
import shlex


def to_wsl_path(path: str) -> str:
    """Convert C:\\folder\\file to /mnt/c/folder/file."""
    text = str(path).replace("\\", "/")
    if text.startswith("//"):
        raise ValueError("Network (UNC) paths are not supported. Copy the files to a local drive first.")
    match = re.match(r"^([A-Za-z]):/(.*)$", text)
    if match:
        return f"/mnt/{match.group(1).lower()}/{match.group(2)}"
    return text


def build_command(wsl_root: str, playbook: str, targets: list, forks: int,
                  profile_wsl: str = "", extra_vars: dict | None = None) -> str:
    """Build the bash command that runs one playbook from the remote folder."""
    parts = ["ansible-playbook", "-i", f"{wsl_root}/generated/inventory.ini", playbook,
             "--forks", str(forks), "--limit", ",".join(targets)]
    if profile_wsl:
        parts += ["-e", "@" + profile_wsl]
    if extra_vars:
        parts += ["-e", json.dumps(extra_vars)]
    return f"cd {shlex.quote(wsl_root + '/remote')} && " + " ".join(shlex.quote(p) for p in parts)
