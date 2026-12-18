"""Log viewer for the CSV files that the Monitor page writes (logs/metrics/<hostname>.csv).

A separate window with the list of logged Pis on the left, a line chart (temperature, RAM or core volt),
a list of findings (what looks unusual, see log_findings.py) and a table of the readings on the right. It reads the files again by itself while it is open, so a
running Monitor log shows up as it grows.
"""
from __future__ import annotations

import bisect
import math
import os
import statistics
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import ttk, messagebox

from provisioning import log_findings, metrics, theme
from provisioning.theme import FONT
from provisioning.ui import tree_box, fit_columns, CellTip, select_all_key

RANGES = [("Last hour", 3600), ("Last 6 hours", 6 * 3600), ("Last 24 hours", 86400),
          ("Last 7 days", 7 * 86400), ("Everything", None)]
# label, sample key, value format, smallest span of the value axis
CHART_METRICS = [("Temperature", "temp", "{:.1f} C", 6.0), ("RAM used", "ram_pct", "{:.1f} %", 6.0),
                 ("Core volt", "volts", "{:.3f} V", 0.06)]
MAX_TABLE_ROWS = 2000
REFRESH_MS = 15000
# Line colours: eight hues checked for colour-blind safety and contrast, light and dark (the reference
# palette of the dataviz guide, validated on these chart surfaces). More than eight colours can no longer
# be told apart, so with more than eight Pis the lines are grey and only the Pis you click get a colour.
SERIES = {"light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
          "dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]}
GREY_LINE = {"light": "#c9c9c4", "dark": "#4b4f57"}
MAX_COLOURS = 8
NEAR_PX = 18              # how close the mouse must be to a line to pick it
TIME_STEPS = [60, 120, 300, 600, 900, 1800, 3600, 7200, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 2 * 86400, 7 * 86400]


def nice_ticks(lo, hi, count=5):
    """Round numbers between lo and hi for the value axis."""
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.ceil(lo / step) * step
    ticks, v = [], first
    while v <= hi + step * 1e-6:
        ticks.append(round(v, 6))
        v += step
    return ticks


class LogViewer:
    def __init__(self, app, log_dir: Path, select=None):
        self.app = app
        self.log_dir = log_dir
        self._cache = {}          # name -> (signature, samples, datetimes)
        self._view = []           # [(name, samples in range)] for the selected Pis
        self._rendered = None     # the selection the right side shows
        self._plot = None         # geometry of the last chart, for the hover read-out
        self._after = None
        self._readings_note = ""
        self._findings = []
        self._highlight = None    # (start, end, pis) of the finding clicked in the list
        self._slots = {}          # Pi clicked in the chart -> its colour slot (when more than eight Pis are shown)
        self._near = None         # the Pi whose line is under the mouse
        self._tab = "findings"
        self.finding_text = tk.StringVar()
        self.range_text = tk.StringVar(value=RANGES[2][0])
        self.metric_text = tk.StringVar(value=CHART_METRICS[0][0])
        self.problems_only = tk.BooleanVar(value=False)
        self.subtitle = tk.StringVar()
        self.stats = tk.StringVar()
        self.table_note = tk.StringVar()
        self._build()
        self.reload(select=select)
        self._schedule()

    # ------------------------------------------------------------------ window
    @property
    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def show(self, select=None):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_set()
        self.reload(select=select)

    def close(self):
        if self._after is not None:
            try:
                self.win.after_cancel(self._after)
            except tk.TclError:
                pass
        self.win.destroy()

    def _colors(self):
        return getattr(self.app, "colors", None) or theme.LIGHT

    def _mode(self):
        return "dark" if getattr(self.app, "theme_mode", "light") == "dark" else "light"

    def _build(self):
        app = self.app
        c = self._colors()
        win = tk.Toplevel(app)
        self.win = win
        win.title("Monitor logs")
        win.geometry(f"{min(1240, win.winfo_screenwidth() - 60)}x{min(800, win.winfo_screenheight() - 100)}")
        win.minsize(820, 560)
        win.configure(bg=c["bg"])
        win.protocol("WM_DELETE_WINDOW", self.close)
        theme._dark_titlebar(win, self._mode() == "dark")

        frame = ttk.Frame(win, padding=(18, 14, 18, 14))
        frame.pack(fill="both", expand=True)

        head = ttk.Frame(frame)
        head.pack(fill="x", pady=(0, 10))
        head.columnconfigure(0, weight=1)
        left = ttk.Frame(head)
        left.grid(row=0, column=0, sticky="new")
        ttk.Label(left, text="Monitor logs", style="H1.TLabel").pack(anchor="w")
        subtitle = ttk.Label(left, textvariable=self.subtitle, style="Muted.TLabel")
        subtitle.pack(anchor="w", fill="x")
        self.finding_label = ttk.Label(left, textvariable=self.finding_text, style="Ok.TLabel",
                                       font=(FONT, 10, "bold"))
        self.finding_label.pack(anchor="w", fill="x", pady=(4, 0))
        left.bind("<Configure>", lambda e: [lbl.configure(wraplength=max(e.width - 8, 200))
                                            for lbl in (subtitle, self.finding_label)], add="+")
        right = ttk.Frame(head)
        right.grid(row=0, column=1, sticky="ne", padx=(12, 0))

        def place_controls(event):
            # The controls sit next to the title, or under it when the window is too narrow for both.
            wide = event.width >= right.winfo_reqwidth() + 520
            where = {"row": 0, "column": 1, "sticky": "ne", "padx": (12, 0), "pady": 0} if wide else \
                {"row": 1, "column": 0, "sticky": "w", "padx": 0, "pady": (8, 0)}
            if right.grid_info().get("row") != where["row"]:
                right.grid(**where)
        head.bind("<Configure>", place_controls, add="+")
        ttk.Label(right, text="Show", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        box = ttk.Combobox(right, textvariable=self.metric_text, state="readonly", width=13,
                           values=[m[0] for m in CHART_METRICS])
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda e: self._draw())
        ttk.Label(right, text="Period", style="Muted.TLabel").pack(side="left", padx=(12, 4))
        box = ttk.Combobox(right, textvariable=self.range_text, state="readonly", width=13,
                           values=[r[0] for r in RANGES])
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda e: self._refresh_view())
        ttk.Button(right, text="Reload", command=lambda: self.reload(force=True)).pack(side="left", padx=(12, 0))

        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # Left: the logged Pis.
        side = ttk.Frame(body)
        side.grid(row=0, column=0, sticky="nsw", padx=(0, 14))
        ttk.Label(side, text="Pis with a log", style="H3.TLabel").pack(anchor="w", pady=(0, 6))
        pibox, self.pis = tree_box(side, [("pi", "Pi", 70, False), ("last", "Last reading", 118, False),
                                          ("bad", "Problems", 72, False)], height=10)
        pibox.pack(fill="both", expand=True)
        fit_columns(self.pis)
        CellTip(self.pis)
        select_all_key(self.pis)
        self.pis.bind("<<TreeviewSelect>>", lambda e: self._on_select())
        buttons = ttk.Frame(side)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Select all", command=self._select_all).pack(side="left")
        ttk.Button(buttons, text="Open CSV", command=self._open_csv).pack(side="left", padx=6)
        help_label = ttk.Label(side, text="Ctrl-click or Shift-click to compare Pis, Ctrl+A for all. Problems "
                                          "counts readings where the Pi did not answer, reported a power problem "
                                          "right now or was 80 C or hotter.",
                               style="Small.TLabel", wraplength=300)
        help_label.pack(anchor="w", fill="x", pady=(8, 0))
        pibox.bind("<Configure>", lambda e: help_label.configure(wraplength=max(e.width, 200)), add="+")

        # Right: chart and summary on top, findings or readings below; drag the divider to resize.
        split = ttk.Panedwindow(body, orient="vertical")
        split.grid(row=0, column=1, sticky="nsew")
        self.split = split
        top = ttk.Frame(split)
        top.columnconfigure(0, weight=1)
        top.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(top, height=260, highlightthickness=1, bd=0, cursor="crosshair")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda e: self._draw())
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<Leave>", lambda e: self.canvas.delete("hover"))
        self.canvas.bind("<Button-1>", self._click)

        bottom = ttk.Frame(split)
        bottom.columnconfigure(0, weight=1)
        bottom.rowconfigure(2, weight=1)
        bar = ttk.Frame(bottom)
        bar.grid(row=0, column=0, sticky="ew", pady=(10, 2))
        self.chips = {}
        for key, label in (("findings", "Findings"), ("readings", "Readings")):
            chip = ttk.Button(bar, text=label, style="Chip.TButton", command=lambda k=key: self._show_tab(k))
            chip.pack(side="left", padx=(0, 6))
            self.chips[key] = chip
        self.problems_check = ttk.Checkbutton(bar, text="Only problems and warnings", variable=self.problems_only,
                                              command=self._fill_table)
        note = ttk.Label(bottom, textvariable=self.table_note, style="Small.TLabel")
        note.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        bottom.bind("<Configure>", lambda e: note.configure(wraplength=max(e.width - 10, 150)), add="+")

        # Findings as wrapped text, so every sentence can be read in full.
        findbox = ttk.Frame(bottom)
        findbox.grid(row=2, column=0, sticky="nsew")
        self.found = tk.Text(findbox, wrap="word", cursor="arrow", height=8, width=40)
        fbar = ttk.Scrollbar(findbox, orient="vertical", command=self.found.yview)
        self.found.configure(yscrollcommand=fbar.set, state="disabled")
        fbar.pack(side="right", fill="y")
        self.found.pack(side="left", fill="both", expand=True)
        self.findbox = findbox
        self._selected = None

        tablebox, self.table = tree_box(bottom, [("time", "Time", 140, False), ("pi", "Pi", 70, False),
                                                 ("ram", "RAM used", 150, False), ("temp", "Temp", 64, False),
                                                 ("volts", "Core volt", 76, False),
                                                 ("power", "Power status", 260, True),
                                                 ("status", "Status", 150, False)],
                                          height=8, selectmode="browse")
        tablebox.grid(row=2, column=0, sticky="nsew")
        fit_columns(self.table, stretch="power")
        CellTip(self.table)
        self.tablebox = tablebox
        split.add(top, weight=3)
        split.add(bottom, weight=2)
        # Start with the chart on 55 % of the height; the divider can be dragged.
        split.bind("<Map>", lambda e: split.after_idle(
            lambda: split.sashpos(0, int(split.winfo_height() * 0.55))), add="+")
        self._show_tab(self._tab)
        self.retheme()

    def retheme(self):
        if not self.alive:
            return
        c = self._colors()
        self.win.configure(bg=c["bg"])
        self.canvas.configure(bg=c["input"], highlightbackground=c["border"])
        for tree in (self.pis, self.table):
            tree.tag_configure("warn", foreground=c["warn"])
            tree.tag_configure("good", foreground=c["good"])
            tree.tag_configure("bad", foreground=c["bad"])
            tree.tag_configure("info", foreground=c["muted"])
        style = ttk.Style(self.win)
        style.configure("Log.TPanedwindow", background=c["border"])
        style.configure("Log.TPanedwindow.Sash", sashthickness=6, background=c["border"])
        self.split.configure(style="Log.TPanedwindow")
        theme.style_text(self.found, c)
        self.found.configure(padx=12, pady=8, spacing1=2, spacing3=2)
        self.found.tag_configure("head", font=(FONT, 10, "bold"), spacing1=8)
        self.found.tag_configure("body", font=(FONT, 10), lmargin1=18, lmargin2=18, spacing3=6)
        for level in ("bad", "warn", "info"):
            self.found.tag_configure(level, foreground=c[{"info": "muted"}.get(level, level)])
        self.found.tag_configure("picked", background=c["sel_bg"])
        self.found.tag_configure("muted", foreground=c["muted"])
        theme._dark_titlebar(self.win, self._mode() == "dark")
        self._draw()

    # ------------------------------------------------------------------ data
    def _schedule(self):
        self._after = self.win.after(REFRESH_MS, self._tick)

    def _tick(self):
        if not self.alive:
            return
        try:
            self.reload()
        finally:
            self._schedule()

    def reload(self, select=None, force=False):
        """Read the log folder again. Only files that changed are parsed again."""
        files = metrics.log_files(self.log_dir)
        changed = force or set(files) != set(self._cache)
        for name, paths in files.items():
            sig = []
            for p in paths:
                try:
                    st = p.stat()
                    sig.append((str(p), st.st_mtime_ns, st.st_size))
                except OSError:
                    pass
            sig = tuple(sig)
            cached = self._cache.get(name)
            if force or cached is None or cached[0] != sig:
                samples = metrics.load_log(paths)
                self._cache[name] = (sig, samples, [s["dt"] for s in samples])
                changed = True
        for name in [n for n in self._cache if n not in files]:
            del self._cache[name]

        if changed:
            self._fill_pis()
        if select:
            wanted = [n for n in select if self.pis.exists(n)]
            if wanted:
                self.pis.selection_set(wanted)
                self.pis.see(wanted[0])
        elif not self.pis.selection() and self._cache:
            self.pis.selection_set(list(self._cache))
        if changed or select:
            self._refresh_view()
        if not self._cache:
            self.subtitle.set(f"No log files yet in {self.log_dir}. Start logging on the Monitor page first.")

    def _fill_pis(self):
        names = sorted(self._cache)
        for item in self.pis.get_children():
            if item not in self._cache:
                self.pis.delete(item)
        for index, name in enumerate(names):
            samples = self._cache[name][1]
            last = samples[-1] if samples else None
            bad = sum(1 for s in samples if metrics.severity(s) == "bad")
            when = ""
            if last:
                when = f"{last['dt']:%H:%M:%S}" if last["dt"].date() == datetime.now().date() else \
                    f"{last['dt']:%d/%m %H:%M}"
            values = (name, when, bad)
            tag = (metrics.severity(last),) if last else ()
            if self.pis.exists(name):
                self.pis.item(name, values=values, tags=tag)
                self.pis.move(name, "", index)
            else:
                self.pis.insert("", index, iid=name, values=values, tags=tag)
        self.pis.fit()

    def _on_select(self):
        if tuple(self.pis.selection()) != self._rendered:
            self._refresh_view()

    def _select_all(self):
        self.pis.selection_set(self.pis.get_children())

    def _period(self):
        """(start, end) of the shown period. The end is the newest reading of the selected Pis, so an old
        log still shows its last hour instead of an empty chart. A log shorter than the period fills the
        chart instead of sitting squeezed against the right edge."""
        names = self.pis.selection()
        lasts = [self._cache[n][2][-1] for n in names if n in self._cache and self._cache[n][2]]
        if not lasts:
            return None, None
        end = max(lasts)
        seconds = dict(RANGES).get(self.range_text.get())
        start = min(self._cache[n][2][0] for n in names if n in self._cache and self._cache[n][2])
        if seconds is not None:
            start = max(start, end - timedelta(seconds=seconds))
        if end - start < timedelta(minutes=2):
            start = end - timedelta(minutes=2)
        return start, end

    def _refresh_view(self):
        names = tuple(self.pis.selection())
        self._rendered = names
        start, end = self._period()
        self._view = []
        for name in names:
            if name not in self._cache or start is None:
                continue
            _sig, samples, dts = self._cache[name]
            lo = bisect.bisect_left(dts, start)
            hi = bisect.bisect_right(dts, end)
            self._view.append((name, samples[lo:hi]))
        self._start, self._end = start, end
        self._slots = {n: slot for n, slot in self._slots.items() if n in names}
        total = len(self._cache)
        if start is None:
            self.subtitle.set(f"{total} Pi(s) logged in {self.log_dir}. Select a Pi on the left."
                              if total else self.subtitle.get())
        else:
            self.subtitle.set(f"{len(names)} of {total} Pis · {start:%d/%m %H:%M} to {end:%d/%m %H:%M} · "
                              f"updates by itself")
        self._update_stats()
        self._fill_findings()
        self._fill_table()
        self._draw()

    def _update_stats(self):
        rows = [s for _n, samples in self._view for s in samples]
        if not rows:
            self.stats.set("No readings in this period." if self._view else "")
            return
        ok = [s for s in rows if s["ok"]]
        parts = [f"{len(rows)} readings", f"{len(rows) - len(ok)} without an answer"]
        temps = [s["temp"] for s in ok if s["temp"] is not None]
        if temps:
            hottest = max(((s["temp"], n) for n, samples in self._view for s in samples
                           if s["ok"] and s["temp"] is not None))
            parts.append(f"temperature {min(temps):.1f} to {max(temps):.1f} C, average "
                         f"{statistics.fmean(temps):.1f} C (hottest {hottest[1]})")
        ram = [s["ram_pct"] for s in ok if s["ram_pct"] is not None]
        if ram:
            parts.append(f"RAM up to {max(ram):.1f} %")
        volts = [s["volts"] for s in ok if s["volts"] is not None]
        if volts:
            parts.append(f"core volt {min(volts):.3f} to {max(volts):.3f} V")
        now = [s for s in ok if (s["throttled_value"] or 0) & 0b1111]
        under = [s for s in ok if (s["throttled_value"] or 0) & 0b1]
        if now:
            who = sorted({n for n, samples in self._view for s in samples if (s["throttled_value"] or 0) & 0b1111})
            parts.append(f"power problem right now in {len(now)} readings ({len(under)} under-voltage) on "
                         + ", ".join(who))
        else:
            parts.append("no power problems at the time of a reading")
        self.stats.set(" · ".join(parts))

    # ------------------------------------------------------------------ findings
    def _show_tab(self, key):
        self._tab = key
        for k, chip in self.chips.items():
            chip.configure(style="ChipOn.TButton" if k == key else "Chip.TButton")
        if key == "findings":
            self.tablebox.grid_remove()
            self.findbox.grid()
            self.problems_check.pack_forget()
        else:
            self.findbox.grid_remove()
            self.tablebox.grid()
            self.problems_check.pack(side="left", padx=(12, 0))
        self._update_note()

    def _update_note(self):
        if self._tab == "findings":
            self.table_note.set("Newest first. Click one to mark it on the chart, double-click for its readings."
                                if self._findings else "")
        else:
            self.table_note.set(self._readings_note)

    def _fill_findings(self):
        old = self._findings[self._selected] if self._selected is not None and \
            self._selected < len(self._findings) else None
        old_key = (old["start"], old["text"]) if old else None
        top = self.found.yview()[0]
        self._findings = log_findings.find(self._view)
        self._selected = None
        text = self.found
        text.configure(state="normal")
        text.delete("1.0", "end")
        for tag in [t for t in text.tag_names() if t.startswith("f")]:
            text.tag_delete(tag)
        if self.stats.get():
            text.insert("end", "Summary\n", ("head", "muted"))
            text.insert("end", self.stats.get() + "\n", ("body", "muted"))
        if not self._findings:
            text.insert("end", "Nothing unusual in the selected Pis and period." if self._view else "", ("body", "muted"))
        for i, f in enumerate(self._findings):
            tag = f"f{i}"
            pis = f["pis"][0] if len(f["pis"]) == 1 else ", ".join(sorted(f["pis"])) if len(f["pis"]) <= 6 \
                else f"{len(f['pis'])} Pis"
            mark = {"bad": "Problem", "warn": "Warning", "info": "Info"}[f["level"]]
            body = f["text"][0].upper() + f["text"][1:]
            text.insert("end", f"{mark}  ·  {f['start']:%d/%m %H:%M}  ·  {pis}\n", ("head", f["level"], tag))
            text.insert("end", body + "\n", ("body", tag))
            text.tag_bind(tag, "<Button-1>", lambda e, i=i: self._pick_finding(i))
            text.tag_bind(tag, "<Double-1>", lambda e, i=i: self._finding_to_readings(i))
            if old_key == (f["start"], f["text"]):
                self._selected = i
        text.configure(state="disabled")
        text.yview_moveto(top)
        if self._selected is not None:
            self._pick_finding(self._selected, redraw=False)
        else:
            self._highlight = None
        bad = sum(1 for f in self._findings if f["level"] == "bad")
        warn = sum(1 for f in self._findings if f["level"] == "warn")
        self.finding_text.set(log_findings.summary(self._findings) if self._view else "")
        self.finding_label.configure(style="Bad.TLabel" if bad else "Warn.TLabel" if warn else "Ok.TLabel")
        self.chips["findings"].configure(text=f"Findings ({bad + warn})" if bad + warn else "Findings")
        self._update_note()

    def _pick_finding(self, index, redraw=True):
        """Mark finding `index` in the list and on the chart."""
        self._selected = index
        text = self.found
        text.tag_remove("picked", "1.0", "end")
        ranges = text.tag_ranges(f"f{index}")
        if ranges:
            text.tag_add("picked", ranges[0], ranges[-1])
            text.tag_raise("picked")
            text.see(ranges[0])
        f = self._findings[index]
        self._highlight = (f["start"], f["end"], set(f["pis"]))
        if redraw:
            self._draw()

    def _finding_to_readings(self, index):
        f = self._findings[index]
        self.problems_only.set(False)
        self._fill_table()
        self._show_tab("readings")
        for item in self.table.get_children():
            when, pi = self.table.item(item, "values")[:2]
            if pi in f["pis"] and when <= f"{f['end']:%Y-%m-%d %H:%M:%S}":
                self.table.selection_set(item)
                self.table.see(item)
                break
        return "break"

    def _fill_table(self):
        self.table.delete(*self.table.get_children())
        rows = [(s, n) for n, samples in self._view for s in samples]
        if self.problems_only.get():
            rows = [(s, n) for s, n in rows if metrics.severity(s) != "good"]
        rows.sort(key=lambda r: (r[0]["dt"], r[1]), reverse=True)
        shown = rows[:MAX_TABLE_ROWS]
        for i, (s, name) in enumerate(shown):
            ram = "" if s["ram_used"] is None else f"{s['ram_used']} / {s['ram_total']} MB ({s['ram_pct']}%)"
            temp = "" if s["temp"] is None else f"{s['temp']:.1f} C"
            volts = "" if s["volts"] is None else f"{s['volts']:.4f} V"
            self.table.insert("", "end", iid=str(i), values=(s["time"], name, ram, temp, volts, s["power"],
                                                             s["status"]), tags=(metrics.severity(s),))
        self.table.fit()
        if len(rows) > len(shown):
            self._readings_note = f"newest {len(shown)} of {len(rows)} rows, newest first"
        else:
            self._readings_note = f"{len(rows)} rows, newest first"
        self._update_note()

    # ------------------------------------------------------------------ chart
    def _metric(self):
        return next((m for m in CHART_METRICS if m[0] == self.metric_text.get()), CHART_METRICS[0])

    def _fonts(self):
        """Fonts for the chart, measured in the real font so the layout also fits with display scaling."""
        if getattr(self, "_font", None) is None:
            self._font = tkfont.Font(self.canvas, family=FONT, size=9)
            self._font_b = tkfont.Font(self.canvas, family=FONT, size=9, weight="bold")
            self._bold = tkfont.Font(self.canvas, family=FONT, size=10, weight="bold")
        return self._font, self._bold

    def _colour_map(self, names):
        """{name: colour} for the Pis drawn in colour, and whether that is every Pi. Up to eight Pis each get
        their own colour; with more, only the clicked Pis (or the Pis of the clicked finding) do."""
        palette = SERIES[self._mode()]
        if len(names) <= MAX_COLOURS:
            return {n: palette[i] for i, n in enumerate(names)}, True
        # A clicked Pi keeps its colour while others are added or removed (the colour follows the Pi).
        picked = {n: slot for n, slot in self._slots.items() if n in names}
        if not picked and self._highlight and len(self._highlight[2]) <= MAX_COLOURS:
            picked = {n: i for i, n in enumerate(n for n in names if n in self._highlight[2])}
        return {n: palette[slot] for n, slot in picked.items()}, False

    def _draw(self):
        cv = self.canvas
        cv.delete("all")
        self._plot = None
        c = self._colors()
        font, bold = self._fonts()
        lh = font.metrics("linespace")
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 160 or h < 120:
            return
        label, key, fmt, min_span = self._metric()
        if not self._view or self._start is None:
            cv.create_text(w / 2, h / 2, text="Select one or more Pis on the left.", fill=c["muted"],
                           font=bold, width=w - 20)
            return
        values = [s[key] for _n, samples in self._view for s in samples if s["ok"] and s[key] is not None]
        if not values:
            cv.create_text(w / 2, h / 2, text=f"No {label.lower()} readings in this period.",
                           fill=c["muted"], font=bold, width=w - 20)
            return

        names = [n for n, _s in self._view]
        colours, every = self._colour_map(names)
        grey = GREY_LINE[self._mode()]

        # Value range and its labels first: they decide the left margin.
        t0, t1 = self._start, self._end
        tspan = max((t1 - t0).total_seconds(), 1.0)
        vmin, vmax = min(values), max(values)
        if key == "temp" and vmax >= 64:
            vmax = max(vmax, metrics.TEMP_WARN + 2)
        if vmax - vmin < min_span:
            mid = (vmax + vmin) / 2
            vmin, vmax = mid - min_span / 2, mid + min_span / 2
        pad = (vmax - vmin) * 0.08
        vmin, vmax = vmin - pad, vmax + pad
        if key == "ram_pct":
            vmin = max(vmin, 0)
        tick_count = max(2, min(6, int((h - 6 * lh) // (2.2 * lh))))
        ticks = [(v, fmt.format(v).replace(".000", "").replace(".0 ", " ")) for v in nice_ticks(vmin, vmax, tick_count)]
        left = max([font.measure(text) for _v, text in ticks] + [font.measure("events")]) + 18
        # The coloured lines get their name at the right end, so they can be told apart without the legend.
        labelled = [n for n in names if n in colours]
        right = 14 + (max(font.measure(n) for n in labelled) + 18 if labelled else 0)

        # Legend: the metric name, the coloured Pis, a note about the grey ones, and the event marks.
        x0 = 12
        legend, x, y = [], x0 + bold.measure(label) + 18, 0
        row_h = lh + 4
        max_rows = max(int(h * 0.25 / row_h), 1)
        entries = [("pi", n, 26 + font.measure(n) + 14) for n in labelled]
        if not every:
            others = len(names) - len(labelled)
            note = (f"{others} other Pis in grey: click a line to colour it" if labelled or self._slots
                    else f"{len(names)} Pis in grey: click a line (or hover) to pick one out")
            entries.append(("note", note, font.measure(note) + 18))
            if self._slots:
                entries.append(("clear", "clear colours", font.measure("clear colours") + 18))
        entries += [("missed", "no answer", 20 + font.measure("no answer") + 14),
                    ("power", "power problem", 20 + font.measure("power problem") + 14)]
        for kind, value, width in entries:
            if x + width > w - 14 and x > x0:
                y += 1
                x = x0
            if y >= max_rows:
                break
            legend.append((kind, value, x, y))
            x += width
        rows = max((item[3] for item in legend), default=0) + 1
        top = 10 + rows * row_h + 8
        bottom = 2 * lh + 22
        pw, ph = w - left - right, h - top - bottom
        if pw < 60 or ph < 40:
            cv.create_text(w / 2, h / 2, text="Make the window larger to see the chart.", fill=c["muted"],
                           font=font, width=w - 20)
            return

        def xof(dt):
            return left + (dt - t0).total_seconds() / tspan * pw

        def yof(v):
            return top + (vmax - v) / (vmax - vmin) * ph

        cv.create_text(x0, 10 + row_h / 2, text=label, anchor="w", fill=c["fg"], font=bold)
        for kind, value, lx, ly in legend:
            yy = 10 + ly * row_h + row_h / 2
            if kind == "pi":
                tag = ("legend", f"pi:{value}")
                cv.create_line(lx, yy, lx + 18, yy, fill=colours[value], width=3, tags=tag)
                cv.create_text(lx + 23, yy, text=value, anchor="w", fill=c["fg"], font=font, tags=tag)
            elif kind == "note":
                cv.create_line(lx, yy, lx + 10, yy, fill=grey, width=2)
                cv.create_text(lx + 14, yy, text=value, anchor="w", fill=c["muted"], font=font)
            elif kind == "clear":
                cv.create_text(lx, yy, text=value, anchor="w", fill=c["accent"], font=font,
                               tags=("legend", "clear"))
            else:
                colour = c["bad"] if kind == "missed" else c["warn"]
                cv.create_line(lx + 6, yy - lh / 3, lx + 6, yy + lh / 3, fill=colour, width=3)
                cv.create_text(lx + 16, yy, text=value, anchor="w", fill=c["muted"], font=font)
        cv.tag_bind("legend", "<Enter>", lambda e: cv.configure(cursor="hand2"))
        cv.tag_bind("legend", "<Leave>", lambda e: cv.configure(cursor="crosshair"))

        # Value axis and grid.
        for v, text in ticks:
            y = yof(v)
            cv.create_line(left, y, left + pw, y, fill=c["border"])
            cv.create_text(left - 8, y, text=text, anchor="e", fill=c["muted"], font=font)
        if key == "temp":
            for limit, colour, name in ((metrics.TEMP_WARN, c["warn"], "70 C"), (metrics.TEMP_BAD, c["bad"], "80 C")):
                if vmin <= limit <= vmax:
                    y = yof(limit)
                    cv.create_line(left, y, left + pw, y, fill=colour, dash=(4, 3))
                    cv.create_text(left + 4, y - lh / 2, text=name, anchor="w", fill=colour, font=font)
        if self._highlight is not None:
            hs, he, _pis = self._highlight
            hx0, hx1 = max(xof(hs), left), min(xof(he), left + pw)
            if hx1 >= left and hx0 <= left + pw:
                cv.create_rectangle(hx0 - 3, top, hx1 + 3, top + ph, fill=c["accent_soft"], outline=c["accent"])
        cv.create_rectangle(left, top, left + pw, top + ph, outline=c["border"])

        # Time axis: as many labels as fit next to each other.
        if tspan > 86400:
            tfmt = "%d/%m %H:%M"
        else:
            tfmt = "%H:%M"
        label_w = font.measure("00/00 00:00" if tfmt != "%H:%M" else "00:00") + 28
        step = next((st for st in TIME_STEPS if tspan / st <= max(pw / label_w, 1)), TIME_STEPS[-1])
        if step >= 86400:
            tfmt = "%d/%m"
        midnight = t0.replace(hour=0, minute=0, second=0, microsecond=0)
        t = midnight + timedelta(seconds=(int((t0 - midnight).total_seconds()) // step + 1) * step)
        while t <= t1:
            x = xof(t)
            if left <= x <= left + pw:
                cv.create_line(x, top + ph, x, top + ph + 4, fill=c["muted"])
                cv.create_text(x, top + ph + 6, text=t.strftime(tfmt), anchor="n", fill=c["muted"], font=font)
            t += timedelta(seconds=step)

        # Lines, one per Pi: grey ones first, coloured ones on top. A line breaks where the Pi did not answer
        # or where readings are missing.
        series, segments = [], {}
        strip_y = h - lh / 2 - 6
        cv.create_text(left - 8, strip_y, text="events", anchor="e", fill=c["muted"], font=font)
        tick = max(lh // 2 - 1, 4)
        missed_px, power_px = set(), set()
        focus = self._highlight[2] if self._highlight else set()
        order = sorted(range(len(self._view)), key=lambda i: (self._view[i][0] in colours, self._view[i][0] in focus))
        for index in order:
            name, samples = self._view[index]
            colour = colours.get(name, grey)
            width = (3 if name in focus else 2) if name in colours else 1.5
            dts = [s["dt"] for s in samples]
            gaps = [(b - a).total_seconds() for a, b in zip(dts, dts[1:])]
            max_gap = 3 * statistics.median(gaps) if gaps else tspan
            series.append((index, name, colour, dts, samples, max_gap))
            segs, segment, prev = [], [], None
            for s in samples:
                v = s[key] if s["ok"] else None
                if v is None or (prev is not None and (s["dt"] - prev).total_seconds() > max_gap):
                    segs.append(self._line(segment, colour, pw, width))
                    segment = []
                if v is not None:
                    segment.append((xof(s["dt"]), yof(v)))
                prev = s["dt"]
                px = int(xof(s["dt"]))
                if not s["ok"]:
                    missed_px.add(px)
                elif (s["throttled_value"] or 0) & 0b1111:
                    power_px.add(px)
            segs.append(self._line(segment, colour, pw, width))
            segments[name] = [sg for sg in segs if sg]
        series = [item[1:] for item in sorted(series)]
        for px in power_px - missed_px:
            cv.create_line(px, strip_y - tick, px, strip_y + tick, fill=c["warn"], width=2)
        for px in missed_px:
            cv.create_line(px, strip_y - tick, px, strip_y + tick, fill=c["bad"], width=2)

        # Names at the right end of the coloured lines, moved apart where they would overlap.
        ends = []
        for name in labelled:
            if segments.get(name):
                ex, ey = segments[name][-1][-1]
                ends.append([ey, ex, ey, name])
        if ends and len(ends) * lh <= ph:
            ends.sort()
            for k in range(1, len(ends)):
                ends[k][0] = max(ends[k][0], ends[k - 1][0] + lh)
            ends[-1][0] = min(ends[-1][0], top + ph - lh / 2)
            for k in range(len(ends) - 2, -1, -1):
                ends[k][0] = min(ends[k][0], ends[k + 1][0] - lh)
            for ly, ex, ey, name in ends:
                lx = left + pw + 8
                cv.create_line(ex, ey, lx - 2, ly, fill=colours[name], width=1)
                cv.create_text(lx, ly, text=name, anchor="w", fill=c["fg"], font=font)

        self._plot = {"left": left, "top": top, "pw": pw, "ph": ph, "t0": t0, "tspan": tspan, "vmin": vmin,
                      "vmax": vmax, "series": series, "segments": segments, "key": key, "fmt": fmt,
                      "every": every, "colours": colours}

    def _line(self, points, colour, pw, width=2, tags=()):
        """Draw one stretch of a line; returns the points drawn (thinned to the pixel width)."""
        if not points:
            return []
        if len(points) == 1:
            x, y = points[0]
            r = max(width, 2)
            self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=colour, outline=colour, tags=tags)
            return points
        if len(points) > 2 * pw:
            # More points than pixels: keep the lowest and highest point of every pixel column.
            buckets = {}
            for x, y in points:
                b = buckets.setdefault(int(x), [(x, y), (x, y)])
                if y < b[0][1]:
                    b[0] = (x, y)
                if y > b[1][1]:
                    b[1] = (x, y)
            points = [p for col in sorted(buckets) for p in sorted(buckets[col])]
        flat = [v for p in points for v in p]
        self.canvas.create_line(*flat, fill=colour, width=width, tags=tags)
        return points

    def _readout(self, t):
        """[(name, colour, sample or None, distance)] per Pi at time t, for the hover read-out."""
        p = self._plot
        out = []
        for name, colour, dts, samples, max_gap in p["series"]:
            if not dts:
                continue
            i = bisect.bisect_left(dts, t)
            near = min((j for j in (i - 1, i) if 0 <= j < len(dts)), key=lambda j: abs((dts[j] - t).total_seconds()))
            s = samples[near]
            if abs((s["dt"] - t).total_seconds()) > max(max_gap, 60):
                continue
            out.append((name, colour, s))
        return out

    def _nearest(self, event):
        """The Pi whose line is closest to the mouse (within NEAR_PX), or None."""
        p = self._plot
        if not p or not (p["left"] <= event.x <= p["left"] + p["pw"]):
            return None
        t = p["t0"] + timedelta(seconds=(event.x - p["left"]) / p["pw"] * p["tspan"])
        best, best_d = None, NEAR_PX
        for name, _colour, s in self._readout(t):
            v = s[p["key"]] if s["ok"] else None
            if v is None:
                continue
            y = p["top"] + (p["vmax"] - v) / (p["vmax"] - p["vmin"]) * p["ph"]
            if abs(y - event.y) < best_d:
                best, best_d = name, abs(y - event.y)
        return best

    def _click(self, event):
        """Click a line to give that Pi a colour (or take it away); also the legend names and 'clear colours'."""
        cv = self.canvas
        tags = cv.gettags("current")
        if "clear" in tags:
            self._slots = {}
            self._draw()
            return
        name = next((t[3:] for t in tags if t.startswith("pi:")), None) or self._nearest(event)
        if not name or not self._plot or self._plot["every"]:
            return
        if name in self._slots:
            del self._slots[name]
        else:
            free = [i for i in range(MAX_COLOURS) if i not in self._slots.values()]
            if not free:   # all eight colours in use: the first clicked Pi gives its colour up
                oldest = next(iter(self._slots))
                free = [self._slots.pop(oldest)]
            self._slots[name] = free[0]
        self._draw()
        self._hover(event)

    def _hover(self, event):
        cv = self.canvas
        cv.delete("hover")
        p = self._plot
        if not p or not (p["left"] <= event.x <= p["left"] + p["pw"]) or not (p["top"] <= event.y <= p["top"] + p["ph"]):
            return
        c = self._colors()
        font, _bold = self._fonts()
        grey = GREY_LINE[self._mode()]
        t = p["t0"] + timedelta(seconds=(event.x - p["left"]) / p["pw"] * p["tspan"])
        near = self._nearest(event)
        cv.create_line(event.x, p["top"], event.x, p["top"] + p["ph"], fill=c["muted"], dash=(2, 2), tags="hover")
        # The line under the mouse stands out: thicker, in its colour or, when it is grey, in the text colour.
        if near:
            colour = p["colours"].get(near, c["fg"])
            for seg in p["segments"].get(near, []):
                self._line(seg, colour, p["pw"], 4, tags="hover")
        # Highest value first, so the read-out follows the order of the lines in the chart.
        rows = []
        for name, colour, s in self._readout(t):
            if not s["ok"]:
                rows.append((float("-inf"), name, colour, f"no answer ({s['status']})"))
            elif s[p["key"]] is None:
                rows.append((float("-inf"), name, colour, "no value"))
            else:
                text = p["fmt"].format(s[p["key"]])
                if (s["throttled_value"] or 0) & 0b1111:
                    text += "  power problem"
                rows.append((s[p["key"]], name, colour, text))
        rows.sort(key=lambda r: (-r[0], r[1]))
        lines = [(colour if colour != grey or name == near else grey, f"{name}  {text}", name == near)
                 for _v, name, colour, text in rows]
        if not lines:
            return
        # Lay the entries out in as many columns as needed so that all of them fit inside the chart.
        w, h = cv.winfo_width(), cv.winfo_height()
        row_h = font.metrics("linespace") + 3
        head = t.strftime("%d/%m %H:%M:%S") + (f"  ·  {near}: click to {'remove its' if near in self._slots else 'give it a'} colour"
                                               if near and not p["every"] else "")
        col_w = max(self._font_b.measure(text) for _c, text, _b in lines) + 34
        per_col = max(int((h - 12 - row_h - 12) // row_h), 1)
        cols = -(-len(lines) // per_col)
        max_cols = max(int((w - 16) // col_w), 1)
        more = 0
        if cols > max_cols:
            cols = max_cols
            more = len(lines) - cols * per_col + 1
            lines = lines[:cols * per_col - 1]
        per_col = -(-len(lines) // cols) if cols > 1 else len(lines)
        nrows = per_col + (1 if more and len(lines) % per_col == 0 else 0)
        width = min(max(cols * col_w + 12, font.measure(head) + 24), w - 8)
        height = row_h * (nrows + 1) + 14
        x = event.x + 16 if event.x + 16 + width <= w - 4 else event.x - 16 - width
        x = min(max(x, 4), max(w - width - 4, 4))
        y = min(max(event.y - height / 2, 4), max(h - height - 4, 4))
        cv.create_rectangle(x, y, x + width, y + height, fill=c["surface"], outline=c["border"], tags="hover")
        cv.create_text(x + 10, y + 7 + row_h / 2, text=head, anchor="w", fill=c["muted"], font=font, tags="hover")
        for i, (colour, text, is_near) in enumerate(lines):
            col, row = divmod(i, per_col)
            lx = x + 10 + col * col_w
            ly = y + 7 + row_h * (row + 1) + row_h / 2
            cv.create_line(lx, ly, lx + 12, ly, fill=colour, width=3, tags="hover")
            cv.create_text(lx + 18, ly, text=text, anchor="w", fill=c["fg"], font=self._font_b if is_near else font,
                           tags="hover")
        if more:
            i = len(lines)
            col, row = divmod(i, per_col) if i < cols * per_col else (cols - 1, per_col)
            cv.create_text(x + 10 + col * col_w, y + 7 + row_h * (row + 1) + row_h / 2, text=f"+{more} more",
                           anchor="w", fill=c["muted"], font=font, tags="hover")

    # ------------------------------------------------------------------ files
    def _open_csv(self):
        sel = self.pis.selection()
        if len(sel) != 1:
            messagebox.showinfo("Select one Pi", "Select exactly one Pi in the list first.", parent=self.win)
            return
        paths = metrics.log_files(self.log_dir).get(sel[0])
        if paths:
            os.startfile(paths[-1])
