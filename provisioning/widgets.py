"""Reusable widgets for a responsive layout."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk


class ScrollFrame(ttk.Frame):
    """A tab body that stretches to fill the window when there is room and
    scrolls vertically when the window is too small. Long wrapped labels
    re-wrap to the current width. Put your widgets into .body"""

    def __init__(self, parent, padding=12):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", self._fit)
        self.body.bind("<Configure>", self._fit)

    def overflows(self) -> bool:
        return self.body.winfo_reqheight() > self.canvas.winfo_height()

    def scroll(self, units: int) -> None:
        if self.overflows():
            self.canvas.yview_scroll(units, "units")

    def _fit(self, _event=None):
        width = max(self.canvas.winfo_width(), 1)
        height = max(self.canvas.winfo_height(), 1)
        need = self.body.winfo_reqheight()
        total = max(height, need)
        self.canvas.itemconfigure(self._window, width=width, height=total)
        self.canvas.configure(scrollregion=(0, 0, width, total))
        self._rewrap(self.body, max(width - 120, 240))
        if need <= height:
            self.canvas.yview_moveto(0)

    def _rewrap(self, widget, limit):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Label):
                try:
                    current = int(float(str(child.cget("wraplength"))))
                except (tk.TclError, ValueError):
                    current = 0
                if current > 0 and current != limit:
                    child.configure(wraplength=limit)
            self._rewrap(child, limit)


class RangeSelect:
    """Shift-click support for a list of check boxes.

    A normal click remembers the box. A shift-click sets every box between the remembered
    one and the clicked one (both included) to the new state of the clicked box."""

    def __init__(self):
        self.vars = []
        self.anchor = None

    def clear(self):
        self.vars = []
        self.anchor = None

    def add(self, check, var):
        index = len(self.vars)
        self.vars.append(var)
        check.bind("<Button-1>", lambda _e: self._remember(index), add="+")
        check.bind("<Shift-Button-1>", lambda _e: self._range(index))

    def set_all(self, value):
        for var in self.vars:
            var.set(value)

    def _remember(self, index):
        self.anchor = index

    def _range(self, index):
        value = not self.vars[index].get()
        start = index if self.anchor is None or self.anchor >= len(self.vars) else self.anchor
        lo, hi = sorted((start, index))
        for var in self.vars[lo:hi + 1]:
            var.set(value)
        self.anchor = index
        # Stop the normal click handling, otherwise the clicked box would toggle back.
        return "break"
