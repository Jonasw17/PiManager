"""SSH reachability tests.

The TCP port check runs on Windows. The login test runs ssh inside WSL with the
same key that Ansible uses, so a green result here means Ansible can connect too.
"""
from __future__ import annotations

import ipaddress
import re
import shlex
import socket
import subprocess

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
KEY_PREFIXES = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

REMOTE_COMMAND = (
    "hostname; cloud-init status 2>/dev/null | head -1; "
    "timeout 5 ping -c1 -W2 deb.debian.org >/dev/null 2>&1 && echo internet=yes || echo internet=no"
)


def check_port(ip: str, port: int = 22, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_name(name: str, suffix: str = "mshome.net") -> str:
    """Windows Internet Connection Sharing registers leases as <name>.mshome.net."""
    try:
        return socket.gethostbyname(f"{name}.{suffix}")
    except OSError:
        return ""


def wsl_command(distro: str, shell_cmd: str) -> list:
    return ["wsl.exe"] + (["-d", distro] if distro else []) + ["bash", "-lc", shell_cmd]


def key_arg(path: str) -> str:
    """Quote a key path for bash but keep a leading ~/ expandable."""
    path = path.strip()
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


def run_wsl(distro: str, shell_cmd: str, timeout: float):
    try:
        proc = subprocess.run(
            wsl_command(distro, shell_cmd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out.replace("\x00", "")
    except FileNotFoundError:
        return 127, "wsl.exe not found"
    except subprocess.TimeoutExpired:
        return 124, "wsl command timed out"


def classify(rc: int, out: str):
    """Turn a failed ssh run into a short status and a hint."""
    low = out.lower()
    rules = [
        (("wsl command timed out",),
         "Slow answer",
         "Login probably worked but the test command did not finish in time (slow DNS or a busy Pi)."),
        (("host key verification failed", "remote host identification has changed"),
         "Host key problem",
         "Pi was re-flashed or the IP changed hands. Use 'Forget host key', or tick 'Trust new host keys'."),
        (("not accessible: no such file",),
         "Key file missing",
         "SSH_PRIVATE_KEY_PATH does not exist inside WSL."),
        (("permission denied",),
         "Key rejected",
         "The Pi does not accept this key. Re-flash with the matching public key."),
        (("connection refused",), "SSH not running", "The Pi answers but nothing listens on port 22."),
        (("timed out",), "Timed out", "No answer. Pi off, wrong IP, or WSL cannot reach the subnet."),
        (("no route to host", "network is unreachable"), "No route", "WSL has no route to this address."),
        (("there is no distribution", "wsl.exe not found", "bash: not found", "not found"),
         "WSL problem", "Check WSL_DISTRO and that Ubuntu is installed."),
    ]
    for needles, status, hint in rules:
        if any(n in low for n in needles):
            return status, hint
    first = next((l.strip() for l in out.splitlines() if l.strip()), "")
    return f"Failed (exit {rc})", first[:160]


def ssh_login(ip: str, username: str, key_path: str, distro: str = "",
              trust_new: bool = True, timeout: int = 6):
    """Return (ok, status, info)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False, "Invalid IP", ip
    if not USERNAME_RE.match(username or ""):
        return False, "Invalid username", username or ""
    cmd = (f"ssh -i {key_arg(key_path)} -o BatchMode=yes {bind_opt(ip)}-o ConnectTimeout={int(timeout)} "
           + ("-o StrictHostKeyChecking=accept-new " if trust_new else "")
           + f"{username}@{ip} {shlex.quote(REMOTE_COMMAND)}")
    rc, out = run_wsl(distro, cmd, timeout * 2 + 15)
    if rc != 0:
        status, hint = classify(rc, out)
        return False, status, hint
    lines = [l.strip() for l in out.splitlines()
             if l.strip() and not l.strip().lower().startswith("warning:")]
    host = lines[0] if lines else "?"
    cloud = next((l.split(":", 1)[1].strip() for l in lines if l.startswith("status:")), "n/a")
    net = next((l.split("=", 1)[1] for l in lines if l.startswith("internet=")), "?")
    return True, "OK", f"hostname {host}, cloud-init {cloud}, internet {net}"


def forget_host_key(ip: str, distro: str = ""):
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False, "Invalid IP"
    rc, out = run_wsl(distro, f"ssh-keygen -R {ip}", 20)
    return rc == 0, out.strip().splitlines()[-1] if out.strip() else ""


def read_public_key(private_key_path: str, distro: str = ""):
    """Read <private key>.pub from inside WSL. Return (ok, key_or_error)."""
    rc, out = run_wsl(distro, f"cat {key_arg(private_key_path)}.pub", 20)
    line = out.strip().splitlines()[0].strip() if out.strip() else ""
    if rc == 0 and line.startswith(KEY_PREFIXES):
        return True, line
    return False, (line or "Could not read the public key")[:200]

def bind_opt(ip: str) -> str:
    """Return '-o BindAddress=<own address> ' when this PC has an address in the same /24 as the Pi.
    Needed when one adapter carries several addresses (mirrored WSL picks the wrong one)."""
    try:
        target = ipaddress.ip_address(ip)
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except (ValueError, OSError):
        return ""
    for own in sorted({i[4][0] for i in infos}):
        addr = ipaddress.ip_address(own)
        if addr.is_loopback or addr.is_link_local:
            continue
        if target in ipaddress.ip_network(f"{own}/24", strict=False):
            return f"-o BindAddress={own} "
    return ""

def open_terminal(ip: str, username: str, key_path: str, distro: str = "", trust_new: bool = True):
    """Open a new console window with an interactive ssh session (through WSL)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        raise ValueError(f"Invalid IP: {ip}") from None
    if not USERNAME_RE.match(username or ""):
        raise ValueError("Invalid username")
    cmd = (f"ssh -i {key_arg(key_path)} {bind_opt(ip)}-o ConnectTimeout=10 "
           + ("-o StrictHostKeyChecking=accept-new " if trust_new else "")
           + f"{username}@{ip}; rc=$?; "
           + '[ "$rc" -ne 0 ] && read -r -p "ssh exited with code $rc. Press Enter to close. " _')
    subprocess.Popen(wsl_command(distro, cmd),
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))