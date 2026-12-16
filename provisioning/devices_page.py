"""The Devices page: one card per Pi, a shared selection and an action bar for the selected Pis."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from provisioning.theme import FONT
from provisioning.ui import page_header, badge, set_badge, card

CARD_WIDTH = 250
FILTERS = [("all", "All"), ("online", "Online"), ("offline", "Offline"), ("warning", "Warning"),
           ("unknown", "Not checked")]


def check_texts(info: dict):
    """Return (port, ssh): a short result for each of the two checks behind the status."""
    reach = info.get("reach")
    login = info.get("ssh_login")
    port = {True: "open", False: "closed"}.get(reach, "not checked")
    if reach is False:
        ssh = "-"
    elif login == "testing..." or (login is None and reach is True):
        ssh = "checking..."
    else:
        ssh = login or "not checked"
    return port, ssh


def pi_status(info: dict, has_ip: bool):
    """Return (kind, label, note) for a Pi from what the app knows about it.

    Online means both checks passed: port 22 answers and the SSH login with the app's key works.
    """
    if not has_ip:
        return "unknown", "No IP", "Set its address in Settings or use Find Pis"
    reach = info.get("reach")
    login = info.get("ssh_login")
    if reach is False:
        return "offline", "Offline", info.get("seen") or "Port 22 not reachable"
    if login and login not in ("OK", "testing..."):
        return "warning", "SSH failed", f"Port 22 open, but the SSH login failed: {login}"
    if login == "OK":
        problems = [info.get("job_problem")]
        if info.get("sev") in ("warn", "bad"):
            problems.append(info.get("sample_note"))
        problems = [p for p in problems if p]
        if problems:
            return "warning", "Warning", problems[0]
        return "online", "Online", info.get("ssh_info") or "Port 22 open and SSH login works"
    if reach is True:
        return "unknown", "Checking SSH", "Port 22 open, testing the SSH login..."
    return "unknown", "Not checked", "Waiting for the first check"


class DevicesPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.filter = "all"
        self.cards = {}
        self.summary = tk.StringVar()
        self.count_text = tk.StringVar()
        self.activity_text = tk.StringVar(value="No jobs yet")
        self.found_text = tk.StringVar()
        self._cols = 0
        self._build()

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        right = page_header(f, "Devices", subtitle_var=self.summary)
        ttk.Button(right, text="Find Pis on network", command=self.app.find_ips).pack(side="left")
        ttk.Button(right, text="Add existing Pi", command=self.app.open_adopt).pack(side="left", padx=6)
        ttk.Button(right, text="Provision new Pis", style="Accent.TButton",
                   command=lambda: self.app.show_page("provision")).pack(side="left")

        # Shown after Find Pis when addresses differ from .env
        self.found_bar = card(f, padding=10, style="Warn.TFrame")
        ttk.Label(self.found_bar, textvariable=self.found_text, wraplength=640).pack(side="left", fill="x",
                                                                                     expand=True)
        ttk.Button(self.found_bar, text="Save to .env", style="Accent.TButton",
                   command=self.app.save_found_ips).pack(side="right")

        self.filter_row = ttk.Frame(f)
        self.filter_row.pack(fill="x", pady=(0, 12))
        self.filter_buttons = {}
        for key, label in FILTERS:
            btn = ttk.Button(self.filter_row, style="Chip.TButton", command=lambda k=key: self.set_filter(k))
            btn.pack(side="left", padx=(0, 6))
            self.filter_buttons[key] = (btn, label)
        ttk.Button(self.filter_row, text="Select none", style="Link.TButton",
                   command=lambda: self.app.select_all(False)).pack(side="right")
        ttk.Button(self.filter_row, text="Select all", style="Link.TButton",
                   command=lambda: self.app.select_all(True)).pack(side="right", padx=6)

        self.grid = ttk.Frame(f)
        self.grid.pack(fill="x")
        self.grid.bind("<Configure>", self._on_resize)

        # The action bar and the activity line stay at the bottom of the window (see show_dock).
        self.dock = ttk.Frame(self.app.content, padding=(28, 10, 28, 0))
        bar = ttk.Frame(self.dock, style="Bar.TFrame", padding=(14, 10))
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.count_text, style="Bar.TLabel").pack(side="left", padx=(0, 12))
        a = self.app
        for text, cmd, primary in (("Configure", a.configure_selected, True),
                                   ("Test SSH", a.ssh_test_selected, False),
                                   ("Open terminal", a.open_terminals, False),
                                   ("Send file", lambda: a.show_page("files"), False),
                                   ("Reboot", a.reboot_selected, False),
                                   ("Forget host key", a.forget_selected_keys, False)):
            ttk.Button(bar, text=text, command=cmd,
                       style="BarPrimary.TButton" if primary else "Bar.TButton").pack(side="left", padx=3)
        ttk.Label(bar, text="Shift-click selects a range", style="BarMuted.TLabel").pack(side="right")

        act = card(self.dock, padding=(14, 8))
        act.pack(fill="x", pady=(8, 0))
        ttk.Label(act, text="Activity", font=(FONT, 10, "bold")).pack(side="left")
        ttk.Label(act, textvariable=self.activity_text, style="Muted.TLabel", wraplength=640).pack(
            side="left", padx=12, fill="x", expand=True)
        ttk.Button(act, text="Show log", style="Link.TButton",
                   command=lambda: self.app.show_page("activity")).pack(side="right")

        self.rebuild()

    # ------------------------------------------------------------------
    def rebuild(self):
        """Recreate the cards after the list of Pis changed."""
        for widget in self.grid.winfo_children():
            widget.destroy()
        self.cards = {}
        self.app.range.clear()
        for name in self.app.device_names:
            self.cards[name] = self._make_card(name)
        self._cols = 0
        self.refresh_all()

    def _make_card(self, name):
        c = ttk.Frame(self.grid, style="Card.TFrame", padding=12)
        top = ttk.Frame(c)
        top.pack(fill="x")
        var = self.app.sel[name]
        check = ttk.Checkbutton(top, variable=var)
        check.pack(side="left")
        self.app.range.add(check, var)
        ttk.Label(top, text=name, font=(FONT, 12, "bold")).pack(side="left", padx=(2, 0))
        b = badge(top)
        b.pack(side="right")
        note = ttk.Label(c, style="Muted.TLabel", wraplength=CARD_WIDTH - 30)
        note.pack(anchor="w", pady=(6, 2))
        checks = ttk.Label(c, style="Small.TLabel", wraplength=CARD_WIDTH - 30)
        checks.pack(anchor="w", pady=(0, 10))
        stats = ttk.Frame(c)
        stats.pack(fill="x")
        values = {}
        for i, label in enumerate(("CPU temp", "RAM", "Power")):
            stats.columnconfigure(i, weight=1, uniform="s")
            ttk.Label(stats, text=label, style="Small.TLabel").grid(row=0, column=i, sticky="w")
            v = ttk.Label(stats, text="-", font=(FONT, 12, "bold"))
            v.grid(row=1, column=i, sticky="w")
            values[label] = v
        ttk.Button(c, text="Details", style="Link.TButton",
                   command=lambda n=name: self.app.open_detail(n)).pack(anchor="w", pady=(8, 0))
        for widget in (c, top, note, checks, stats):
            widget.bind("<Double-1>", lambda _e, n=name: self.app.open_detail(n))
        return {"frame": c, "badge": b, "note": note, "checks": checks, "values": values, "kind": "unknown"}

    def _on_resize(self, event):
        cols = max(1, event.width // CARD_WIDTH)
        if cols != self._cols:
            self._cols = cols
            self._layout()

    def _layout(self):
        cols = max(self._cols, 1)
        for c in range(8):
            self.grid.columnconfigure(c, weight=1 if c < cols else 0, uniform="cards" if c < cols else "")
        i = 0
        for name in self.app.device_names:
            entry = self.cards.get(name)
            if entry is None:
                continue
            frame = entry["frame"]
            if self.filter != "all" and entry["kind"] != self.filter:
                frame.grid_remove()
                continue
            frame.grid(row=i // cols, column=i % cols, sticky="nsew", padx=(0, 12), pady=(0, 12))
            i += 1

    def set_filter(self, key):
        self.filter = key
        self._update_filters()
        self._layout()

    def _update_filters(self):
        kinds = [e["kind"] for e in self.cards.values()]
        for key, (btn, label) in self.filter_buttons.items():
            count = len(kinds) if key == "all" else kinds.count(key)
            btn.configure(text=f"{label} {count}", style="ChipOn.TButton" if key == self.filter else "Chip.TButton")

    # ------------------------------------------------------------------
    def refresh(self, name):
        entry = self.cards.get(name)
        if entry is None:
            return
        info = self.app.pi_info.get(name, {})
        ip = self.app._ip_for(name)
        kind, label, note = pi_status(info, bool(ip))
        old_kind = entry["kind"]
        entry["kind"] = kind
        set_badge(entry["badge"], label, kind)
        entry["note"].configure(text=(ip + " · " if ip else "") + note)
        port, ssh = check_texts(info)
        entry["checks"].configure(text=f"Port 22: {port}  ·  SSH login: {ssh}" if ip else "")
        v = entry["values"]
        v["CPU temp"].configure(text=info.get("temp") or "-")
        v["RAM"].configure(text=info.get("ram") or "-")
        v["Power"].configure(text=info.get("power") or "-")
        self.refresh_selection(name)
        if old_kind != kind:
            self._update_filters()
            self._update_summary()
            if self.filter != "all":
                self._layout()

    def refresh_all(self):
        for name in self.app.device_names:
            self.refresh(name)
        self._update_filters()
        self._update_summary()
        self._layout()
        self.refresh_selection()

    def refresh_selection(self, name=None):
        names = [name] if name else list(self.cards)
        for n in names:
            entry = self.cards.get(n)
            if entry is not None:
                entry["frame"].configure(style="CardSel.TFrame" if self.app.sel[n].get() else "Card.TFrame")
                entry["frame"].configure(padding=11 if self.app.sel[n].get() else 12)
        count = len(self.app.selected_names())
        self.count_text.set(f"{count} of {len(self.app.device_names)} selected")

    def _update_summary(self):
        kinds = [e["kind"] for e in self.cards.values()]
        parts = [f"{len(kinds)} Pis", f"{kinds.count('online')} online"]
        if kinds.count("offline"):
            parts.append(f"{kinds.count('offline')} offline")
        if kinds.count("warning"):
            parts.append(f"{kinds.count('warning')} need attention")
        self.summary.set(" · ".join(parts))

    def show_found(self, text):
        if text:
            self.found_text.set(text)
            if not self.found_bar.winfo_manager():
                self.found_bar.pack(fill="x", pady=(0, 12), before=self.filter_row)
        elif self.found_bar.winfo_manager():
            self.found_bar.pack_forget()

    def show_dock(self, visible):
        if visible and not self.dock.winfo_manager():
            self.dock.pack(side="bottom", fill="x")
        elif not visible and self.dock.winfo_manager():
            self.dock.pack_forget()

    def retheme(self):
        from provisioning.ui import rebadge
        rebadge(self.grid)
