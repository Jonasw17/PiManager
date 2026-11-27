"""Offer to enable WSL mirrored networking (needs Windows 11 22H2 or newer).

Mirrored networking lets WSL reach the same networks as Windows, including extra
addresses added to the Ethernet adapter. The change goes into %UserProfile%\\.wslconfig.
Nothing is changed without the user's consent, and an existing file is backed up first.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tkinter import messagebox

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MIN_BUILD = 22621   # Windows 11 22H2
LINE = "networkingMode=mirrored"


def config_path() -> Path:
    return Path(os.environ.get("USERPROFILE") or str(Path.home())) / ".wslconfig"


def supported() -> bool:
    try:
        return sys.getwindowsversion().build >= MIN_BUILD
    except AttributeError:
        return False


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
    except OSError:
        return ""


def has_setting(text: str) -> bool:
    """True when the file already chooses a networking mode (any value). That choice is respected."""
    return bool(re.search(r"(?im)^\s*networkingMode\s*=", text))


def apply(path: Path) -> None:
    """Create the file, or add the setting to its [wsl2] section (the old file is saved as .wslconfig.bak)."""
    if path.is_file():
        backup = path.with_name(path.name + ".bak")
        if not backup.exists():
            shutil.copy2(path, backup)
        lines = _read(path).splitlines()
        for i, line in enumerate(lines):
            if line.strip().lower() == "[wsl2]":
                lines.insert(i + 1, LINE)
                break
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines += ["[wsl2]", LINE]
        text = "\n".join(lines) + "\n"
    else:
        text = "[wsl2]\n" + LINE + "\n"
    path.write_text(text, encoding="utf-8", newline="\r\n")


def restart_wsl() -> bool:
    try:
        proc = subprocess.run(["wsl.exe", "--shutdown"], capture_output=True, timeout=60,
                              creationflags=NO_WINDOW)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def offer(app, config_dir) -> None:
    """Ask once (per choice) whether to enable mirrored networking. Call from the GUI thread."""
    marker = Path(config_dir) / "wslconfig_declined.txt"
    if marker.exists() or not supported():
        return
    path = config_path()
    if has_setting(_read(path)):
        return
    answer = messagebox.askyesnocancel(
        "WSL networking",
        "Pis on another subnet (for example 192.168.0.x) can be reached from Windows but not from WSL, so "
        "the SSH test, Ansible and monitoring time out for them.\n\n"
        "Mirrored networking fixes that. This adds the line\n\n    " + LINE + "\n\nto " + str(path) +
        ("" if not path.is_file() else " (your current file is saved as .wslconfig.bak)") +
        ". It applies to every WSL distro on this PC and needs Windows 11 22H2 or newer.\n\n"
        "Yes: enable it\nNo: ask me again next time\nCancel: never ask again")
    if answer is None:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("declined\n", encoding="ascii")
        except OSError:
            pass
        return
    if not answer:
        return
    try:
        apply(path)
    except OSError as exc:
        messagebox.showerror("WSL networking", "Could not write " + str(path) + ":\n" + str(exc))
        return
    app.log_message("Enabled WSL mirrored networking in " + str(path))
    if getattr(app, "ansible_running", False):
        messagebox.showinfo("WSL networking", "Saved. It takes effect after you run 'wsl --shutdown' "
                                              "in PowerShell (not now, an Ansible run is active).")
        return
    if messagebox.askyesno("Restart WSL", "The setting takes effect after WSL restarts. Restart WSL now?\n\n"
                                          "This stops everything running inside WSL."):
        ok = restart_wsl()
        app.log_message("WSL restarted." if ok else "Could not restart WSL. Run 'wsl --shutdown' yourself.")
    else:
        messagebox.showinfo("WSL networking", "Run 'wsl --shutdown' in PowerShell when you are ready.")