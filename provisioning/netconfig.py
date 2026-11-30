"""Change hostname or IP settings on already-running Pis over SSH (through WSL)."""
from __future__ import annotations

import base64
import ipaddress
import re
import shlex
import time

from . import ssh_test

HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

HOSTNAME_SCRIPT = r"""set -e
NEW="__NEW__"
hostnamectl set-hostname "$NEW"
printf '%s\n' "$NEW" > /etc/hostname
if grep -q '^127\.0\.1\.1' /etc/hosts; then
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1 $NEW/" /etc/hosts
else
  printf '127.0.1.1 %s\n' "$NEW" >> /etc/hosts
fi
mkdir -p /etc/cloud/cloud.cfg.d
printf 'preserve_hostname: true\nmanage_etc_hosts: false\n' > /etc/cloud/cloud.cfg.d/99-keep-hostname.cfg
systemctl restart avahi-daemon 2>/dev/null || true
echo "ok: hostname is now $(hostname)"
"""

NM_FIND = r"""set -e
command -v nmcli >/dev/null || { echo "ERROR: nmcli not found (this Pi does not use NetworkManager)"; exit 1; }
DEV=$(nmcli -t -f DEVICE,TYPE device status | awk -F: '$2=="ethernet"{print $1; exit}')
[ -n "$DEV" ] || { echo "ERROR: no ethernet device found"; exit 1; }
CON=$(nmcli -t -f NAME,DEVICE connection show --active | awk -F: -v d="$DEV" '$2==d{print $1; exit}')
[ -n "$CON" ] || { echo "ERROR: no active connection on $DEV"; exit 1; }
"""

STATIC_SCRIPT = NM_FIND + r"""nmcli connection modify "$CON" ipv4.method manual ipv4.addresses "__IP__/__PREFIX__" ipv4.gateway "__GW__" ipv4.dns "__DNS__" ipv4.ignore-auto-dns yes
systemd-run --quiet --on-active=3 --unit=pi-manager-net /usr/bin/nmcli connection up "$CON"
echo "ok: $CON on $DEV will use __IP__/__PREFIX__"
"""

DHCP_SCRIPT = NM_FIND + r"""nmcli connection modify "$CON" ipv4.method auto ipv4.addresses "" ipv4.gateway "" ipv4.dns "" ipv4.ignore-auto-dns no
systemd-run --quiet --on-active=3 --unit=pi-manager-net /usr/bin/nmcli connection up "$CON"
echo "ok: $CON switched back to DHCP"
"""


def validate_hostname(name: str) -> str:
    name = (name or "").strip().lower()
    if not HOSTNAME_RE.match(name):
        raise ValueError("Hostname: lowercase letters, digits and dashes only, "
                         "not starting or ending with a dash (max 63 characters).")
    return name


def validate_static(ip: str, prefix, gateway: str, dns: str):
    """Return (ip, prefix, gateway, dns_list) or raise ValueError."""
    try:
        ip_obj = ipaddress.IPv4Address((ip or "").strip())
        gw_obj = ipaddress.IPv4Address((gateway or "").strip())
    except ValueError:
        raise ValueError("IP address and gateway must be valid IPv4 addresses.") from None
    try:
        prefix = int(str(prefix).strip())
    except ValueError:
        raise ValueError("Prefix length must be a number, for example 24.") from None
    if not 8 <= prefix <= 30:
        raise ValueError("Prefix length must be between 8 and 30.")
    net = ipaddress.ip_network(f"{ip_obj}/{prefix}", strict=False)
    if gw_obj not in net:
        raise ValueError("The gateway is not inside the same subnet as the IP address.")
    if ip_obj == gw_obj:
        raise ValueError("The IP address cannot be the same as the gateway.")
    if ip_obj in (net.network_address, net.broadcast_address):
        raise ValueError("That address is the network or broadcast address of the subnet.")
    servers = [d for d in re.split(r"[,\s]+", dns or "") if d] or [str(gw_obj)]
    try:
        servers = [str(ipaddress.IPv4Address(d)) for d in servers]
    except ValueError:
        raise ValueError("DNS servers must be valid IPv4 addresses.") from None
    return str(ip_obj), prefix, str(gw_obj), servers


def _run_script(ip, username, key_path, distro, script, timeout=40):
    """Run a bash script as root on the Pi. Return (ok, message)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False, f"Invalid IP: {ip}"
    if not ssh_test.USERNAME_RE.match(username or ""):
        return False, "Invalid username"
    b64 = base64.b64encode(script.encode("ascii")).decode("ascii")
    remote = f"echo {b64} | base64 -d | sudo -n bash"
    cmd = (f"ssh -i {ssh_test.key_arg(key_path)} -o BatchMode=yes {ssh_test.bind_opt(ip)}-o ConnectTimeout=6 "
           f"-o StrictHostKeyChecking=accept-new {username}@{ip} {shlex.quote(remote)}")
    rc, out = ssh_test.run_wsl(distro, cmd, timeout)
    lines = [l.strip() for l in out.splitlines()
             if l.strip() and not l.strip().lower().startswith("warning:")]
    if rc != 0:
        err = next((l for l in lines if l.startswith("ERROR:")), None)
        if err:
            return False, err[len("ERROR:"):].strip()
        status, hint = ssh_test.classify(rc, out)
        return False, f"{status}: {hint}"
    return True, next((l for l in reversed(lines) if l.startswith("ok:")), "ok: done")[3:].strip()


def set_hostname(ip, username, key_path, distro, new_name):
    new_name = validate_hostname(new_name)
    return _run_script(ip, username, key_path, distro, HOSTNAME_SCRIPT.replace("__NEW__", new_name))


def set_static_ip(ip, username, key_path, distro, new_ip, prefix, gateway, dns):
    new_ip, prefix, gateway, servers = validate_static(new_ip, prefix, gateway, dns)
    script = (STATIC_SCRIPT.replace("__IP__", new_ip).replace("__PREFIX__", str(prefix))
              .replace("__GW__", gateway).replace("__DNS__", " ".join(servers)))
    return _run_script(ip, username, key_path, distro, script)


def use_dhcp(ip, username, key_path, distro):
    return _run_script(ip, username, key_path, distro, DHCP_SCRIPT)


def wait_for_port(ip: str, seconds: int = 60) -> bool:
    """Wait until port 22 answers on ip (used after an address change)."""
    time.sleep(4)
    end = time.time() + seconds
    while time.time() < end:
        if ssh_test.check_port(ip):
            return True
        time.sleep(2)
    return False