"""The 'RGB camera' page: change the RGB camera settings in ~/camera_config.json on the selected Pis.

The page reads cameras.rpi_noir.controls from every selected Pi (provisioning/camera_settings.py) and
writes them with the playbook remote/camera_settings.yml, which also restarts the camera client
(it reads the controls only when it starts).

Two modes:
- fixed: auto exposure and auto white balance off, the same exposure time, gain and colour gains on every
  camera, so the same surface looks the same in every camera. The brightness slider changes the gain
  (and below gain 1 the exposure time).
- auto: every camera measures the light itself; the slider is libcamera's ExposureValue (EV), which
  shifts the brightness auto exposure aims for. EV does nothing while auto exposure is off.
"""
from __future__ import annotations

import json
import re
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from provisioning import camera_settings as cs
from provisioning.ui import page_header, card, TargetChips, tree_box, autowrap

EV_LOW, EV_HIGH = -4.0, 4.0     # auto slider range; libcamera accepts -8 to 8, past +-4 is rarely useful
STEP = 0.1

HELP = {
    "fixed": (
        "Every camera uses the same exposure time, gain and white balance, so skin, curtains and floor look "
        "the same in every camera. The brightness no longer follows the light: when the lamps change, adjust "
        "it here. 0 = 40 ms x gain 5.0. Each step of 1.0 halves (-1) or doubles (+1) the brightness, so -1.0 "
        "makes the photos about half as bright. Lower it when shoulders, chest or other skin come out white; "
        "raise it when the photos are too dark or noisy. The exposure time stays at 40 ms and only the gain "
        "changes, until the gain reaches 1; darker than that shortens the time."
    ),
    "auto": (
        "Every camera measures the light itself (auto exposure and auto white balance); EV shifts the "
        "brightness it aims for. Each step of 1.0 halves (-1) or doubles (+1) the brightness. Cameras that "
        "see more bright floor come out darker than cameras that see more curtain, and a person filling the "
        "frame changes the exposure."
    ),
}


MODE_LABELS = {"fixed": "Fixed (same on every camera)", "auto": "Auto (every camera measures itself)"}


def _fmt(value) -> str:
    return f"{value:+.1f}" if value else "0.0"


class CameraPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.mode = tk.StringVar(value="fixed")
        self.value = tk.DoubleVar(value=0.0)
        self.value_text = tk.StringVar(value="0.0")
        self.wb_red = tk.StringVar(value=f"{cs.DEFAULT_WB[0]:.2f}")
        self.wb_blue = tk.StringVar(value=f"{cs.DEFAULT_WB[1]:.2f}")
        self.result_text = tk.StringVar()
        self.help_text = tk.StringVar()
        self.preview = tk.StringVar()
        self.read_note = tk.StringVar(value="Not read yet.")
        self._read_gen = 0
        self._pending = {}
        self._build()
        self._mode_changed()

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        page_header(f, "RGB camera", "Exposure and white balance of the RGB camera (RPi NoIR) in "
                                     "~/camera_config.json on the Pis")
        TargetChips(f, self.app).pack(fill="x", pady=(0, 10))

        box = card(f, "1. Current settings on the Pis")
        box.pack(fill="x", pady=(0, 12))
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Button(row, text="Read from the selected Pis", command=self.read,
                   style="Accent.TButton").pack(side="left")
        ttk.Label(row, textvariable=self.read_note, style="Muted.TLabel").pack(side="left", padx=12)
        tbox, self.tree = tree_box(box, [("pi", "Pi", 80, False), ("exp", "Exposure", 260, False),
                                         ("wb", "White balance", 150, False),
                                         ("other", "Other camera controls", 200, True),
                                         ("client", "Camera client", 140, False)], height=6)
        tbox.pack(fill="x", pady=(8, 0))

        box = card(f, "2. Exposure")
        box.pack(fill="x", pady=(0, 12))
        modes = ttk.Frame(box)
        modes.pack(fill="x", pady=(0, 8))
        ttk.Label(modes, text="Mode:").pack(side="left")
        self.mode_box = ttk.Combobox(modes, state="readonly", width=36, values=list(MODE_LABELS.values()))
        self.mode_box.pack(side="left", padx=(8, 0))
        self.mode_box.bind("<<ComboboxSelected>>", lambda _e: self._mode_picked())

        grid = ttk.Frame(box)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.value_label = ttk.Label(grid, text="Brightness (stops):")
        self.value_label.grid(row=0, column=0, sticky="w")
        self.scale = ttk.Scale(grid, from_=cs.STOPS_MIN, to=cs.STOPS_MAX, orient="horizontal",
                               variable=self.value, command=lambda _v: self._set_value(self.value.get()))
        self.scale.grid(row=0, column=1, sticky="ew", padx=8)
        self.spin = ttk.Spinbox(grid, from_=cs.STOPS_MIN, to=cs.STOPS_MAX, increment=STEP, width=6,
                                textvariable=self.value_text, command=self._typed, format="%.1f")
        self.spin.grid(row=0, column=2, sticky="w")
        self.spin.bind("<Return>", lambda _e: self._typed())
        self.spin.bind("<FocusOut>", lambda _e: self._typed())
        ttk.Button(grid, text="Reset to 0", command=lambda: self._set_value(0.0)).grid(row=0, column=3,
                                                                                       padx=(8, 0))
        ends = ttk.Frame(grid)
        ends.grid(row=1, column=1, sticky="ew", padx=8)
        self.low_label = ttk.Label(ends, style="Muted.TLabel")
        self.low_label.pack(side="left")
        self.high_label = ttk.Label(ends, style="Muted.TLabel")
        self.high_label.pack(side="right")
        ttk.Label(grid, textvariable=self.result_text, style="Muted.TLabel").grid(
            row=2, column=1, sticky="w", padx=8, pady=(4, 0))

        self.wb_row = ttk.Frame(box)
        ttk.Label(self.wb_row, text="White balance:  red").pack(side="left")
        for var, label in ((self.wb_red, "  blue"), (self.wb_blue, None)):
            sp = ttk.Spinbox(self.wb_row, from_=cs.WB_MIN, to=cs.WB_MAX, increment=0.01, width=6,
                             textvariable=var, format="%.2f", command=self._wb_changed)
            sp.pack(side="left", padx=(6, 0))
            sp.bind("<Return>", lambda _e: self._wb_changed())
            sp.bind("<FocusOut>", lambda _e: self._wb_changed())
            if label:
                ttk.Label(self.wb_row, text=label).pack(side="left", padx=(8, 0))
        ttk.Button(self.wb_row, text="Default", command=self._wb_default).pack(side="left", padx=(8, 0))
        ttk.Label(self.wb_row, style="Muted.TLabel",
                  text="  (colour gains; more red = warmer, more blue = colder)").pack(side="left")
        self.wb_row.pack(fill="x", pady=(10, 0))

        self.help_label = autowrap(ttk.Label(box, style="Muted.TLabel", wraplength=900,
                                             textvariable=self.help_text))
        self.help_label.pack(fill="x", pady=(8, 0))

        box = card(f, "3. Save")
        box.pack(fill="x", pady=(0, 12))
        ttk.Label(box, text="Written to ~/camera_config.json on every selected Pi:",
                  style="Muted.TLabel").pack(anchor="w")
        self.preview_label = ttk.Label(box, textvariable=self.preview, font=("Consolas", 10), justify="left")
        self.preview_label.pack(anchor="w", pady=(4, 8))
        ttk.Button(box, text="Save and send to the selected Pis", command=self.save,
                   style="Accent.TButton").pack(anchor="w")
        autowrap(ttk.Label(box, style="Muted.TLabel", wraplength=900, text=(
            "Only these camera controls change; the rest of the file and other camera controls stay as they "
            "are, and the old file is kept next to it as a dated backup. On every Pi where something changed, "
            "the camera client restarts to load it, which stops a capture or livestream for a few seconds. "
            "Pis that already have these values are left alone. The Activity page shows per Pi whether the "
            "camera took the new values."
        ))).pack(fill="x", pady=(8, 0))

    # ------------------------------------------------------------------
    def rebuild_targets(self):
        """Targets come from the shared selection on the Devices page."""

    def _range(self):
        return (cs.STOPS_MIN, cs.STOPS_MAX) if self.mode.get() == "fixed" else (EV_LOW, EV_HIGH)

    def _mode_picked(self):
        label = self.mode_box.get()
        self.mode.set(next(k for k, v in MODE_LABELS.items() if v == label))
        self._mode_changed()

    def _mode_changed(self):
        fixed = self.mode.get() == "fixed"
        self.mode_box.set(MODE_LABELS[self.mode.get()])
        low, high = self._range()
        self.scale.configure(from_=low, to=high)
        self.spin.configure(from_=low, to=high)
        self.value_label.configure(text="Brightness (stops):" if fixed else "Exposure (EV):")
        self.low_label.configure(text=f"{low:+.0f}  darker")
        self.high_label.configure(text=f"brighter  {high:+.0f}")
        if fixed:
            self.wb_row.pack(fill="x", pady=(10, 0), before=self.help_label)
        else:
            self.wb_row.pack_forget()
        self.help_text.set(HELP[self.mode.get()])
        self._set_value(self.value.get())

    def _set_value(self, value):
        low, high = self._range()
        value = round(min(max(float(value), low), high) / STEP) * STEP
        value = round(value, 1) + 0.0          # no -0.0
        if abs(self.value.get() - value) > 1e-9:
            self.value.set(value)
        self.value_text.set(f"{value:.1f}")
        if self.mode.get() == "fixed":
            time_us, gain = cs.fixed_from_stops(value)
            self.result_text.set(f"= exposure time {time_us / 1000:.1f} ms x gain {gain:.2f}")
        else:
            self.result_text.set("")
        self._update_preview()

    def _typed(self):
        try:
            value = float(self.value_text.get().replace(",", "."))
        except ValueError:
            self.value_text.set(f"{self.value.get():.1f}")
            return
        self._set_value(value)

    def _wb(self):
        """The white balance in the boxes, clamped; None when a box is not a number."""
        try:
            vals = [float(v.get().replace(",", ".")) for v in (self.wb_red, self.wb_blue)]
        except ValueError:
            return None
        return tuple(round(min(max(v, cs.WB_MIN), cs.WB_MAX), 2) for v in vals)

    def _wb_changed(self):
        wb = self._wb() or cs.DEFAULT_WB
        self.wb_red.set(f"{wb[0]:.2f}")
        self.wb_blue.set(f"{wb[1]:.2f}")
        self._update_preview()

    def _wb_default(self):
        self.wb_red.set(f"{cs.DEFAULT_WB[0]:.2f}")
        self.wb_blue.set(f"{cs.DEFAULT_WB[1]:.2f}")
        self._update_preview()

    def _controls(self):
        return cs.build_controls(self.mode.get(), round(self.value.get(), 1), self._wb() or cs.DEFAULT_WB)

    def _update_preview(self):
        controls, remove = self._controls()
        block = {"cameras": {"rpi_noir": {"controls": controls}}}
        text = re.sub(r"\[\s+([^\[\]]*?)\s+\]", lambda m: "[" + re.sub(r"\s+", " ", m.group(1)) + "]",
                      json.dumps(block, indent=2))
        text +="\n\nRemoved if present: " + ", ".join(remove)
        self.preview.set(text)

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
                self.tree.insert("", "end", iid=name,
                                 values=(name, "-", "-", "No IP in .env (use Find IPs first)", "-"))
                continue
            self.tree.insert("", "end", iid=name, values=(name, "reading...", "", "", ""))
            self._pending[name] = None
            threading.Thread(target=self._read_worker, args=(gen, name, ip), daemon=True).start()
        self.read_note.set(f"Reading {len(self._pending)} Pi(s)..." if self._pending else "Nothing to read.")

    def _read_worker(self, gen, name, ip):
        s = self.app.settings
        try:
            result = cs.read_controls(ip, s.username, s.ssh_private_key_path, s.wsl_distro)
        except Exception as exc:
            result = {"ok": False, "controls": {}, "service": "-", "error": f"{type(exc).__name__}: {exc}"}
        self.app.events.put(("camera", (gen, name, result)))

    def show_read(self, gen, name, result):
        """Called on the UI thread with the result of one Pi."""
        if gen != self._read_gen or not self.tree.exists(name):
            return
        client = result.get("service", "-")
        client = "not running" if client == "-" else client
        if not result.get("ok"):
            self.tree.item(name, values=(name, "-", "-", "ERROR: " + result.get("error", ""), client))
            self._pending[name] = "error"
        else:
            d = cs.describe(result.get("controls"))
            if d["mode"] == "fixed":
                exp = f"fixed {d['time'] / 1000:.1f} ms x {d['gain']:.2f} ({_fmt(d['stops'])} stops)"
                wb = f"fixed {d['wb'][0]:.2f} / {d['wb'][1]:.2f}" if d["wb"] else "auto"
                state = ("fixed", d["stops"], d["wb"])
            else:
                exp = "auto, EV " + (_fmt(d["ev"]) if d["ev"] is not None else "0.0 (not set)")
                wb = "auto"
                state = ("auto", d["ev"] or 0.0, None)
            other = ", ".join(f"{k}={v}" for k, v in d["other"].items()) or "-"
            self.tree.item(name, values=(name, exp, wb, other, client))
            self._pending[name] = state
        if any(v is None for v in self._pending.values()):
            return
        states = {v for v in self._pending.values() if v != "error"}
        errors = sum(1 for v in self._pending.values() if v == "error")
        if not states:
            self.read_note.set("Could not read any Pi.")
            return
        if len(states) == 1:
            mode, value, wb = next(iter(states))
            self.mode.set(mode)
            if wb:
                self.wb_red.set(f"{wb[0]:.2f}")
                self.wb_blue.set(f"{wb[1]:.2f}")
            self.value.set(value)
            self._mode_changed()
            unit = "stops" if mode == "fixed" else "EV"
            note = f"All read Pis use {mode} exposure, {_fmt(value)} {unit}; the page is set to it."
        else:
            note = "The Pis use different settings; the page was not changed."
        if errors:
            note += f" {errors} Pi(s) could not be read."
        self.read_note.set(note)

    # ------------------------------------------------------------------
    def save(self):
        names = self._need_targets()
        if not names:
            return
        self._typed()
        if self.mode.get() == "fixed" and self._wb() is None:
            messagebox.showerror("Invalid white balance", "The red and blue gains must be numbers.")
            return
        self._wb_changed()
        controls, remove = self._controls()
        value = round(self.value.get(), 1) + 0.0
        if self.mode.get() == "fixed":
            what = (f"Set the RGB camera to fixed exposure {_fmt(value)} stops "
                    f"({controls['ExposureTime'] / 1000:.1f} ms x gain {controls['AnalogueGain']:.2f})")
        else:
            what = f"Set the RGB camera to auto exposure, {_fmt(value)} EV"
        self.app.run_playbook("camera_settings.yml", names,
                              {"rpi_controls": controls, "rpi_remove_controls": remove},
                              what + " and restart the camera client")
