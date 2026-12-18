"""The Setup check page: a live check of the needed tools plus the first-use guide."""
from __future__ import annotations

import shlex
import subprocess
import threading
import tkinter as tk
from tkinter import ttk

from provisioning import ssh_test
from provisioning.flasher import find_imager
from provisioning.remote import to_wsl_path
from provisioning.ui import page_header, card

CHECK_NAMES = ["Administrator rights", "Raspberry Pi Imager", "WSL distro", "Ansible in WSL",
               "SSH client in WSL", "SSH key in WSL", "SSH public key in settings",
               "Project visible from WSL", "sshpass in WSL (optional)"]

# Guide content. ("p", text) paragraph, ("c", command) copyable command, ("n", text) note.
GUIDE = [
    ("1. What this app does", [
        ("p", "It writes Raspberry Pi OS to USB drives (one per Pi), and afterwards configures the running "
              "Pis over Ethernet with Ansible. Windows runs the app; Ansible and SSH run inside WSL "
              "(Windows Subsystem for Linux)."),
        ("p", "Order of work: install the tools, create an SSH key in WSL, fill in Settings, flash "
              "the drives, boot the Pis, test SSH, then configure them."),
    ]),
    ("2. Install the Windows tools", [
        ("p", "Install Python 3.11 or newer and Raspberry Pi Imager 2.x (older Imager versions do not "
              "understand the cloud-init format used by current images). Download a Raspberry Pi OS Lite "
              "64-bit image for the Pi 4."),
        ("p", "Start the app with run.bat or PiManager.exe. Flashing needs Administrator rights, so Windows "
              "shows a UAC prompt. The status bar warns you when the app is not elevated."),
    ]),
    ("3. Set up WSL and Ansible", [
        ("p", "Open PowerShell as Administrator and install Ubuntu. Restart Windows if asked, then open "
              "Ubuntu once from the Start menu and create a Linux user name and password."),
        ("c", "wsl --install -d Ubuntu"),
        ("p", "Check the distro name and put it in the WSL distro field on Settings (leave it "
              "empty to use the default distro)."),
        ("c", "wsl -l -v"),
        ("p", "Inside Ubuntu, install Ansible and the SSH client:"),
        ("c", "sudo apt update && sudo apt install ansible openssh-client -y"),
        ("p", "Optional: sshpass lets the Add existing Pi button log in once with a password to install the key."),
        ("c", "sudo apt install sshpass -y"),
        ("n", "The app folder must be on a local drive (C:\\...). Network (UNC) paths cannot be reached "
              "from WSL."),
    ]),
    ("4. Create the SSH key", [
        ("p", "Run this inside Ubuntu. Press Enter for an empty passphrase so Ansible can log in "
              "unattended."),
        ("c", "ssh-keygen -t ed25519 -f ~/.ssh/pi_manager"),
        ("p", "Then go to Settings and click Load from WSL next to SSH public key. The private "
              "key never leaves WSL. Never share it or commit it to Git."),
    ]),
    ("5. Fill in Settings", [
        ("p", "Set the Linux username, the number of Pis, the SSH key and the image path, then click "
              "Save. The IP addresses can stay empty for now: you fill them in after the first boot "
              "(step 7). Settings are stored in the .env file next to the app."),
    ]),
    ("6. Flash the drives", [
        ("p", "On the Provision page: pick the image, check the key, plug in one drive, give it a Pi name and "
              "go to step 4. Check the disk number, model and size before typing ERASE. After "
              "flashing, use Eject selected and wait for 'Safe to unplug'."),
        ("p", "Test with one spare drive and one Pi before doing all of them."),
    ]),
    ("7. Boot the Pis and find their addresses", [
        ("p", "Put each drive in its Pi, connect Ethernet and power. Give the first boot a few minutes: "
              "cloud-init creates the user and installs packages."),
        ("p", "If the Pis get their address from Windows Internet Connection Sharing (addresses like "
              "192.168.137.x), click Find Pis on network on the Devices page, then Save to .env. "
              "Otherwise read the addresses from your router and type them on Settings, one "
              "field per Pi. A DHCP reservation in the router keeps them stable."),
        ("p", "Select all Pis on the Devices page and click Test SSH. Every Pi should show SSH login OK. A re-flashed Pi has "
              "a new host key: use Forget host key first (Devices action bar or the Pi's detail page)."),
    ]),
    ("Adding a Pi that already works", [
        ("p", "You do not have to flash a Pi that already runs. On the Devices page click Add existing Pi, enter "
              "its IP address or name (raspberrypi.local works), or click Find Pis on the network if you do not "
              "know it, then enter the user name and the password if the app's key is not on it yet. "
              "The app shows the hostname, model and addresses it found and can add it to the list in .env."),
        ("p", "A Pi that has no usable IPv4 address (for example a fixed address from another network) shows up "
              "as 'no IPv4 address' with a fe80:: address. WSL cannot reach those, so the app logs in with "
              "Windows' own ssh.exe instead (the OpenSSH Client feature of Windows) using the password. "
              "Switch Pi to DHCP then gives it an address from Internet Connection Sharing."),
    ]),
    ("8. Configure and manage", [
        ("p", "Configure on the Devices page runs the full baseline (system upgrade and packages). Files and "
              "packages sends files, lists and deletes folders, and installs or removes packages "
              "without a full upgrade. The detail page of a Pi (click Details on its card) changes the "
              "hostname or sets a static IP."),
    ]),
    ("9. Monitoring", [
        ("p", "The Monitor page reads RAM use, CPU temperature and core voltage from each Pi. Start logging "
              "writes one CSV file per Pi to logs\\metrics (open it in Excel). The Power status column shows "
              "under-voltage and throttling reported by the Pi itself."),
    ]),
    ("Troubleshooting", [
        ("p", "Find Pis finds nothing: click Diagnose connection in the Add existing Pi dialog. A Pi on a bare cable "
              "with no DHCP server gets no normal address, and the app cannot reach 169.254.x.x addresses. Turn on "
              "Internet Connection Sharing for the Ethernet adapter, or use your router."),
        ("p", "No USB drives listed: start the app as Administrator and check Get-Disk in PowerShell."),
        ("p", "WinError 740 when flashing: the app is not elevated. Start it with run.bat or PiManager.exe."),
        ("p", "Port 22 not reachable: Pi is off, still booting, has another IP, or SSH is not running."),
        ("p", "Key rejected: the Pi was flashed with a different public key. Flash again with the key "
              "shown on Settings."),
        ("p", "WSL problem: run the setup check above and compare WSL distro with the output of "
              "wsl -l -v."),
        ("p", "Crash at start: details are in logs\\crash.log."),
    ]),
]


