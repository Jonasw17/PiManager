"""One input field per Pi for the IP addresses on the Settings tab.

The fields stay in sync with the single PI_IPS value (comma separated), so the
.env file format does not change.
"""
from __future__ import annotations

import ipaddress
import tkinter as tk
from tkinter import ttk

from provisioning.config import names_from_values

NAME_KEYS = ("PI_COUNT", "PI_HOSTNAME_PREFIX", "PI_HOSTNAMES")


def _split(text: str) -> list:
    return [p.strip() for p in text.split(",") if p.strip()]


class IpFields:
    def __init__(self, parent, env_vars: dict):
        self.env_vars = env_vars
        self.frame = ttk.Frame(parent)
        self.rows = []          # (name, StringVar, status label)
        self.names = []
        self.values = _split(env_vars["PI_IPS"].get())
        self._busy = False
        self._pending = None
        env_vars["PI_IPS"].trace_add("write", self._env_changed)
        for key in NAME_KEYS:
            env_vars[key].trace_add("write", self._names_changed)
        self.rebuild()

    # ------------------------------------------------------------------
    def _current_names(self):
        return names_from_values({k: self.env_vars[k].get() for k in NAME_KEYS})

    def _names_changed(self, *_):
        if self._pending is not None:
            self.frame.after_cancel(self._pending)
        self._pending = self.frame.after(300, self.rebuild)

    def rebuild(self):
        """Create one row per Pi. Does nothing while the count or prefix is invalid."""
        self._pending = None
        names = self._current_names()
        if names is None or (names == self.names and self.rows):
            return
        for widget in self.frame.winfo_children():
            widget.destroy()
        self.rows = []
        self.names = names
        self._busy = True
        try:
            for i, name in enumerate(names):
                r, c = divmod(i, 2)
                col = c * 3
                ttk.Label(self.frame, text=name + ":").grid(
                    row=r, column=col, sticky="w", padx=(0 if c == 0 else 28, 6), pady=2)
                var = tk.StringVar(value=self.values[i] if i < len(self.values) else "")
                var.trace_add("write", self._entry_changed)
                ttk.Entry(self.frame, textvariable=var, width=17).grid(row=r, column=col + 1, pady=2)
                status = ttk.Label(self.frame, text="", style="Muted.TLabel", width=10)
                status.grid(row=r, column=col + 2, sticky="w", padx=(6, 0))
                self.rows.append((name, var, status))
        finally:
            self._busy = False
        self._refresh_status()

    # ------------------------------------------------------------------
    def _entry_changed(self, *_):
        if self._busy:
            return
        vals = [var.get().strip() for _n, var, _s in self.rows]
        self.values = vals + self.values[len(vals):]
        self._refresh_status()
        text = ",".join(vals) if any(vals) else ""
        if text != self.env_vars["PI_IPS"].get():
            self._busy = True
            try:
                self.env_vars["PI_IPS"].set(text)
            finally:
                self._busy = False

    def _env_changed(self, *_):
        """PI_IPS was changed from outside (load from file, restore defaults)."""
        if self._busy:
            return
        self.values = _split(self.env_vars["PI_IPS"].get())
        self._busy = True
        try:
            for i, (_n, var, _s) in enumerate(self.rows):
                var.set(self.values[i] if i < len(self.values) else "")
        finally:
            self._busy = False
        self._refresh_status()

    def _refresh_status(self):
        seen = {}
        for _n, var, _s in self.rows:
            v = var.get().strip()
            if v:
                seen[v] = seen.get(v, 0) + 1
        for _name, var, status in self.rows:
            v = var.get().strip()
            if not v:
                status.configure(text="", style="Muted.TLabel")
                continue
            try:
                ipaddress.ip_address(v)
            except ValueError:
                status.configure(text="invalid", style="Warn.TLabel")
                continue
            if seen.get(v, 0) > 1:
                status.configure(text="duplicate", style="Warn.TLabel")
            else:
                status.configure(text="ok", style="Ok.TLabel")

    # ------------------------------------------------------------------
    def problems(self) -> list:
        """Messages that should block saving. Empty list means fine."""
        out = []
        pairs = [(n, var.get().strip()) for n, var, _s in self.rows]
        filled = [(n, v) for n, v in pairs if v]
        if filled and len(filled) != len(pairs):
            missing = [n for n, v in pairs if not v]
            out.append("No IP address entered for: " + ", ".join(missing) +
                       ". Fill in every Pi, or leave all of them empty.")
        seen = {}
        for n, v in filled:
            try:
                ipaddress.ip_address(v)
            except ValueError:
                out.append(f"{n}: {v} is not a valid IP address.")
                continue
            if v in seen:
                out.append(f"{n} and {seen[v]} have the same IP address ({v}).")
            else:
                seen[v] = n
        return out

    def fill(self, found: dict) -> int:
        """Fill fields from a {name: ip} dict (the Find IPs results). Return how many were set."""
        count = 0
        for name, var, _s in self.rows:
            ip = found.get(name)
            if ip:
                var.set(ip)
                count += 1
        return count
