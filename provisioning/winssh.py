"""Run commands on a Pi with Windows' own OpenSSH client (ssh.exe).

Why: WSL sits behind its own virtual network and cannot reach a Pi that only has an IPv6
link-local address (fe80::...%interface). ssh.exe on Windows can. The password is handed to
ssh.exe through SSH_ASKPASS and an environment variable of that one process: it is never put
on a command line, never written to disk and never logged.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ssh() -> str:
    """Path of Windows' OpenSSH client, or ''."""
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    if system.is_file():
        return str(system)
    return shutil.which("ssh") or ""


def _console_python() -> str:
    exe = Path(sys.executable)
    candidate = exe.with_name("python.exe")
    return str(candidate if candidate.is_file() else exe)


def run(target: str, username: str, remote: str, password: str, timeout: int = 45):
    """Run one remote command with a password. Return (returncode, output)."""
    ssh = find_ssh()
    if not ssh:
        return 127, "ssh.exe not found"
    tmp = tempfile.mkdtemp(prefix="pimgr-")
    try:
        askpass = os.path.join(tmp, "askpass.cmd")
        with open(askpass, "w", encoding="utf-8", newline="") as handle:
            handle.write('@echo off\r\n"%s" -c "import os;print(os.environ[\'PI_ADOPT_PW\'])"\r\n'
                         % _console_python())
        env = dict(os.environ)
        env.update({"SSH_ASKPASS": askpass, "SSH_ASKPASS_REQUIRE": "force",
                    "DISPLAY": "pi-manager:0", "PI_ADOPT_PW": password})
        cmd = [ssh, "-o", "StrictHostKeyChecking=accept-new",
               "-o", "PreferredAuthentications=password,keyboard-interactive",
               "-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1",
               "-o", "ConnectTimeout=8", f"{username}@{target}", remote]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                    errors="replace", env=env, creationflags=NO_WINDOW)
        except OSError as exc:
            return 127, str(exc)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Kill ssh.exe and everything it started, so no child keeps the pipes open.
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, creationflags=NO_WINDOW)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            return 124, "timed out"
        return proc.returncode, ((out or "") + (err or "")).replace("\x00", "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def explain(rc: int, out: str) -> str:
    low = out.lower()
    if "permission denied" in low:
        return "Wrong user name or password."
    if rc == 127:
        return ("Windows' OpenSSH client was not found. Install it: Settings > Apps > Optional features > "
                "Add a feature > OpenSSH Client.")
    if rc == 124 or "timed out" in low or "no route" in low or "unreachable" in low:
        return ("The Pi did not answer on that address. Check the number after the % sign (the interface "
                "number of the Ethernet adapter) and that the Pi is powered and on the cable.")
    if "host key verification failed" in low or "identification has changed" in low:
        return "Host key problem: remove the old entry for this Pi from %USERPROFILE%\\.ssh\\known_hosts."
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    return f"ssh failed (exit {rc}): {first[:160]}" if first else f"ssh failed (exit {rc})"
