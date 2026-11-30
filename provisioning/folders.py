"""List the folders inside a directory on a Pi (read only), over SSH through WSL."""
from __future__ import annotations

import base64
import ipaddress
import posixpath
import shlex
import time

from pathlib import Path
from . import ssh_test

_TRACE = Path(__file__).resolve().parent.parent / "logs" / "folders-debug.log"

SCRIPT = r"""shopt -s nullglob
cd __PATH__ 2>/dev/null || { echo "ERROR: cannot open that folder (does it exist?)"; exit 1; }
for d in */ __HIDDEN_D__; do
  [ -d "$d" ] || continue
  size=$(timeout 2 du -sh -- "$d" 2>/dev/null | cut -f1)
  printf 'DIR\t%s\t%s\n' "${size:->2s}" "$d"
done
for f in * __HIDDEN_F__; do
  [ -f "$f" ] || continue
  size=$(du -sh -- "$f" 2>/dev/null | cut -f1)
  printf 'FILE\t%s\t%s\n' "${size:-?}" "$f"
done
echo END
"""

def _trace(msg):
    try:
        _TRACE.parent.mkdir(exist_ok=True)
        with _TRACE.open("a", encoding="ascii", errors="replace") as handle:
            handle.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass

def normalize_path(raw: str, username: str) -> str:
    """Turn ~/x into /home/<user>/x and clean the path. Raise ValueError if unusable."""
    raw = (raw or "").strip()
    if raw in ("", "~"):
        raw = "~/"
    if raw.startswith("~/"):
        raw = f"/home/{username}/" + raw[2:]
    if not raw.startswith("/"):
        raise ValueError("Use an absolute path or one starting with ~/")
    if any(ch in raw for ch in "\r\n\x00"):
        raise ValueError("The path contains invalid characters.")
    return posixpath.normpath(raw)


def list_folders(ip, username, key_path, distro, path, hidden=False):
    """Return (True, [(folder, size), ...]) or (False, error message)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False, f"Invalid IP: {ip}"
    if not ssh_test.USERNAME_RE.match(username or ""):
        return False, "Invalid username"
    script = (SCRIPT.replace("__PATH__", shlex.quote(path))
              .replace("__HIDDEN_D__", ".[!.]*/" if hidden else "")
              .replace("__HIDDEN_F__", ".[!.]*" if hidden else ""))
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    remote = f"echo {b64} | base64 -d | bash"
    cmd = (f"ssh -i {ssh_test.key_arg(key_path)} -o BatchMode=yes {ssh_test.bind_opt(ip)}-o ConnectTimeout=6 "
           f"-o StrictHostKeyChecking=accept-new {username}@{ip} {shlex.quote(remote)}")
    _trace(f"ssh start: {ip} {path}")
    rc, out = ssh_test.run_wsl(distro, cmd, 180)
    _trace(f"ssh done: rc={rc} bytes={len(out)} head={out[:300]!r}")
    lines = [ln.rstrip("\r") for ln in out.splitlines()]
    err = next((ln for ln in lines if ln.startswith("ERROR:")), None)
    if err:
        return False, err[len("ERROR:"):].strip()
    if rc != 0 or "END" not in lines:
        status, hint = ssh_test.classify(rc, out)
        return False, f"{status}: {hint}"
    dirs, files = [], []
    for ln in lines:
        parts = ln.split("\t", 2)
        if len(parts) == 3 and parts[0] in ("DIR", "FILE"):
            (dirs if parts[0] == "DIR" else files).append((parts[2], parts[1]))
    dirs.sort(key=lambda r: r[0].lower())
    files.sort(key=lambda r: r[0].lower())
    return True, dirs + files
