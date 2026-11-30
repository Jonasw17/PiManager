"""Read RAM, temperature and voltage from a Pi over SSH, and log it to one CSV file per Pi."""
from __future__ import annotations

import base64
import csv
import ipaddress
import shlex
import time
from pathlib import Path

from . import ssh_test

SCRIPT = r"""ram=$(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} END{printf "%d %d", (t-a)/1024, t/1024}' /proc/meminfo 2>/dev/null)
temp=$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null)
volts=$(vcgencmd measure_volts core 2>/dev/null | sed 's/[^0-9.]//g')
thr=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
echo "M ram=$ram|temp=$temp|volts=$volts|thr=$thr"
"""

CSV_COLUMNS = ["timestamp", "hostname", "ip", "ram_used_mb", "ram_total_mb", "ram_percent",
               "temp_c", "core_volts", "throttled", "power_status", "status"]
MAX_LOG_BYTES = 5 * 1024 * 1024
TEMP_WARN = 70.0
TEMP_BAD = 80.0

NOW_FLAGS = ((0, "under-voltage"), (1, "ARM frequency capped"), (2, "throttled"), (3, "soft temperature limit"))
PAST_FLAGS = ((16, "under-voltage"), (17, "frequency cap"), (18, "throttling"), (19, "soft temperature limit"))


def decode_throttled(value: int) -> str:
    now = [name for bit, name in NOW_FLAGS if value >> bit & 1]
    past = [name for bit, name in PAST_FLAGS if value >> bit & 1]
    if not now and not past:
        return "OK"
    parts = []
    if now:
        parts.append("NOW: " + ", ".join(now))
    if past:
        parts.append("since boot: " + ", ".join(past))
    return "; ".join(parts)


def severity(sample: dict) -> str:
    """'good', 'warn' or 'bad' for the row colour."""
    if not sample.get("ok"):
        return "bad"
    value = sample.get("throttled_value")
    temp = sample.get("temp")
    if (value is not None and value & 0b1111) or (temp is not None and temp >= TEMP_BAD):
        return "bad"
    if (value is not None and value) or (temp is not None and temp >= TEMP_WARN):
        return "warn"
    return "good"


def failed(message: str) -> dict:
    return {"ok": False, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "status": message,
            "ram_used": None, "ram_total": None, "ram_pct": None, "temp": None, "volts": None,
            "throttled": "", "throttled_value": None, "power": ""}


def parse(out: str) -> dict:
    line = next((ln for ln in out.splitlines() if ln.startswith("M ")), "")
    if not line:
        return failed("No data returned")
    fields = dict(part.split("=", 1) for part in line[2:].split("|") if "=" in part)
    sample = failed("ok")
    sample["ok"] = True
    ram = fields.get("ram", "").split()
    if len(ram) == 2 and ram[0].isdigit() and ram[1].isdigit() and int(ram[1]) > 0:
        sample["ram_used"], sample["ram_total"] = int(ram[0]), int(ram[1])
        sample["ram_pct"] = round(100.0 * int(ram[0]) / int(ram[1]), 1)
    if fields.get("temp", "").lstrip("-").isdigit():
        sample["temp"] = round(int(fields["temp"]) / 1000.0, 1)
    try:
        sample["volts"] = float(fields.get("volts", ""))
    except ValueError:
        pass
    thr = fields.get("thr", "").strip()
    if thr:
        try:
            value = int(thr, 16)
            sample["throttled"] = thr
            sample["throttled_value"] = value
            sample["power"] = decode_throttled(value)
        except ValueError:
            pass
    missing = [name for name, key in (("RAM", "ram_used"), ("temperature", "temp"), ("voltage", "volts"))
               if sample[key] is None]
    if missing:
        sample["status"] = "No data for: " + ", ".join(missing)
    return sample


def read_metrics(ip, username, key_path, distro, timeout=40) -> dict:
    """Return a sample dict (see failed()). Blocking: call from a thread."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return failed("Invalid IP")
    if not ssh_test.USERNAME_RE.match(username or ""):
        return failed("Invalid user name")
    if not ssh_test.check_port(ip):
        return failed("Port 22 not reachable")
    b64 = base64.b64encode(SCRIPT.encode("ascii")).decode("ascii")
    remote = f"echo {b64} | base64 -d | bash"
    cmd = (f"ssh -i {ssh_test.key_arg(key_path)} -o BatchMode=yes {ssh_test.bind_opt(ip)}-o ConnectTimeout=6 "
           f"-o StrictHostKeyChecking=accept-new {username}@{ip} {shlex.quote(remote)}")
    rc, out = ssh_test.run_wsl(distro, cmd, timeout)
    if rc != 0:
        status, hint = ssh_test.classify(rc, out)
        return failed(status)
    return parse(out)


def append_csv(folder: Path, name: str, ip: str, sample: dict) -> Path:
    """Append one row to <folder>/<name>.csv. Each Pi has its own file."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.csv"
    if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
        path.replace(folder / f"{name}.old.csv")
    new = not path.is_file()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(CSV_COLUMNS)
        writer.writerow([sample["time"], name, ip,
                         _s(sample["ram_used"]), _s(sample["ram_total"]), _s(sample["ram_pct"]),
                         _s(sample["temp"]), _s(sample["volts"]), sample["throttled"],
                         sample["power"], sample["status"]])
    return path


def _s(value) -> str:
    return "" if value is None else str(value)
