#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pi Health Logger - logt systeemstatus van een Raspberry Pi 4 naar CSV + events-log.

- Alleen standaardbibliotheek (geen pip install nodig)
- Elke regel wordt geflusht + gefsynced, zodat de laatste data een plotse
  stroomonderbreking overleeft
- Dagelijkse CSV-bestanden, oude bestanden worden automatisch opgeruimd
- Events-log (alleen veranderingen + kernel-meldingen) voor snel terugzoeken

Starten:  sudo python3 pi_health_logger.py
(root is nodig om kernel-logs te lezen; de rest werkt ook zonder root)
"""
import csv
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime, timedelta

# ----------------------------------------------------------------------------
# Instellingen
# ----------------------------------------------------------------------------
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pi_health_logs")
INTERVAL_S = 5            # seconden tussen metingen
KEEP_DAYS = 14            # hoeveel dagen logs bewaren
PROCESS_MATCH = "rpi_client.py"   # naam van jouw camera-script

# USB-devices die aanwezig moeten zijn (vid:pid in hex, lowercase)
USB_WATCH = {
    "openmv": "37c5:124a",
    "esp32": "0416:b002",
}

# Kernel-regels die we in de events-log willen
KERNEL_PATTERN = re.compile(
    r"under-?voltage|over-?current|voltage|throttl|thermal|temperature|"
    r"usb .*(disconnect|reset|error|fail|over-current|cannot|timeout)|"
    r"out of memory|oom|killed process|"
    r"mmc|i/o error|ext4-fs|blk_update_request|"
    r"brcmfmac|eth0.*(down|up)|link is (down|up)|"
    r"watchdog|segfault|call trace|panic|"
    r"unicam|csi|camera|imx219|ov5647|dwc_otg|xhci",
    re.IGNORECASE,
)

THROTTLE_BITS = {
    0: "UNDERVOLTAGE_NOW",
    1: "FREQ_CAPPED_NOW",
    2: "THROTTLED_NOW",
    3: "SOFT_TEMP_LIMIT_NOW",
    16: "UNDERVOLTAGE_OCCURRED",
    17: "FREQ_CAPPED_OCCURRED",
    18: "THROTTLED_OCCURRED",
    19: "SOFT_TEMP_LIMIT_OCCURRED",
}

CSV_FIELDS = [
    "timestamp", "uptime_s",
    "cpu_temp_c", "gpu_temp_c", "arm_clock_mhz", "core_volt_v",
    "throttled_hex", "throttled_flags",
    "cpu_pct", "load1", "load5", "load15",
    "ram_total_mb", "ram_used_mb", "ram_avail_mb", "ram_used_pct",
    "swap_used_mb", "disk_used_pct", "disk_free_mb",
    "proc_alive", "proc_pid", "proc_rss_mb", "proc_threads", "proc_fds",
    "usb_openmv", "usb_esp32", "usb_total", "serial_ports",
    "net_ip", "sd_errors_hint",
]

_events_lock = threading.Lock()


# ----------------------------------------------------------------------------
# Hulpfuncties
# ----------------------------------------------------------------------------
def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def run(cmd, timeout=3):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return out.stdout.strip()
    except Exception:
        return ""


def write_event(msg):
    """Write a line to the events log (with fsync)."""
    try:
        up = int(float(read_file("/proc/uptime").split()[0]))
    except Exception:
        up = 0
    line = f"{now_str()} | up={up}s | {msg}\n"
    path = os.path.join(LOG_DIR, "events.log")
    with _events_lock:
        with open(path, "a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    print(line, end="")


def read_file(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except Exception:
        return default


def cleanup_old_logs():
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    for name in os.listdir(LOG_DIR):
        if name.startswith("health_") and name.endswith(".csv"):
            try:
                d = datetime.strptime(name[7:17], "%Y-%m-%d")
                if d < cutoff:
                    os.remove(os.path.join(LOG_DIR, name))
            except Exception:
                pass


# ----------------------------------------------------------------------------
# Metingen
# ----------------------------------------------------------------------------
def cpu_temp():
    raw = read_file("/sys/class/thermal/thermal_zone0/temp").strip()
    return round(int(raw) / 1000.0, 1) if raw.isdigit() else ""


def vcgencmd(*args):
    return run(["vcgencmd", *args])


def gpu_temp():
    m = re.search(r"([\d.]+)", vcgencmd("measure_temp"))
    return float(m.group(1)) if m else ""


def arm_clock_mhz():
    m = re.search(r"=(\d+)", vcgencmd("measure_clock", "arm"))
    return round(int(m.group(1)) / 1e6) if m else ""


def core_volt():
    m = re.search(r"([\d.]+)V", vcgencmd("measure_volts", "core"))
    return float(m.group(1)) if m else ""


def throttled():
    """Geeft (hex, [flag-namen]) terug. Bit 0/16 = undervoltage (voeding!)."""
    m = re.search(r"0x([0-9a-fA-F]+)", vcgencmd("get_throttled"))
    if not m:
        return "", []
    val = int(m.group(1), 16)
    flags = [name for bit, name in THROTTLE_BITS.items() if val & (1 << bit)]
    return f"0x{val:x}", flags


_prev_cpu = None


def cpu_percent():
    global _prev_cpu
    parts = read_file("/proc/stat").splitlines()[0].split()[1:]
    vals = list(map(int, parts))
    idle = vals[3] + vals[4]
    total = sum(vals)
    if _prev_cpu is None:
        _prev_cpu = (idle, total)
        return ""
    d_idle, d_total = idle - _prev_cpu[0], total - _prev_cpu[1]
    _prev_cpu = (idle, total)
    return round(100.0 * (1 - d_idle / d_total), 1) if d_total > 0 else ""


def meminfo():
    info = {}
    for line in read_file("/proc/meminfo").splitlines():
        k, v = line.split(":", 1)
        info[k] = int(v.split()[0]) // 1024  # MB
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", 0)
    used = total - avail
    swap_used = info.get("SwapTotal", 0) - info.get("SwapFree", 0)
    return total, used, avail, round(100.0 * used / total, 1) if total else "", swap_used


def find_process(match):
    """Zoek PID van het camera-script via /proc."""
    me = os.getpid()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) == me:
            continue
        try:
            cmd = read_file(f"/proc/{pid}/cmdline").replace("\x00", " ")
            if match in cmd and "pi_health_logger" not in cmd:
                return int(pid)
        except Exception:
            continue
    return None


def process_stats(pid):
    if pid is None:
        return 0, "", "", "", ""
    rss = threads = ""
    for line in read_file(f"/proc/{pid}/status").splitlines():
        if line.startswith("VmRSS:"):
            rss = int(line.split()[1]) // 1024
        elif line.startswith("Threads:"):
            threads = int(line.split()[1])
    try:
        fds = len(os.listdir(f"/proc/{pid}/fd"))
    except Exception:
        fds = ""
    return 1, pid, rss, threads, fds


def usb_devices():
    found = set()
    base = "/sys/bus/usb/devices"
    try:
        for dev in os.listdir(base):
            vid = read_file(f"{base}/{dev}/idVendor").strip().lower()
            pid = read_file(f"{base}/{dev}/idProduct").strip().lower()
            if vid and pid:
                found.add(f"{vid}:{pid}")
    except Exception:
        pass
    return found


def serial_ports():
    try:
        return sorted(
            d for d in os.listdir("/dev")
            if d.startswith(("ttyUSB", "ttyACM"))
        )
    except Exception:
        return []


def primary_ip():
    out = run(["hostname", "-I"])
    return out.split()[0] if out else ""


def disk_stats():
    try:
        du = shutil.disk_usage("/")
        return round(100.0 * du.used / du.total, 1), du.free // (1024 * 1024)
    except Exception:
        return "", ""


# ----------------------------------------------------------------------------
# Kernel-log watcher (thread)
# ----------------------------------------------------------------------------
def kernel_watcher(stop):
    """Volgt de kernel-log en schrijft relevante regels naar events.log."""
    cmd = ["journalctl", "-k", "-f", "-n", "0", "-o", "short-iso", "--no-pager"]
    # Fallback: dmesg -w als journalctl niet werkt
    while not stop.is_set():
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True)
        except Exception:
            try:
                proc = subprocess.Popen(["dmesg", "-w", "-T"], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True)
            except Exception as e:
                write_event(f"KERNEL watcher kon niet starten: {e}")
                return
        for line in proc.stdout:
            if stop.is_set():
                proc.kill()
                return
            if KERNEL_PATTERN.search(line):
                write_event(f"KERNEL | {line.strip()}")
        time.sleep(2)


# ----------------------------------------------------------------------------
# Hoofdlus
# ----------------------------------------------------------------------------
def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    stop = threading.Event()

    boot_id = read_file("/proc/sys/kernel/random/boot_id").strip()[:8]
    write_event(f"START logger | boot_id={boot_id} | uptime={read_file('/proc/uptime').split()[0]}s")

    threading.Thread(target=kernel_watcher, args=(stop,), daemon=True).start()

    prev = {"flags": None, "proc": None, "usb": {}, "ip": None}
    current_day = None
    csv_file = None
    writer = None
    last_cleanup = 0

    try:
        while True:
            t0 = time.monotonic()

            # --- dagelijks nieuw bestand ---
            day = datetime.now().strftime("%Y-%m-%d")
            if day != current_day:
                if csv_file:
                    csv_file.close()
                path = os.path.join(LOG_DIR, f"health_{day}.csv")
                new = not os.path.exists(path)
                csv_file = open(path, "a", newline="")
                writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
                if new:
                    writer.writeheader()
                current_day = day

            if time.time() - last_cleanup > 3600:
                cleanup_old_logs()
                last_cleanup = time.time()

            # --- metingen verzamelen ---
            thr_hex, thr_flags = throttled()
            total, used, avail, used_pct, swap = meminfo()
            load = os.getloadavg()
            pid = find_process(PROCESS_MATCH)
            alive, ppid, rss, thr, fds = process_stats(pid)
            usb = usb_devices()
            ports = serial_ports()
            ip = primary_ip()
            disk_pct, disk_free = disk_stats()

            usb_state = {name: int(vp in usb) for name, vp in USB_WATCH.items()}

            row = {
                "timestamp": now_str(),
                "uptime_s": int(float(read_file("/proc/uptime").split()[0])),
                "cpu_temp_c": cpu_temp(),
                "gpu_temp_c": gpu_temp(),
                "arm_clock_mhz": arm_clock_mhz(),
                "core_volt_v": core_volt(),
                "throttled_hex": thr_hex,
                "throttled_flags": "|".join(thr_flags),
                "cpu_pct": cpu_percent(),
                "load1": round(load[0], 2), "load5": round(load[1], 2), "load15": round(load[2], 2),
                "ram_total_mb": total, "ram_used_mb": used, "ram_avail_mb": avail,
                "ram_used_pct": used_pct, "swap_used_mb": swap,
                "disk_used_pct": disk_pct, "disk_free_mb": disk_free,
                "proc_alive": alive, "proc_pid": ppid, "proc_rss_mb": rss,
                "proc_threads": thr, "proc_fds": fds,
                "usb_openmv": usb_state["openmv"], "usb_esp32": usb_state["esp32"],
                "usb_total": len(usb), "serial_ports": ",".join(ports),
                "net_ip": ip, "sd_errors_hint": "",
            }

            writer.writerow(row)
            csv_file.flush()
            os.fsync(csv_file.fileno())

            # --- veranderingen -> events-log ---
            flags_key = tuple(thr_flags)
            if prev["flags"] is not None and flags_key != prev["flags"]:
                write_event(f"THROTTLE change | {thr_hex} | {'|'.join(thr_flags) or 'OK'} | "
                            f"temp={row['cpu_temp_c']}C volt={row['core_volt_v']}V")
            elif prev["flags"] is None and thr_flags:
                write_event(f"THROTTLE at start | {thr_hex} | {'|'.join(thr_flags)}")
            prev["flags"] = flags_key

            if prev["proc"] is not None and alive != prev["proc"]:
                write_event(f"PROCESS {PROCESS_MATCH} " +
                            ("STARTED" if alive else "DISAPPEARED") +
                            f" | pid={ppid} ram_avail={avail}MB temp={row['cpu_temp_c']}C")
            prev["proc"] = alive

            for name, state in usb_state.items():
                if name in prev["usb"] and prev["usb"][name] != state:
                    write_event(f"USB {name} ({USB_WATCH[name]}) " +
                                ("CONNECTED" if state else "DISCONNECTED") +
                                f" | ports={','.join(ports)}")
            prev["usb"] = usb_state

            if prev["ip"] is not None and ip != prev["ip"]:
                write_event(f"NETWORK ip change: {prev['ip'] or 'none'} -> {ip or 'none'}")
            prev["ip"] = ip

            # Waarschuwingen bij kritieke waarden
            if isinstance(row["cpu_temp_c"], float) and row["cpu_temp_c"] >= 80:
                write_event(f"WARN hoge temperatuur: {row['cpu_temp_c']}C")
            if isinstance(row["ram_avail_mb"], int) and row["ram_avail_mb"] < 200:
                write_event(f"WARN weinig RAM beschikbaar: {row['ram_avail_mb']}MB")

            time.sleep(max(0, INTERVAL_S - (time.monotonic() - t0)))

    except KeyboardInterrupt:
        write_event("STOP logger (KeyboardInterrupt)")
    finally:
        stop.set()
        if csv_file:
            csv_file.close()


if __name__ == "__main__":
    main()