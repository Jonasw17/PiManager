"""Dialog: connect to one or more already working Pis and add them to the list."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from provisioning import adopt, netscan, netconfig
from provisioning.config import update_env_file, load_settings, TEMP_PIS
from provisioning.widgets import ScrollFrame

MAX_PARALLEL = 4


class AdoptDialog(tk.Toplevel):
    def __init__(self, app, env_path):
        super().__init__(app)
        self.app = app
        self.env_path = env_path
        self.title("Add existing Pis")
        self.transient(app)
        width = min(900, self.winfo_screenwidth() - 80)
        height = min(780, self.winfo_screenheight() - 120)
        self.geometry(f"{width}x{height}")
        self.minsize(min(620, width), min(460, height))
        self.resizable(True, True)
        self.configure(bg=ttk.Style(app).lookup("TFrame", "background") or "#f0f0f0")
        self.queue = queue.Queue()
        self.slots = threading.Semaphore(MAX_PARALLEL)
        self.scanning = False
        self.pending = set()     # row keys that are being connected right now
        self.results = {}        # row key -> info dict of a successful connect (kept while the window is open)
        self.errors = {}         # row key -> last error message
        self.added = set()       # row keys already added to the list
        self.base_note = {}      # row key -> text from the network scan
        self.target = ""         # link-local target for 'Switch Pi to DHCP'
        self.dhcp_ok = False
        self.unreach = None      # (pi_ip, if_index) when a selected Pi is on another subnet
        self.temp_added = None   # (if_index, pc_ip) while the extra PC address exists
        self.temp_text = tk.StringVar(value="Add temporary PC address")
        self._btn_cols = 0

        s = app.settings
        self.ip = tk.StringVar()
        self.user = tk.StringVar(value=s.username)
        self.password = tk.StringVar()
        self.install_key = tk.BooleanVar(value=bool(s.ssh_public_key))
        self.temp_only = tk.BooleanVar(value=True)
        self.result = {k: tk.StringVar(value="-") for k in ("host", "model", "os", "addresses", "sudo", "key")}
        self.note = tk.StringVar(value="")
        self._build()
        self.bind("<MouseWheel>", self._wheel)
        self.after(150, self._poll)
        self.grab_set()
        self.focus_set()

    # ------------------------------------------------------------------
    def _wheel(self, event):
        """Scroll this window (not the main window behind it)."""
        try:
            under = self.winfo_containing(event.x_root, event.y_root)
        except (KeyError, tk.TclError):
            return None
        if isinstance(under, (ttk.Treeview, tk.Text)):
            return None
        self.page.scroll(-1 if event.delta > 0 else 1)
        return "break"

    def _layout_buttons(self, _event=None):
        """Place the buttons in as many columns as fit, wrapping to more rows when narrow."""
        count = len(self._btn_list)
        cols = max(1, min(count, self.btns.winfo_width() // 190))
        if cols == self._btn_cols:
            return
        self._btn_cols = cols
        for c in range(count):
            if c < cols:
                self.btns.columnconfigure(c, weight=1, uniform="b")
            else:
                self.btns.columnconfigure(c, weight=0, uniform="")
        for i, button in enumerate(self._btn_list):
            button.grid(row=i // cols, column=i % cols, sticky="ew", padx=3, pady=3)

    def _build(self):
        self.page = ScrollFrame(self, padding=14)
        self.page.pack(fill="both", expand=True)
        self.page.canvas.configure(bg=ttk.Style(self).lookup("TFrame", "background") or "#f0f0f0")
        body = self.page.body

        ttk.Label(body, text="Connect to Pis that are already running",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(body, text="Click 'Find Pis on the network', select one or more devices (Ctrl or Shift click, "
                             "Ctrl+A selects all), enter the user name and password and click Connect. The same "
                             "user name and password are used for every selected device. Results are kept while "
                             "this window is open, so you can deselect and reselect a device without connecting "
                             "again. You can also type an address or name yourself. If the app's SSH key is not "
                             "on a Pi yet, the password is used once to install it and is not stored.",
                  style="Muted.TLabel", wraplength=740, justify="left").pack(anchor="w", fill="x", pady=(4, 10))

        form = ttk.Frame(body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Address or name:").grid(row=0, column=0, sticky="w", pady=3)
        ip_entry = ttk.Entry(form, textvariable=self.ip, width=10)
        ip_entry.grid(row=0, column=1, sticky="ew", padx=8)
        self.scan_button = ttk.Button(form, text="Find Pis on the network", command=self.scan)
        self.scan_button.grid(row=0, column=2, sticky="ew", pady=2)
        self.diag_button = ttk.Button(form, text="Diagnose connection", command=self.diagnose)
        self.diag_button.grid(row=1, column=2, sticky="ew", pady=2)
        ttk.Label(form, text="User name:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.user, width=10).grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Label(form, text="Password (optional):").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.password, show="*", width=10).grid(row=2, column=1, sticky="ew", padx=8)
        check = ttk.Checkbutton(form, text="Install the app's SSH key on the Pis (needs the password)",
                                variable=self.install_key)
        check.grid(row=3, column=1, columnspan=2, sticky="w", padx=8, pady=(4, 0))
        if not self.app.settings.ssh_public_key:
            check.state(["disabled"])
            self.install_key.set(False)
            ttk.Label(form, text="No SSH public key in the settings yet (use Load from WSL).",
                      style="Warn.TLabel").grid(row=4, column=1, columnspan=2, sticky="w", padx=8)
        ttk.Checkbutton(form, text="Temporary: only for this session, do not save to .env",
                        variable=self.temp_only).grid(row=5, column=1, columnspan=2, sticky="w", padx=8, pady=(2, 0))
        ip_entry.focus_set()

        found = ttk.LabelFrame(body, text="Devices with SSH on this network", padding=6)
        found.pack(fill="both", expand=True, pady=(10, 0))
        holder = ttk.Frame(found)
        holder.pack(fill="both", expand=True)
        self.scan_tree = ttk.Treeview(holder, columns=("ip", "mac", "state"), show="headings",
                                      height=6, selectmode="extended")
        for col, label, width, stretch in (("ip", "IP address", 170, False),
                                           ("mac", "Hardware address", 140, False),
                                           ("state", "Status", 300, True)):
            self.scan_tree.heading(col, text=label)
            self.scan_tree.column(col, width=width, minwidth=60, anchor="w", stretch=stretch)
        bar = ttk.Scrollbar(holder, orient="vertical", command=self.scan_tree.yview)
        self.scan_tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.scan_tree.pack(side="left", fill="both", expand=True)
        self.scan_tree.bind("<<TreeviewSelect>>", self._on_select)
        self.scan_tree.bind("<Control-a>", self._select_all)
        ttk.Label(found, text="Raspberry Pi hardware is marked. A Pi that is switched off, still booting or has "
                              "SSH disabled will not show up.",
                  style="Muted.TLabel", wraplength=740, justify="left").pack(anchor="w", fill="x", pady=(4, 0))

        self.btns = ttk.Frame(body)
        self.btns.pack(fill="x", pady=8)
        self.connect_button = ttk.Button(self.btns, text="Connect", command=self.connect, style="Accent.TButton")
        self.add_button = ttk.Button(self.btns, text="Add selected to Pi list", command=self.add)
        self.add_button.state(["disabled"])
        self.dhcp_button = ttk.Button(self.btns, text="Switch Pi to DHCP", command=self.switch_dhcp)
        self.dhcp_button.state(["disabled"])
        self.temp_button = ttk.Button(self.btns, textvariable=self.temp_text, command=self.toggle_temp)
        self.temp_button.state(["disabled"])
        close_button = ttk.Button(self.btns, text="Close", command=self.destroy)
        self._btn_list = [self.connect_button, self.add_button, self.dhcp_button,
                          self.temp_button, close_button]
        self.btns.bind("<Configure>", self._layout_buttons)
        self._layout_buttons()

        box = ttk.LabelFrame(body, text="Found on the Pi (select one device to see its details)", padding=8)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate((("host", "Hostname"), ("model", "Model"), ("os", "System"),
                                            ("addresses", "Addresses"), ("sudo", "Passwordless sudo"),
                                            ("key", "SSH key login"))):
            ttk.Label(box, text=label + ":").grid(row=row, column=0, sticky="nw", pady=2)
            ttk.Label(box, textvariable=self.result[key], wraplength=500,
                      justify="left").grid(row=row, column=1, sticky="w", padx=8)
        ttk.Label(body, textvariable=self.note, wraplength=740, justify="left").pack(anchor="w", fill="x",
                                                                                      pady=(10, 0))
        self.bind("<Return>", lambda _e: self.connect())

    # ------------------------------------------------------------------
    # Row state helpers
    # ------------------------------------------------------------------
    def _usable(self, key):
        info = self.results.get(key)
        return bool(info and info.get("ip_used"))

    def _state(self, key):
        if key in self.pending:
            return "connecting..."
        if key in self.added:
            return "Added"
        info = self.results.get(key)
        if info:
            host = info.get("host", "?")
            if info.get("ip_used"):
                return "Connected: " + host
            return "Found " + host + ", not reachable yet"
        if key in self.errors:
            return "Failed: " + self.errors[key][:70]
        return self.base_note.get(key, "")

    def _refresh_row(self, key):
        if self.scan_tree.exists(key):
            self.scan_tree.set(key, "state", self._state(key))

    def _ensure_row(self, key):
        if not self.scan_tree.exists(key):
            self.scan_tree.insert("", "end", iid=key, values=(key, "", self._state(key)))

    def _select_all(self, _event=None):
        self.scan_tree.selection_set(self.scan_tree.get_children())
        return "break"

    # ------------------------------------------------------------------
    # Selection and details
    # ------------------------------------------------------------------
    def _on_select(self, _event=None):
        sel = self.scan_tree.selection()
        if len(sel) == 1:
            self.ip.set(str(sel[0]))
        self._show_selection()

    def _clear_details(self):
        for var in self.result.values():
            var.set("-")

    def _warnings(self, info):
        warnings = []
        s = self.app.settings
        if info.get("linklocal"):
            if info.get("reach_note"):
                warnings.append(info["reach_note"])
            if not info.get("ip_used"):
                warnings.append("Click 'Switch Pi to DHCP' to give it an address from this PC's Internet "
                                "Connection Sharing.")
        if not info.get("key_ok") and not info.get("linklocal"):
            warnings.append("The app's key is not installed on this Pi, so Ansible and the other tabs cannot "
                            "log in until it is.")
        if info.get("sudo") != "yes":
            warnings.append("This user has no passwordless sudo. Ansible and the Network tab need it.")
        if info.get("user") and info["user"] != s.username:
            warnings.append(f"The app uses one user name for all Pis (PI_USERNAME={s.username}), "
                            f"but this Pi login is {info['user']}.")
        return warnings

    def _show_selection(self):
        sel = list(self.scan_tree.selection())
        self.unreach = None
        for key in sel:
            info = self.results.get(key)
            if info and info.get("unreachable") and info.get("if_index") and not info.get("ip_used"):
                self.unreach = (info["unreachable"], info["if_index"])
                break
        self.dhcp_ok = False
        self.target = ""
        if len(sel) == 1:
            self._display(sel[0])
        else:
            self._clear_details()
            if len(sel) > 1:
                good = sum(1 for k in sel if self._usable(k))
                bad = sum(1 for k in sel if k in self.errors)
                busy = sum(1 for k in sel if k in self.pending)
                self.note.set(f"{len(sel)} devices selected: {good} connected, {bad} failed, {busy} connecting. "
                              "Select a single device to see its details.")
            elif not self.pending:
                self.note.set("")
        self._update_buttons()

    def _display(self, key):
        info = self.results.get(key)
        if info is None:
            self._clear_details()
            if key in self.pending:
                self.note.set("Connecting...")
            elif key in self.errors:
                self.note.set(self.errors[key])
            else:
                self.note.set("Not connected yet. Click Connect.")
            return
        self.result["host"].set(info.get("host", "?"))
        self.result["model"].set(info.get("model") or "unknown")
        self.result["os"].set(info.get("os") or "unknown")
        addrs = info.get("addresses") or []
        self.result["addresses"].set(", ".join(f"{a} ({i})" for i, a in addrs) or "none")
        self.result["sudo"].set("yes" if info.get("sudo") == "yes" else "no")
        self.result["key"].set("works" if info.get("key_ok") else
                               ("not verified" if info.get("linklocal") else "not installed"))
        warnings = self._warnings(info)
        if info.get("linklocal") and not info.get("ip_used"):
            self.target = info.get("target", "")
            self.dhcp_ok = True
        if self.unreach and not self.temp_added:
            warnings.append("Click 'Add temporary PC address' to reach it without changing the Pi.")
        where = info.get("ip_used") or info.get("target") or key
        self.note.set(f"Connected to {where}. " + (" ".join(warnings) if warnings else "Everything looks fine."))

    def _addable(self):
        return any(self._usable(k) and k not in self.added for k in self.scan_tree.selection())

    def _update_buttons(self):
        self.add_button.state(["!disabled"] if self._addable() else ["disabled"])
        self.dhcp_button.state(["!disabled"] if self.dhcp_ok else ["disabled"])
        can_temp = bool(self.temp_added or self.unreach)
        self.temp_button.state(["!disabled"] if can_temp else ["disabled"])

    # ------------------------------------------------------------------
    # Connect (several devices at once)
    # ------------------------------------------------------------------
    def connect(self):
        user = self.user.get().strip()
        if not user:
            self.note.set("Enter a user name.")
            return
        keys = list(self.scan_tree.selection())
        if not keys:
            typed = self.ip.get().strip()
            if typed:
                self._ensure_row(typed)
                keys = [typed]
        if not keys:
            self.note.set("Select one or more devices, or type an address or name.")
            return
        todo = [k for k in keys if not self._usable(k) and k not in self.pending and k not in self.added]
        if not todo:
            self.note.set("The selected devices are already connected.")
            self._show_selection()
            return
        s = self.app.settings
        password = self.password.get()
        pubkey = s.ssh_public_key
        install = bool(self.install_key.get())
        for key in todo:
            self.errors.pop(key, None)
            self.results.pop(key, None)
            self.pending.add(key)
            self._refresh_row(key)
            threading.Thread(target=self._worker,
                             args=(key, user, s.ssh_private_key_path, s.wsl_distro, password, pubkey, install),
                             daemon=True).start()
        self.connect_button.state(["disabled"])
        self.note.set(f"Connecting to {len(todo)} device(s)...")

    def _worker(self, key, user, key_path, distro, password, pubkey, install):
        with self.slots:
            try:
                result = adopt.inspect(key, user, key_path, distro, password, pubkey, install)
            except Exception as exc:
                result = (False, "Unexpected error: " + str(exc))
        if not result:
            result = (False, "The connect step returned nothing")
        self.queue.put(("result", key, result[0], result[1]))

    # ------------------------------------------------------------------
    # Scan, diagnose
    # ------------------------------------------------------------------
    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.scan_button.state(["disabled"])
        self.note.set("Scanning your networks for devices with SSH open (about 10 seconds)...")
        exclude = set(self.app.settings.ips)

        def work():
            try:
                self.queue.put(("scan", netscan.scan(), exclude))
            except Exception as exc:
                self.queue.put(("scan", str(exc), exclude))
        threading.Thread(target=work, daemon=True).start()

    def _show_scan(self, result, known):
        self.scanning = False
        self.scan_button.state(["!disabled"])
        if isinstance(result, str):
            self.note.set("Scan failed: " + result)
            return
        keep = list(self.scan_tree.selection())
        for item in self.scan_tree.get_children():
            self.scan_tree.delete(item)
        self.base_note = {}
        for r in result:
            key = r["ip"]
            if self.scan_tree.exists(key):
                continue
            note = ("already in your list" if key in known else
                    ("Raspberry Pi, no IPv4 address (log in with Windows ssh)" if r.get("linklocal") else
                     "Raspberry Pi, SSH not open" if r["is_pi"] and not r.get("ssh", True) else
                     "Raspberry Pi" if r["is_pi"] else ""))
            self.base_note[key] = note
            self.scan_tree.insert("", "end", iid=key, values=(key, r["mac"], self._state(key)))
        for key in list(self.results):
            self._ensure_row(key)
            self._refresh_row(key)
        keep = [k for k in keep if self.scan_tree.exists(k)]
        if keep:
            self.scan_tree.selection_set(keep)
        pis = sum(1 for r in result if r["is_pi"])
        self.note.set(f"Found {len(result)} device(s) with SSH open, {pis} with Raspberry Pi hardware. "
                      "Select one or more, enter the user name and click Connect." if result else
                      "Nothing found. Click 'Diagnose connection' to see what the cable to the Pi looks like "
                      "from this PC.")

    def diagnose(self):
        self.diag_button.state(["disabled"])
        self.note.set("Diagnosing the connection (about 10 seconds)...")
        typed = [self.ip.get()]

        def work():
            try:
                self.queue.put(("diag", netscan.diagnose(typed), None))
            except Exception as exc:
                self.queue.put(("diag", [f"The diagnosis failed: {exc}"], None))
        threading.Thread(target=work, daemon=True).start()

    def _show_diag(self, lines):
        self.diag_button.state(["!disabled"])
        self.note.set("Diagnosis finished.")
        win = tk.Toplevel(self)
        win.title("Connection diagnosis")
        win.transient(self)
        win.geometry(f"{min(760, self.winfo_screenwidth() - 80)}x{min(480, self.winfo_screenheight() - 120)}")
        win.minsize(360, 240)
        win.configure(bg=ttk.Style(self).lookup("TFrame", "background") or "#f0f0f0")
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        row = ttk.Frame(frame)
        row.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(row, text="Copy", command=lambda: (self.clipboard_clear(),
                                                      self.clipboard_append("\n".join(lines)))).pack(side="left")
        ttk.Button(row, text="Close", command=win.destroy).pack(side="right")
        text_box = ttk.Frame(frame)
        text_box.pack(side="top", fill="both", expand=True)
        text = tk.Text(text_box, width=20, height=10, wrap="word")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled", bg=ttk.Style(self).lookup("TEntry", "fieldbackground") or "white",
                       fg=ttk.Style(self).lookup("TLabel", "foreground") or "black", relief="flat", padx=8, pady=6)
        text_bar = ttk.Scrollbar(text_box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=text_bar.set)
        text_bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------------
    # Event loop
    # ------------------------------------------------------------------
    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            self._handle(self.queue.get_nowait())
        except queue.Empty:
            pass
        except Exception as exc:
            self.pending.clear()
            self.connect_button.state(["!disabled"])
            self.note.set("Internal error: " + str(exc))
        self.after(150, self._poll)

    def _handle(self, item):
        if item is None:
            raise ValueError("a background step returned nothing")
        kind = item[0]
        if kind == "result":
            _k, key, ok, data = item
            self.pending.discard(key)
            if ok:
                self.results[key] = data
                self.errors.pop(key, None)
            else:
                self.errors[key] = str(data)
            self._refresh_row(key)
            if not self.pending:
                self.connect_button.state(["!disabled"])
            self._show_selection()
        elif kind == "scan":
            self._show_scan(item[1], item[2])
        elif kind == "dhcp":
            self._show_dhcp(item[1], item[2])
        elif kind == "diag":
            self._show_diag(item[1])
        elif kind == "temp":
            self._show_temp(*item[1:])

    # ------------------------------------------------------------------
    # Switch to DHCP (one device)
    # ------------------------------------------------------------------
    def switch_dhcp(self):
        target = self.target
        user = self.user.get().strip()
        password = self.password.get()
        if not target or not password:
            self.note.set("Select the device, enter the password and click Connect first.")
            return
        if not messagebox.askyesno(
                "Switch to DHCP",
                f"Set the wired connection of {self.result['host'].get()} to automatic (DHCP)?\n\n"
                "Its fixed address is removed. It will ask this PC for a 192.168.137.x address within a "
                "minute. The connection to the Pi drops for a moment.", parent=self):
            return
        self.dhcp_button.state(["disabled"])
        self.note.set("Switching the Pi to DHCP...")

        def work():
            self.queue.put(("dhcp",) + adopt.switch_to_dhcp(target, user, password))
        threading.Thread(target=work, daemon=True).start()

    def _show_dhcp(self, ok, message):
        if not ok:
            self.dhcp_button.state(["!disabled"])
            self.note.set("Could not switch to DHCP: " + message)
            return
        self.note.set("Done: " + message + ". Waiting 40 seconds, then scanning for the Pi again...")
        self.after(40000, lambda: self.winfo_exists() and self.scan())

    # ------------------------------------------------------------------
    # Temporary PC address
    # ------------------------------------------------------------------
    def toggle_temp(self):
        if self.temp_added:
            idx, pc = self.temp_added
            self.temp_button.state(["disabled"])
            self.note.set(f"Removing {pc} ...")

            def undo():
                ok, msg = netscan.remove_temp_address(idx, pc)
                self.queue.put(("temp", ok, msg, "remove", idx, pc))
            threading.Thread(target=undo, daemon=True).start()
            return
        if not self.unreach:
            return
        pi_ip, idx = self.unreach
        self.temp_button.state(["disabled"])
        self.note.set("Looking for a free address...")

        def work():
            try:
                pc = netscan.pick_pc_address(pi_ip)
            except ValueError as exc:
                self.queue.put(("temp", False, str(exc), "add", idx, ""))
                return
            self.queue.put(("temp", None, pc, "confirm", idx, pc))
        threading.Thread(target=work, daemon=True).start()

    def _show_temp(self, ok, msg, action, idx, pc):
        if action == "confirm":
            if not messagebox.askyesno(
                    "Add temporary address",
                    f"Add {pc}/24 to this PC's adapter (interface {idx}), next to its existing "
                    "address?\n\nThe Pis are not changed. The address disappears when Windows "
                    "restarts, or when you click 'Remove temporary address'.", parent=self):
                self._update_buttons()
                self.note.set("Cancelled.")
                return
            self.note.set(f"Adding {pc} ...")

            def go():
                ok2, msg2 = netscan.add_temp_address(idx, pc)
                self.queue.put(("temp", ok2, msg2, "add", idx, pc))
            threading.Thread(target=go, daemon=True).start()
            return
        if action == "add":
            if ok:
                self.temp_added = (idx, pc)
                self.temp_text.set("Remove temporary address")
                self.note.set(msg + " Connecting again...")
                self._update_buttons()
                self.after(1500, lambda: self.winfo_exists() and self.connect())
            else:
                self.note.set("Could not add the address: " + msg)
                self._update_buttons()
            return
        if ok:
            self.temp_added = None
            self.temp_text.set("Add temporary PC address")
        self.note.set(msg)
        self._update_buttons()

    # ------------------------------------------------------------------
    # Add to the Pi list (all selected, connected devices)
    # ------------------------------------------------------------------
    def add(self):
        keys = [k for k in self.scan_tree.selection() if self._usable(k) and k not in self.added]
        if not keys:
            return
        temp = bool(self.temp_only.get())
        pairs = [(self.results[k]["host"], self.results[k]["ip_used"]) for k in keys]
        try:
            base = load_settings(self.env_path, with_temp=False)
            if temp:
                if not base.ips:
                    raise ValueError("Fill in the addresses of the other Pis first, "
                                     "or untick 'Temporary' to replace the placeholder list.")
                names = set(base.device_names) | {h for h, _i in TEMP_PIS}
                taken = set(base.ips) | {i for _h, i in TEMP_PIS}
                new = []
                for host, ip in pairs:
                    host = netconfig.validate_hostname(host)
                    if host in names or host in [h for h, _i in new]:
                        raise ValueError(f"The name {host} is already in the list (or two selected devices "
                                         "have the same hostname). Every Pi needs its own hostname.")
                    if ip in taken or ip in [i for _h, i in new]:
                        raise ValueError(f"The address {ip} is already in the list.")
                    new.append((host, ip))
                updates, text = None, ""
            else:
                updates, text = adopt.plan_add_many(base, pairs)
                new = []
        except ValueError as exc:
            messagebox.showerror("Cannot add", str(exc), parent=self)
            return
        lines = "\n".join(f"{h} ({i})" for h, i in (new if temp else pairs))
        warn = []
        for k in keys:
            for w in self._warnings(self.results[k]):
                warn.append(f"{self.results[k]['host']}: {w}")
        extra = ("\n\nWarnings:\n- " + "\n- ".join(warn)) if warn else ""
        if temp:
            question = (f"Add {len(new)} Pi(s) for this session only?\n\n{lines}\n\nThey are NOT written to "
                        ".env and are gone when the app closes." + extra)
        else:
            question = text + "\n\n" + lines + extra + "\n\nSave this to .env?"
        if not messagebox.askyesno("Add to Pi list", question, parent=self):
            return
        if temp:
            TEMP_PIS.extend(new)
            try:
                self.app._apply_settings(load_settings(self.env_path))
            except Exception as exc:
                messagebox.showerror("Could not update the list", str(exc), parent=self)
                return
            self.app.log_message("Added for this session only (not in .env): " +
                                ", ".join(f"{h} ({i})" for h, i in new))
            self.note.set(f"Added {len(new)} Pi(s) for this session. Not saved to .env.")
        else:
            try:
                update_env_file(self.env_path, updates)
            except Exception as exc:
                messagebox.showerror("Could not save .env", str(exc), parent=self)
                return
            self.app.log_message("Added existing Pis to .env: " + text)
            self.note.set("Saved. The Pi list reloads in a moment. " + text)
        self.added.update(keys)
        for k in keys:
            self._refresh_row(k)
        self._update_buttons()