"""The Pi detail page: everything about one Pi, including its hostname and IP address."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from provisioning.theme import FONT
from provisioning.ui import badge, set_badge, card
from provisioning.devices_page import pi_status


class DetailPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.name = None
        self.title = tk.StringVar(value="No Pi selected")
        self.subtitle = tk.StringVar()
        self.problem = tk.StringVar()
        self.ssh_text = tk.StringVar(value="Not tested yet")
        self.result = tk.StringVar()
        self.hostname = tk.StringVar()
        self.ip = tk.StringVar()
        self.prefix = tk.StringVar(value=str(app.settings.prefix_len))
        self.gateway = tk.StringVar(value=app.settings.gateway)
        self.dns = tk.StringVar(value=app.settings.dns)
        self.tiles = {}
        self._build()

    def _build(self):
        f = self.frame
        crumb = ttk.Frame(f)
        crumb.pack(fill="x")
        ttk.Button(crumb, text="Devices", style="Link.TButton",
                   command=lambda: self.app.show_page("devices")).pack(side="left")
        ttk.Label(crumb, textvariable=self.title, style="Muted.TLabel").pack(side="left")

        head = ttk.Frame(f)
        head.pack(fill="x", pady=(4, 14))
        ttk.Label(head, textvariable=self.title, style="H1.TLabel").pack(side="left")
        self.badge = badge(head)
        self.badge.pack(side="left", padx=10)
        ttk.Label(head, textvariable=self.subtitle, style="Muted.TLabel").pack(side="left")
        btns = ttk.Frame(head)
        btns.pack(side="right")
        for text, cmd, style in (("Open terminal", self._terminal, "TButton"),
                                 ("Test SSH", self._test, "TButton"),
                                 ("Reboot", self._reboot, "TButton")):
            ttk.Button(btns, text=text, command=cmd, style=style).pack(side="left", padx=(6, 0))

        self.banner = card(f, padding=(14, 10), style="Warn.TFrame")
        ttk.Label(self.banner, textvariable=self.problem, wraplength=640).pack(side="left", fill="x", expand=True)
        ttk.Button(self.banner, text="Forget host key and test again", command=self._forget_and_test).pack(
            side="right")

        self.tile_row = ttk.Frame(f)
        self.tile_row.pack(fill="x", pady=(0, 14))
        for i, label in enumerate(("CPU temp", "RAM used", "Core voltage", "Power")):
            self.tile_row.columnconfigure(i, weight=1, uniform="t")
            t = card(self.tile_row, padding=(14, 10))
            t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 12, 0))
            ttk.Label(t, text=label, style="Small.TLabel").pack(anchor="w")
            value = ttk.Label(t, text="-", style="Big.TLabel")
            value.pack(anchor="w")
            sub = ttk.Label(t, text="", style="Small.TLabel")
            sub.pack(anchor="w")
            self.tiles[label] = (value, sub)

        row = ttk.Frame(f)
        row.pack(fill="x")
        row.columnconfigure(0, weight=3, uniform="r")
        row.columnconfigure(1, weight=2, uniform="r")

        left = card(row, "Connection")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(left, textvariable=self.ssh_text, wraplength=460, justify="left").pack(anchor="w")
        lb = ttk.Frame(left)
        lb.pack(anchor="w", pady=(12, 0))
        ttk.Button(lb, text="Forget host key", command=self._forget).pack(side="left")
        ttk.Button(lb, text="Read metrics now", command=self._read).pack(side="left", padx=6)
        ttk.Label(left, text="History", style="H3.TLabel").pack(anchor="w", pady=(16, 6))
        self.history = tk.Text(left, height=6, wrap="word", state="disabled")
        self.history.pack(fill="both", expand=True)

        form = card(row, "Name and address")
        form.grid(row=0, column=1, sticky="nsew")
        for label, var in (("Hostname", self.hostname), ("IP address", self.ip),
                           ("Prefix length", self.prefix), ("Gateway", self.gateway),
                           ("DNS servers", self.dns)):
            ttk.Label(form, text=label, style="Small.TLabel").pack(anchor="w", pady=(6, 2))
            ttk.Entry(form, textvariable=var).pack(fill="x")
        b1 = ttk.Frame(form)
        b1.pack(fill="x", pady=(12, 0))
        ttk.Button(b1, text="Apply hostname", command=self.app.net_apply_hostname).pack(side="left")
        ttk.Button(b1, text="Apply static IP", style="Accent.TButton",
                   command=self.app.net_apply_static).pack(side="left", padx=6)
        ttk.Button(form, text="Switch back to DHCP", style="Link.TButton",
                   command=self.app.net_apply_dhcp).pack(anchor="w", pady=(6, 0))
        ttk.Label(form, textvariable=self.result, style="Muted.TLabel", wraplength=300).pack(anchor="w", pady=(6, 0))
        ttk.Label(form, text="After a static IP change the Pi reconnects on the new address within a few "
                             "seconds. A wrong or used address can make it unreachable: try one Pi first.",
                  style="Warn.TLabel", wraplength=300).pack(anchor="w", pady=(8, 0))

    # ------------------------------------------------------------------
    def show(self, name):
        if name != self.name:
            self.result.set("")
        self.name = name
        self.hostname.set(name)
        self.ip.set(self.app._ip_for(name))
        self.refresh()

    def refresh(self, name=None):
        if self.name is None or (name and name != self.name):
            return
        n = self.name
        if n not in self.app.device_names:
            self.title.set(f"{n} (removed)")
            return
        info = self.app.pi_info.get(n, {})
        ip = self.app._ip_for(n)
        kind, label, note = pi_status(info, bool(ip))
        self.title.set(n)
        set_badge(self.badge, label, kind)
        found = self.app.found_ips.get(n)
        extra = f" · found on network as {found}" if found and found != ip else ""
        self.subtitle.set((ip or "no IP address") + extra)
        if kind == "warning":
            self.problem.set(note + ". If the Pi was reflashed, its host key changed: forget the old key, "
                                    "then test again.")
            if not self.banner.winfo_manager():
                self.banner.pack(fill="x", pady=(0, 14), before=self.tile_row)
        elif self.banner.winfo_manager():
            self.banner.pack_forget()
        s = info.get("sample") or {}
        t = self.tiles
        t["CPU temp"][0].configure(text=info.get("temp") or "-")
        t["CPU temp"][1].configure(text=s.get("time", "") if s else "no reading yet")
        t["RAM used"][0].configure(text=info.get("ram") or "-")
        t["RAM used"][1].configure(text=(f"{s['ram_used']} of {s['ram_total']} MB"
                                         if s.get("ram_used") is not None else ""))
        t["Core voltage"][0].configure(text=f"{s['volts']:.2f} V" if s.get("volts") is not None else "-")
        t["Core voltage"][1].configure(text="normal 0.8 to 1.0 V")
        t["Power"][0].configure(text=info.get("power") or "-")
        t["Power"][1].configure(text=s.get("power", "") if s.get("power") not in ("", "OK", None) else "")
        lines = [f"Port 22: {info.get('port', 'not checked')}",
                 f"SSH login: {info.get('ssh_login', 'not tested')}"]
        if info.get("ssh_info"):
            lines.append(info["ssh_info"])
        if info.get("job_problem"):
            lines.append("Last job: " + info["job_problem"])
        self.ssh_text.set("\n".join(lines))
        self._history()

    def _history(self):
        rows = [line for line in self.app.log_lines if self.name and self.name in line][-200:]
        self.history.configure(state="normal")
        self.history.delete("1.0", "end")
        self.history.insert("end", "\n".join(rows) if rows else "Nothing logged for this Pi yet.")
        self.history.see("end")
        self.history.configure(state="disabled")

    def log_added(self, line):
        if self.name and self.name in line and self.app.current_page == "detail":
            self._history()

    # ------------------------------------------------------------------
    def _need(self):
        if not self.name:
            return None
        return [self.name]

    def _test(self):
        if self._need():
            self.app._start_ssh_tests([self.name])

    def _terminal(self):
        if self._need():
            self.app.open_terminals([self.name])

    def _reboot(self):
        if self._need():
            self.app.run_playbook("reboot.yml", [self.name], {}, "Reboot")

    def _forget(self):
        if self._need():
            self.app.forget_selected_keys([self.name])

    def _forget_and_test(self):
        if self._need():
            self.app.forget_selected_keys([self.name], then_test=True)

    def _read(self):
        if self._need():
            self.app.monitor.read_names([self.name])
