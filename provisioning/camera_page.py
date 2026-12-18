"""The 'RGB camera' page: change the RGB camera settings in ~/camera_config.json on the selected Pis.

The page reads cameras.rpi_noir.controls from every selected Pi (provisioning/camera_settings.py) and
writes the exposure with the playbook remote/camera_settings.yml, which also restarts the camera client
(it reads the controls only when it starts).
"""
from __future__ import annotations

import json
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from provisioning import camera_settings
from provisioning.ui import page_header, card, TargetChips, tree_box, autowrap

EV_LOW, EV_HIGH = -4.0, 4.0     # slider range; libcamera accepts -8 to 8, past +-4 is rarely useful
EV_STEP = 0.1


def _fmt_ev(value) -> str:
    return f"{value:+.1f}" if value else "0.0"


class CameraPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.ev = tk.DoubleVar(value=0.0)
        self.ev_text = tk.StringVar(value="0.0")
        self.preview = tk.StringVar()
        self.read_note = tk.StringVar(value="Not read yet.")
        self._read_gen = 0
        self._pending = {}
        self._build()
        self._set_ev(0.0)

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        page_header(f, "RGB camera", "Exposure of the RGB camera (RPi NoIR) in ~/camera_config.json on the Pis")
        TargetChips(f, self.app).pack(fill="x", pady=(0, 10))

        box = card(f, "1. Current settings on the Pis")
        box.pack(fill="x", pady=(0, 12))
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Button(row, text="Read from the selected Pis", command=self.read,
                   style="Accent.TButton").pack(side="left")
        ttk.Label(row, textvariable=self.read_note, style="Muted.TLabel").pack(side="left", padx=12)
        tbox, self.tree = tree_box(box, [("pi", "Pi", 90, False), ("ev", "Exposure (EV)", 110, False),
                                         ("other", "Other camera controls", 280, True),
                                         ("client", "Camera client", 150, False)], height=6)
        tbox.pack(fill="x", pady=(8, 0))

        box = card(f, "2. Exposure")
        box.pack(fill="x", pady=(0, 12))
        grid = ttk.Frame(box)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        ttk.Label(grid, text="Exposure (EV):").grid(row=0, column=0, sticky="w")
        self.scale = ttk.Scale(grid, from_=EV_LOW, to=EV_HIGH, orient="horizontal", variable=self.ev,
                               command=lambda _v: self._set_ev(self.ev.get()))
        self.scale.grid(row=0, column=1, sticky="ew", padx=8)
        spin = ttk.Spinbox(grid, from_=EV_LOW, to=EV_HIGH, increment=EV_STEP, width=6,
                           textvariable=self.ev_text, command=self._typed, format="%.1f")
        spin.grid(row=0, column=2, sticky="w")
        spin.bind("<Return>", lambda _e: self._typed())
        spin.bind("<FocusOut>", lambda _e: self._typed())
        ttk.Button(grid, text="Reset to 0", command=lambda: self._set_ev(0.0)).grid(row=0, column=3, padx=(8, 0))
        ends = ttk.Frame(grid)
        ends.grid(row=1, column=1, sticky="ew", padx=8)
        ttk.Label(ends, text=f"{EV_LOW:+.0f}  darker", style="Muted.TLabel").pack(side="left")
        ttk.Label(ends, text=f"brighter  {EV_HIGH:+.0f}", style="Muted.TLabel").pack(side="right")
        autowrap(ttk.Label(box, style="Muted.TLabel", wraplength=900, text=(
            "The camera keeps measuring the light itself (auto exposure); EV shifts the brightness it aims for. "
            "Each step of 1.0 halves (-1) or doubles (+1) the brightness, so -1.0 makes the photos about half as "
            "bright as 0. Lower it when skin or bright areas come out white, raise it when photos are too dark."
        ))).pack(fill="x", pady=(8, 0))

        box = card(f, "3. Save")
        box.pack(fill="x", pady=(0, 12))
        ttk.Label(box, text="Written to ~/camera_config.json on every selected Pi:",
                  style="Muted.TLabel").pack(anchor="w")
        self.preview_label = ttk.Label(box, textvariable=self.preview, font=("Consolas", 10), justify="left")
        self.preview_label.pack(anchor="w", pady=(4, 8))
        ttk.Button(box, text="Save and send to the selected Pis", command=self.save,
                   style="Accent.TButton").pack(anchor="w")
        autowrap(ttk.Label(box, style="Muted.TLabel", wraplength=900, text=(
            "Only the exposure changes; the rest of the file and other camera controls stay as they are, and "
            "the old file is kept next to it as a dated backup. On every Pi where the value changed, the "
            "camera client restarts to load it, which stops a capture or livestream for a few seconds. Pis "
            "that already have this value are left alone. The Activity page shows per Pi whether the camera "
            "took the new value."
        ))).pack(fill="x", pady=(8, 0))

    # ------------------------------------------------------------------
    def rebuild_targets(self):
        """Targets come from the shared selection on the Devices page."""

    def _set_ev(self, value):
        value = round(min(max(float(value), EV_LOW), EV_HIGH) / EV_STEP) * EV_STEP
        value = round(value, 1) + 0.0          # no -0.0
        if abs(self.ev.get() - value) > 1e-9:
            self.ev.set(value)
        self.ev_text.set(f"{value:.1f}")
        block = {"cameras": {"rpi_noir": {"controls": {"ExposureValue": value}}}}
        self.preview.set(json.dumps(block, indent=2))

    def _typed(self):
        try:
            value = float(self.ev_text.get().replace(",", "."))
        except ValueError:
            self.ev_text.set(f"{self.ev.get():.1f}")
            return
        self._set_ev(value)

    def _need_targets(self):
        names = self.app.selected_names()
        if not names:
            messagebox.showinfo("No Pis selected", "Select at least one Pi on the Devices page.")
        return names

    # ------------------------------------------------------------------
    def read(self):
        names = self._need_targets()
        if not names:
            return
        self._read_gen += 1
        gen = self._read_gen
        self._pending = {}
        for item in self.tree.get_children():
            self.tree.delete(item)
        for name in names:
            ip = self.app._ip_for(name)
            if not ip:
                self.tree.insert("", "end", iid=name, values=(name, "-", "No IP in .env (use Find IPs first)", "-"))
                continue
            self.tree.insert("", "end", iid=name, values=(name, "reading...", "", ""))
            self._pending[name] = None
            threading.Thread(target=self._read_worker, args=(gen, name, ip), daemon=True).start()
        self.read_note.set(f"Reading {len(self._pending)} Pi(s)..." if self._pending else "Nothing to read.")

    def _read_worker(self, gen, name, ip):
        s = self.app.settings
        try:
            result = camera_settings.read_controls(ip, s.username, s.ssh_private_key_path, s.wsl_distro)
        except Exception as exc:
            result = {"ok": False, "controls": {}, "service": "-", "error": f"{type(exc).__name__}: {exc}"}
        self.app.events.put(("camera", (gen, name, result)))

    def show_read(self, gen, name, result):
        """Called on the UI thread with the result of one Pi."""
        if gen != self._read_gen or not self.tree.exists(name):
            return
        controls = dict(result.get("controls") or {})
        ev = controls.pop("ExposureValue", None)
        if result.get("ok"):
            ev_text = _fmt_ev(ev) if isinstance(ev, (int, float)) else "0.0 (not set)"
            other = ", ".join(f"{k}={v}" for k, v in controls.items()) or "-"
        else:
            ev_text, other = "-", "ERROR: " + result.get("error", "")
        client = result.get("service", "-")
        self.tree.item(name, values=(name, ev_text, other, "not running" if client == "-" else client))
        self._pending[name] = (float(ev) if isinstance(ev, (int, float)) else 0.0) if result.get("ok") else "error"
        if any(v is None for v in self._pending.values()):
            return
        values = sorted({v for v in self._pending.values() if v != "error"})
        errors = sum(1 for v in self._pending.values() if v == "error")
        if not values:
            self.read_note.set("Could not read any Pi.")
            return
        if len(values) == 1:
            self._set_ev(values[0])
            note = f"All read Pis use {_fmt_ev(values[0])} EV; the slider is set to it."
        else:
            note = "The Pis use different values; the slider was not changed."
        if errors:
            note += f" {errors} Pi(s) could not be read."
        self.read_note.set(note)

    # ------------------------------------------------------------------
    def save(self):
        names = self._need_targets()
        if not names:
            return
        self._typed()
        value = round(self.ev.get(), 1) + 0.0
        if not camera_settings.EV_MIN <= value <= camera_settings.EV_MAX:
            messagebox.showerror("Invalid exposure", "The exposure must be between -8 and +8.")
            return
        self.app.run_playbook("camera_settings.yml", names, {"rpi_controls": {"ExposureValue": value}},
                              f"Set the RGB exposure to {_fmt_ev(value)} EV and restart the camera client")
