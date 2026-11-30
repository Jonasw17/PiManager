"""Connect to a Pi that is already running and find out its hostname and addresses.

Login works with the app's SSH key. If the key is not installed on that Pi yet, a
password can be used once (through sshpass inside WSL) to log in and install the key.
The password is sent to WSL through stdin only: it is never written to disk, never
logged and never put on a command line.
"""
from __future__ import annotations

import base64
import ipaddress
import shlex
import subprocess
import time
import threading

from pathlib import Path

from . import netconfig, netscan, ssh_test, winssh

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

INFO_SCRIPT = r"""echo "HOST=$(hostname)"
echo "USER=$(id -un)"
echo "MODEL=$(tr -d '\000' < /proc/device-tree/model 2>/dev/null)"
echo "OS=$(. /etc/os-release 2>/dev/null; echo "$PRETTY_NAME")"
ip -4 -o addr show scope global 2>/dev/null | awk '{print "IP=" $2 " " $4}'
if sudo -n true 2>/dev/null; then echo SUDO=yes; else echo SUDO=no; fi
echo END
"""

INSTALL_KEY_SCRIPT = r"""set -e
umask 077
mkdir -p ~/.ssh
touch ~/.ssh/authorized_keys
grep -qxF __KEY__ ~/.ssh/authorized_keys || printf '%s\n' __KEY__ >> ~/.ssh/authorized_keys
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
echo KEYOK
"""

_SSHPASS_LOCK = threading.Lock()

_TRACE = Path(__file__).resolve().parent.parent / "logs" / "connect-debug.log"


def _trace(msg):
    try:
        _TRACE.parent.mkdir(exist_ok=True)
        with _TRACE.open("a", encoding="ascii", errors="replace") as handle:
            handle.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass

def have_sshpass(distro: str = "") -> bool:
    rc, _out = ssh_test.run_wsl(distro, "command -v sshpass", 20)
    return rc == 0

def install_sshpass(distro: str = ""):
    """Install sshpass inside WSL as root (no sudo password needed). Return (ok, message)."""
    script = ("export DEBIAN_FRONTEND=noninteractive; "
              "apt-get update -qq && apt-get install -y -qq sshpass")
    cmd = (["wsl.exe"] + (["-d", distro] if distro else []) +
           ["-u", "root", "bash", "-c", script])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=240, stdin=subprocess.DEVNULL,
                              creationflags=NO_WINDOW)
    except FileNotFoundError:
        return False, "wsl.exe not found"
    except subprocess.TimeoutExpired:
        return False, "timed out (does WSL have internet access?)"
    out = ((proc.stdout or "") + (proc.stderr or "")).replace("\x00", "").strip()
    if proc.returncode != 0:
        last = out.splitlines()[-1] if out else "unknown error"
        return False, last[:160]
    return True, "installed"

def _ssh_run(ip, username, key_path, distro, script, password=None, timeout=45):
    """Run a bash script on the Pi. Return (returncode, output)."""
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    remote = f"echo {b64} | base64 -d | bash"
    tail = (f"{ssh_test.bind_opt(ip)}-o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "
            f"{username}@{ip} {shlex.quote(remote)}")
    if password is None:
        shell = f"ssh -i {ssh_test.key_arg(key_path)} -o BatchMode=yes {tail}"
        kwargs = {"stdin": subprocess.DEVNULL}
    else:
        shell = ("read -r SSHPASS; export SSHPASS; sshpass -e ssh "
                 "-o PreferredAuthentications=password,keyboard-interactive "
                 f"-o PubkeyAuthentication=no {tail}")
        kwargs = {"input": password + "\n"}
    try:
        proc = subprocess.run(ssh_test.wsl_command(distro, shell), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              creationflags=NO_WINDOW, **kwargs)
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).replace("\x00", "")
    except FileNotFoundError:
        return 127, "wsl.exe not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"


def parse_info(out: str):
    """Parse the INFO_SCRIPT output. Return a dict, or None if it is incomplete."""
    lines = [ln.strip() for ln in out.splitlines()]
    if "END" not in lines:
        return None
    info = {"addresses": []}
    for ln in lines:
        if ln.startswith("IP="):
            parts = ln[3:].split()
            if len(parts) == 2:
                info["addresses"].append((parts[0], parts[1].split("/")[0]))
        elif "=" in ln and ln.split("=", 1)[0] in ("HOST", "USER", "MODEL", "OS", "SUDO"):
            key, value = ln.split("=", 1)
            info[key.lower()] = value.strip()
    if not info.get("host"):
        return None
    return info


def is_link_local_v6(text: str) -> bool:
    """True for fe80::... addresses, with or without a %interface suffix."""
    try:
        addr = ipaddress.ip_address((text or "").strip().split("%")[0])
    except ValueError:
        return False
    return addr.version == 6 and addr.is_link_local


