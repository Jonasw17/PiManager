import json
import subprocess


def detect_usb_disks():
    """Return USB physical disks from Windows. Does not mount or modify them."""
    script = r"""
    Get-Disk |
      Where-Object { $_.BusType -eq 'USB' } |
      Select-Object Number, FriendlyName, Size, BusType, IsSystem, IsBoot, SerialNumber, UniqueId |
      ConvertTo-Json -Depth 3
    """
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    raw = result.stdout.strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        data = [data]

    disks = []
    for item in data:
        size = int(item.get("Size") or 0)
        number = int(item["Number"])
        # A Pi OS boot drive should normally be at least 8 GB.
        # Small USB devices are shown but cannot be flashed by this starter.
        blocked = (bool(item.get("IsSystem")) or bool(item.get("IsBoot"))
                   or size < 8 * (1024 ** 3))
        disks.append({
            "number": number,
            "uid": str(item.get("UniqueId") or item.get("SerialNumber") or "").strip(),
            "model": item.get("FriendlyName") or "Unknown USB storage",
            "size_bytes": size,
            "size_label": f"{size / (1024**3):.1f} GiB",
            "blocked": blocked,
            "blocked_reason": (
                "Windows system/boot disk" if (bool(item.get("IsSystem")) or bool(item.get("IsBoot")))
                else "Under 8 GiB" if size < 8 * (1024 ** 3)
                else ""
            ),
            "assigned": ""
        })
    return disks


def safe_disk_label(disk):
    return f"PhysicalDrive{disk['number']} - {disk['model']} - {disk['size_label']}"