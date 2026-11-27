"""Dialog: connect to an already working Pi and add it to the list in .env."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from provisioning import adopt, netscan, netconfig
from provisioning.config import update_env_file, load_settings, TEMP_PIS
from provisioning import adopt, netscan
from provisioning.config import update_env_file


class AdoptDialog(tk.Toplevel):
    def __init__(self, app, env_path):
        super().__init__(app)
        self.app = app
        self.env_path = env_path
        self.title("Add an existing Pi")
        self.transient(app)
        self.minsize(700, 640)
        self.configure(bg=ttk.Style(app).lookup("TFrame", "background") or "#f0f0f0")
        self.queue = queue.Queue()
        self.scanning = False
        self.info = None
        self.busy = False

        s = app.settings
        self.ip = tk.StringVar()
        self.user = tk.StringVar(value=s.username)
        self.password = tk.StringVar()
        self.install_key = tk.BooleanVar(value=bool(s.ssh_public_key))
        self.temp_only = tk.BooleanVar(value=True)
        self.result = {k: tk.StringVar(value="-") for k in ("host", "model", "os", "addresses", "sudo", "key")}
        self.note = tk.StringVar(value="")
        self.temp_text = tk.StringVar(value="Add temporary PC address")
        self.temp_added = None   # (if_index, pc_ip) while the extra address exists
        self.unreach = None      # (pi_ip, if_index) when the Pi is on another subnet
        self._build()
        self.after(150, self._poll)
        self.grab_set()
        self.focus_set()

    def _build(self):
        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Connect to a Pi that is already running",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(body, text="Enter the IP address or name of the Pi (for example 192.168.1.50 or "
                             "raspberrypi.local), or click 'Find Pis on the network' if you do not know "
                             "it. The app logs in, reads its hostname and addresses and can add it to your "
                             "list. If the app's SSH key is not on that Pi yet, enter the password once: "
                             "the key is installed and the password is not stored.",
                  style="Muted.TLabel", wraplength=650, justify="left").pack(anchor="w", pady=(4, 10))

        form = ttk.Frame(body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="IP address or name:").grid(row=0, column=0, sticky="w", pady=3)
        ip_entry = ttk.Entry(form, textvariable=self.ip, width=24)
        ip_entry.grid(row=0, column=1, sticky="w", padx=8)
        self.scan_button = ttk.Button(form, text="Find Pis on the network", command=self.scan)
        self.scan_button.grid(row=0, column=2, sticky="w")
        self.diag_button = ttk.Button(form, text="Diagnose connection", command=self.diagnose)
        self.diag_button.grid(row=1, column=2, sticky="w")
        ttk.Label(form, text="User name:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.user, width=24).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(form, text="Password (optional):").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self.password, show="*", width=24).grid(row=2, column=1, sticky="w", padx=8)
        check = ttk.Checkbutton(form, text="Install the app's SSH key on that Pi (needs the password)",
                                variable=self.install_key)
        check.grid(row=3, column=1, sticky="w", padx=8, pady=(4, 0))
        if not self.app.settings.ssh_public_key:
            check.state(["disabled"])
            self.install_key.set(False)
            ttk.Label(form, text="No SSH public key in the settings yet (use Load from WSL).",
                      style="Warn.TLabel").grid(row=4, column=1, sticky="w", padx=8)
        ttk.Checkbutton(form, text="Temporary: only for this session, do not save to .env",
                        variable=self.temp_only).grid(row=5, column=1, sticky="w", padx=8, pady=(2, 0))
        ip_entry.focus_set()

        found = ttk.LabelFrame(body, text="Devices with SSH on this network", padding=6)
        found.pack(fill="x", pady=(10, 0))
        holder = ttk.Frame(found)
        holder.pack(fill="x")
        self.scan_tree = ttk.Treeview(holder, columns=("ip", "name", "mac", "note"), show="headings",
                                      height=4, selectmode="browse")
        for col, label, width, stretch in (("ip", "IP address", 120, False), ("name", "Name", 190, True),
                                           ("mac", "Hardware address", 140, False), ("note", "", 140, False)):
            self.scan_tree.heading(col, text=label)
            self.scan_tree.column(col, width=width, minwidth=50, anchor="w", stretch=stretch)
        bar = ttk.Scrollbar(holder, orient="vertical", command=self.scan_tree.yview)
        self.scan_tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.scan_tree.pack(side="left", fill="x", expand=True)
        self.scan_tree.bind("<<TreeviewSelect>>", self._pick)
        ttk.Label(found, text="Click a row to fill in the address. Raspberry Pi hardware is marked. A Pi that "
                              "is switched off, still booting or has SSH disabled will not show up.",
                  style="Muted.TLabel", wraplength=650, justify="left").pack(anchor="w", pady=(4, 0))

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=10)
        self.connect_button = ttk.Button(btns, text="Connect", command=self.connect, style="Accent.TButton")
        self.connect_button.pack(side="left")
        self.add_button = ttk.Button(btns, text="Add to Pi list", command=self.add)
        self.add_button.pack(side="left", padx=8)
        self.add_button.state(["disabled"])
        self.dhcp_button = ttk.Button(btns, text="Switch Pi to DHCP", command=self.switch_dhcp)
        self.dhcp_button.pack(side="left")
        self.dhcp_button.state(["disabled"])
        self.temp_button = ttk.Button(btns, textvariable=self.temp_text, command=self.toggle_temp)
        self.temp_button.pack(side="left", padx=8)
        self.temp_button.state(["disabled"])
        ttk.Button(btns, text="Close", command=self.destroy).pack(side="right")

        box = ttk.LabelFrame(body, text="Found on the Pi", padding=8)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate((("host", "Hostname"), ("model", "Model"), ("os", "System"),
                                            ("addresses", "Addresses"), ("sudo", "Passwordless sudo"),
                                            ("key", "SSH key login"))):
            ttk.Label(box, text=label + ":").grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(box, textvariable=self.result[key]).grid(row=row, column=1, sticky="w", padx=8)
        ttk.Label(body, textvariable=self.note, wraplength=600, justify="left").pack(anchor="w", pady=(10, 0))
        self.bind("<Return>", lambda _e: self.connect())

    # ------------------------------------------------------------------
    def connect(self):
        if self.busy:
            return
        ip = self.ip.get().strip()
        user = self.user.get().strip()
        if not ip or not user:
            self.note.set("Enter an IP address or name, and a user name.")
            return
        s = self.app.settings
        self.busy = True
        self.info = None
        self.connect_button.state(["disabled"])
        self.add_button.state(["disabled"])
        self.dhcp_button.state(["disabled"])
        for var in self.result.values():
            var.set("-")
        self.note.set("Connecting...")
        args = (ip, user, s.ssh_private_key_path, s.wsl_distro, self.password.get(),
                s.ssh_public_key, bool(self.install_key.get()))
        def work():
            try:
                result = adopt.inspect(*args)
            except Exception as exc:
                result = (False, "Unexpected error: " + str(exc))
            adopt._trace("result queued: %s" % (result[0],))
            self.queue.put(result)
        threading.Thread(target=work, daemon=True).start()

    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.scan_button.state(["disabled"])
        for item in self.scan_tree.get_children():
            self.scan_tree.delete(item)
        self.note.set("Scanning your networks for devices with SSH open (about 10 seconds)...")
        exclude = set(self.app.settings.ips)

        def work():
            try:
                self.queue.put(("scan", netscan.scan(), exclude))
            except Exception as exc:
                self.queue.put(("scan", str(exc), exclude))
        threading.Thread(target=work, daemon=True).start()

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
        win.configure(bg=ttk.Style(self).lookup("TFrame", "background") or "#f0f0f0")
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, width=90, height=18, wrap="word")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled", bg=ttk.Style(self).lookup("TEntry", "fieldbackground") or "white",
                       fg=ttk.Style(self).lookup("TLabel", "foreground") or "black", relief="flat", padx=8, pady=6)
        text.pack(fill="both", expand=True)
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="Copy", command=lambda: (self.clipboard_clear(),
                                                      self.clipboard_append("\n".join(lines)))).pack(side="left")
        ttk.Button(row, text="Close", command=win.destroy).pack(side="right")

    def _pick(self, _event=None):
        sel = self.scan_tree.selection()
        if sel:
            self.ip.set(str(self.scan_tree.item(sel[0], "values")[0]))

    def _show_scan(self, result, known):
        self.scanning = False
        self.scan_button.state(["!disabled"])
        if isinstance(result, str):
            self.note.set("Scan failed: " + result)
            return
        for r in result:
            note = ("already in your list" if r["ip"] in known else
                    ("Raspberry Pi, no IPv4 address (log in with Windows ssh)" if r.get("linklocal") else
                    "Raspberry Pi, SSH not open" if r["is_pi"] and not r.get("ssh", True) else
                     "Raspberry Pi" if r["is_pi"] else ""))
            self.scan_tree.insert("", "end", iid=r["ip"], values=(r["ip"], r["name"], r["mac"], note))
        pis = sum(1 for r in result if r["is_pi"])
        self.note.set(f"Found {len(result)} device(s) with SSH open, {pis} with Raspberry Pi hardware. "
                      "Select one, enter the user name and click Connect." if result else
                      "Nothing found. Click 'Diagnose connection' to see what the cable to the Pi looks like "
                      "from this PC.")

    def _poll(self):
        if not self.winfo_exists():
            return
        try:
            self._handle(self.queue.get_nowait())
        except queue.Empty:
            pass
        except Exception as exc:
            self.busy = False
            self.connect_button.state(["!disabled"])
            self.note.set("Internal error: " + str(exc))
        self.after(150, self._poll)

    def _handle(self, item):
        if item is None:
            raise ValueError("the connect step returned nothing")
        kind = item[0]
        if kind == "scan":
            self._show_scan(item[1], item[2])
        elif kind == "dhcp":
            self._show_dhcp(item[1], item[2])
        elif kind == "diag":
            self._show_diag(item[1])
        elif kind == "temp":
            self._show_temp(*item[1:])
        else:
            ok, data = item
            self.busy = False
            self.connect_button.state(["!disabled"])
            if not ok:
                self.note.set(data)
            else:
                self._show(data)

    def _show(self, info):
        self.info = info
        self.result["host"].set(info.get("host", "?"))
        self.result["model"].set(info.get("model") or "unknown")
        self.result["os"].set(info.get("os") or "unknown")
        addrs = info.get("addresses") or []
        self.result["addresses"].set(", ".join(f"{a} ({i})" for i, a in addrs) or "none")
        self.result["sudo"].set("yes" if info.get("sudo") == "yes" else "no")
        self.result["key"].set("works" if info.get("key_ok") else
                               ("not verified" if info.get("linklocal") else "not installed"))
        warnings = []
        if info.get("linklocal"):
            self.target = info.get("target", "")
            if info.get("reach_note"):
                warnings.append(info["reach_note"])
            if not info.get("ip_used"):
                warnings.append("Click 'Switch Pi to DHCP' to give it an address from this PC's Internet "
                                "Connection Sharing.")
                self.dhcp_button.state(["!disabled"])
        if not info.get("key_ok") and not info.get("linklocal"):
            warnings.append("The app's key is not installed on this Pi, so Ansible and the other tabs cannot "
                            "log in until it is.")
        if info.get("sudo") != "yes":
            warnings.append("This user has no passwordless sudo. Ansible and the Network tab need it.")
        s = self.app.settings
        if info.get("user") and info["user"] != s.username:
            warnings.append(f"The app uses one user name for all Pis (PI_USERNAME={s.username}), "
                            f"but this Pi login is {info['user']}.")
        self.unreach = ((info["unreachable"], info["if_index"])
                        if info.get("unreachable") and info.get("if_index") else None)
        if self.unreach and not self.temp_added:
            self.temp_button.state(["!disabled"])
            warnings.append("Click 'Add temporary PC address' to reach it without changing the Pi.")
        self.note.set(f"Connected to {info.get('ip_used') or info.get('target')}. " + (" ".join(warnings) if warnings else "Everything looks fine."))
        if info.get("ip_used"):
            self.add_button.state(["!disabled"])
        self.warnings = warnings

    def switch_dhcp(self):
        target = getattr(self, "target", "")
        user = self.user.get().strip()
        password = self.password.get()
        if not target or not password:
            self.note.set("Connect first, with the password.")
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

    def add(self):
        if not self.info:
            return
        temp = bool(self.temp_only.get())
        ip = self.info["ip_used"]
        try:
            base = load_settings(self.env_path, with_temp=False)
            updates, text = adopt.plan_add(base, self.info["host"], ip)
            host = netconfig.validate_hostname(self.info["host"])
            if temp:
                if not base.ips:
                    raise ValueError("Fill in the addresses of the other Pis first, "
                                     "or untick 'Temporary' to replace the placeholder list.")
                if any(h == host or i == ip for h, i in TEMP_PIS):
                    raise ValueError(f"{host} is already added for this session.")
        except ValueError as exc:
            messagebox.showerror("Cannot add", str(exc), parent=self)
            return
        extra = ("\n\nWarnings:\n- " + "\n- ".join(self.warnings)) if getattr(self, "warnings", None) else ""
        if temp:
            question = (f"Add {host} ({ip}) for this session only?\n\nIt is NOT written to .env "
                        "and is gone when the app closes." + extra)
        else:
            question = text + extra + "\n\nSave this to .env?"
        if not messagebox.askyesno("Add to Pi list", question, parent=self):
            return
        if temp:
            TEMP_PIS.append((host, ip))
            try:
                self.app._apply_settings(load_settings(self.env_path))
            except Exception as exc:
                messagebox.showerror("Could not update the list", str(exc), parent=self)
                return
            self.app.log_message(f"Added {host} ({ip}) for this session only (not in .env).")
            self.note.set(f"Added {host} for this session. It is not saved to .env.")
        else:
            try:
                update_env_file(self.env_path, updates)
            except Exception as exc:
                messagebox.showerror("Could not save .env", str(exc), parent=self)
                return
            self.app.log_message("Added existing Pi to .env: " + text)
            self.note.set("Saved. The Pi list reloads in a moment. " + text)
        self.add_button.state(["disabled"])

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
                    "address?\n\nThe Pi is not changed. The address disappears when Windows "
                    "restarts, or when you click 'Remove temporary address'.", parent=self):
                self.temp_button.state(["!disabled"])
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
                self.temp_button.state(["!disabled"])
                self.note.set(msg + " Connecting again...")
                self.after(1500, lambda: self.winfo_exists() and self.connect())
            else:
                self.temp_button.state(["!disabled"])
                self.note.set("Could not add the address: " + msg)
            return
        if ok:
            self.temp_added = None
            self.temp_text.set("Add temporary PC address")
            self.temp_button.state(["!disabled"] if self.unreach else ["disabled"])
        else:
            self.temp_button.state(["!disabled"])
        self.note.set(msg)