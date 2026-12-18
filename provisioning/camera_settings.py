"""Read the RGB camera settings (cameras.rpi_noir.controls in ~/camera_config.json) from a Pi over SSH.

Writing them is done by the playbook remote/camera_settings.yml.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import shlex

from . import ssh_test

# The camera client's service name differs per Pi (see remote/camera_settings.yml).
SCRIPT = r"""python3 - <<'EOF'
import json, os, subprocess
try:
    with open(os.path.expanduser("~/camera_config.json")) as f:
        cfg = json.load(f)
    print("CONTROLS " + json.dumps(cfg["cameras"]["rpi_noir"].get("controls") or {}))
except Exception as exc:
    print("ERROR " + type(exc).__name__ + ": " + str(exc))
running = [s for s in ("rpi-camera-client", "rpi_client")
           if subprocess.run(["systemctl", "is-active", "--quiet", s]).returncode == 0]
print("SERVICE " + (running[0] if running else "-"))
EOF
"""

EV_MIN, EV_MAX = -8.0, 8.0     # libcamera's range for ExposureValue


def parse(out: str) -> dict:
    """Turn the script output into {ok, controls, service, error}."""
    result = {"ok": False, "controls": {}, "service": "-", "error": ""}
    for line in out.splitlines():
        line = line.rstrip("\r")
        if line.startswith("CONTROLS "):
            try:
                controls = json.loads(line[len("CONTROLS "):])
            except ValueError:
                result["error"] = "unreadable controls"
                continue
            if isinstance(controls, dict):
                result["controls"], result["ok"] = controls, True
        elif line.startswith("ERROR "):
            result["error"] = line[len("ERROR "):]
        elif line.startswith("SERVICE "):
            result["service"] = line[len("SERVICE "):]
    if not result["ok"] and not result["error"]:
        result["error"] = "no answer from the Pi"
    return result


def read_controls(ip, username, key_path, distro, timeout=40) -> dict:
    """Blocking: call from a thread."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return {"ok": False, "controls": {}, "service": "-", "error": "Invalid IP"}
    if not ssh_test.USERNAME_RE.match(username or ""):
        return {"ok": False, "controls": {}, "service": "-", "error": "Invalid user name"}
    if not ssh_test.check_port(ip):
        return {"ok": False, "controls": {}, "service": "-", "error": "Port 22 not reachable"}
    b64 = base64.b64encode(SCRIPT.encode("ascii")).decode("ascii")
    remote = f"echo {b64} | base64 -d | bash"
    cmd = (f"ssh -i {ssh_test.key_arg(key_path)} -o BatchMode=yes {ssh_test.bind_opt(ip)}-o ConnectTimeout=6 "
           f"-o StrictHostKeyChecking=accept-new {username}@{ip} {shlex.quote(remote)}")
    rc, out = ssh_test.run_wsl(distro, cmd, timeout)
    if rc != 0:
        status, _hint = ssh_test.classify(rc, out)
        return {"ok": False, "controls": {}, "service": "-", "error": status}
    return parse(out)