def _wrap(script: str, sudo: bool = False) -> str:
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return f"echo {b64} | base64 -d | {'sudo -n ' if sudo else ''}bash"


def inspect_link_local(target, username, key_path, distro, password, pubkey, install_key):
    """Log in with Windows' ssh.exe (the only client that can use fe80:: addresses), read the Pi's
    details and optionally install the app's key. Return (True, info) or (False, message)."""
    target = target.strip()
    if ":" in target and "%" not in target:
        return False, ("A link-local address needs the interface number of the Ethernet adapter, for example "
                       "fe80::1234:5678%12. Pick the row from 'Find Pis on the network' or copy it from "
                       "'Diagnose connection'.")
    if not ssh_test.USERNAME_RE.match(username or ""):
        return False, "Invalid user name."
    if not password:
        return False, ("This Pi has no normal IPv4 address, so the app's key cannot be used yet (WSL cannot reach "
                       "it). Enter the password of that user: the app logs in with Windows' ssh instead.")
    if "\n" in password or "\r" in password:
        return False, "The password cannot contain line breaks."
    _trace("login start")
    rc, out = winssh.run(target, username, _wrap(INFO_SCRIPT), password)
    _trace("login done rc=%s" % rc)
    info = parse_info(out) if rc == 0 else None
    if info is None:
        return False, winssh.explain(rc, out)
    if install_key:
        if "\n" in pubkey or not pubkey.startswith(ssh_test.KEY_PREFIXES):
            return False, "No valid SSH public key in the settings. Load it on the Settings tab first."
        script = INSTALL_KEY_SCRIPT.replace("__KEY__", shlex.quote(pubkey))
        rc, out = winssh.run(target, username, _wrap(script), password)
        if "KEYOK" not in out:
            return False, "Could not install the key on the Pi: " + winssh.explain(rc, out)
    _trace("subnets start")
    # Can the app (WSL) reach the Pi's IPv4 address? Then the key can be verified.
    nets = netscan.local_subnets()[0]
    _trace("subnets done")
    info["linklocal"] = True
    info["target"] = target
    info["method"] = "password (Windows ssh)"
    info["key_ok"] = False
    info["ip_used"] = ""
    info["reach_note"] = ""
    for _iface, addr in info.get("addresses", []):
        _trace("check %s" % addr)
        hint = netscan.reach_hint(addr, nets)
        if hint and not ssh_test.check_port(addr, timeout=2.0):
            info["reach_note"] = hint
            scope = target.split("%", 1)[1] if "%" in target else ""
            try:
                if scope.isdigit() and not ipaddress.ip_address(addr).is_link_local:
                    info["unreachable"] = addr
                    info["if_index"] = int(scope)
            except ValueError:
                pass
            continue
        info["ip_used"] = addr
        if ssh_test.check_port(addr):
            rc2, out2 = _ssh_run(addr, username, key_path, distro, INFO_SCRIPT)
            info["key_ok"] = rc2 == 0 and parse_info(out2) is not None
        break
    _trace("loop finished")
    if not info["addresses"]:
        info["reach_note"] = "The Pi has no IPv4 address at all."
    return True, info


def switch_to_dhcp(target, username, password):
    """Set the Pi's wired connection to automatic (DHCP) through Windows' ssh. Return (ok, message)."""
    if not password:
        return False, "Enter the password first."
    rc, out = winssh.run(target, username, _wrap(netconfig.DHCP_SCRIPT, sudo=True), password, timeout=60)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.strip().lower().startswith("warning:")]
    if rc != 0:
        err = next((ln for ln in lines if ln.startswith("ERROR:")), None)
        if err:
            return False, err[len("ERROR:"):].strip()
        if "sudo" in out.lower():
            return False, "This user cannot use sudo without a password, so the network cannot be changed."
        return False, winssh.explain(rc, out)
    return True, next((ln for ln in reversed(lines) if ln.startswith("ok:")), "ok: switched to DHCP")[3:].strip()


