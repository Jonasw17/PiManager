"""Load settings from a .env file (no third-party packages needed)."""
from __future__ import annotations

import ipaddress
import os
import re
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.ssh_test import bind_opt
from provisioning import paths

ROOT = paths.DATA_DIR
ENV_FILE = paths.ENV_PATH
TEMP_PIS = []

VALID_KEY_PREFIXES = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")
TIMEZONE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*$")


def parse_env(text: str) -> dict:
    """Parse KEY=VALUE lines. Supports comments, quotes and 'export KEY=VALUE'."""
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            if end != -1:
                value = value[1:end]
            else:
                value = value[1:]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def load_env(path: Path = ENV_FILE) -> dict:
    """Read .env. Real environment variables take precedence over the file."""
    values = {}
    if path.is_file():
        # utf-8-sig silently drops a BOM that some Windows editors add.
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        values.update(parse_env(text))
    for key in list(values):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


@dataclass
class Settings:
    username: str = "pi"
    count: int = 6
    hostname_prefix: str = "pi"
    ssh_public_key: str = ""
    ssh_private_key_path: str = "~/.ssh/pi_manager"
    ips: list = field(default_factory=list)
    image_path: str = ""
    imager_path: str = ""
    wsl_distro: str = ""
    env_found: bool = False
    hostnames: list = field(default_factory=list)
    gateway: str = ""
    dns: str = ""
    prefix_len: int = 24
    timezone: str = "Europe/Brussels"

    @property
    def device_names(self) -> list:
        if len(self.hostnames) == self.count:
            return list(self.hostnames)
        return [f"{self.hostname_prefix}-{i:02d}" for i in range(1, self.count + 1)]


def load_settings(path: Path = ENV_FILE, with_temp: bool = True) -> Settings:
    env = load_env(path)
    try:
        count = int(env.get("PI_COUNT", "6"))
    except ValueError:
        count = 6
    count = max(1, min(count, 99))
    ips = [ip.strip() for ip in env.get("PI_IPS", "").split(",") if ip.strip()]
    hostnames = [h.strip().lower() for h in env.get("PI_HOSTNAMES", "").split(",") if h.strip()]
    try:
        prefix_len = int(env.get("PI_PREFIX_LEN", "24"))
    except ValueError:
        prefix_len = 24
    settings = Settings(
        username=env.get("PI_USERNAME", "pi").strip() or "pi",
        count=count,
        hostname_prefix=env.get("PI_HOSTNAME_PREFIX", "pi").strip() or "pi",
        ssh_public_key=env.get("SSH_PUBLIC_KEY", "").strip(),
        ssh_private_key_path=env.get("SSH_PRIVATE_KEY_PATH", "~/.ssh/pi_manager").strip(),
        ips=ips,
        image_path=env.get("IMAGE_PATH", "").strip(),
        imager_path=env.get("IMAGER_PATH", "").strip(),
        wsl_distro=env.get("WSL_DISTRO", "").strip(),
        env_found=path.is_file(),
        hostnames=hostnames,
        gateway=env.get("PI_GATEWAY", "").strip(),
        dns=env.get("PI_DNS", "").strip(),
        prefix_len=prefix_len,
        timezone=env.get("PI_TIMEZONE", "Europe/Brussels").strip() or "Europe/Brussels",
    )
    return _with_temp(settings) if with_temp else settings

def _with_temp(settings: Settings) -> Settings:
    """Append the session-only Pis to the list. The file on disk is not touched."""
    if not TEMP_PIS:
        return settings
    names = settings.device_names
    if len(settings.ips) != len(names):
        return settings
    extra = [(h, i) for h, i in TEMP_PIS if h not in names and i not in settings.ips]
    if not extra:
        return settings
    return dataclasses.replace(
        settings,
        count=min(len(names) + len(extra), 99),
        hostnames=names + [h for h, _i in extra],
        ips=list(settings.ips) + [i for _h, i in extra])

