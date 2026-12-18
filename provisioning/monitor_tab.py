"""The Monitor page: RAM, temperature and voltage per Pi, with one CSV log file per Pi."""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path

from provisioning import metrics
from provisioning.log_viewer import LogViewer
from provisioning.ui import page_header, card, fit_columns, CellTip, select_all_key, wrap_to_width

MIN_INTERVAL, MAX_INTERVAL = 10, 3600


class MonitorTab:
    def __init__(self, app, frame, log_dir: Path):
        self.app = app
        self.frame = frame
        self.log_dir = log_dir
        self.interval = tk.StringVar(value="60")
        self.toggle_text = tk.StringVar(value="Start logging")
        self.state_text = tk.StringVar(value="Not logging. Read now shows one reading and does not write a file.")
        self._samples = {}
        self._stop = None
        self._last_sev = {}
        self._last_row = {}
        self._logged_bad = {}
        self.viewer = None
        self._build()
        self.rebuild()

    @property
    def logging(self) -> bool:
        return self._stop is not None and not self._stop.is_set()

    def _build(self):
        f = self.frame
        right = page_header(f, "Monitor", subtitle_var=self.state_text)
        ttk.Label(right, text="Interval (s)", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        ttk.Spinbox(right, from_=MIN_INTERVAL, to=MAX_INTERVAL, increment=10, width=6,
                    textvariable=self.interval).pack(side="left")
        ttk.Button(right, text="Read all now", command=lambda: self.read_now(False)).pack(side="left", padx=6)
        ttk.Button(right, textvariable=self.toggle_text, command=self.toggle, style="Accent.TButton"
                   ).pack(side="left")

        tiles = ttk.Frame(f)
        tiles.pack(fill="x", pady=(0, 14))
        self.tiles = {}
        for i, label in enumerate(("Hottest", "Average temp", "Power problems", "Not reporting")):
            tiles.columnconfigure(i, weight=1, uniform="t")
            t = card(tiles, padding=(14, 10))
            t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 12, 0))
            ttk.Label(t, text=label, style="Small.TLabel").pack(anchor="w")
            value = ttk.Label(t, text="-", style="Big.TLabel")
            value.pack(anchor="w")
            sub = ttk.Label(t, text="no readings yet", style="Small.TLabel", wraplength=200)
            sub.pack(anchor="w", fill="x")
            wrap_to_width(sub, t, margin=30, minimum=80)
            self.tiles[label] = (value, sub)

        cols = ("pi", "time", "ram", "temp", "volts", "power", "status")
        box = ttk.Frame(f)
        box.pack(fill="both", expand=True, pady=4)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=7, selectmode="extended")
        for col, label, width, stretch in (("pi", "Pi", 70, False), ("time", "Last reading", 140, False),
                                           ("ram", "RAM used", 170, False), ("temp", "Temp", 70, False),
                                           ("volts", "Core volt", 80, False), ("power", "Power status", 220, True),
                                           ("status", "Status", 150, False)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=50, anchor="w", stretch=stretch)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        fit_columns(self.tree, stretch="power")
        CellTip(self.tree)
        select_all_key(self.tree)

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="Read selected Pis", command=lambda: self.read_now(True)).pack(side="left")
        ttk.Button(row, text="Open log folder", command=self.open_folder).pack(side="right")
        ttk.Button(row, text="View logs", command=self.open_viewer).pack(
            side="right", padx=(8, 0))
        ttk.Button(row, text="Open selected log", command=self.open_selected_log).pack(
            side="right", padx=8)

        info = ttk.Label(f, text="Ctrl-click or Shift-click to select several rows, Ctrl+A for all. Core volt is the voltage of the Pi's own processor, normally around 0.8 to 1.0 V. The Pi 4 "
                          "has no sensor for the 5 V power input. The Power status column shows what the Pi itself "
                          "reports: under-voltage (weak power supply or cable), frequency capping and throttling, "
                          "both right now and since the last boot. Temperatures from 70 C are shown in orange, "
                          "from 80 C in red (the Pi starts to throttle there).",
                  style="Muted.TLabel", wraplength=900)
        info.pack(anchor="w", fill="x", pady=(6, 0))
        wrap_to_width(info, f, margin=16)

    # ------------------------------------------------------------------
    def rebuild(self):
        """Rebuild the rows after the list of Pis changed. Keeps the latest reading of known Pis."""
        for item in self.tree.get_children():
            self.tree.delete(item)
        for name in self.app.device_names:
            values = self._last_row.get(name, (name, "", "", "", "", "", ""))
            self.tree.insert("", "end", iid=name, values=values, tags=(self._last_sev.get(name, ""),))
        self.tree.fit()

    def _targets(self, selected_only):
        """Rows selected in the table here, otherwise the Pis selected on the Devices page."""
        if selected_only:
            names = list(self.tree.selection()) or self.app.selected_names()
        else:
            names = list(self.app.device_names)
        return [n for n in names if n in self.app.device_names]

    def read_now(self, selected_only):
        names = self._targets(selected_only)
        if not names:
            messagebox.showinfo("Select a Pi", "Select one or more rows in the table (Ctrl-click or Shift-click "
                                               "for several), or Pis on the Devices page.")
            return
        self.read_names(names)

    def read_names(self, names):
        for name in names:
            self.tree.set(name, "status", "reading...")
            threading.Thread(target=self._sample, args=(name, False), daemon=True).start()

    def _sample(self, name, write):
        s = self.app.settings
        ip = self.app._ip_for(name)
        sample = metrics.failed("No IP in .env") if not ip else metrics.read_metrics(
            ip, s.username, s.ssh_private_key_path, s.wsl_distro)
        if write:
            try:
                metrics.append_csv(self.log_dir, name, ip or "", sample)
            except OSError as exc:
                sample["status"] = f"{sample['status']} (log failed: {exc})"
        self.app.events.put(("metrics", (name, sample, write)))

    def toggle(self):
        if self.logging:
            self._stop.set()
            self.toggle_text.set("Start logging")
            self.state_text.set("Logging stopped.")
            return
        try:
            interval = int(self.interval.get())
        except ValueError:
            interval = 0
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            messagebox.showerror("Invalid interval", f"Use a whole number from {MIN_INTERVAL} to {MAX_INTERVAL} seconds.")
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Cannot create log folder", str(exc))
            return
        self._stop = threading.Event()
        self.toggle_text.set("Stop logging")
        self.state_text.set(f"Logging every {interval} s to {self.log_dir}\\<hostname>.csv")
        threading.Thread(target=self._loop, args=(interval, self._stop), daemon=True).start()

    def _loop(self, interval, stop):
        while not stop.is_set():
            workers = [threading.Thread(target=self._sample, args=(name, True), daemon=True)
                       for name in list(self.app.device_names)]
            for w in workers:
                w.start()
            for w in workers:
                w.join(timeout=60)
            stop.wait(interval)

    # ------------------------------------------------------------------
    def show_sample(self, name, sample, logged):
        ram = ""
        if sample["ram_used"] is not None:
            ram = f"{sample['ram_used']} / {sample['ram_total']} MB ({sample['ram_pct']}%)"
        temp = "" if sample["temp"] is None else f"{sample['temp']:.1f} C"
        volts = "" if sample["volts"] is None else f"{sample['volts']:.4f} V"
        values = (name, sample["time"], ram, temp, volts, sample["power"], sample["status"])
        sev = metrics.severity(sample)
        self._last_row[name] = values
        if self.tree.exists(name):
            self.tree.item(name, values=values, tags=(sev,))
            self.tree.fit()
        self._last_sev[name] = sev
        self._samples[name] = sample
        self._update_tiles()
        # Only write to the activity log when a Pi gets worse, so a long run does not flood it.
        key = sample["status"] + "|" + sample["power"]
        if logged and sev == "bad":
            if self._logged_bad.get(name) != key:
                self._logged_bad[name] = key
                what = sample["status"] if not sample["ok"] else (sample["power"] or temp)
                self.app.log_message(f"Monitor {name}: {what}")
        else:
            self._logged_bad.pop(name, None)

    def _update_tiles(self):
        names = [n for n in self.app.device_names if n in self._samples]
        ok = [(n, self._samples[n]) for n in names if self._samples[n]["ok"]]
        temps = [(s["temp"], n) for n, s in ok if s["temp"] is not None]
        t = self.tiles
        if temps:
            hot, who = max(temps)
            t["Hottest"][0].configure(text=f"{hot:.0f} C")
            t["Hottest"][1].configure(text=who)
            t["Average temp"][0].configure(text=f"{sum(v for v, _n in temps) / len(temps):.0f} C")
            t["Average temp"][1].configure(text=f"{len(temps)} Pi(s) reporting")
        power = [n for n, s in ok if s.get("throttled_value")]
        t["Power problems"][0].configure(text=f"{len(power)} Pi(s)")
        t["Power problems"][1].configure(text=", ".join(power) if power else "none reported")
        quiet = [n for n in names if not self._samples[n]["ok"]]
        t["Not reporting"][0].configure(text=f"{len(quiet)} Pi(s)")
        t["Not reporting"][1].configure(text=", ".join(quiet) if quiet else "all answered")

    def open_folder(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(self.log_dir)

    def open_selected_log(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Select a Pi", "Click one row in the table first.")
            return
        if len(sel) > 1:
            self.open_viewer()      # several rows: compare them in the log viewer
            return
        path = self.log_dir / f"{sel[0]}.csv"
        if path.is_file():
            os.startfile(path)
        else:
            messagebox.showinfo("No log yet", f"There is no log file for {sel[0]} yet. Start logging first.")

    def open_viewer(self):
        """The log viewer window: the rows selected here when there are two or more, otherwise every logged Pi."""
        sel = list(self.tree.selection())
        select = sel if len(sel) > 1 else None
        if self.viewer is not None and self.viewer.alive:
            self.viewer.show(select=select or self.viewer.pis.get_children())
        else:
            self.viewer = LogViewer(self.app, self.log_dir, select=select)

    def retheme(self):
        if self.viewer is not None and self.viewer.alive:
            self.viewer.retheme()
