from pathlib import Path
import re

DEFAULT_PACKAGES = ["python3", "python3-venv", "python3-pip", "git", "curl", "wget", "htop", "nano"]
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-]*$")


def write_cloud_init(path: Path, hostname: str, username: str, ssh_public_key: str,
                     packages=None, timezone: str = "") -> Path:
    """Create per-device cloud-init user-data for a current Raspberry Pi OS Trixie image."""
    if "\n" in hostname or not hostname.replace("-", "").isalnum():
        raise ValueError(f"Invalid hostname: {hostname!r}")
    if not username.replace("_", "").replace("-", "").isalnum():
        raise ValueError(f"Invalid username: {username!r}")
    if "\n" in ssh_public_key or not ssh_public_key.startswith(
        ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")
    ):
        raise ValueError("Invalid SSH public key.")

    packages = list(packages or DEFAULT_PACKAGES)
    for pkg in packages:
        if not PACKAGE_RE.match(pkg):
            raise ValueError(f"Invalid package name: {pkg!r}")
    package_lines = "\n".join(f"  - {pkg}" for pkg in packages)
    tz_line = ""
    if timezone:
        if not re.match(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*$", timezone):
            raise ValueError(f"Invalid timezone: {timezone!r}")
        tz_line = f"timezone: {timezone}\n"

    # Public key is a single-line value. Keep it quoted for YAML.
    content = f"""#cloud-config
hostname: {hostname}
manage_etc_hosts: true
hostname: {hostname}
manage_etc_hosts: true
{tz_line}

users:
  - name: {username}
    groups: [adm, dialout, cdrom, sudo, audio, video, plugdev, games, users, input, render, netdev]
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: true
    ssh_authorized_keys:
      - "{ssh_public_key}"

enable_ssh: true
ssh_pwauth: false
disable_root: true
package_update: true
package_upgrade: true
packages:
{package_lines}

runcmd:
  - [ mkdir, -p, /home/{username}/projects ]
  - [ chown, -R, {username}:{username}, /home/{username}/projects ]
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path