def write_inventory(settings: Settings, path: Path) -> Path:
    """Generate the Ansible inventory from .env so there is one source of truth."""
    names = settings.device_names
    if len(settings.ips) != len(names):
        raise ValueError(
            f"PI_IPS has {len(settings.ips)} address(es) but PI_COUNT is {len(names)}. "
            "Fix them in .env."
        )
    lines = ["[raspberry_pis]"]
    for name, ip in zip(names, settings.ips):
        opt = bind_opt(ip).strip()
        extra = f" ansible_ssh_common_args='{opt}'" if opt else ""
        lines.append(f"{name} ansible_host={ip}{extra}")
    lines += [
        "",
        "[raspberry_pis:vars]",
        f"ansible_user={settings.username}",
        f"ansible_ssh_private_key_file={settings.ssh_private_key_path}",
        "ansible_become=true",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------------------
# .env creation, editing and validation
# ---------------------------------------------------------------------------

DEFAULT_ENV_TEXT = """# Raspberry Pi Provisioning Manager settings.
# You can edit this file by hand or in the app's Settings tab.
# Do not commit it to Git: it contains your SSH public key and local paths.
# Save it as plain UTF-8 or ASCII text.

# Linux username created on every Pi (also used by Ansible)
PI_USERNAME=pi

# Number of Pis and hostname prefix: pi-01 ... pi-06
PI_COUNT=6
PI_HOSTNAME_PREFIX=pi

# Contents of ~/.ssh/pi_manager.pub from WSL (one single line)
SSH_PUBLIC_KEY=

# Private key path as seen from INSIDE WSL (used by Ansible and the SSH test)
SSH_PRIVATE_KEY_PATH=~/.ssh/pi_manager

# Addresses of the Pis in order pi-01 ... (comma separated).
# Use the SSH test tab's "Find IPs" button to fill these in.
PI_IPS=

# Optional: prefill the image path and Imager executable
IMAGE_PATH=
IMAGER_PATH=

# Name of the WSL distro that has Ansible (run "wsl -l -v"), e.g. Ubuntu
WSL_DISTRO=
"""

# key, label, help text
ENV_FIELDS = [
    ("PI_USERNAME", "Linux username", "Created on every Pi and used by Ansible and SSH."),
    ("PI_COUNT", "Number of Pis", "1 to 99. Names become <prefix>-01, <prefix>-02, ..."),
    ("PI_HOSTNAME_PREFIX", "Hostname prefix", "Letters, digits and dashes. Default: pi"),
    ("SSH_PUBLIC_KEY", "SSH public key", "One line from your .pub file (ssh-ed25519 AAAA... name)."),
    ("SSH_PRIVATE_KEY_PATH", "SSH private key (in WSL)", "Path inside WSL, for example ~/.ssh/pi_manager"),
    ("PI_IPS", "Pi IP addresses", "Comma separated, in order pi-01, pi-02, ..."),
    ("IMAGE_PATH", "Image file", "Raspberry Pi OS Lite .img.xz file."),
    ("IMAGER_PATH", "Imager executable", "Leave empty to auto-detect."),
    ("WSL_DISTRO", "WSL distro", "Name from 'wsl -l -v'. Empty uses the default distro."),
    ("PI_HOSTNAMES", "Hostnames (optional)", "Comma separated, overrides prefix + count."),
    ("PI_GATEWAY", "Gateway", "Default gateway for static IPs, for example 192.168.137.1"),
    ("PI_DNS", "DNS servers", "Comma separated. Empty uses the gateway."),
    ("PI_PREFIX_LEN", "Subnet prefix length", "24 means 255.255.255.0"),
    ("PI_TIMEZONE", "Time zone", "IANA name, for example Europe/Brussels or UTC"),
]

# Layout of the Settings tab: (section title, keys). ENV_SHORT keys get a narrow field.
ENV_SECTIONS = [
    ("Account and SSH", ["PI_USERNAME", "SSH_PUBLIC_KEY", "SSH_PRIVATE_KEY_PATH", "WSL_DISTRO"]),
    ("Raspberry Pis", ["PI_COUNT", "PI_HOSTNAME_PREFIX", "PI_HOSTNAMES", "PI_IPS"]),
    ("Static IP defaults (Network tab)", ["PI_GATEWAY", "PI_DNS", "PI_PREFIX_LEN"]),
    ("Image and tools", ["IMAGE_PATH", "IMAGER_PATH"]),
]
ENV_SHORT = {"PI_USERNAME", "PI_COUNT", "PI_HOSTNAME_PREFIX", "PI_PREFIX_LEN", "WSL_DISTRO"}


def names_from_values(values: dict):
    """Pi names for a dict of raw form values, or None while count/prefix are not valid yet."""
    try:
        count = int(str(values.get("PI_COUNT", "")).strip())
    except ValueError:
        return None
    if not 1 <= count <= 99:
        return None
    prefix = str(values.get("PI_HOSTNAME_PREFIX", "")).strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9-]*$", prefix):
        return None
    hostnames = [h.strip().lower() for h in str(values.get("PI_HOSTNAMES", "")).split(",") if h.strip()]
    if len(hostnames) == count:
        return hostnames
    return [f"{prefix}-{i:02d}" for i in range(1, count + 1)]


