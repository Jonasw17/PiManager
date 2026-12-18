from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from provisioning import ssh_test, netconfig, paths

APP_DIR = paths.DATA_DIR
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
        (APP_DIR / "logs").mkdir(parents=True, exist_ok=True)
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
from provisioning.usb import detect_usb_disks, eject_disk
from provisioning.widgets import RangeSelect, ScrollFrame
from provisioning.cloudinit import write_cloud_init
from provisioning.flasher import find_imager, flash_image
from provisioning.profile import ensure_profile, load_lists
from provisioning.remote import build_command, to_wsl_path
from provisioning.tools_tab import ToolsTab
from provisioning.esp_tab import EspTab
from provisioning.camera_page import CameraPage
from provisioning.ip_fields import IpFields
from provisioning.help_tab import HelpTab
from provisioning.monitor_tab import MonitorTab
from provisioning.adopt_dialog import AdoptDialog
from provisioning.devices_page import DevicesPage
from provisioning.detail_page import DetailPage
from provisioning.provision_page import ProvisionPage
from provisioning.activity_page import ActivityPage
from provisioning.ui import Sidebar, page_header, card, set_badge

REMOTE_DIR = paths.REMOTE_DIR    # the playbooks (inside the install folder when packaged)
CONFIG = paths.CONFIG_DIR
LOG_DIR = paths.LOG_DIR
paths.prepare_data_dir()
PROFILE_PATH = paths.PROFILE_PATH
UI_PATH = paths.UI_PATH
REACH_INTERVAL_MS = 30000
SSH_RECHECK_S = 300          # re-test the SSH login of a reachable Pi every 5 minutes


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


ENV_PATH = paths.ENV_PATH
GENERATED = paths.GENERATED_DIR


def disk_key(disk):
    """Stable identity for a drive. Disk numbers can be reused by Windows, so prefer the unique id."""
    return disk.get("uid") or f"{disk['number']}|{disk['model']}|{disk['size_bytes']}"


def short_power(sample):
    value = sample.get("throttled_value")
    if value is None:
        return ""
    if value == 0:
        return "OK"
    if value & 0x1 or value & 0x10000:
        return "Under-volt"
    if value & 0x4 or value & 0x40000:
        return "Throttled"
    return "Warning"


class ProvisionerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Raspberry Pi Provisioning Manager")
        width = min(1280, self.winfo_screenwidth() - 80)
        height = min(860, self.winfo_screenheight() - 120)
        self.geometry(f"{width}x{height}")
        self.minsize(min(900, width), min(560, height))
        self.events = queue.Queue()
        self.disks = []
        self.assignments = {}
        self.flashing = False
        self.ansible_running = False
        self._scanning = False
        self._ssh_busy = set()       # Pis with an SSH login test running
        self._disk_sig = None
        self._last_scan_err = ""
        self.found_ips = {}
        self._find_pending = 0
        self.env_dirty = False
        self._env_loading = False
        self.pi_info = {}            # name -> what the app knows about that Pi (status, metrics, ssh)
        self.log_lines = []
        self.scroll_frames = []
        self.pages = {}
        self.current_page = None
        self.sel = {}                # name -> BooleanVar: the shared Pi selection
        self.range = RangeSelect()
        self.selection_listeners = []
        self._sel_pending = False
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
        self.trust_new = tk.BooleanVar(value=True)
        self.status = tk.StringVar(
            value="Ready" if self.settings.env_found else "No .env file found: copy .env.example to .env")
        self.admin_text = tk.StringVar(value="")
        self.theme_mode = theme.load_choice(UI_PATH)
        self.colors = theme.colors(self.theme_mode)
        self.theme_button_text = tk.StringVar()
        self._make_selection()
        self._build()
        theme.apply_theme(self, self.theme_mode)
        self.bind_all("<MouseWheel>", self._on_wheel)
        self.refresh_disks()
        if not is_admin():
            self.admin_text.set("Not running as Administrator: flashing will fail")
        self.show_page("devices")
        if self.env_created:
            self.show_page("setup")
            self.status.set("First start: follow the setup check, then fill in Settings.")
            self.log_message("No .env found: created a default one at " + str(ENV_PATH))
        self.after(150, self._drain_events)
        self.after(2000, self._poll_env)
        self.after(4000, self._poll_usb)
        self.after(1200, self._check_wslconfig)
        self.after(800, self.help.start_checks)
        self.after(1000, self._poll_reach)

    # ------------------------------------------------------------------
    # Layout and navigation
    # ------------------------------------------------------------------
    def _build(self):
        self.sidebar = Sidebar(self, {"devices", "provision", "files", "esp", "camera", "monitor", "activity",
                                     "settings"})
        self.sidebar.pack(side="left", fill="y")
        main = ttk.Frame(self)
        main.pack(side="left", fill="both", expand=True)
        self.content = ttk.Frame(main)
        self.content.pack(fill="both", expand=True)
        footer = ttk.Frame(main, padding=(28, 6))
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        ttk.Label(footer, textvariable=self.admin_text, style="Warn.TLabel").pack(side="right")

        for key in ("devices", "detail", "provision", "files", "esp", "camera", "monitor", "activity", "settings",
                    "setup"):
            page = ScrollFrame(self.content, padding=(28, 24, 28, 24))
            self.pages[key] = page
            self.scroll_frames.append(page)

        # The activity page is built first so jobs started by other pages can be shown.
        self.activity = ActivityPage(self, self.pages["activity"].body)
        self.devices = DevicesPage(self, self.pages["devices"].body)
        self.detail = DetailPage(self, self.pages["detail"].body)
        self.provision = ProvisionPage(self, self.pages["provision"].body)
        self.tools = ToolsTab(self, self.pages["files"].body, PROFILE_PATH)
        self.esp = EspTab(self, self.pages["esp"].body)
        self.camera = CameraPage(self, self.pages["camera"].body)
        self.monitor = MonitorTab(self, self.pages["monitor"].body, LOG_DIR / "metrics")
        self._build_settings_page()
        self.help = HelpTab(self, self.pages["setup"].body, is_admin, str(REMOTE_DIR))

    def show_page(self, key):
        if key not in self.pages:
            return
        if self.current_page and self.current_page != key:
            self.pages[self.current_page].pack_forget()
        self.devices.show_dock(key == "devices")
        self.pages[key].pack(fill="both", expand=True)
        self.current_page = key
        self.sidebar.select("devices" if key == "detail" else key)
        if key == "detail":
            self.detail.refresh()
        elif key == "provision":
            self.provision.go(self.provision.step)

    def open_detail(self, name):
        self.detail.show(name)
        self.show_page("detail")

    def _on_wheel(self, event):
        """Scroll the page under the mouse. Lists and text boxes scroll themselves."""
        try:
            under = self.winfo_containing(event.x_root, event.y_root)
            if isinstance(under, (ttk.Treeview, tk.Text, ttk.Combobox, ttk.Spinbox)):
                return
            if under is not None and under.winfo_toplevel() is not self:
                return
            if under is not None and str(under).startswith(str(self.sidebar)):
                return
            page = self.pages.get(self.current_page)
            if page is not None:
                page.scroll(-1 if event.delta > 0 else 1)
        except Exception:
            pass

    def colored_trees(self):
        return [getattr(self, "tree", None), self.monitor.tree, self.help.tree, self.tools.folder_tree,
                self.activity.tree]

    def text_widgets(self):
        return [(self.activity.output, True), (self.detail.history, False),
                (self.tools.install_text, True), (self.tools.remove_text, True)]

    def retheme(self):
        self.devices.retheme()
        self.activity.retheme()
        self.monitor.retheme()
        set_badge(self.detail.badge, self.detail.badge.cget("text"), getattr(self.detail.badge, "kind", "unknown"))

    def _check_wslconfig(self):
        from provisioning import wslconfig
        wslconfig.offer(self, CONFIG)

    def toggle_theme(self):
        mode = "light" if self.theme_mode == "dark" else "dark"
        theme.save_choice(UI_PATH, mode)
        theme.apply_theme(self, mode)

    def _header_label(self):
        return f"{len(self.device_names)} x Raspberry Pi 4 · Raspberry Pi OS Lite"

    def open_logs(self):
        LOG_DIR.mkdir(exist_ok=True)
        os.startfile(LOG_DIR)

    # ------------------------------------------------------------------
    # Shared selection
    # ------------------------------------------------------------------
    def _make_selection(self):
        previous = {n: v.get() for n, v in self.sel.items()}
        self.sel = {}
        for name in self.device_names:
            var = tk.BooleanVar(value=previous.get(name, False))
            var.trace_add("write", lambda *_: self._selection_changed())
            self.sel[name] = var

    def selected_names(self):
        return [n for n in self.device_names if n in self.sel and self.sel[n].get()]

    def select_all(self, value):
        for var in self.sel.values():
            var.set(value)

    def _selection_changed(self):
        if self._sel_pending:
            return
        self._sel_pending = True
        self.after_idle(self._notify_selection)

    def _notify_selection(self):
        self._sel_pending = False
        if hasattr(self, "devices"):
            self.devices.refresh_selection()
        for listener in list(self.selection_listeners):
            try:
                listener()
            except tk.TclError:
                pass

    def _need_selection(self, names=None):
        names = list(names) if names else self.selected_names()
        if not names:
            messagebox.showinfo("No Pis selected", "Select one or more Pis first (tick their cards).")
        return names

    # ------------------------------------------------------------------
    # Pi status
    # ------------------------------------------------------------------
    def update_pi(self, name, **fields):
        self.pi_info.setdefault(name, {}).update(fields)
        self.devices.refresh(name)
        self.detail.refresh(name)

    def _poll_reach(self):
        """Check port 22 of every Pi in the background. A Pi whose port answers also gets an SSH login
        test (see _auto_ssh_test), because the card only shows Online when both work."""
        for name in list(self.device_names):
            ip = self._ip_for(name)
            if ip:
                threading.Thread(target=lambda n=name, i=ip: self.events.put(
                    ("reach", (n, i, ssh_test.check_port(i)))), daemon=True).start()
        self.after(REACH_INTERVAL_MS, self._poll_reach)

    def _auto_ssh_test(self, name, ip):
        """Test the SSH login in the background, without logging every result."""
        if name in self._ssh_busy:
            return
        s = self.settings
        self._ssh_busy.add(name)
        threading.Thread(target=self._ssh_worker,
                         args=(name, ip, s.username, s.ssh_private_key_path, s.wsl_distro,
                               bool(self.trust_new.get()), True),
                         daemon=True).start()

    def open_adopt(self):
        AdoptDialog(self, ENV_PATH)

    def _ip_for(self, name):
        try:
            return self.settings.ips[self.device_names.index(name)]
        except (ValueError, IndexError):
            return ""

    # ------------------------------------------------------------------
    # SSH tests, terminals and host keys
    # ------------------------------------------------------------------
    def ssh_test_selected(self):
        names = self._need_selection()
        if names:
            self._start_ssh_tests(names)

    def _start_ssh_tests(self, names):
        s = self.settings
        trust = bool(self.trust_new.get())
        started = 0
        for name in names:
            ip = self._ip_for(name)
            if not ip:
                self.update_pi(name, ssh_login="No IP", ssh_info="Set its IP in Settings or use Find Pis first.")
                continue
            self.update_pi(name, ssh_login="testing...", ssh_info="")
            self._ssh_busy.add(name)
            threading.Thread(target=self._ssh_worker,
                             args=(name, ip, s.username, s.ssh_private_key_path, s.wsl_distro, trust),
                             daemon=True).start()
            started += 1
        if started:
            self.status.set(f"Testing SSH on {started} Pi(s)...")

    def _ssh_worker(self, name, ip, username, key, distro, trust, auto=False):
        if not ssh_test.check_port(ip):
            self.events.put(("ssh", (name, ip, "closed", "Port closed",
                                     "Port 22 not reachable: Pi off, wrong IP, or SSH not running.", auto)))
            return
        ok, status, info = ssh_test.ssh_login(ip, username, key, distro, trust)
        self.events.put(("ssh", (name, ip, "open", status, info, auto)))

    def find_ips(self):
        names = list(self.device_names)
        self.status.set("Looking up Pi names on the network...")
        self._find_pending = len(names)
        for name in names:
            threading.Thread(target=lambda n=name: self.events.put(("found", (n, ssh_test.resolve_name(n)))),
                             daemon=True).start()

    def _found_finished(self):
        new = {n: ip for n, ip in self.found_ips.items() if n in self.device_names and ip != self._ip_for(n)}
        missing = [n for n in self.device_names if n not in self.found_ips]
        if new:
            text = (f"Found {len(new)} address(es) that are not in .env yet: "
                    + ", ".join(f"{n} {ip}" for n, ip in new.items()))
            if missing:
                text += f". Not found: {', '.join(missing)}."
            self.devices.show_found(text)
        else:
            self.devices.show_found("")
        self.log_message(f"Find Pis: {len(self.found_ips)} of {len(self.device_names)} found on the network.")
        self.status.set("Name lookup finished")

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
                                   "\n\nPower those Pis on, wait a few minutes, then click Find Pis again.")
            return
        try:
            update_env_file(ENV_PATH, {"PI_IPS": ",".join(ips)})
            self.log_message("Saved PI_IPS to .env: " + ",".join(ips))
            self.devices.show_found("")
        except Exception as exc:
            messagebox.showerror("Could not save .env", str(exc))

    def forget_selected_keys(self, names=None, then_test=False):
        names = self._need_selection(names)
        if not names:
            return
        distro = self.settings.wsl_distro
        for name in names:
            ip = self._ip_for(name)
            if not ip:
                continue
            threading.Thread(target=self._forget_worker, args=(name, ip, distro, then_test), daemon=True).start()

    def _forget_worker(self, name, ip, distro, then_test):
        ok, msg = ssh_test.forget_host_key(ip, distro)
        self.events.put(("log", f"{name} ({ip}): " + ("host key forgotten" if ok
                                                      else f"could not forget host key: {msg}")))
        if then_test:
            self.events.put(("retest", name))

    def open_terminals(self, names=None):
        names = self._need_selection(names)
        if not names:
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
    # Hostname and IP (Pi detail page)
    # ------------------------------------------------------------------
    def _net_target(self):
        name = self.detail.name
        if not name or name not in self.device_names:
            messagebox.showinfo("Select a Pi", "Open a Pi from the Devices page first.")
            return None
        ip = self._ip_for(name)
        if not ip:
            messagebox.showinfo("No IP", "This Pi has no IP address yet. Use Find Pis on the Devices page first.")
            return None
        return name, ip

    def _net_set(self, name, text):
        if self.detail.name == name:
            self.detail.result.set(text)

    def net_apply_hostname(self):
        target = self._net_target()
        if not target:
            return
        name, ip = target
        try:
            new = netconfig.validate_hostname(self.detail.hostname.get())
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
        d = self.detail
        try:
            new_ip, prefix, gw, dns = netconfig.validate_static(
                d.ip.get(), d.prefix.get(), d.gateway.get(), d.dns.get())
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
    # Settings page
    # ------------------------------------------------------------------
    def _build_settings_page(self):
        frame = self.pages["settings"].body
        self.env_note = tk.StringVar(value=f"Stored in {ENV_PATH}")
        right = page_header(frame, "Settings", subtitle_var=self.env_note)
        ttk.Button(right, text="Open .env in editor", command=lambda: self.open_file(ENV_PATH)).pack(side="left")
        ttk.Button(right, text="Reload", command=self._load_env_form).pack(side="left", padx=6)
        ttk.Button(right, text="Save", command=self.save_env_form, style="Accent.TButton").pack(side="left")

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
            box = card(frame, title.replace(" (Network tab)", ""))
            box.pack(fill="x", pady=(0, 12))
            grid = ttk.Frame(box)
            grid.pack(fill="x")
            grid.columnconfigure(1, weight=1)
            row = 0
            for key in keys:
                label, help_text = info[key]
                var = self.env_vars[key]
                ttk.Label(grid, text=label).grid(row=row, column=0, sticky="nw", pady=(8, 0), padx=(0, 12))
                if key == "PI_IPS":
                    self.ip_fields = IpFields(grid, self.env_vars)
                    self.ip_fields.frame.grid(row=row, column=1, sticky="w", pady=(6, 0))
                    ttk.Button(grid, text="Fill from Find Pis", command=self.fill_ips_from_found).grid(
                        row=row, column=2, sticky="n", pady=(6, 0))
                    ttk.Label(grid, text="One field per Pi, in order. Leave them empty until the Pis have "
                                         "booted, then use Find Pis on the Devices page.",
                              style="Small.TLabel").grid(row=row + 1, column=1, sticky="w")
                    row += 2
                    continue
                short = key in ENV_SHORT
                cell = ttk.Frame(grid)
                cell.grid(row=row, column=1, sticky="ew", pady=(6, 0))
                entry = ttk.Entry(cell, textvariable=var, width=18 if short else 20)
                if short:
                    entry.pack(side="left")
                    ttk.Label(cell, text=help_text, style="Small.TLabel").pack(side="left", padx=10)
                else:
                    entry.pack(fill="x")
                    ttk.Label(grid, text=help_text, style="Small.TLabel").grid(row=row + 1, column=1, sticky="w")
                if key == "IMAGE_PATH":
                    ttk.Button(grid, text="Browse...", command=self._browse_image_env).grid(
                        row=row, column=2, pady=(6, 0), padx=(8, 0))
                elif key == "IMAGER_PATH":
                    ttk.Button(grid, text="Browse...", command=self._browse_imager_env).grid(
                        row=row, column=2, pady=(6, 0), padx=(8, 0))
                elif key == "SSH_PUBLIC_KEY":
                    ttk.Button(grid, text="Load from WSL", command=self.load_pubkey_from_wsl).grid(
                        row=row, column=2, pady=(6, 0), padx=(8, 0))
                row += 1 if short else 2

        conn = card(frame, "Connections")
        conn.pack(fill="x", pady=(0, 12))
        ttk.Checkbutton(conn, text="Trust unknown host keys on first connection (stores them for Ansible)",
                        variable=self.trust_new).pack(anchor="w")

        bottom = ttk.Frame(frame)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Restore defaults", command=self.restore_env_defaults).pack(side="left")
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
        self.env_note.set(f"Stored in {ENV_PATH}")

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
            self.env_note.set("No addresses found yet. Use Find Pis on the Devices page first.")
            return
        count = self.ip_fields.fill(self.found_ips)
        self.env_note.set(f"Filled {count} address(es) from Find Pis. Click Save to keep them.")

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

    def load_pubkey_from_wsl(self, target=None):
        key_path = self.env_vars["SSH_PRIVATE_KEY_PATH"].get().strip() or "~/.ssh/pi_manager"
        distro = self.env_vars["WSL_DISTRO"].get().strip()
        self.status.set("Reading the public key from WSL...")
        threading.Thread(
            target=lambda: self.events.put(("pubkey", (*ssh_test.read_public_key(key_path, distro), target))),
            daemon=True).start()

    def choose_image(self):
        path = filedialog.askopenfilename(
            title="Select Raspberry Pi OS Lite image",
            filetypes=[("Raspberry Pi images", "*.img *.img.xz *.zip *.xz"), ("All files", "*.*")]
        )
        if path:
            self.image_path.set(path)

    # ------------------------------------------------------------------
    # USB drives (Provision page)
    # ------------------------------------------------------------------
    def _render_tree(self, keep=()):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for disk in self.disks:
            safety = f"Blocked: {disk['blocked_reason']}" if disk["blocked"] else "Eligible (check carefully)"
            self.tree.insert("", "end", iid=str(disk["number"]),
                             values=(f"PhysicalDrive{disk['number']}",
                                     disk["model"], disk["size_label"],
                                     disk.get("assigned", "") or ("-" if disk["blocked"] else "choose a name"),
                                     safety),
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
        if self.provision.step == 3:
            self.provision._show_summary()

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

    def assign_disk(self, disk, target):
        self.assignments = {k: v for k, v in self.assignments.items() if v != target}
        for d in self.disks:
            if d.get("assigned") == target:
                d["assigned"] = ""
        disk["assigned"] = target
        self.assignments[disk_key(disk)] = target
        self._render_tree(keep=self.tree.selection())

    def assign_selected(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Select one drive", "Select exactly one USB drive first.")
            return
        disk = next((d for d in self.disks if str(d["number"]) == selected[0]), None)
        if disk is None:
            return
        if disk["blocked"]:
            messagebox.showerror("Blocked drive", f"This drive is blocked: {disk['blocked_reason']}")
            return
        target = self.assign_target.get()
        other = next((d for d in self.disks if d.get("assigned") == target and d is not disk), None)
        if other is not None and not messagebox.askyesno(
                "Name already used", f"{target} is already given to PhysicalDrive{other['number']}. Move it?"):
            return
        self.assign_disk(disk, target)

    def unassign_selected(self):
        for iid in self.tree.selection():
            for d in self.disks:
                if str(d["number"]) == iid and d.get("assigned"):
                    self.assignments.pop(disk_key(d), None)
                    d["assigned"] = ""
        self._render_tree(keep=self.tree.selection())

    def _validate_flash_settings(self):
        image = Path(self.image_path.get().strip().strip('"'))
        if not image.is_file():
            raise ValueError("Select an existing Raspberry Pi OS image file first (step 1).")
        if not self.username.get().strip():
            raise ValueError("Enter a Linux username (step 2).")
        key = self.ssh_public_key.get().strip()
        if not key.startswith(ssh_test.KEY_PREFIXES):
            raise ValueError("Paste a valid SSH public key (step 2).")
        imager = find_imager(self.imager_path.get().strip() or None)
        if not imager:
            raise ValueError("Raspberry Pi Imager was not found. Install it or set its executable path.")
        return image, key, imager

    def start_flash(self, disk_list, confirmed=False):
        """Start writing the image. The Provision page asks for ERASE before it calls this."""
        try:
            if self.flashing:
                raise ValueError("A flash batch is already running.")
            if not confirmed:
                raise ValueError("Type ERASE to confirm first.")
            if not is_admin():
                raise ValueError("Restart this app from a PowerShell opened with "
                                 "'Run as administrator'. Imager cannot write to disks otherwise.")
            image, key, imager = self._validate_flash_settings()
            if not disk_list:
                raise ValueError("No drives have a Pi name yet.")
            for disk in disk_list:
                if disk["blocked"]:
                    raise ValueError(f"Disk {disk['number']} is blocked: {disk['blocked_reason']}")
                if not disk.get("assigned"):
                    raise ValueError(f"Disk {disk['number']} has no Pi name.")
        except Exception as exc:
            messagebox.showerror("Cannot start flashing", str(exc))
            return False
        username = self.username.get().strip()
        self.flashing = True
        job = self.activity.new_job(f"Flash {len(disk_list)} drive(s)", [d["assigned"] for d in disk_list])
        threading.Thread(target=self._flash_worker,
                         args=(job.id, disk_list, image, key, username, imager), daemon=True).start()
        return True

    def _flash_worker(self, jid, disk_list, image, key, username, imager):
        results = {}
        lines = []
        for i, disk in enumerate(disk_list, 1):
            name = disk["assigned"]
            try:
                ensure_profile(PROFILE_PATH)
                userdata = write_cloud_init(GENERATED / f"{name}-user-data",
                                            hostname=name, username=username,
                                            ssh_public_key=key,
                                            packages=load_lists(PROFILE_PATH)["packages"] or None,
                                            timezone=self.settings.timezone)
                text = f"Writing {name} on PhysicalDrive{disk['number']} ({i} of {len(disk_list)})..."
                self.events.put(("status", text))
                self.events.put(("flashprog", text))
                self.events.put(("joblog", (jid, text)))
                flash_image(imager, image, disk["number"], userdata,
                            log_path=LOG_DIR / f"flash-{name}.log")
                line = f"SUCCESS: {name} flashed and verified."
                results[name] = ("ok", "flashed")
            except Exception as exc:
                line = f"FAILED: {name}: {exc}"
                results[name] = ("failed", "failed")
            lines.append(line)
            self.events.put(("joblog", (jid, line)))
            self.events.put(("log", line))
        self.events.put(("status", "Flashing batch finished. Check the Activity page for each drive."))
        self.events.put(("flashprog", "Finished: " + "; ".join(lines)))
        self.events.put(("jobdone", (jid, 0 if all(k == "ok" for k, _t in results.values()) else 1, results)))
        self.events.put(("flashdone", None))
        self.events.put(("refresh", None))
        self.events.put(("popup", "\n".join(lines)))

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

    # ------------------------------------------------------------------
    # Ansible jobs
    # ------------------------------------------------------------------
    def configure_selected(self):
        names = self._need_selection()
        if names:
            self.run_playbook("site.yml", names, {}, "Configure")

    def reboot_selected(self):
        names = self._need_selection()
        if names:
            self.run_playbook("reboot.yml", names, {}, "Reboot")

    def run_playbook(self, playbook_name, targets, extra_vars, title):
        """Run one playbook from the remote folder on the given Pis through WSL."""
        playbook = REMOTE_DIR / playbook_name
        if not playbook.exists():
            messagebox.showerror("Missing file", f"remote/{playbook_name} is missing.")
            return False
        if not targets:
            messagebox.showinfo("No Pis selected", "Select one or more Pis on the Devices page first.")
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
        job = self.activity.new_job(title, targets, playbook_name, extra_vars)
        self.devices.activity_text.set(self.activity.last_summary())
        threading.Thread(target=self._ansible_worker,
                         args=(job.id, playbook_name, targets, extra_vars), daemon=True).start()
        return True

    def _ansible_worker(self, jid, playbook_name, targets, extra_vars):
        code = None
        try:
            remote_wsl = to_wsl_path(str(REMOTE_DIR))
            inventory_wsl = to_wsl_path(str(GENERATED / "inventory.ini"))
            profile_wsl = to_wsl_path(str(PROFILE_PATH))
            shell_cmd = build_command(remote_wsl, inventory_wsl, playbook_name, targets, len(self.device_names),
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
                    self.events.put(("joblog", (jid, line.rstrip())))
                    self.events.put(("log", line.rstrip()))
            code = proc.wait()
            self.events.put(("status", f"{playbook_name} finished with exit code {code}"))
        except Exception as exc:
            self.events.put(("joblog", (jid, f"Ansible error: {exc}")))
            self.events.put(("log", f"Ansible error: {exc}"))
            self.events.put(("status", "Ansible failed"))
            code = -1
        finally:
            self.ansible_running = False
            self.events.put(("jobdone", (jid, code, None)))

    def _job_finished(self, job):
        if job is None:
            return
        for name, (kind, text) in job.results.items():
            if name in self.device_names:
                self.update_pi(name, job_problem="" if kind == "ok" else f"{job.title}: {text}")
        self.devices.activity_text.set(self.activity.last_summary())

    def open_file(self, path):
        if path.exists():
            os.startfile(path)
        else:
            messagebox.showerror("File not found", str(path))

    # ------------------------------------------------------------------
    # .env reloading
    # ------------------------------------------------------------------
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
            self.assignments = {k: v for k, v in self.assignments.items() if v in names}
            for d in self.disks:
                if d.get("assigned") not in names:
                    d["assigned"] = ""
            self._render_tree(keep=self.tree.selection())
            self.provision.names_changed()
            self._make_selection()
            self.devices.rebuild()
            self.tools.rebuild_targets()
            self.esp.rebuild_targets()
            self.camera.rebuild_targets()
            self.monitor.rebuild()
            self._notify_selection()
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
            for name in names:
                for key in ("reach", "port", "ssh_login", "ssh_info", "ssh_checked"):
                    self.pi_info.get(name, {}).pop(key, None)
            self.devices.refresh_all()
        if new.wsl_distro != old.wsl_distro:
            changes.append("WSL_DISTRO")
        if (new.gateway, new.dns, new.prefix_len) != (old.gateway, old.dns, old.prefix_len):
            self.detail.gateway.set(new.gateway)
            self.detail.dns.set(new.dns)
            self.detail.prefix.set(str(new.prefix_len))
        if new.timezone != old.timezone:
            self.tools.timezone.set(new.timezone)
            changes.append("time zone")
        self.detail.refresh()
        if self.env_dirty:
            self.log_message("(.env changed on disk; your unsaved edits in Settings were kept)")
        else:
            self._load_env_form()
        if changes:
            self.log_message("Reloaded .env: " + ", ".join(changes))
        if new.ips and len(new.ips) != new.count:
            self.log_message(f"WARNING: PI_IPS has {len(new.ips)} address(es) but PI_COUNT is {new.count}.")

    # ------------------------------------------------------------------
    # Events from worker threads
    # ------------------------------------------------------------------
    def _drain_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                try:
                    self._handle_event(kind, value)
                except Exception as exc:
                    self.log_message(f"Event error ({kind}): {type(exc).__name__}: {exc}")
        except queue.Empty:
            pass
        self.after(150, self._drain_events)

    def _handle_event(self, kind, value):
        if kind == "status":
            self.status.set(value)
        elif kind == "log":
            self.log_message(value)
        elif kind == "joblog":
            self.activity.job_line(*value)
        elif kind == "jobdone":
            self._job_finished(self.activity.job_done(*value))
        elif kind == "refresh":
            self.refresh_disks()
        elif kind == "flashdone":
            self.flashing = False
            self.provision.flash_finished()
        elif kind == "flashprog":
            self.provision.set_progress(value)
        elif kind == "disks":
            sig = tuple(sorted((disk_key(d), d["number"], d["blocked"]) for d in value))
            if not self.flashing and sig != self._disk_sig:
                self._apply_disks(value, announce=True)
            self._last_scan_err = ""
        elif kind == "reach":
            name, ip, ok = value
            if name in self.device_names and ip == self._ip_for(name):
                info = self.pi_info.get(name, {})
                was_up = info.get("reach") is True
                if was_up and not ok:
                    self.log_message(f"{name} ({ip}) stopped answering on port 22")
                fields = {"reach": ok, "port": "open" if ok else "closed"}
                if ok:
                    fields["seen"] = "last seen " + time.strftime("%H:%M")
                    if not was_up:
                        # Just came up: an old login result says nothing about the Pi that answers now.
                        fields.update(ssh_login=None, ssh_info="", ssh_checked=None)
                self.update_pi(name, **fields)
                checked = self.pi_info[name].get("ssh_checked")
                if ok and (checked is None or time.monotonic() - checked > SSH_RECHECK_S):
                    self._auto_ssh_test(name, ip)
        elif kind == "ssh":
            name, ip, port, login, info, auto = value
            self._ssh_busy.discard(name)
            if name not in self.device_names or ip != self._ip_for(name):
                return
            old = self.pi_info.get(name, {}).get("ssh_login")
            self.update_pi(name, port=port, ssh_login=login, ssh_info=info, reach=port == "open",
                           ssh_checked=time.monotonic())
            line = (f"SSH {name} ({ip}): {login if port == 'open' else 'port closed'}"
                    + (f" - {info}" if info else ""))
            if not auto:
                self.log_message(line)
                self.status.set("SSH test finished")
            elif port == "open" and login != old and not (old in (None, "testing...") and login == "OK"):
                # Background test: only log when the login result changes.
                self.log_message(line)
        elif kind == "retest":
            self._start_ssh_tests([value])
        elif kind == "found":
            name, ip = value
            if ip:
                self.found_ips[name] = ip
            else:
                self.found_ips.pop(name, None)
            self._find_pending -= 1
            if name in self.device_names:
                self.detail.refresh(name)
            if self._find_pending <= 0:
                self._found_finished()
        elif kind == "net":
            name, what, ok, msg, new = value
            self._net_set(name, ("OK: " if ok else "FAILED: ") + msg)
            self.log_message(f"Network {name} ({what}): {msg}")
            if ok and new:
                self._net_save(name, what, new)
            elif ok and what == "dhcp":
                self.log_message(f"{name} is on DHCP again. Use Find Pis on the Devices page "
                                 "in a minute, then Save to .env.")
            self.status.set("Network change finished")
        elif kind == "pubkey":
            ok, text, target = value
            if ok:
                (target or self.env_vars["SSH_PUBLIC_KEY"]).set(text)
                self.status.set("Public key loaded from WSL." + ("" if target else " Click Save to keep it."))
            else:
                messagebox.showerror("Could not read the key", text +
                                     "\n\nCreate it in WSL with: ssh-keygen -t ed25519 -f ~/.ssh/pi_manager")
        elif kind == "metrics":
            name, sample, _logged = value
            self.monitor.show_sample(*value)
            if name in self.device_names:
                self._metrics_to_pi(name, sample)
        elif kind == "setupcheck":
            self.help.show_checks(value)
        elif kind == "camera":
            self.camera.show_read(*value)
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

    def _metrics_to_pi(self, name, sample):
        from provisioning import metrics
        if not sample["ok"]:
            self.update_pi(name, sample_ok=False, sev="bad", sample_note=sample["status"], sample=sample)
            return
        temp = sample.get("temp")
        note = ""
        sev = metrics.severity(sample)
        if sev != "good":
            note = sample.get("power") if sample.get("throttled_value") else f"CPU {temp:.0f} C"
        self.update_pi(name, sample_ok=True, sev=sev, sample_note=note, sample=sample, reach=True,
                       temp="-" if temp is None else f"{temp:.0f} C",
                       ram="-" if sample.get("ram_pct") is None else f"{sample['ram_pct']:.0f}%",
                       power=short_power(sample) or "-")

    def log_message(self, message):
        line = time.strftime("%H:%M:%S ") + message if message and not message.startswith(" ") else message
        self.log_lines.append(line)
        if len(self.log_lines) > 5000:
            del self.log_lines[:1000]
        self.activity.log_added(line)
        self.detail.log_added(line)
        if not self.activity.order:
            self.devices.activity_text.set(message[:160])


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
    if paths.FROZEN:
        # Packaged exe: start the exe itself again, elevated.
        launcher = sys.executable
        params = "--elevated"
    else:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        launcher = str(pythonw if pythonw.is_file() else exe)
        params = f'"{Path(sys.argv[0]).resolve()}" --elevated'
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", launcher, params, str(paths.EXE_DIR), 1)
    if result > 32:
        sys.exit(0)
    # Declined: continue. The status bar warns that flashing will fail.


def fix_tcl_env():
    """Point Tcl/Tk at the base Python install. The elevated process can lose
    this, which gives 'Can't find a usable init.tcl'. The packaged exe brings its own Tcl/Tk."""
    import sys
    if paths.FROZEN:
        return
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