def run_checks(settings, imager_path: str, admin: bool, remote_dir: str) -> list:
    """Return [(check, 'OK' | 'PROBLEM' | 'SKIPPED', detail)]. Runs WSL commands, so call from a thread."""
    rows = []

    def add(name, ok, detail=""):
        rows.append((name, "OK" if ok else "PROBLEM", detail))

    add(CHECK_NAMES[0], admin, "" if admin else "Start the app with run.bat or PiManager.exe (UAC prompt).")
    imager = find_imager(imager_path or None)
    add(CHECK_NAMES[1], bool(imager), imager or "Not found. Install Imager 2.x or set its path in Settings.")

    distro = settings.wsl_distro
    rc, out = ssh_test.run_wsl(distro, "echo wsl-ok", 30)
    wsl_ok = rc == 0 and "wsl-ok" in out
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "No answer")
    add(CHECK_NAMES[2], wsl_ok, ("Distro: " + (distro or "default")) if wsl_ok else first[:160])
    if not wsl_ok:
        for name in CHECK_NAMES[3:6] + CHECK_NAMES[7:]:
            rows.append((name, "SKIPPED", "WSL is not working"))
    else:
        rc, out = ssh_test.run_wsl(distro, "ansible --version 2>&1 | head -1", 30)
        line = out.strip().splitlines()[0] if out.strip() else ""
        add(CHECK_NAMES[3], rc == 0 and "ansible" in line.lower(),
            line[:100] if "ansible" in line.lower()
            else "Install with: sudo apt update && sudo apt install ansible -y")
        rc, out = ssh_test.run_wsl(distro, "ssh -V 2>&1", 20)
        line = out.strip().splitlines()[0] if out.strip() else ""
        add(CHECK_NAMES[4], "openssh" in line.lower(), line[:100] or "Install with: sudo apt install openssh-client -y")
        key = ssh_test.key_arg(settings.ssh_private_key_path)
        rc, out = ssh_test.run_wsl(distro, f"test -f {key} && test -f {key}.pub && echo key-ok", 20)
        add(CHECK_NAMES[5], "key-ok" in out,
            settings.ssh_private_key_path if "key-ok" in out
            else "Missing. Create it: ssh-keygen -t ed25519 -f ~/.ssh/pi_manager")
        rc, out = ssh_test.run_wsl(distro, "command -v sshpass", 20)
        rows.append((CHECK_NAMES[8], "OK" if rc == 0 else "OPTIONAL",
                     "Installed" if rc == 0 else "Only needed for Add existing Pi with a password: "
                     "sudo apt install sshpass -y"))
        try:
            site = to_wsl_path(remote_dir) + "/site.yml"
            rc, out = ssh_test.run_wsl(distro, f"test -f {shlex.quote(site)} && echo path-ok", 20)
            add(CHECK_NAMES[7], "path-ok" in out,
                "Ansible can see the playbooks" if "path-ok" in out else "WSL cannot open " + site)
        except ValueError as exc:
            add(CHECK_NAMES[7], False, str(exc))
    has_key = settings.ssh_public_key.startswith(ssh_test.KEY_PREFIXES)
    # Keep the table order stable.
    rows.insert(6, (CHECK_NAMES[6], "OK" if has_key else "PROBLEM",
                    "" if has_key else "Use Load from WSL on Settings, then Save."))
    order = {n: i for i, n in enumerate(CHECK_NAMES)}
    rows.sort(key=lambda r: order.get(r[0], 99))
    return rows