ENV_DEFAULTS = {
    "PI_USERNAME": "pi", "PI_COUNT": "6", "PI_HOSTNAME_PREFIX": "pi", "SSH_PUBLIC_KEY": "",
    "SSH_PRIVATE_KEY_PATH": "~/.ssh/pi_manager", "PI_IPS": "", "IMAGE_PATH": "",
    "IMAGER_PATH": "", "WSL_DISTRO": "",
    "PI_HOSTNAMES": "", "PI_GATEWAY": "", "PI_DNS": "", "PI_PREFIX_LEN": "24",
    "PI_TIMEZONE": "Europe/Brussels",
}


def ensure_env_file(path: Path = ENV_FILE) -> bool:
    """Create a default .env if none exists. Return True if it was created."""
    if path.is_file():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_ENV_TEXT, encoding="utf-8", newline="\n")
    return True


def format_env_value(value: str) -> str:
    value = value.strip()
    if "\n" in value or "\r" in value:
        raise ValueError("Values must be a single line.")
    if value[:1] in ("'", '"') or " #" in value:
        quote = '"' if '"' not in value else "'"
        if quote in value:
            raise ValueError("A value cannot contain both quote types.")
        return f"{quote}{value}{quote}"
    return value


def update_env_file(path: Path, updates: dict) -> None:
    """Change KEY=VALUE lines in place, keeping comments and unknown keys."""
    lines = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    formatted = {key: format_env_value(value) for key, value in updates.items()}
    done = set()
    out = []
    for line in lines:
        body = line.strip()
        if body.startswith("export "):
            body = body[len("export "):].strip()
        key = body.split("=", 1)[0].strip() if "=" in body and not body.startswith("#") else None
        if key in formatted:
            if key not in done:
                out.append(f"{key}={formatted[key]}")
                done.add(key)
            continue
        out.append(line)
    missing = [key for key in formatted if key not in done]
    if missing:
        if out and out[-1].strip():
            out.append("")
        out.extend(f"{key}={formatted[key]}" for key in missing)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")


def validate_values(values: dict):
    """Return (errors, warnings) for a dict of .env values."""
    errors, warnings = [], []
    username = values.get("PI_USERNAME", "").strip()
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", username):
        errors.append("Linux username: lowercase letters, digits, - and _ only, starting with a letter.")
    try:
        count = int(values.get("PI_COUNT", "").strip())
        if not 1 <= count <= 99:
            raise ValueError
    except ValueError:
        count = None
        errors.append("Number of Pis must be a whole number from 1 to 99.")
    prefix = values.get("PI_HOSTNAME_PREFIX", "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9-]*$", prefix):
        errors.append("Hostname prefix: letters, digits and dashes only.")
    key = values.get("SSH_PUBLIC_KEY", "").strip()
    if key and not key.startswith(VALID_KEY_PREFIXES):
        errors.append("SSH public key must start with ssh-ed25519, ssh-rsa or ecdsa-sha2-.")
    if not key:
        warnings.append("No SSH public key set: flashing is blocked until you add one.")
    if not values.get("SSH_PRIVATE_KEY_PATH", "").strip():
        errors.append("SSH private key path cannot be empty.")
    ips = [ip.strip() for ip in values.get("PI_IPS", "").split(",") if ip.strip()]
    for ip in ips:
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            errors.append(f"Not a valid IP address: {ip}")
    if count is not None and ips and len(ips) != count:
        warnings.append(f"PI_IPS has {len(ips)} address(es) but the count is {count}.")
    distro = values.get("WSL_DISTRO", "").strip()
    if distro and not re.match(r"^[\w.\- ]+$", distro):
        errors.append("WSL distro name contains unusual characters.")
    names = [h.strip() for h in values.get("PI_HOSTNAMES", "").split(",") if h.strip()]
    for n in names:
        if not re.match(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", n):
            errors.append(f"Invalid hostname in PI_HOSTNAMES: {n}")
    if len(set(names)) != len(names):
        errors.append("PI_HOSTNAMES contains duplicates.")
    if names and count is not None and len(names) != count:
        warnings.append("PI_HOSTNAMES does not match the count, so it is ignored.")
    for key_name in ("PI_GATEWAY",):
        v = values.get(key_name, "").strip()
        if v:
            try:
                ipaddress.IPv4Address(v)
            except ValueError:
                errors.append(f"{key_name} is not a valid IPv4 address.")
    for d in [x.strip() for x in values.get("PI_DNS", "").split(",") if x.strip()]:
        try:
            ipaddress.IPv4Address(d)
        except ValueError:
            errors.append(f"Not a valid DNS server: {d}")
    pl = values.get("PI_PREFIX_LEN", "").strip()
    if pl and not (pl.isdigit() and 8 <= int(pl) <= 30):
        errors.append("PI_PREFIX_LEN must be a number from 8 to 30.")
    tz = values.get("PI_TIMEZONE", "").strip()
    if tz and not TIMEZONE_RE.match(tz):
        errors.append("Time zone must look like Europe/Brussels or UTC.")
    return errors, warnings