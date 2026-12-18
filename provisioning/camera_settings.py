"""Read the RGB camera settings (cameras.rpi_noir.controls in ~/camera_config.json) from a Pi over SSH.

Writing them is done by the playbook remote/camera_settings.yml.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import math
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

# Fixed exposure (auto exposure and auto white balance off): the same light gives the same picture on
# every camera. "0 stops" = 40 ms x gain 5.0, set on all Pis on 18 Dec 2026 (a bit below the median of
# what auto exposure chose then). The exposure time stays at most 40 ms: the sensor mode runs at 47 ms a
# frame, and a longer time blurs people who move. Darker than gain 1 shortens the time instead.
REF_TIME_US = 40000
REF_GAIN = 5.0
MAX_TIME_US = 40000
GAIN_MIN, GAIN_MAX = 1.0, 10.0          # the IMX219's analogue gain goes to ~10.7
STOPS_MIN, STOPS_MAX = -4.0, 1.0        # 12.5 ms x 1.0 .. 40 ms x 10.0
DEFAULT_WB = (0.82, 2.0)                # red, blue; the median of auto white balance on 18 Dec 2026
WB_MIN, WB_MAX = 0.3, 4.0
# Controls the page manages; switching mode removes the ones of the other mode.
FIXED_KEYS = ("AeEnable", "ExposureTime", "AnalogueGain", "AwbEnable", "ColourGains")
AUTO_KEYS = ("ExposureValue",)


def fixed_from_stops(stops: float) -> tuple[int, float]:
    """(ExposureTime in us, AnalogueGain) for a brightness in stops relative to 40 ms x 5.0."""
    stops = min(max(stops, STOPS_MIN), STOPS_MAX)
    total = REF_TIME_US * REF_GAIN * 2.0 ** stops
    gain = total / MAX_TIME_US
    if gain >= GAIN_MIN:
        return MAX_TIME_US, round(min(gain, GAIN_MAX), 2)
    return int(round(total / GAIN_MIN)), GAIN_MIN


def stops_from_fixed(time_us: float, gain: float) -> float:
    return math.log2(time_us * gain / (REF_TIME_US * REF_GAIN))


def describe(controls: dict) -> dict:
    """What the controls of one Pi mean: {mode: fixed|auto, stops|ev, wb, other}."""
    c = dict(controls or {})
    t, g = c.get("ExposureTime"), c.get("AnalogueGain")
    if c.get("AeEnable") is False and _num(t) and _num(g) and t > 0 and g > 0:
        wb = c.get("ColourGains")
        wb = (tuple(float(x) for x in wb) if c.get("AwbEnable") is False and isinstance(wb, list)
              and len(wb) == 2 and all(_num(x) for x in wb) else None)
        other = {k: v for k, v in c.items() if k not in FIXED_KEYS + AUTO_KEYS}
        return {"mode": "fixed", "stops": round(stops_from_fixed(t, g), 1), "time": t, "gain": g,
                "wb": wb, "other": other}
    ev = c.get("ExposureValue")
    other = {k: v for k, v in c.items() if k != "ExposureValue"}
    return {"mode": "auto", "ev": float(ev) if _num(ev) else None, "other": other}


def build_controls(mode: str, value: float, wb=DEFAULT_WB) -> tuple[dict, list]:
    """(controls to set, controls to remove) for the playbook."""
    if mode == "fixed":
        time_us, gain = fixed_from_stops(value)
        return ({"AeEnable": False, "ExposureTime": time_us, "AnalogueGain": gain, "AwbEnable": False,
                 "ColourGains": [round(float(wb[0]), 2), round(float(wb[1]), 2)]}, list(AUTO_KEYS))
    return {"ExposureValue": round(float(value), 1) + 0.0}, list(FIXED_KEYS)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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