def inspect(ip, username, key_path, distro, password="", pubkey="", install_key=True):
    """Return (True, info dict) or (False, message). Blocking: call from a thread."""
    typed = (ip or "").strip()
    if is_link_local_v6(typed):
        return inspect_link_local(typed, username, key_path, distro, password, pubkey, install_key)
    ip = netscan.resolve_host(typed)
    if not ip:
        return False, (f"Could not find '{typed}' on the network. Click 'Find Pis on the network', "
                       "or enter its IP address.")
    if not ssh_test.USERNAME_RE.match(username or ""):
        return False, "Invalid user name."
    if "\n" in password or "\r" in password:
        return False, "The password cannot contain line breaks."
    if not ssh_test.check_port(ip):
        where = f"{ip} (the name '{typed}' points there)" if typed != ip else ip
        hint = netscan.reach_hint(ip, netscan.local_subnets()[0])
        return False, (f"Port 22 is not reachable on {where}. " +
                       (hint or "Check the IP, the cable and that SSH is enabled on the Pi."))

    method = "key"
    rc, out = _ssh_run(ip, username, key_path, distro, INFO_SCRIPT)
    info = parse_info(out) if rc == 0 else None
    key_ok = info is not None
    if info is None:
        status, hint = ssh_test.classify(rc, out)
        if status == "Host key problem":
            return False, f"{status}: {hint}"
        if status in ("Timed out", "No route") and password:
            return inspect_link_local(ip, username, key_path, distro, password, pubkey, install_key)
        if not password:
            return False, (f"The app's key is not accepted there ({status}). Enter the password of that "
                           "user to log in once and install the key.")
        with _SSHPASS_LOCK:
            if not have_sshpass(distro):
                ok_i, msg_i = install_sshpass(distro)
                if not ok_i or not have_sshpass(distro):
                    return False, ("sshpass is not installed in WSL and the automatic install failed: "
                                   + msg_i + ". Run in Ubuntu: sudo apt install sshpass -y")
        rc, out = _ssh_run(ip, username, key_path, distro, INFO_SCRIPT, password=password)
        if rc == 5 or "permission denied" in out.lower():
            return False, "Wrong user name or password."
        if rc != 0:
            status, hint = ssh_test.classify(rc, out)
            return False, f"{status}: {hint}"
        info = parse_info(out)
        if info is None:
            return False, "The Pi gave an unexpected answer."
        method = "password"
        if install_key:
            if "\n" in pubkey or not pubkey.startswith(ssh_test.KEY_PREFIXES):
                return False, "No valid SSH public key in the settings. Load it on the Settings tab first."
            script = INSTALL_KEY_SCRIPT.replace("__KEY__", shlex.quote(pubkey))
            rc, out = _ssh_run(ip, username, key_path, distro, script, password=password)
            if "KEYOK" not in out:
                return False, "Could not install the key on the Pi."
            rc, out = _ssh_run(ip, username, key_path, distro, INFO_SCRIPT)
            again = parse_info(out) if rc == 0 else None
            if again:
                info = again
                key_ok = True
    info["method"] = method
    info["key_ok"] = key_ok
    info["ip_used"] = ip
    return True, info


def plan_add(settings, hostname: str, ip: str):
    """Work out the .env changes for adding a Pi. Return (updates dict, description) or raise ValueError."""
    host = netconfig.validate_hostname(hostname)
    ipaddress.ip_address(ip)
    names = list(settings.device_names)
    ips = list(settings.ips)
    if host in names:
        raise ValueError(f"{host} is already in the list.")
    if ip in ips:
        raise ValueError(f"The address {ip} is already in the list.")
    if not ips:
        return ({"PI_COUNT": "1", "PI_HOSTNAMES": host, "PI_IPS": ip},
                f"No addresses are stored yet, so the list will contain only {host} ({ip}). "
                f"The placeholder names ({', '.join(names)}) are replaced.")
    if len(ips) != len(names):
        raise ValueError("PI_IPS does not list an address for every Pi. Fix that on the Settings tab first.")
    if len(names) >= 99:
        raise ValueError("The list is full (99 Pis).")
    return ({"PI_COUNT": str(len(names) + 1), "PI_HOSTNAMES": ",".join(names + [host]),
             "PI_IPS": ",".join(ips + [ip])},
            f"Add {host} ({ip}) as Pi number {len(names) + 1}.")

def plan_add_many(settings, pairs):
    """pairs: [(hostname, ip), ...]. Return (updates dict, description) or raise ValueError."""
    names = list(settings.device_names)
    ips = list(settings.ips)
    if ips and len(ips) != len(names):
        raise ValueError("PI_IPS does not list an address for every Pi. Fix that on the Settings tab first.")
    placeholder = not ips
    if placeholder:
        names, ips = [], []
    new_names, new_ips = [], []
    for hostname, ip in pairs:
        host = netconfig.validate_hostname(hostname)
        ipaddress.ip_address(ip)
        if host in names or host in new_names:
            raise ValueError(f"{host} is already in the list (or two devices have the same hostname).")
        if ip in ips or ip in new_ips:
            raise ValueError(f"The address {ip} is already in the list.")
        new_names.append(host)
        new_ips.append(ip)
    if len(names) + len(new_names) > 99:
        raise ValueError("The list is full (99 Pis).")
    all_names = names + new_names
    updates = {"PI_COUNT": str(len(all_names)), "PI_HOSTNAMES": ",".join(all_names),
               "PI_IPS": ",".join(ips + new_ips)}
    text = (f"Add {len(new_names)} Pi(s) as numbers {len(names) + 1} to {len(all_names)}." if not placeholder
            else f"No addresses are stored yet, so the list will contain only these {len(new_names)} Pi(s). "
                 "The placeholder names are replaced.")
    return updates, text