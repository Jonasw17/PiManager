"""Find devices with SSH open on the local networks, and look up host names (no extra packages)."""
from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor

from . import ssh_test

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Hardware address prefixes registered to Raspberry Pi. A Pi with another prefix still shows up
# in the scan (it has SSH open), it just is not labelled.
RPI_PREFIXES = ("b8:27:eb", "dc:a6:32", "e4:5f:01", "d8:3a:dd", "28:cd:c1", "2c:cf:67")
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
ARP_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3})\s+((?:[0-9a-fA-F]{2}[-:]){5}[0-9a-fA-F]{2})")


def resolve_host(text: str) -> str:
    """Return an IP address for an IP, a host name, name.local or a Windows sharing name. '' if unknown."""
    text = (text or "").strip()
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    if not HOST_RE.match(text):
        return ""
    candidates = [text]
    if "." not in text:
        candidates += [text + ".local", text + ".mshome.net"]
    for name in candidates:
        try:
            return socket.gethostbyname(name)
        except OSError:
            continue
    return ""


def local_subnets(limit: int = 4) -> list:
    """The /24 networks this PC is connected to (loopback and link-local excluded)."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:  # the address used for the default route; no packet is sent
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 9))
        found.add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    nets, own = [], set()
    for ip in sorted(found):
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_link_local or not addr.is_private:
            continue
        own.add(ip)
        net = ipaddress.ip_network(f"{ip}/24", strict=False)
        if net not in nets:
            nets.append(net)
    return nets[:limit], own


def reach_hint(ip: str, networks) -> str:
    """Why this PC may not be able to reach an IPv4 address ('' when it looks reachable)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    if addr.version != 4 or any(addr in net for net in networks):
        return ""
    if addr.is_link_local:
        return (f"{ip} is a self-assigned (169.254.x.x) address: the Pi asked for an address and got no answer. "
                "This PC's Ethernet adapter has no route to it. Power-cycle the Pi (or unplug and replug the "
                "cable) so that it asks Internet Connection Sharing for an address.")
    return (f"{ip} is in a network this PC is not connected to, so there is no route to it. The Pi probably "
            "has a fixed address from another network. Set the Pi to automatic (DHCP), or give this PC's "
            "Ethernet adapter an extra address in that network.")

