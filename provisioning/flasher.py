from pathlib import Path
import os
import shutil
import subprocess


def find_imager(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates += ["rpi-imager-cli.exe", "rpi-imager.exe", "rpi-imager"]
    # Imager 2.x may install per-user or system-wide, so check all usual roots.
    roots = [os.environ.get(v) for v in
             ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    for root in roots:
        if not root:
            continue
        for base in (Path(root), Path(root) / "Programs"):
            folder = base / "Raspberry Pi Imager"
            for exe in ("rpi-imager-cli.exe", "rpi-imager.exe"):
                candidates.append(str(folder / exe))
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
        if Path(candidate).is_file():
            return str(Path(candidate).resolve())
    return None


def flash_image(imager, image: Path, physical_disk_number: int,
                cloud_init_file: Path, log_path: Path):
    """
    Invoke Raspberry Pi Imager CLI on Windows.
    WARNING: Imager CLI does not prompt before erasing the target disk.
    """
    if not image.is_file():
        raise FileNotFoundError(image)
    if not cloud_init_file.is_file():
        raise FileNotFoundError(cloud_init_file)

    destination = rf"\\.\PhysicalDrive{int(physical_disk_number)}"
    command = [
        imager,
        "--cli",
        "--cloudinit-userdata", str(cloud_init_file.resolve()),
        str(image.resolve()),
        destination
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        log.write("Command: " + " ".join(command) + "\n\n")
        log.flush()
        proc = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                              text=True, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError(
            f"Raspberry Pi Imager returned exit code {proc.returncode}. "
            f"See {log_path}"
        )
    return True