"""The Activity page: one row per job (Ansible run, flash batch) with per-Pi results and output."""
from __future__ import annotations

import re
import time
import tkinter as tk
from tkinter import ttk

from provisioning.theme import FONT
from provisioning.ui import page_header, card, badge, tree_box

RECAP_RE = re.compile(r"^(\S+)\s*:\s*ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class Job:
    def __init__(self, jid, title, targets, playbook=None, extra=None):
        self.id = jid
        self.title = title
        self.targets = list(targets)
        self.playbook = playbook
        self.extra = dict(extra or {})
        self.started = time.strftime("%H:%M")
        self.day = time.strftime("%Y-%m-%d")
        self.lines = []
        self.results = {}        # pi -> (kind, text) with kind ok / failed / unreachable
        self.code = None         # None while running

    @property
    def running(self):
        return self.code is None

    def add(self, line):
        line = ANSI_RE.sub("", line)
        self.lines.append(line)
        m = RECAP_RE.match(line.strip())
        if m:
            name, ok, changed, unreach, failed = m.group(1), *map(int, m.groups()[1:])
            if unreach:
                self.results[name] = ("unreachable", "unreachable")
            elif failed:
                self.results[name] = ("failed", f"failed ({failed} task(s))")
            else:
                self.results[name] = ("ok", f"ok · {changed} changed")

    def failed_targets(self):
        return [n for n, (kind, _t) in self.results.items() if kind != "ok"]

    def summary(self):
        if self.running:
            return "running..."
        if not self.results:
            return "finished" if self.code == 0 else f"failed (exit code {self.code})"
        good = sum(1 for k, _t in self.results.values() if k == "ok")
        bad = len(self.results) - good
        return f"{good} ok" + (f", {bad} failed" if bad else "")


class ActivityPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.jobs = {}
        self.order = []
        self._next = 1
        self.shown = "all"
        self.title = tk.StringVar(value="All activity")
        self.meta = tk.StringVar(value="Everything the app logged since it started")
        self._build()

    def _build(self):
        f = self.frame
        right = page_header(f, "Activity", "Every job you ran, with the result per Pi")
        ttk.Button(right, text="Open logs folder", command=self.app.open_logs).pack(side="left")

        row = ttk.Frame(f)
        row.pack(fill="both", expand=True)
        row.columnconfigure(0, weight=2, uniform="a")
        row.columnconfigure(1, weight=3, uniform="a")
        row.rowconfigure(0, weight=1)

        left = card(row, padding=0)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        box, self.tree = tree_box(left, [("job", "Job", 200, True), ("result", "Result", 120, False),
                                         ("time", "Time", 60, False)], height=16, selectmode="browse")
        box.pack(fill="both", expand=True, padx=1, pady=1)
        self.tree.insert("", "end", iid="all", values=("All activity", "", ""))
        self.tree.selection_set("all")
        self.tree.bind("<<TreeviewSelect>>", self._picked)

        detail = card(row)
        detail.grid(row=0, column=1, sticky="nsew")
        top = ttk.Frame(detail)
        top.pack(fill="x")
        texts = ttk.Frame(top)
        texts.pack(side="left", fill="x", expand=True)
        ttk.Label(texts, textvariable=self.title, style="H2.TLabel").pack(anchor="w")
        ttk.Label(texts, textvariable=self.meta, style="Muted.TLabel", wraplength=420).pack(anchor="w")
        self.retry_btn = ttk.Button(top, text="Retry failed Pis", style="Accent.TButton", command=self.retry)
        self.copy_btn = ttk.Button(top, text="Copy output", command=self.copy)
        self.copy_btn.pack(side="right", padx=(6, 0))
        self.results = ttk.Frame(detail)
        self.results.pack(fill="x", pady=(10, 0))
        self.output = tk.Text(detail, height=18, wrap="word", state="disabled")
        self.output.pack(fill="both", expand=True, pady=(10, 0))

    # ------------------------------------------------------------------
    def new_job(self, title, targets, playbook=None, extra=None):
        jid = f"job{self._next}"
        self._next += 1
        job = Job(jid, title, targets, playbook, extra)
        self.jobs[jid] = job
        self.order.append(jid)
        self.tree.insert("", 1, iid=jid, values=(title, job.summary(), job.started))
        self.tree.selection_set(jid)
        return job

    def job_line(self, jid, line):
        job = self.jobs.get(jid)
        if job is None:
            return
        job.add(line)
        if self.shown == jid:
            self._append(line)

    def job_done(self, jid, code, results=None):
        job = self.jobs.get(jid)
        if job is None:
            return None
        if results:
            job.results.update(results)
        job.code = code
        if not job.results and code not in (0, None):
            for name in job.targets:
                job.results[name] = ("failed", f"failed (exit code {code})")
        self.tree.item(jid, values=(job.title, job.summary(), job.started),
                       tags=(("bad",) if job.failed_targets() or code else ("good",)))
        if self.shown == jid:
            self._show(jid)
        return job

    def last_summary(self):
        if not self.order:
            return "No jobs yet"
        job = self.jobs[self.order[-1]]
        pis = ", ".join(job.targets[:4]) + (f" and {len(job.targets) - 4} more" if len(job.targets) > 4 else "")
        return f"{job.title} · {pis} · {job.summary()} · {job.started}"

    def log_added(self, line):
        if self.shown == "all":
            self._append(line)

    # ------------------------------------------------------------------
    def _picked(self, _event=None):
        sel = self.tree.selection()
        if sel:
            self._show(sel[0])

    def _show(self, jid):
        self.shown = jid
        for widget in self.results.winfo_children():
            widget.destroy()
        if jid == "all":
            self.title.set("All activity")
            self.meta.set("Everything the app logged since it started. The same lines go to logs\\ansible.log "
                          "for Ansible runs.")
            lines = self.app.log_lines
            self.retry_btn.pack_forget()
        else:
            job = self.jobs[jid]
            self.title.set(job.title)
            what = f"{job.playbook} · " if job.playbook else ""
            self.meta.set(f"{job.day} {job.started} · {what}{len(job.targets)} Pi(s) · {job.summary()}")
            lines = job.lines
            for name in job.targets:
                kind, text = job.results.get(name, ("unknown", "running..." if job.running else "no result"))
                b = badge(self.results, f"{name}: {text}",
                          {"ok": "online", "failed": "danger", "unreachable": "warning"}.get(kind, "unknown"))
                b.pack(side="left", padx=(0, 6), pady=2)
            if job.playbook and job.failed_targets() and not job.running:
                if not self.retry_btn.winfo_manager():
                    self.retry_btn.pack(side="right")
            else:
                self.retry_btn.pack_forget()
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("end", "\n".join(lines[-3000:]) + ("\n" if lines else ""))
        self.output.see("end")
        self.output.configure(state="disabled")

    def _append(self, line):
        self.output.configure(state="normal")
        self.output.insert("end", line + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def retry(self):
        job = self.jobs.get(self.shown)
        if job and job.playbook:
            self.app.run_playbook(job.playbook, job.failed_targets(), job.extra, "Retry: " + job.title)

    def copy(self):
        text = self.output.get("1.0", "end").strip()
        self.app.clipboard_clear()
        self.app.clipboard_append(text)
        self.app.status.set("Output copied to the clipboard")

    def retheme(self):
        from provisioning.ui import rebadge
        rebadge(self.results)
