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

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_powershell(script: str, timeout: int = 90):
    """Run a PowerShell script without a console window. Return (ok, output)."""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, "Timed out"
    except OSError as exc:
        return False, str(exc)
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, output


def _prepare_eject(number: int):
    """Check the disk is a removable USB disk, flush cached writes and return
    (ok, pnp_device_id_or_error)."""
    n = int(number)
    script = f"""
$ErrorActionPreference = 'Stop'
try {{
    $d = Get-Disk -Number {n}
    if ($d.BusType -ne 'USB' -or $d.IsSystem -or $d.IsBoot) {{ throw 'Refusing: not a removable USB disk.' }}
    foreach ($p in (Get-Partition -DiskNumber {n} -ErrorAction SilentlyContinue)) {{
        if ("$($p.DriveLetter)" -match '^[A-Za-z]$') {{ Write-VolumeCache -DriveLetter $p.DriveLetter }}
    }}
    $w = Get-CimInstance Win32_DiskDrive -Filter "Index={n}"
    if (-not $w) {{ throw 'Disk not found.' }}
    Write-Output ('PNP=' + $w.PNPDeviceID)
}} catch {{
    Write-Output $_.Exception.Message
    exit 1
}}
"""
    ok, output = _run_powershell(script)
    if not ok:
        return False, output or "Could not read the disk information"
    for line in output.splitlines():
        if line.startswith("PNP="):
            return True, line[4:].strip()
    return False, "Could not find the device id"


def _request_eject(pnp_id: str):
    """Ask Windows plug and play to eject the device, like the tray icon does.
    Only the disk and its direct parent (the USB device) are tried, never a hub."""
    try:
        import ctypes
        from ctypes import wintypes
        cfg = ctypes.windll.cfgmgr32
    except (ImportError, AttributeError, OSError):
        return False, "Eject is only available on Windows."
    devinst = wintypes.DWORD()
    if cfg.CM_Locate_DevNodeW(ctypes.byref(devinst), pnp_id, 0) != 0:
        return False, "Windows could not find the device."
    node = devinst.value
    message = "Windows refused to eject the drive."
    for _ in range(2):
        veto_type = ctypes.c_int(0)
        veto_name = ctypes.create_unicode_buffer(260)
        result = cfg.CM_Request_Device_EjectW(node, ctypes.byref(veto_type), veto_name, 260, 0)
        if result == 0:
            return True, "Safe to unplug"
        if result == 0x17:  # CR_REMOVE_VETOED
            message = "The drive is in use" + (f" by {veto_name.value}" if veto_name.value else "") + "."
        parent = wintypes.DWORD()
        if cfg.CM_Get_Parent(ctypes.byref(parent), node, 0) != 0:
            break
        node = parent.value
    return False, message


def eject_disk(number: int):
    """Safely remove a USB disk. Refuses anything that is not a USB disk or that
    Windows marks as system/boot. Return (ok, message)."""
    ok, info = _prepare_eject(number)
    if not ok:
        return False, info
    return _request_eject(info)