class HelpTab:
    def __init__(self, app, frame, is_admin, root: str):
        self.app = app
        self.frame = frame
        self.is_admin = is_admin
        self.root = root
        self.running = False
        self.summary = tk.StringVar(value="Checks the tools this app needs on Windows and in WSL")
        self._build()

    def _build(self):
        f = self.frame
        right = page_header(f, "Setup check", subtitle_var=self.summary)
        self.run_button = ttk.Button(right, text="Run check again", command=self.start_checks,
                                     style="Accent.TButton")
        ttk.Button(right, text="Open WSL terminal", command=self.open_wsl).pack(side="left", padx=(0, 6))
        self.run_button.pack(side="left")

        box = card(f)
        box.pack(fill="x")
        cols = ("check", "result", "detail")
        holder = ttk.Frame(box)
        holder.pack(fill="x")
        self.tree = ttk.Treeview(holder, columns=cols, show="headings", height=len(CHECK_NAMES),
                                 selectmode="none")
        for col, label, width in (("check", "Check", 200), ("result", "Result", 90), ("detail", "Details", 560)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=60, anchor="w", stretch=col == "detail")
        self.tree.pack(fill="x")
        for name in CHECK_NAMES:
            self.tree.insert("", "end", iid=name, values=(name, "not run", ""))
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="Go to Settings", style="Link.TButton",
                   command=lambda: self.app.show_page("settings")).pack(side="left")
        ttk.Label(f, text="Guide", style="H2.TLabel").pack(anchor="w", pady=(18, 0))

        for title, items in GUIDE:
            sec = card(f, title)
            sec.pack(fill="x", pady=(10, 0))
            for kind, text in items:
                if kind == "c":
                    self._command(sec, text)
                else:
                    style = "Warn.TLabel" if kind == "n" else "TLabel"
                    ttk.Label(sec, text=text, style=style, wraplength=900, justify="left").pack(
                        anchor="w", pady=(2, 4))

    def _command(self, parent, text):
        line = ttk.Frame(parent)
        line.pack(fill="x", pady=(2, 6))
        entry = ttk.Entry(line, font=("Consolas", 10))
        entry.insert(0, text)
        entry.configure(state="readonly")
        entry.pack(side="left", fill="x", expand=True)
        ttk.Button(line, text="Copy", width=7, command=lambda: self._copy(text)).pack(side="left", padx=(8, 0))

    def _copy(self, text):
        self.app.clipboard_clear()
        self.app.clipboard_append(text)
        self.app.status.set("Copied to the clipboard")

    # ------------------------------------------------------------------
    def start_checks(self):
        if self.running:
            return
        self.running = True
        self.run_button.state(["disabled"])
        for name in CHECK_NAMES:
            self.tree.item(name, values=(name, "checking...", ""), tags=())
        self.app.status.set("Running setup check...")
        self.summary.set("Checking...")
        self.app.sidebar.set_setup(0, 0, running=True)
        s = self.app.settings
        imager = self.app.imager_path.get().strip()
        admin = bool(self.is_admin())
        threading.Thread(target=self._worker, args=(s, imager, admin), daemon=True).start()

    def _worker(self, settings, imager, admin):
        try:
            rows = run_checks(settings, imager, admin, self.root)
        except Exception as exc:
            rows = [(CHECK_NAMES[0], "PROBLEM", f"Check failed: {exc}")]
        self.app.events.put(("setupcheck", rows))

    def show_checks(self, rows):
        for name, status, detail in rows:
            if self.tree.exists(name):
                tag = "good" if status == "OK" else ("bad" if status == "PROBLEM" else "")
                self.tree.item(name, values=(name, status, detail), tags=(tag,) if tag else ())
        bad = [r for r in rows if r[1] == "PROBLEM"]
        counted = [r for r in rows if r[1] in ("OK", "PROBLEM", "SKIPPED")]
        passed = sum(1 for r in counted if r[1] == "OK")
        self.app.sidebar.set_setup(passed, len(counted))
        self.summary.set(f"{passed} of {len(counted)} ready" + (" · fix the open items before your first batch"
                                                              if bad else " · everything looks fine"))
        self.app.status.set("Setup check: everything looks fine" if not bad
                            else f"Setup check: {len(bad)} problem(s) found")
        self.running = False
        self.run_button.state(["!disabled"])

    def open_wsl(self):
        distro = self.app.settings.wsl_distro
        cmd = ["wsl.exe"] + (["-d", distro] if distro else [])
        try:
            subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as exc:
            self.app.status.set(f"Could not open WSL: {exc}")