def _ps(script: str, timeout: int = 40):
    """Run a PowerShell script without a console window. Return (ok, output)."""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=timeout, errors="replace",
            creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, "Timed out"
    except OSError as exc:
        return False, str(exc)
    return proc.returncode == 0, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _answers_ping(ip: str) -> bool:
    try:
        proc = subprocess.run(["ping", "-n", "1", "-w", "700", ip], capture_output=True,
                              text=True, timeout=10, errors="replace", creationflags=NO_WINDOW)
        return proc.returncode == 0 and "TTL=" in (proc.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def pick_pc_address(pi_ip: str) -> str:
    """A free address in the same /24 as the Pi for the PC, for example 192.168.0.10."""
    net = ipaddress.ip_network(f"{pi_ip}/24", strict=False)
    for last in (10, 11, 12, 200, 201, 250):
        cand = str(net.network_address + last)
        if cand != pi_ip and not _answers_ping(cand):
            return cand
    raise ValueError("Could not find a free address in the Pi's network.")


def add_temp_address(if_index: int, ip: str, prefix: int = 24):
    """Add an extra IPv4 address to an adapter. ActiveStore = not persistent, gone after a reboot.
    Needs Administrator rights. Return (ok, message)."""
    idx = int(if_index)
    ipaddress.IPv4Address(ip)
    prefix = int(prefix)
    script = f"""
$ErrorActionPreference = 'Stop'
try {{
    $have = Get-NetIPAddress -InterfaceIndex {idx} -AddressFamily IPv4 |
            Where-Object {{ $_.IPAddress -eq '{ip}' }}
    if ($have) {{ Write-Output 'EXISTS'; exit 0 }}
    New-NetIPAddress -InterfaceIndex {idx} -IPAddress '{ip}' -PrefixLength {prefix} -PolicyStore ActiveStore | Out-Null
    Write-Output 'ADDED'
}} catch {{
    Write-Output $_.Exception.Message
    exit 1
}}
"""
    ok, out = _ps(script)
    if not ok:
        return False, out or "Windows refused to add the address (is the app running as Administrator?)"
    return True, ("The address was already there." if "EXISTS" in out else f"Added {ip}/{prefix}.")


def remove_temp_address(if_index: int, ip: str):
    idx = int(if_index)
    ipaddress.IPv4Address(ip)
    script = (f"$ErrorActionPreference='Stop'; try {{ Remove-NetIPAddress -InterfaceIndex {idx} "
              f"-IPAddress '{ip}' -PolicyStore ActiveStore -Confirm:$false; Write-Output 'REMOVED' }} "
              f"catch {{ Write-Output $_.Exception.Message; exit 1 }}")
    ok, out = _ps(script)
    return ok, ("Removed " + ip + ".") if ok else (out or "Could not remove the address.")

def parse_arp(text: str) -> dict:
    """Map ip -> mac (lower case, colon separated) from the output of 'arp -a'."""
    table = {}
    for ip, mac in ARP_RE.findall(text or ""):
        mac = mac.lower().replace("-", ":")
        if mac not in ("ff:ff:ff:ff:ff:ff",) and not mac.startswith("01:00:5e"):
            table[ip] = mac
    return table


def _arp_table() -> dict:
    try:
        proc = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=15,
                              errors="replace", creationflags=NO_WINDOW)
        return parse_arp(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        return {}


def _name_of(ip: str) -> str:
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return ""


def scan(subnets=None, port: int = 22, timeout: float = 0.6, exclude=()) -> list:
    """Return [{'ip', 'mac', 'is_pi', 'name'}] for hosts with the port open. Blocking (a few seconds)."""
    if subnets is None:
        subnets, own = local_subnets()
        exclude = set(exclude) | own
    hosts = [str(h) for net in subnets for h in net.hosts() if str(h) not in exclude]
    with ThreadPoolExecutor(max_workers=100) as pool:
        flags = list(pool.map(lambda ip: ssh_test.check_port(ip, port, timeout), hosts))
    open_hosts = [ip for ip, ok in zip(hosts, flags) if ok]
    arp = _arp_table()
    with ThreadPoolExecutor(max_workers=16) as pool:
        names = list(pool.map(_name_of, open_hosts))
    result = []
    for ip, name in zip(open_hosts, names):
        mac = arp.get(ip, "")
        result.append({"ip": ip, "mac": mac, "is_pi": mac.startswith(RPI_PREFIXES), "name": name,
                       "ssh": True})
    # Raspberry Pi hardware the PC already knows about (also 169.254.x.x) that was not in the scan or
    # did not answer on the SSH port: show it so it is not invisible.
    seen = set(open_hosts)
    for ip, mac in _arp_table().items():
        if ip in seen or not mac.startswith(RPI_PREFIXES):
            continue
        result.append({"ip": ip, "mac": mac, "is_pi": True, "name": "",
                       "ssh": ssh_test.check_port(ip, port, timeout)})
    try:
        known_macs = {r["mac"] for r in result if r["mac"]}
        result += [r for r in link_local_pis(_run_diag_script()) if r["mac"] not in known_macs]
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    result.sort(key=lambda r: (not r["is_pi"], bool(r.get("linklocal")), r["ip"].count(":"), r["ip"]))
    return result


# ----------------------------------------------------------------------
# Diagnose: what does the cable to the Pi look like from Windows?
# ----------------------------------------------------------------------
DIAG_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$ad = @(Get-NetAdapter | Where-Object { $_.Status -eq 'Up' -and -not $_.Virtual })
foreach ($a in $ad) { ping.exe -6 -n 2 -w 700 ("ff02::1%" + $a.ifIndex) | Out-Null }
$idx = @($ad | ForEach-Object { $_.ifIndex })
$ips = @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $idx -contains $_.InterfaceIndex } |
         Select-Object InterfaceAlias, IPAddress, PrefixLength)
$nb = @(Get-NetNeighbor | Where-Object { $_.State -ne 'Unreachable' -and $_.LinkLayerAddress -and ($idx -contains $_.InterfaceIndex) } |
        Select-Object InterfaceAlias, IPAddress, LinkLayerAddress)
