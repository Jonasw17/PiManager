from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from provisioning import ssh_test, netconfig

APP_DIR = Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _show_fatal(text):
    """Show an error box. Works without a console (pythonw and the packaged exe)."""
    try:
        ctypes.windll.user32.MessageBoxW(
            0, text[-1800:] + "\n\nDetails: " + str(APP_DIR / "logs" / "crash.log"),
            "Raspberry Pi Provisioning Manager - error", 0x10)
    except Exception:
        try:
            print(text)
        except Exception:
            pass


def _crash_hook(exc_type, exc, tb):
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        (APP_DIR / "logs").mkdir(exist_ok=True)
        (APP_DIR / "logs" / "crash.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    _show_fatal(text)


sys.excepthook = _crash_hook

# Imported after the crash hook so a missing tkinter shows an error dialog even without a console.
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from provisioning.config import (load_settings, write_inventory, load_env, ensure_env_file,
                                 update_env_file, validate_values, ENV_FIELDS, ENV_DEFAULTS,
                                 ENV_SECTIONS, ENV_SHORT)
from provisioning import ssh_test, theme
from provisioning.usb import detect_usb_disks, safe_disk_label, eject_disk
from provisioning.widgets import RangeSelect
from provisioning.cloudinit import write_cloud_init
from provisioning.flasher import find_imager, flash_image
from provisioning.profile import ensure_profile, load_lists
from provisioning.remote import build_command, to_wsl_path
from provisioning.tools_tab import ToolsTab
from provisioning.esp_tab import EspTab
from provisioning.widgets import ScrollFrame
from provisioning.ip_fields import IpFields
from provisioning.help_tab import HelpTab
from provisioning.monitor_tab import MonitorTab
from provisioning.adopt_dialog import AdoptDialog

ROOT = APP_DIR
CONFIG = ROOT / "config"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
CONFIG.mkdir(exist_ok=True)
PROFILE_PATH = CONFIG / "profile.yaml"
UI_PATH = CONFIG / "ui.json"

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


ENV_PATH = ROOT / ".env"
GENERATED = ROOT / "generated"


def disk_key(disk):
    """Stable identity for a drive. Disk numbers can be reused by Windows, so prefer the unique id."""
    return disk.get("uid") or f"{disk['number']}|{disk['model']}|{disk['size_bytes']}"

class ScrollableTab(ttk.Frame):
    """A tab page that scrolls when its content does not fit.

    Build the tab contents inside `.body`, not inside the tab itself.
    """

    def __init__(self, parent, padding=12):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, width=1, height=1)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self.body = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._update)
        self.canvas.bind("<Configure>", self._update)
        self.refresh_theme()

    def refresh_theme(self):
        """Match the canvas background to the current ttk theme (call after switching dark mode)."""
        self.canvas.configure(background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")

    def _update(self, _event=None):
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        rw, rh = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
        width, height = max(cw, rw), max(ch, rh)
        self.canvas.itemconfigure(self._window, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))

    def _on_wheel(self, event):
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return
        while widget is not None and widget is not self:
            widget = widget.master
        if widget is None:
            return
        steps = -1 if event.delta > 0 else 1
        if event.state & 0x0001:
            self.canvas.xview_scroll(steps, "units")
        else:
            self.canvas.yview_scroll(steps * 3, "units")

class ProvisionerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Raspberry Pi Provisioning Manager")
        width = min(1060, self.winfo_screenwidth() - 80)
        height = min(860, self.winfo_screenheight() - 120)
        self.geometry(f"{width}x{height}")
        self.minsize(min(820, width), min(560, height))
        self.events = queue.Queue()
        self.disks = []
        self.assignments = {}
        self.flashing = False
        self.ansible_running = False
        self._scanning = False
        self._disk_sig = None
        self._last_scan_err = ""
        self.found_ips = {}
        self.env_dirty = False
        self._env_loading = False
        try:
            self.env_created = ensure_env_file(ENV_PATH)
        except OSError:
            self.env_created = False
        self.settings = load_settings(ENV_PATH)
        self.device_names = list(self.settings.device_names)
        self._env_stamp_value = self._env_stamp()
        self.header_text = tk.StringVar(value=self._header_label())
        self.image_path = tk.StringVar(value=self.settings.image_path)
        self.ssh_public_key = tk.StringVar(value=self.settings.ssh_public_key)
        self.username = tk.StringVar(value=self.settings.username)
        self.imager_path = tk.StringVar(value=self.settings.imager_path or find_imager() or "")
        self.status = tk.StringVar(
            value="Ready" if self.settings.env_found else "No .env file found: copy .env.example to .env")
        self.theme_mode = theme.load_choice(UI_PATH)
        self.theme_button_text = tk.StringVar()
        self._build()
        theme.apply_theme(self, self.theme_mode)
        self.bind_all("<MouseWheel>", self._on_wheel)
        self.bind("<Configure>", self._on_resize)
        self.refresh_disks()
        if not is_admin():
            self.status.set("NOT running as Administrator: flashing will fail (WinError 740)")
        if self.env_created:
            self.tabs.select(self.help_tab)
            self.status.set("First start: follow the Help and setup tab, then fill in the Settings tab.")
            self.log_message("No .env found: created a default one at " + str(ENV_PATH))
        self.after(150, self._drain_events)
        self.after(2000, self._poll_env)
        self.after(4000, self._poll_usb)
        self.after(1200, self._check_wslconfig)

    def _pack_tree(self, tree, box, **pack):
        bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        box.pack(fill="both", expand=True, **pack)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)

    def _on_resize(self, event):
        """Hide the header subtitle when the window is too narrow for it."""
        if event.widget is not self:
            return
        narrow = event.width < 960
        shown = bool(self.header_info.winfo_manager())
        if narrow and shown:
            self.header_info.pack_forget()
        elif not narrow and not shown:
            self.header_info.pack(side="right")

    def _on_wheel(self, event):
        """Scroll the active tab when the mouse is over it."""
        try:
            under = self.winfo_containing(event.x_root, event.y_root)

            # Let widgets with their own scrolling handle the wheel.
            if isinstance(under, (ttk.Treeview, tk.Text, ttk.Combobox)):
                return

            tab = self.tabs.nametowidget(self.tabs.select())

            if isinstance(tab, ScrollFrame):
                tab.scroll(-1 if event.delta > 0 else 1)

            elif isinstance(tab, ScrollableTab):
                # Only scroll if the mouse is inside this tab.
                widget = under
                while widget is not None and widget is not tab:
                    widget = widget.master

                if widget is tab:
                    steps = -1 if event.delta > 0 else 1

                    if event.state & 0x0001:
                        tab.canvas.xview_scroll(steps, "units")
                    else:
                        tab.canvas.yview_scroll(steps * 3, "units")

        except Exception:
            pass

    def _check_wslconfig(self):
        from provisioning import wslconfig
        wslconfig.offer(self, CONFIG)

    def toggle_theme(self):
        mode = "light" if self.theme_mode == "dark" else "dark"
        theme.save_choice(UI_PATH, mode)
        theme.apply_theme(self, mode)

    def _header_label(self):
        return f"{len(self.device_names)} x Raspberry Pi 4 - Raspberry Pi OS Lite"

    def _build(self):
        root = ttk.Frame(self, padding=14)
        root.pack(fill="both", expand=True)

        header = ttk.Frame(root)
        header.pack(fill="x")
        ttk.Label(header, text="Raspberry Pi Provisioning Manager", style="Title.TLabel",
                  font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Button(header, textvariable=self.theme_button_text,
                   command=self.toggle_theme).pack(side="right", padx=(12, 0))
        self.header_info = ttk.Label(header, textvariable=self.header_text, style="Muted.TLabel")
        self.header_info.pack(side="right")

        paned = ttk.PanedWindow(root, orient="vertical")
        paned.pack(fill="both", expand=True, pady=(14, 8))
        tabs = ttk.Notebook(paned)
        paned.add(tabs, weight=8)
        self.tabs = tabs

        self.flash_tab = ScrollFrame(tabs)
        self.remote_tab = ScrollFrame(tabs)
        self.tools_tab = ScrollFrame(tabs)
        self.esp_tab = ScrollFrame(tabs)
        self.ssh_tab = ScrollFrame(tabs)
        self.net_tab = ScrollableTab(tabs)
        self.settings_tab = ScrollFrame(tabs)
        self.help_tab = ScrollFrame(tabs)
        self.monitor_tab = ScrollFrame(tabs)
        tabs.add(self.flash_tab, text="USB flashing")
        tabs.add(self.remote_tab, text="Remote configuration")
        tabs.add(self.tools_tab, text="Files and packages")
        tabs.add(self.esp_tab, text="ESP32 flashing")
        tabs.add(self.ssh_tab, text="SSH test")
        tabs.add(self.net_tab, text="Network and hostname")
        tabs.add(self.monitor_tab, text="Monitoring")
        tabs.add(self.settings_tab, text="Settings (.env)")
        tabs.add(self.help_tab, text="Help and setup")

        self._build_flash_tab()
        self._build_remote_tab()
        self.tools = ToolsTab(self, self.tools_tab.body, PROFILE_PATH)
        self.esp = EspTab(self, self.esp_tab.body)
        self._build_ssh_tab()
        self._build_net_tab()
        self._build_settings_tab()
        self.help = HelpTab(self, self.help_tab.body, is_admin, str(ROOT))
        self.check_tree = self.help.tree
        self.monitor = MonitorTab(self, self.monitor_tab.body, LOG_DIR / "metrics")
        self.monitor_tree = self.monitor.tree

        log_frame = ttk.LabelFrame(paned, text="Activity log", padding=6)
        paned.add(log_frame, weight=1)
        log_bar = ttk.Scrollbar(log_frame, orient="vertical")
        self.log_text = tk.Text(log_frame, height=3, wrap="word", state="disabled",
                                yscrollcommand=log_bar.set)
        log_bar.configure(command=self.log_text.yview)
        log_bar.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        footer = ttk.Frame(root)
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status).pack(side="left")
        ttk.Label(footer, text="Destructive actions require explicit confirmation",
                  style="Warn.TLabel").pack(side="right")

    def _build_flash_tab(self):
        frame = self.flash_tab.body
        ttk.Label(frame, text="1. Select the Raspberry Pi OS Lite image",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w")
        image_row = ttk.Frame(frame)
        image_row.pack(fill="x", pady=(6, 12))
        ttk.Entry(image_row, textvariable=self.image_path).pack(side="left", fill="x", expand=True)
        ttk.Button(image_row, text="Browse...", command=self.choose_image).pack(side="left", padx=(8, 0))

        ttk.Label(frame, text="2. First-boot SSH configuration",
                  font=("Segoe UI", 11, "bold")).pack(anchor="w")
        config = ttk.Frame(frame)
        config.pack(fill="x", pady=(6, 12))
        ttk.Label(config, text="Linux username:").grid(row=0, column=0, sticky="w")
        ttk.Entry(config, textvariable=self.username, width=18).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(config, text="SSH public key:").grid(row=1, column=0, sticky="nw", pady=(8, 0))
        ttk.Entry(config, textvariable=self.ssh_public_key).grid(row=1, column=1, sticky="ew", padx=8, pady=(8, 0))
        config.columnconfigure(1, weight=1)
        ttk.Label(frame, text="Paste the contents of your .pub file. Password-based SSH is disabled in this starter profile.",
                  style="Muted.TLabel").pack(anchor="w")

        ttk.Separator(frame).pack(fill="x", pady=12)
        title_row = ttk.Frame(frame)
        title_row.pack(fill="x")
        ttk.Label(title_row, text="3. USB drives detected",
                  font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Button(title_row, text="Refresh drives", command=self.refresh_disks).pack(side="right")
        ttk.Label(title_row, text="(updates automatically when you plug in a drive)",
                  style="Muted.TLabel").pack(side="right", padx=8)

        columns = ("disk", "model", "size", "pi", "safety")
        tree_box = ttk.Frame(frame)
        self.tree = ttk.Treeview(tree_box, columns=columns, show="headings", height=6, selectmode="extended")
        for col, label, width in [
            ("disk", "Windows disk", 110), ("model", "Model", 330),
            ("size", "Capacity", 110), ("pi", "Assign to", 130), ("safety", "Safety", 160)
        ]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=60, anchor="w", stretch=True)
        self._pack_tree(self.tree, tree_box, pady=8)

        assign_row = ttk.Frame(frame)
        assign_row.pack(fill="x")
        ttk.Label(assign_row, text="Assign selected drive to:").pack(side="left")
        self.assign_target = tk.StringVar(value=self.device_names[0])
        self.assign_combo = ttk.Combobox(assign_row, textvariable=self.assign_target,
                                         values=self.device_names, state="readonly", width=12)
        self.assign_combo.pack(side="left", padx=8)
        ttk.Button(assign_row, text="Assign", command=self.assign_selected).pack(side="left")
        ttk.Button(assign_row, text="Eject selected", command=self.eject_selected).pack(side="left", padx=(16, 0))
        ttk.Button(assign_row, text="Flash selected", command=self.flash_selected, style="Danger.TButton").pack(side="right")
        ttk.Button(assign_row, text="Flash all assigned", command=self.flash_all, style="Danger.TButton").pack(side="right", padx=8)

        ttk.Label(frame, text="Flashing erases the selected USB drive. Use Raspberry Pi Imager 2.x and a current Raspberry Pi OS Lite image.",
                  style="Warn.TLabel", wraplength=900).pack(anchor="w", pady=(10, 0))

    def _build_remote_tab(self):
        frame = self.remote_tab.body
        ttk.Label(frame, text="Configure already-booted Raspberry Pis over Ethernet",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Set the DHCP-reserved IP addresses (PI_IPS) in the .env file. The Ansible inventory is generated from it. "
                             "Install Ansible in WSL Ubuntu and make the SSH key available inside WSL.",
                  wraplength=900).pack(anchor="w", pady=8)

        self.remote_checks = {}
        self.remote_range = RangeSelect()
        pick = ttk.Frame(frame)
        pick.pack(fill="x")
        ttk.Button(pick, text="All", width=6,
                   command=lambda: self.remote_range.set_all(True)).pack(side="left")
        ttk.Button(pick, text="None", width=6,
                   command=lambda: self.remote_range.set_all(False)).pack(side="left", padx=4)
        ttk.Label(pick, text="Shift-click a Pi to tick or untick every Pi between it and the previous click.",
                  style="Muted.TLabel").pack(side="left", padx=10)
        self.remote_grid = ttk.Frame(frame)
        self.remote_grid.pack(anchor="w", pady=8)
        self._rebuild_remote_checks()

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=8)
        ttk.Button(buttons, text="Open .env",
                   command=lambda: self.open_file(ROOT / ".env")).pack(side="left")
        ttk.Button(buttons, text="Reboot selected", command=self.reboot_selected,
                   style="Danger.TButton").pack(side="left", padx=8)
        ttk.Button(buttons, text="Configure selected",
                   command=self.configure_selected).pack(side="right")
        ttk.Button(buttons, text="Configure all",
                   command=self.configure_all, style="Accent.TButton").pack(side="right", padx=8)

        ttk.Label(frame, text="Remote configuration is intentionally separate from USB flashing. "
                             "It does not erase storage or reinstall the OS.",
                  style="Ok.TLabel").pack(anchor="w", pady=8)

    # ------------------------------------------------------------------
    # SSH test tab
    # ------------------------------------------------------------------
    def _build_ssh_tab(self):
        frame = self.ssh_tab.body
        ttk.Label(frame, text="Test SSH connections to the Pis",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Port 22 is checked from Windows. The login test runs ssh inside WSL with your "
                              "private key, the same way Ansible connects, and reports hostname, cloud-init "
                              "status and whether the Pi has internet.",
                  wraplength=900).pack(anchor="w", pady=8)

        columns = ("pi", "ip", "found", "port", "login", "info")
        ssh_box = ttk.Frame(frame)
        self.ssh_tree = ttk.Treeview(ssh_box, columns=columns, show="headings", height=5,
                                     selectmode="extended")
        for col, label, width in [("pi", "Pi", 70), ("ip", "IP (.env)", 120), ("found", "Found on network", 130),
                                  ("port", "Port 22", 80), ("login", "SSH login", 130), ("info", "Details", 420)]:
            self.ssh_tree.heading(col, text=label)
            self.ssh_tree.column(col, width=width, minwidth=50, anchor="w", stretch=True)
        self._pack_tree(self.ssh_tree, ssh_box, pady=8)

        row = ttk.Frame(frame)
        row.pack(fill="x")
        ttk.Button(row, text="Test all", command=self.ssh_test_all, style="Accent.TButton").pack(side="left")
        ttk.Button(row, text="Test selected", command=self.ssh_test_selected).pack(side="left", padx=8)
        ttk.Button(row, text="Find IPs", command=self.find_ips).pack(side="left")
        ttk.Button(row, text="Save found IPs to .env", command=self.save_found_ips).pack(side="left", padx=8)
        ttk.Button(row, text="Forget host key (selected)", command=self.forget_selected_keys).pack(side="right")
        ttk.Button(row, text="Add existing Pi...", command=self.open_adopt).pack(side="right", padx=8)
        row2 = ttk.Frame(frame)
        row2.pack(fill="x", pady=(8, 0))
        ttk.Button(row2, text="Open terminal (selected)", command=self.open_terminals).pack(side="left")

        self.trust_new = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame, text="Trust unknown host keys on first connection (stores them for Ansible)",
                        variable=self.trust_new).pack(anchor="w", pady=(10, 0))
        ttk.Label(frame, text="Find IPs looks up <name>.mshome.net, the names Windows Internet Connection "
                              "Sharing registers for devices on the shared adapter. A Pi that was re-flashed "
                              "has a new host key: use Forget host key before testing it again.",
                  style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(8, 0))
        self._rebuild_ssh_tree()

    def open_adopt(self):
        AdoptDialog(self, ENV_PATH)

    def _ip_for(self, name):
        try:
            return self.settings.ips[self.device_names.index(name)]
        except (ValueError, IndexError):
            return ""

    def _rebuild_ssh_tree(self):
        for item in self.ssh_tree.get_children():
            self.ssh_tree.delete(item)
        for name in self.device_names:
            self.ssh_tree.insert("", "end", iid=name,
                                 values=(name, self._ip_for(name) or "-",
                                         self.found_ips.get(name, ""), "", "", ""))

    def _ssh_targets(self, selected_only):
        names = list(self.ssh_tree.selection()) if selected_only else list(self.device_names)
        return [n for n in names if n in self.device_names]

    def ssh_test_all(self):
        self._start_ssh_tests(self._ssh_targets(False))

    def ssh_test_selected(self):
        names = self._ssh_targets(True)
        if not names:
            messagebox.showinfo("Select a Pi", "Select one or more rows first.")
            return
        self._start_ssh_tests(names)

    def _start_ssh_tests(self, names):
        s = self.settings
        trust = bool(self.trust_new.get())
        started = 0
        for name in names:
            ip = self._ip_for(name)
            if not ip:
                self.ssh_tree.set(name, "port", "-")
                self.ssh_tree.set(name, "login", "No IP")
                self.ssh_tree.set(name, "info", "Set PI_IPS in .env (or use Find IPs) first.")
                continue
            self.ssh_tree.set(name, "port", "testing...")
            self.ssh_tree.set(name, "login", "")
            self.ssh_tree.set(name, "info", "")
            threading.Thread(target=self._ssh_worker,
                             args=(name, ip, s.username, s.ssh_private_key_path, s.wsl_distro, trust),
                             daemon=True).start()
            started += 1
        if started:
            self.status.set(f"Testing SSH on {started} Pi(s)...")

    def _ssh_worker(self, name, ip, username, key, distro, trust):
        if not ssh_test.check_port(ip):
            self.events.put(("ssh", (name, ip, "closed", "-",
                                     "Port 22 not reachable: Pi off, wrong IP, or SSH not running.")))
            return
        ok, status, info = ssh_test.ssh_login(ip, username, key, distro, trust)
        self.events.put(("ssh", (name, ip, "open", status, info)))

    def find_ips(self):
        names = list(self.device_names)
        self.status.set("Looking up Pi names on the network...")
        for name in names:
            threading.Thread(target=lambda n=name: self.events.put(("found", (n, ssh_test.resolve_name(n)))),
                             daemon=True).start()

    def save_found_ips(self):
        base = load_settings(ENV_PATH, with_temp=False)
        known = dict(zip(base.device_names, base.ips))
        ips, missing = [], []
        for name in base.device_names:
            ip = self.found_ips.get(name) or known.get(name)
            if ip:
                ips.append(ip)
            else:
                missing.append(name)
        if missing:
            messagebox.showwarning("Missing addresses",
                                   "No address known for: " + ", ".join(missing) +
                                   "\n\nPower those Pis on, wait a few minutes, then click Find IPs again.")
            return
        try:
            update_env_file(ENV_PATH, {"PI_IPS": ",".join(ips)})
            self.log_message("Saved PI_IPS to .env: " + ",".join(ips))
        except Exception as exc:
            messagebox.showerror("Could not save .env", str(exc))

    def forget_selected_keys(self):
        names = self._ssh_targets(True)
        if not names:
            messagebox.showinfo("Select a Pi", "Select one or more rows first.")
            return
        distro = self.settings.wsl_distro
        for name in names:
            ip = self._ip_for(name)
            if not ip:
                continue
            threading.Thread(
                target=lambda n=name, i=ip: self.events.put(
                    ("log", f"{n} ({i}): " + ("host key forgotten" if (r := ssh_test.forget_host_key(i, distro))[0]
                                              else f"could not forget host key: {r[1]}"))),
                daemon=True).start()

    def open_terminals(self):
        names = self._ssh_targets(True)
        if not names:
            messagebox.showinfo("Select a Pi", "Select one or more rows first.")
            return
        if len(names) > 4 and not messagebox.askyesno(
                "Many windows", f"This opens {len(names)} terminal windows. Continue?"):
            return
        s = self.settings
        trust = bool(self.trust_new.get())
        for name in names:
            ip = self._ip_for(name)
            if not ip:
                self.log_message(f"{name}: no IP, cannot open a terminal.")
                continue
            try:
                ssh_test.open_terminal(ip, s.username, s.ssh_private_key_path, s.wsl_distro, trust)
                self.log_message(f"Opened a terminal to {name} ({ip}).")
            except (OSError, ValueError) as exc:
                self.log_message(f"{name}: could not open a terminal: {exc}")

    # ------------------------------------------------------------------
    # Network and hostname tab
    # ------------------------------------------------------------------
    def _build_net_tab(self):
        frame = self.net_tab.body
        ttk.Label(frame, text="Change hostname or IP address of running Pis",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Select one Pi, fill in the values and apply. The change is made over SSH "
                              "(through WSL) and the new value is saved to .env afterwards. Pick a static "
                              "address that is in the same subnet as the Pi and not used by another device.",
                  wraplength=900).pack(anchor="w", pady=8)

        self.net_tree = ttk.Treeview(frame, columns=("pi", "ip", "result"), show="headings",
                                     height=6, selectmode="browse")
        for col, label, width in [("pi", "Pi", 100), ("ip", "Current IP (.env)", 150), ("result", "Last result", 560)]:
            self.net_tree.heading(col, text=label)
            self.net_tree.column(col, width=width, anchor="w")
        self.net_tree.pack(fill="x", pady=8)
        self.net_tree.bind("<<TreeviewSelect>>", self._net_selected)

        self.net_hostname = tk.StringVar()
        self.net_ip = tk.StringVar()
        self.net_prefix = tk.StringVar(value=str(self.settings.prefix_len))
        self.net_gateway = tk.StringVar(value=self.settings.gateway)
        self.net_dns = tk.StringVar(value=self.settings.dns)
        form = ttk.Frame(frame)
        form.pack(fill="x", pady=8)
        for r, (label, var) in enumerate([("New hostname:", self.net_hostname),
                                          ("Static IP address:", self.net_ip),
                                          ("Prefix length:", self.net_prefix),
                                          ("Gateway:", self.net_gateway),
                                          ("DNS servers:", self.net_dns)]):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Entry(form, textvariable=var, width=34).grid(row=r, column=1, sticky="w", padx=8)

        row = ttk.Frame(frame)
        row.pack(fill="x", pady=8)
        ttk.Button(row, text="Apply hostname", command=self.net_apply_hostname).pack(side="left")
        ttk.Button(row, text="Apply static IP", command=self.net_apply_static).pack(side="left", padx=8)
        ttk.Button(row, text="Back to DHCP", command=self.net_apply_dhcp).pack(side="left")
        ttk.Label(frame, text="After a static IP change the Pi reconnects on the new address within a few "
                              "seconds. If the new address is wrong or already in use, the Pi may become "
                              "unreachable over the network. Try one Pi first.",
                  foreground="#9a4b00", wraplength=900).pack(anchor="w", pady=(8, 0))
        self._rebuild_net_tree()

    def _rebuild_net_tree(self):
        for item in self.net_tree.get_children():
            self.net_tree.delete(item)
        for name in self.device_names:
            self.net_tree.insert("", "end", iid=name, values=(name, self._ip_for(name) or "-", ""))

    def _net_set(self, name, text):
        if self.net_tree.exists(name):
            self.net_tree.set(name, "result", text)

    def _net_selected(self, _event=None):
        sel = self.net_tree.selection()
        if sel:
            self.net_hostname.set(sel[0])
            self.net_ip.set(self._ip_for(sel[0]))

    def _net_target(self):
        sel = self.net_tree.selection()
        if len(sel) != 1:
            messagebox.showinfo("Select a Pi", "Select exactly one Pi first.")
            return None
        ip = self._ip_for(sel[0])
        if not ip:
            messagebox.showinfo("No IP", "This Pi has no IP in PI_IPS yet. Use Find IPs on the SSH test tab first.")
            return None
        return sel[0], ip

    def net_apply_hostname(self):
        target = self._net_target()
        if not target:
            return
        name, ip = target
        try:
            new = netconfig.validate_hostname(self.net_hostname.get())
        except ValueError as exc:
            messagebox.showerror("Invalid hostname", str(exc))
            return
        if new == name:
            messagebox.showinfo("No change", "The new hostname is the same as the current one.")
            return
        if new in self.device_names:
            messagebox.showerror("Duplicate", f"Another Pi is already called {new}.")
            return
        if not messagebox.askyesno("Change hostname", f"Rename {name} ({ip}) to {new}?"):
            return
        s = self.settings
        self._net_set(name, "working...")
        threading.Thread(target=lambda: self.events.put(
            ("net", (name, "hostname", *netconfig.set_hostname(
                ip, s.username, s.ssh_private_key_path, s.wsl_distro, new), new))),
            daemon=True).start()

    def net_apply_static(self):
        target = self._net_target()
        if not target:
            return
        name, ip = target
        try:
            new_ip, prefix, gw, dns = netconfig.validate_static(
                self.net_ip.get(), self.net_prefix.get(), self.net_gateway.get(), self.net_dns.get())
        except ValueError as exc:
            messagebox.showerror("Invalid network settings", str(exc))
            return
        if new_ip == ip:
            if not messagebox.askyesno("Same address",
                                       "That is the current address. Switch the Pi from DHCP to this "
                                       "static address anyway?"):
                return
        elif not messagebox.askyesno("Set static IP",
                                     f"Change {name} from {ip} to {new_ip}/{prefix} (gateway {gw})?"):
            return
        s = self.settings
        self._net_set(name, "working...")
        threading.Thread(target=self._net_static_worker,
                         args=(name, ip, new_ip, prefix, gw, ", ".join(dns),
                               s.username, s.ssh_private_key_path, s.wsl_distro),
                         daemon=True).start()

    def _net_static_worker(self, name, ip, new_ip, prefix, gw, dns, username, key, distro):
        ok, msg = netconfig.set_static_ip(ip, username, key, distro, new_ip, prefix, gw, dns)
        if not ok:
            self.events.put(("net", (name, "ip", False, msg, None)))
            return
        self.events.put(("status", f"{name}: waiting for {new_ip} ..."))
        if not netconfig.wait_for_port(new_ip, 60):
            self.events.put(("net", (name, "ip", False,
                                     f"Applied, but {new_ip} did not answer within 60 seconds.", None)))
            return
        _ok, status, info = ssh_test.ssh_login(new_ip, username, key, distro, True)
        self.events.put(("net", (name, "ip", True, f"Now on {new_ip}. SSH login: {status}. {info}", new_ip)))

    def net_apply_dhcp(self):
        target = self._net_target()
        if not target:
            return
        name, ip = target
        if not messagebox.askyesno("Back to DHCP", f"Switch {name} ({ip}) back to DHCP?"):
            return
        s = self.settings
        self._net_set(name, "working...")
        threading.Thread(target=lambda: self.events.put(
            ("net", (name, "dhcp", *netconfig.use_dhcp(
                ip, s.username, s.ssh_private_key_path, s.wsl_distro), None))),
            daemon=True).start()

    def _net_save(self, name, what, new):
        try:
            base = load_settings(ENV_PATH, with_temp=False)
            base_names = base.device_names
            if name not in base_names:
                self.log_message(f"{name} is a temporary Pi, so the change was not saved to .env.")
                return
            if what == "hostname":
                names = list(base_names)
                names[names.index(name)] = new
                update_env_file(ENV_PATH, {"PI_HOSTNAMES": ",".join(names)})
            elif what == "ip":
                ips = list(base.ips)
                if len(ips) != len(base_names):
                    raise ValueError("PI_IPS does not list every Pi. Update it by hand.")
                ips[base_names.index(name)] = new
                update_env_file(ENV_PATH, {"PI_IPS": ",".join(ips)})
        except Exception as exc:
            self.log_message(f"Could not save the change to .env: {exc}")

    # ------------------------------------------------------------------
    # Settings (.env) tab
    # ------------------------------------------------------------------
    def _build_settings_tab(self):
        frame = self.settings_tab.body
        ttk.Label(frame, text="Settings stored in the .env file",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text=f"File: {ENV_PATH}. Changes take effect for the other tabs as soon as you save.",
                  style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(2, 10))

        self.env_vars = {}
        info = {}
        for key, label, help_text in ENV_FIELDS:
            var = tk.StringVar(value="")
            var.trace_add("write", self._mark_env_dirty)
            self.env_vars[key] = var
            info[key] = (label, help_text)
        placed = {k for _title, keys in ENV_SECTIONS for k in keys}
        sections = list(ENV_SECTIONS)
        leftovers = [k for k in self.env_vars if k not in placed]
        if leftovers:
            sections.append(("Other", leftovers))

        for title, keys in sections:
            box = ttk.LabelFrame(frame, text=title, padding=10)
            box.pack(fill="x", pady=(8, 0))
            box.columnconfigure(1, weight=1)
            row = 0
            for key in keys:
                label, help_text = info[key]
                var = self.env_vars[key]
                ttk.Label(box, text=label + ":").grid(row=row, column=0, sticky="nw", pady=(6, 0))
                if key == "PI_IPS":
                    self.ip_fields = IpFields(box, self.env_vars)
                    self.ip_fields.frame.grid(row=row, column=1, sticky="w", padx=8, pady=(4, 0))
                    ttk.Button(box, text="Fill from Find IPs", command=self.fill_ips_from_found).grid(
                        row=row, column=2, sticky="n", pady=(4, 0))
                    ttk.Label(box, text="One field per Pi, in order. Leave all empty until the Pis have "
                                        "booted, then use Find IPs on the SSH test tab.",
                              style="Muted.TLabel").grid(row=row + 1, column=1, sticky="w", padx=8)
                    row += 2
                    continue
                short = key in ENV_SHORT
                cell = ttk.Frame(box)
                cell.grid(row=row, column=1, sticky="ew", padx=8, pady=(6, 0))
                entry = ttk.Entry(cell, textvariable=var, width=18 if short else 20)
                if short:
                    entry.pack(side="left")
                    ttk.Label(cell, text=help_text, style="Muted.TLabel").pack(side="left", padx=10)
                else:
                    entry.pack(fill="x")
                    ttk.Label(box, text=help_text, style="Muted.TLabel").grid(
                        row=row + 1, column=1, sticky="w", padx=8)
                if key == "IMAGE_PATH":
                    ttk.Button(box, text="Browse...", command=self._browse_image_env).grid(row=row, column=2, pady=(6, 0))
                elif key == "IMAGER_PATH":
                    ttk.Button(box, text="Browse...", command=self._browse_imager_env).grid(row=row, column=2, pady=(6, 0))
                elif key == "SSH_PUBLIC_KEY":
                    ttk.Button(box, text="Load from WSL", command=self.load_pubkey_from_wsl).grid(row=row, column=2, pady=(6, 0))
                row += 1 if short else 2

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(14, 4))
        ttk.Button(buttons, text="Save", command=self.save_env_form, style="Accent.TButton").pack(side="left")
        ttk.Button(buttons, text="Reload from file", command=self._load_env_form).pack(side="left", padx=8)
        ttk.Button(buttons, text="Restore defaults", command=self.restore_env_defaults).pack(side="left")
        ttk.Button(buttons, text="Open in editor", command=lambda: self.open_file(ENV_PATH)).pack(side="right")
        self.env_note = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.env_note, wraplength=900).pack(anchor="w", pady=(6, 0))
        self._load_env_form()
        self.ip_fields.rebuild()

    def _mark_env_dirty(self, *_):
        if not self._env_loading:
            self.env_dirty = True
            self.env_note.set("Unsaved changes. Click Save to write them to .env.")

    def _load_env_form(self):
        values = dict(ENV_DEFAULTS)
        values.update(load_env(ENV_PATH))
        self._env_loading = True
        try:
            for key, var in self.env_vars.items():
                var.set(values.get(key, ""))
        finally:
            self._env_loading = False
        self.env_dirty = False
        self.env_note.set("")

    def restore_env_defaults(self):
        if not messagebox.askyesno("Restore defaults",
                                   "Fill the form with default values? Nothing is written until you click Save."):
            return
        self._env_loading = True
        try:
            for key, var in self.env_vars.items():
                var.set(ENV_DEFAULTS.get(key, ""))
        finally:
            self._env_loading = False
        self.env_dirty = True
        self.env_note.set("Defaults loaded. Click Save to write them to .env.")

    def save_env_form(self):
        values = {key: var.get().strip() for key, var in self.env_vars.items()}
        ip_problems = self.ip_fields.problems()
        if ip_problems:
            messagebox.showerror("Cannot save", "\n".join(ip_problems))
            return
        errors, warnings = validate_values(values)
        if errors:
            messagebox.showerror("Cannot save", "\n".join(errors))
            return
        try:
            update_env_file(ENV_PATH, values)
        except Exception as exc:
            messagebox.showerror("Could not save .env", str(exc))
            return
        self.env_dirty = False
        self.env_note.set("Saved to .env." + ("  Note: " + " ".join(warnings) if warnings else ""))
        self.log_message("Settings saved to .env")

    def fill_ips_from_found(self):
        if not self.found_ips:
            self.env_note.set("No addresses found yet. Use Find IPs on the SSH test tab first.")
            return
        count = self.ip_fields.fill(self.found_ips)
        self.env_note.set(f"Filled {count} address(es) from Find IPs. Click Save to keep them.")

    def _browse_image_env(self):
        path = filedialog.askopenfilename(
            title="Select Raspberry Pi OS Lite image",
            filetypes=[("Raspberry Pi images", "*.img *.img.xz *.zip *.xz"), ("All files", "*.*")])
        if path:
            self.env_vars["IMAGE_PATH"].set(path)

    def _browse_imager_env(self):
        path = filedialog.askopenfilename(title="Select rpi-imager executable",
                                          filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if path:
            self.env_vars["IMAGER_PATH"].set(path)

    def load_pubkey_from_wsl(self):
        key_path = self.env_vars["SSH_PRIVATE_KEY_PATH"].get().strip() or "~/.ssh/pi_manager"
        distro = self.env_vars["WSL_DISTRO"].get().strip()
        self.env_note.set("Reading the public key from WSL...")
        threading.Thread(
            target=lambda: self.events.put(("pubkey", ssh_test.read_public_key(key_path, distro))),
            daemon=True).start()

    def choose_image(self):
        path = filedialog.askopenfilename(
            title="Select Raspberry Pi OS Lite image",
            filetypes=[("Raspberry Pi images", "*.img *.img.xz *.zip *.xz"), ("All files", "*.*")]
        )
        if path:
            self.image_path.set(path)

    def _rebuild_remote_checks(self):
        previous = {name: var.get() for name, var in self.remote_checks.items()}
        for widget in self.remote_grid.winfo_children():
            widget.destroy()
        self.remote_checks = {}
        self.remote_range.clear()
        for i, name in enumerate(self.device_names):
            var = tk.BooleanVar(value=previous.get(name, True))
            self.remote_checks[name] = var
            check = ttk.Checkbutton(self.remote_grid, text=name, variable=var)
            check.grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 30), pady=5)
            self.remote_range.add(check, var)

    def _render_tree(self, keep=()):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for disk in self.disks:
            safety = f"BLOCKED: {disk['blocked_reason']}" if disk["blocked"] else "Eligible (review carefully)"
            self.tree.insert("", "end", iid=str(disk["number"]),
                             values=(f"PhysicalDrive{disk['number']}",
                                     disk["model"], disk["size_label"],
                                     disk.get("assigned", ""), safety),
                             tags=(("bad",) if disk["blocked"] else ("good",)))
        keep = [i for i in keep if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)

    def _apply_disks(self, disks, announce=False):
        old_by_key = {disk_key(d): d for d in self.disks}
        new_by_key = {disk_key(d): d for d in disks}
        old_number_key = {str(d["number"]): disk_key(d) for d in self.disks}
        selected = [i for i in self.tree.selection()
                    if old_number_key.get(i) == next(
                        (disk_key(d) for d in disks if str(d["number"]) == i), None)]
        if announce:
            for key, d in new_by_key.items():
                if key not in old_by_key:
                    self.log_message(f"USB drive connected: PhysicalDrive{d['number']} "
                                     f"{d['model']} {d['size_label']}")
            for key, d in old_by_key.items():
                if key not in new_by_key:
                    self.log_message(f"USB drive removed: PhysicalDrive{d['number']} {d['model']}")
        for d in disks:
            d["assigned"] = self.assignments.get(disk_key(d), "")
        self.disks = disks
        self._disk_sig = tuple(sorted((disk_key(d), d["number"], d["blocked"]) for d in disks))
        self._render_tree(keep=selected)
        self.status.set(f"Detected {len(self.disks)} USB disk(s)")

    def refresh_disks(self):
        try:
            self._apply_disks(detect_usb_disks(), announce=bool(self.disks))
        except Exception as exc:
            messagebox.showerror("USB detection failed", str(exc))
            self.status.set("USB detection failed")

    def _poll_usb(self):
        if not self.flashing and not self._scanning:
            self._scanning = True
            threading.Thread(target=self._scan_worker, daemon=True).start()
        self.after(4000, self._poll_usb)

    def _scan_worker(self):
        try:
            self.events.put(("disks", detect_usb_disks()))
        except Exception as exc:
            self.events.put(("scanerr", str(exc)))
        finally:
            self._scanning = False

    def _env_stamp(self):
        try:
            st = ENV_PATH.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _poll_env(self):
        stamp = self._env_stamp()
        if stamp != self._env_stamp_value and not self.flashing:
            self._env_stamp_value = stamp
            try:
                self._apply_settings(load_settings(ENV_PATH))
            except Exception as exc:
                self.log_message(f"Could not reload .env: {exc}")
        self.after(2000, self._poll_env)

    def _apply_settings(self, new):
        old = self.settings
        self.settings = new
        changes = []
        names = list(new.device_names)
        if names != self.device_names:
            self.device_names = names
            self.assign_combo.configure(values=names)
            if self.assign_target.get() not in names:
                self.assign_target.set(names[0])
            self.assignments = {k: v for k, v in self.assignments.items() if v in names}
            for d in self.disks:
                if d.get("assigned") not in names:
                    d["assigned"] = ""
            self._render_tree(keep=self.tree.selection())
            self._rebuild_remote_checks()
            self.tools.rebuild_targets()
            self.esp.rebuild_targets()
            self.monitor.rebuild()
            self.header_text.set(self._header_label())
            changes.append(f"{len(names)} Pis ({names[0]} to {names[-1]})")
        for label, var, new_val, old_val in (
                ("username", self.username, new.username, old.username),
                ("SSH key", self.ssh_public_key, new.ssh_public_key, old.ssh_public_key),
                ("image path", self.image_path, new.image_path, old.image_path)):
            if new_val != old_val:
                var.set(new_val)
                changes.append(label)
        if new.imager_path != old.imager_path:
            self.imager_path.set(new.imager_path or find_imager() or "")
            changes.append("Imager path")
        if new.ips != old.ips:
            changes.append("PI_IPS")
        if new.wsl_distro != old.wsl_distro:
            changes.append("WSL_DISTRO")
        if names != getattr(self, "_ssh_names", None) or new.ips != old.ips:
            self._ssh_names = list(names)
            self._rebuild_ssh_tree()
            self._rebuild_net_tree()
        if (new.gateway, new.dns, new.prefix_len) != (old.gateway, old.dns, old.prefix_len):
            self.net_gateway.set(new.gateway)
            self.net_dns.set(new.dns)
            self.net_prefix.set(str(new.prefix_len))
        if self.env_dirty:
            self.log_message("(.env changed on disk; your unsaved edits on the Settings tab were kept)")
        else:
            self._load_env_form()
        if changes:
            self.log_message("Reloaded .env: " + ", ".join(changes))
        if new.ips and len(new.ips) != new.count:
            self.log_message(f"WARNING: PI_IPS has {len(new.ips)} address(es) but PI_COUNT is {new.count}.")
        if new.timezone != old.timezone:
            self.tools.timezone.set(new.timezone)
            changes.append("time zone")

    def assign_selected(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Select one drive", "Select exactly one USB drive first.")
            return
        disk_id = selected[0]
        target = self.assign_target.get()
        if any(d["assigned"] == target and d["number"] != int(disk_id) for d in self.disks):
            messagebox.showwarning("Already assigned", f"{target} already has a USB drive assigned.")
            return
        self.assignments = {k: v for k, v in self.assignments.items() if v != target}
        for disk in self.disks:
            if disk["number"] == int(disk_id):
                disk["assigned"] = target
                self.assignments[disk_key(disk)] = target
        self.tree.set(disk_id, "pi", target)

    def _validate_flash_settings(self):
        image = Path(self.image_path.get())
        if not image.is_file():
            raise ValueError("Select an existing Raspberry Pi OS image file first.")
        if not self.username.get().strip():
            raise ValueError("Enter a Linux username.")
        key = self.ssh_public_key.get().strip()
        if not key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")):
            raise ValueError("Paste a valid SSH public key (the contents of your .pub file).")
        imager = find_imager(self.imager_path.get().strip() or None)
        if not imager:
            raise ValueError("Raspberry Pi Imager was not found. Install it or set its executable path.")
        return image, key, imager

    def _flash(self, disk_list):
        try:
            if not is_admin():
                raise ValueError("Restart this app from a PowerShell opened with "
                                 "'Run as administrator'. Imager cannot write to disks otherwise.")
            image, key, imager = self._validate_flash_settings()
            if not disk_list:
                raise ValueError("No assigned drives to flash.")
            for disk in disk_list:
                if disk["blocked"]:
                    raise ValueError(f"Disk {disk['number']} is blocked because Windows marks it as a system/boot disk.")
                if not disk.get("assigned"):
                    raise ValueError(f"Disk {disk['number']} has no Raspberry Pi assignment.")
            summary = "\n".join(
                f"PhysicalDrive{d['number']} -> {d['assigned']} ({d['size_label']})"
                for d in disk_list
            )
            answer = messagebox.askyesno(
                "ERASE USB DRIVES?",
                "Raspberry Pi Imager will erase every selected drive.\n\n"
                + summary + "\n\nContinue?"
            )
            if not answer:
                return
            phrase = tk.simpledialog.askstring("Final confirmation",
                "Type ERASE to start writing to the listed USB drives:")
            if phrase != "ERASE":
                messagebox.showwarning("Cancelled", "Confirmation did not match. Nothing was flashed.")
                return
            username = self.username.get().strip()
            self.flashing = True
            threading.Thread(target=self._flash_worker,
                             args=(disk_list, image, key, username, imager), daemon=True).start()
        except Exception as exc:
            messagebox.showerror("Cannot start flashing", str(exc))

    def _flash_worker(self, disk_list, image, key, username, imager):
        results = []
        for disk in disk_list:
            name = disk["assigned"]
            try:
                ensure_profile(PROFILE_PATH)
                userdata = write_cloud_init(GENERATED / f"{name}-user-data",
                                            hostname=name, username=username,
                                            ssh_public_key=key,
                                            packages=load_lists(PROFILE_PATH)["packages"] or None,
                                            timezone=self.settings.timezone)
                self.events.put(("status", f"Flashing {name} on PhysicalDrive{disk['number']}..."))
                flash_image(imager, image, disk["number"], userdata,
                            log_path=LOG_DIR / f"flash-{name}.log")
                self.events.put(("log", f"SUCCESS: {name} flashed and verified."))
                results.append(f"OK: {name}")
            except Exception as exc:
                self.events.put(("log", f"FAILED: {name}: {exc}"))
                results.append(f"FAILED: {name}: {exc}")
        self.events.put(("status", "Flashing batch finished. Check logs for individual results."))
        self.events.put(("flashdone", None))
        self.events.put(("refresh", None))
        self.events.put(("popup", "\n".join(results)))

    def flash_selected(self):
        selected = self.tree.selection()
        disks = [d for d in self.disks if str(d["number"]) in selected]
        self._flash(disks)

    def flash_all(self):
        disks = [d for d in self.disks if d.get("assigned")]
        self._flash(disks)

    def eject_selected(self):
        """Safely remove the selected USB drives: flush writes and ask Windows to eject them."""
        if self.flashing:
            messagebox.showinfo("Busy", "Wait until flashing has finished.")
            return
        selected = self.tree.selection()
        disks = [d for d in self.disks if str(d["number"]) in selected]
        if not disks:
            messagebox.showinfo("Select a drive", "Select one or more drives to eject first.")
            return
        system = [d for d in disks if d["blocked_reason"].startswith("Windows")]
        if system:
            messagebox.showerror("Not allowed", "PhysicalDrive" + ", PhysicalDrive".join(
                str(d["number"]) for d in system) + " is a Windows system/boot disk and cannot be ejected here.")
            return
        summary = "\n".join(f"PhysicalDrive{d['number']} - {d['model']} ({d['size_label']})" for d in disks)
        if not messagebox.askyesno("Eject drives", "Safely remove these drives?\n\n" + summary):
            return
        threading.Thread(target=self._eject_worker, args=([d["number"] for d in disks],), daemon=True).start()

    def _eject_worker(self, numbers):
        self.events.put(("status", "Ejecting..."))
        results = []
        for number in numbers:
            ok, message = eject_disk(number)
            line = f"PhysicalDrive{number}: {message}"
            self.events.put(("log", ("EJECTED: " if ok else "EJECT FAILED: ") + line))
            results.append(line)
        self.events.put(("status", "Eject finished"))
        self.events.put(("refresh", None))
        self.events.put(("info", "\n".join(results)))

    def configure_selected(self):
        targets = [name for name, var in self.remote_checks.items() if var.get()]
        if not targets:
            messagebox.showinfo("No devices selected", "Select at least one device.")
            return
        self._run_ansible(targets)

    def reboot_selected(self):
        targets = [name for name, var in self.remote_checks.items() if var.get()]
        if not targets:
            messagebox.showinfo("No devices selected", "Select at least one device.")
            return
        self.run_playbook("reboot.yml", targets, {}, "Reboot")

    def configure_all(self):
        self._run_ansible(list(self.device_names))

    def _run_ansible(self, targets):
        self.run_playbook("site.yml", targets, {}, "Run the shared configuration")

    def run_playbook(self, playbook_name, targets, extra_vars, title):
        """Run one playbook from the remote folder on the given Pis through WSL."""
        playbook = ROOT / "remote" / playbook_name
        if not playbook.exists():
            messagebox.showerror("Missing file", f"remote/{playbook_name} is missing.")
            return False
        if not targets:
            messagebox.showinfo("No devices selected", "Select at least one device.")
            return False
        if self.ansible_running:
            messagebox.showinfo("Busy", "An Ansible run is already in progress. Wait for it to finish.")
            return False
        try:
            ensure_profile(PROFILE_PATH)
            write_inventory(load_settings(ENV_PATH), GENERATED / "inventory.ini")
        except Exception as exc:
            messagebox.showerror("Inventory error", str(exc))
            return False
        if not messagebox.askyesno(title, title + " on:\n\n" + "\n".join(targets) + "\n\nContinue?"):
            return False
        self.ansible_running = True
        threading.Thread(target=self._ansible_worker,
                         args=(playbook_name, targets, extra_vars), daemon=True).start()
        return True

    def _ansible_worker(self, playbook_name, targets, extra_vars):
        try:
            wsl_root = to_wsl_path(str(ROOT))
            profile_wsl = to_wsl_path(str(PROFILE_PATH))
            shell_cmd = build_command(wsl_root, playbook_name, targets, len(self.device_names),
                                      profile_wsl=profile_wsl, extra_vars=extra_vars)
            self.events.put(("status", f"Running {playbook_name} through WSL..."))
            distro = load_settings(ENV_PATH).wsl_distro
            wsl_cmd = ["wsl.exe"] + (["-d", distro] if distro else []) + ["bash", "-lc", shell_cmd]
            proc = subprocess.Popen(wsl_cmd,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace",
                                    creationflags=NO_WINDOW)
            with open(LOG_DIR / "ansible.log", "a", encoding="utf-8") as log:
                for line in proc.stdout:
                    log.write(line)
                    self.events.put(("log", line.rstrip()))
            code = proc.wait()
            self.events.put(("status", f"{playbook_name} finished with exit code {code}"))
        except Exception as exc:
            self.events.put(("log", f"Ansible error: {exc}"))
            self.events.put(("status", "Ansible failed"))
        finally:
            self.ansible_running = False

    def open_file(self, path):
        if path.exists():
            os.startfile(path)
        else:
            messagebox.showerror("File not found", str(path))

    def _drain_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "status":
                    self.status.set(value)
                elif kind == "log":
                    self.log_message(value)
                elif kind == "refresh":
                    self.refresh_disks()
                elif kind == "flashdone":
                    self.flashing = False
                elif kind == "disks":
                    sig = tuple(sorted((disk_key(d), d["number"], d["blocked"]) for d in value))
                    if not self.flashing and sig != self._disk_sig:
                        self._apply_disks(value, announce=True)
                    self._last_scan_err = ""
                elif kind == "ssh":
                    name, ip, port, login, info = value
                    if name in self.device_names:
                        self.ssh_tree.set(name, "port", port)
                        self.ssh_tree.set(name, "login", login)
                        self.ssh_tree.set(name, "info", info)
                        self.ssh_tree.item(name, tags=(("good",) if login == "OK" else ("bad",)))
                    self.log_message(f"SSH {name} ({ip}): {login if port == 'open' else 'port closed'}"
                                     + (f" - {info}" if info else ""))
                    self.status.set("SSH test finished")
                elif kind == "found":
                    name, ip = value
                    if ip:
                        self.found_ips[name] = ip
                    else:
                        self.found_ips.pop(name, None)
                    if name in self.device_names:
                        known = self._ip_for(name)
                        label = ip or "not found"
                        if ip and known and ip != known:
                            label += " (differs from .env)"
                        self.ssh_tree.set(name, "found", label)
                    self.status.set("Name lookup finished")
                elif kind == "net":
                    name, what, ok, msg, new = value
                    self._net_set(name, ("OK: " if ok else "FAILED: ") + msg)
                    self.log_message(f"Network {name} ({what}): {msg}")
                    if ok and new:
                        self._net_save(name, what, new)
                    elif ok and what == "dhcp":
                        self.log_message(f"{name} is on DHCP again. Use Find IPs on the SSH test tab "
                                         "in a minute, then Save found IPs to .env.")
                    self.status.set("Network change finished")
                elif kind == "pubkey":
                    ok, text = value
                    if ok:
                        self.env_vars["SSH_PUBLIC_KEY"].set(text)
                        self.env_note.set("Public key loaded from WSL. Click Save to keep it.")
                    else:
                        self.env_note.set("Could not read the key: " + text +
                                          "  (create it in WSL with: ssh-keygen -t ed25519 -f ~/.ssh/pi_manager)")
                elif kind == "metrics":
                    self.monitor.show_sample(*value)
                elif kind == "setupcheck":
                    self.help.show_checks(value)
                elif kind == "folders":
                    self.tools.show_folders(*value)
                elif kind == "scanerr":
                    if value != self._last_scan_err:
                        self._last_scan_err = value
                        self.log_message(f"USB scan failed: {value}")
                elif kind == "popup":
                    messagebox.showinfo("Flashing finished", value)
                elif kind == "info":
                    messagebox.showinfo("Eject drives", value)
        except queue.Empty:
            pass
        except Exception as exc:
            self.log_message(f"Event error: {type(exc).__name__}: {exc}")
        self.after(150, self._drain_events)

    def log_message(self, message):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


def ensure_admin():
    """Raspberry Pi Imager needs elevation to write to physical drives.
    Relaunch with a UAC prompt if needed. The new process uses pythonw.exe, so no
    console window opens. Errors are shown in a dialog and written to logs/crash.log."""
    if "--elevated" in sys.argv:
        return
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
    except Exception:
        return
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = str(pythonw if pythonw.is_file() else exe)
    script = str(Path(sys.argv[0]).resolve())
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", launcher, f'"{script}" --elevated', str(ROOT), 1)
    if result > 32:
        sys.exit(0)
    # Declined: continue. The status bar warns that flashing will fail.


def fix_tcl_env():
    """Point Tcl/Tk at the base Python install. The elevated process can lose
    this, which gives 'Can't find a usable init.tcl'."""
    import sys
    base = Path(sys.base_prefix) / "tcl"
    if not base.is_dir():
        return
    for var, prefix, marker in (("TCL_LIBRARY", "tcl8", "init.tcl"),
                                ("TK_LIBRARY", "tk8", "tk.tcl")):
        if os.environ.get(var):
            continue
        for folder in sorted(base.glob(prefix + "*")):
            if (folder / marker).is_file():
                os.environ[var] = str(folder)
                break


def run():
    import sys
    import traceback
    try:
        fix_tcl_env()
        # tk.simpledialog is a separate Tkinter submodule on some Python builds.
        from tkinter import simpledialog
        tk.simpledialog = simpledialog
        ProvisionerApp().mainloop()
    except Exception:
        text = traceback.format_exc()
        (LOG_DIR / "crash.log").write_text(text, encoding="utf-8")
        _show_fatal(text)
        sys.exit(1)


if __name__ == "__main__":
    ensure_admin()
    run()