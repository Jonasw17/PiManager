"""The 'Monitoring' tab: RAM, temperature and voltage per Pi, with one CSV log file per Pi."""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path

from provisioning import metrics

MIN_INTERVAL, MAX_INTERVAL = 10, 3600


class MonitorTab:
    def __init__(self, app, frame, log_dir: Path):
        self.app = app
        self.frame = frame
        self.log_dir = log_dir
        self.interval = tk.StringVar(value="60")
        self.toggle_text = tk.StringVar(value="Start logging")
        self.state_text = tk.StringVar(value="Not logging. Read now shows a single reading and does not write a file.")
        self._stop = None
        self._last_sev = {}
        self._last_row = {}
        self._logged_bad = {}
        self._build()
        self.rebuild()

    @property
    def logging(self) -> bool:
        return self._stop is not None and not self._stop.is_set()

    def _build(self):
        f = self.frame
        ttk.Label(f, text="Monitor RAM, temperature and voltage", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(f, text="Each reading is taken over SSH (through WSL). While logging is on, every Pi gets its own "
                          "CSV file in logs\\metrics\\<hostname>.csv, one row per reading, also when a Pi does not "
                          "answer. The table always shows the latest reading.",
                  wraplength=900).pack(anchor="w", pady=8)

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

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="Read all now", command=lambda: self.read_now(False)).pack(side="left")
        ttk.Button(row, text="Read selected", command=lambda: self.read_now(True)).pack(side="left", padx=8)
        ttk.Label(row, text="Interval (seconds):").pack(side="left", padx=(16, 4))
        ttk.Spinbox(row, from_=MIN_INTERVAL, to=MAX_INTERVAL, increment=10, width=6,
                    textvariable=self.interval).pack(side="left")
        ttk.Button(row, textvariable=self.toggle_text, command=self.toggle, style="Accent.TButton"
                   ).pack(side="left", padx=8)
        ttk.Button(row, text="Open log folder", command=self.open_folder).pack(side="right")
        ttk.Button(row, text="Open log of selected Pi", command=self.open_selected_log).pack(side="right", padx=8)

        ttk.Label(f, textvariable=self.state_text, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(8, 0))
        ttk.Label(f, text="Core volt is the voltage of the Pi's own processor, normally around 0.8 to 1.0 V. The Pi 4 "
                          "has no sensor for the 5 V power input. The Power status column shows what the Pi itself "
                          "reports: under-voltage (weak power supply or cable), frequency capping and throttling, "
                          "both right now and since the last boot. Temperatures from 70 C are shown in orange, "
                          "from 80 C in red (the Pi starts to throttle there).",
                  style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(6, 0))

    # ------------------------------------------------------------------
    def rebuild(self):
        """Rebuild the rows after the list of Pis changed. Keeps the latest reading of known Pis."""
        for item in self.tree.get_children():
            self.tree.delete(item)
        for name in self.app.device_names:
            values = self._last_row.get(name, (name, "", "", "", "", "", ""))
            self.tree.insert("", "end", iid=name, values=values, tags=(self._last_sev.get(name, ""),))

    def _targets(self, selected_only):
        names = list(self.tree.selection()) if selected_only else list(self.app.device_names)
        return [n for n in names if n in self.app.device_names]

    def read_now(self, selected_only):
        names = self._targets(selected_only)
        if not names:
            messagebox.showinfo("Select a Pi", "Select one or more rows first.")
            return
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
        self._last_sev[name] = sev
        # Only write to the activity log when a Pi gets worse, so a long run does not flood it.
        key = sample["status"] + "|" + sample["power"]
        if logged and sev == "bad":
            if self._logged_bad.get(name) != key:
                self._logged_bad[name] = key
                what = sample["status"] if not sample["ok"] else (sample["power"] or temp)
                self.app.log_message(f"Monitor {name}: {what}")
        else:
            self._logged_bad.pop(name, None)

    def open_folder(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(self.log_dir)

    def open_selected_log(self):
        sel = self.tree.selection()
        if len(sel) != 1:
            messagebox.showinfo("Select a Pi", "Select exactly one Pi first.")
            return
        path = self.log_dir / f"{sel[0]}.csv"
        if path.is_file():
            os.startfile(path)
        else:
            messagebox.showinfo("No log yet", f"There is no log file for {sel[0]} yet. Start logging first.")