@{ adapters = @($ad | Select-Object Name, LinkSpeed, ifIndex); ips = $ips; neighbors = $nb } | ConvertTo-Json -Depth 4
"""


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def interpret(data: dict, name_lookups: dict | None = None) -> list:
    """Turn the PowerShell result into readable lines. Pure function, easy to test."""
    lines = []
    adapters = _as_list(data.get("adapters"))
    ips = _as_list(data.get("ips"))
    neighbors = _as_list(data.get("neighbors"))
    networks = []
    for i in ips:
        try:
            networks.append(ipaddress.ip_network(f"{i['IPAddress']}/{i['PrefixLength']}", strict=False))
        except (ValueError, KeyError):
            pass
    index_of = {a.get("Name"): a.get("ifIndex") for a in adapters}
    if not adapters:
        lines.append("No network adapter with a cable or Wi-Fi connection is up. Check the cable and the "
                     "Ethernet port.")
    link_local_adapters, shared_adapters = [], []
    for a in adapters:
        mine = [i for i in ips if i.get("InterfaceAlias") == a.get("Name")]
        shown = ", ".join(f"{i['IPAddress']}/{i['PrefixLength']}" for i in mine) or "no IPv4 address"
        lines.append(f"PC adapter '{a.get('Name')}' ({a.get('LinkSpeed', '?')}): {shown}")
        for i in mine:
            if str(i["IPAddress"]).startswith("169.254."):
                link_local_adapters.append(a.get("Name"))
            if i["IPAddress"] == "192.168.137.1":
                shared_adapters.append(a.get("Name"))
    pis = []
    for n in neighbors:
        mac = str(n.get("LinkLayerAddress", "")).lower().replace("-", ":")
        if mac.startswith(RPI_PREFIXES):
            pis.append((n.get("IPAddress", ""), mac, n.get("InterfaceAlias", "")))
    seen = set()
    for ip, mac, alias in pis:
        key = (ip, mac)
        if key in seen:
            continue
        seen.add(key)
        kind = "IPv6 link-local only" if ":" in str(ip) else "IPv4"
        lines.append(f"Raspberry Pi hardware on '{alias}': {ip} ({mac}, {kind})")
    for host, addrs in (name_lookups or {}).items():
        lines.append(f"Name {host}: " + (", ".join(addrs) if addrs else "not found"))
        for a in addrs:
            hint = reach_hint(a, networks)
            if hint:
                lines.append("  -> " + hint)
    lines.append("")
    if pis:
        lines.append("A Raspberry Pi is connected to this PC (it answers on the cable).")
    else:
        lines.append("No Raspberry Pi hardware answered on any adapter. Check the cable, the power and wait "
                     "two minutes after power-on.")
    if link_local_adapters and not shared_adapters:
        lines.append(f"'{link_local_adapters[0]}' has a 169.254.x.x address: Windows asked for an address and "
                     "nobody answered, so there is no DHCP server on this cable. A Pi on a bare cable then "
                     "gets no normal address either, and the app (WSL/Ansible) cannot reach 169.254.x.x or "
                     "fe80:: addresses.")
        lines.append("Fix: turn on Internet Connection Sharing for that Ethernet adapter (adapter properties of "
                     "the connection that has internet > Sharing > pick the Ethernet adapter). Windows then "
                     "gives the adapter 192.168.137.1 and hands out 192.168.137.x addresses. Power-cycle the "
                     "Pi afterwards. Alternatively plug the Pi into your router.")
    elif shared_adapters:
        v6_only = pis and all(":" in str(ip) for ip, _m, _a in pis)
        if v6_only:
            lines.append(f"Internet Connection Sharing is active on '{shared_adapters[0]}' (192.168.137.1), but "
                         "the Pi has no 192.168.137.x address: it did not get one. Power-cycle the Pi (unplug "
                         "the power for 10 seconds) so it asks again, wait two minutes and click Find Pis on the "
                         "network. If it still does not show, the Pi may have a fixed address or a network "
                         "profile from earlier: see the login command below.")
        else:
            lines.append(f"Internet Connection Sharing looks active on '{shared_adapters[0]}' (192.168.137.1). "
                         "The Pi should get an address there within a minute of booting: use Find Pis on the "
                         "network again. If nothing shows, power-cycle the Pi.")
    elif pis and any(":" in ip for ip, _m, _a in pis) and not any(":" not in ip for ip, _m, _a in pis):
        lines.append("The Pi only has an IPv6 link-local address: it got no IPv4 address from DHCP.")
    for ip, _mac, alias in pis:
        if ":" in str(ip) and index_of.get(alias):
            lines.append("")
            lines.append("You can still log in to this Pi from Windows PowerShell (Windows' own ssh handles "
                         "link-local addresses, the app cannot). Replace pi with your user name:")
            lines.append(f"    ssh pi@{str(ip).split('%')[0]}%{index_of[alias]}")
            lines.append("On the Pi, 'ip -4 addr' shows its IPv4 address. To make it use DHCP again: "
                         "sudo nmcli -t -f NAME,DEVICE connection show --active  (note the wired name), then "
                         "sudo nmcli connection modify \"NAME\" ipv4.method auto  and  "
                         "sudo nmcli connection up \"NAME\"")
            break
    return lines


def _run_diag_script() -> dict:
    import json
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           DIAG_SCRIPT], capture_output=True, text=True, timeout=60,
                          errors="replace", creationflags=NO_WINDOW)
    raw = (proc.stdout or "").strip()
    return json.loads(raw) if raw else {}


def link_local_pis(data: dict) -> list:
    """Raspberry Pi hardware that only shows up with an IPv6 link-local address, as scoped targets."""
    index_of = {a.get("Name"): a.get("ifIndex") for a in _as_list(data.get("adapters"))}
    found = []
    for n in _as_list(data.get("neighbors")):
        mac = str(n.get("LinkLayerAddress", "")).lower().replace("-", ":")
        ip = str(n.get("IPAddress", "")).split("%")[0]
        idx = index_of.get(n.get("InterfaceAlias"))
        if mac.startswith(RPI_PREFIXES) and ":" in ip and idx:
            found.append({"ip": f"{ip}%{idx}", "mac": mac, "is_pi": True, "name": "", "ssh": None,
                          "linklocal": True})
    return found


def diagnose(names=()) -> list:
    """Run the diagnosis on Windows. Return lines of text. Blocking (about 10 seconds)."""
    lookups = {}
    for text in names:
        if ":" in (text or ""):
            continue
        text = (text or "").strip()
        if not text or not HOST_RE.match(text):
            continue
        for candidate in ([text] if "." in text else [text, text + ".local"]):
            try:
                infos = socket.getaddrinfo(candidate, None)
                lookups[candidate] = sorted({i[4][0] for i in infos})
            except OSError:
                lookups[candidate] = []
    try:
        data = _run_diag_script()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return [f"The diagnosis could not run: {exc}"]
    return interpret(data, lookups)
