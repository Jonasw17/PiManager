"""Small building blocks for the redesigned layout: sidebar, page header, cards and badges."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from provisioning.theme import FONT

# Sidebar entries: page key -> label.
NAV = [("devices", "Devices"), ("provision", "Provision"), ("files", "Files and packages"),
       ("esp", "ESP32 boards"), ("camera", "RGB camera"), ("monitor", "Monitor"), ("activity", "Activity"),
       ("settings", "Settings")]


class Sidebar(ttk.Frame):
    """White navigation column with the setup-check card and the theme switch at the bottom."""

    def __init__(self, app, keys):
        super().__init__(app, style="Side.TFrame", padding=(12, 18, 12, 14), width=220)
        self.app = app
        self.buttons = {}
        self.pack_propagate(False)
        ttk.Label(self, text="Pi Manager", style="SideTitle.TLabel").pack(anchor="w", padx=10)
        ttk.Label(self, textvariable=app.header_text, style="SideMuted.TLabel",
                  wraplength=180).pack(anchor="w", padx=10, pady=(0, 16))
        for key, label in NAV:
            if key not in keys:
                continue
            btn = ttk.Button(self, text=label, style="Nav.TButton", command=lambda k=key: app.show_page(k))
            btn.pack(fill="x", pady=1)
            self.buttons[key] = btn

        bottom = ttk.Frame(self, style="Side.TFrame")
        bottom.pack(side="bottom", fill="x")
        card = ttk.Frame(bottom, style="SideCard.TFrame", padding=12)
        card.pack(fill="x")
        ttk.Label(card, text="Setup check", style="Side.TLabel", font=(FONT, 10, "bold")).pack(anchor="w")
        self.setup_text = tk.StringVar(value="Not run yet")
        ttk.Label(card, textvariable=self.setup_text, style="SideMuted.TLabel").pack(anchor="w")
        self.setup_bar = ttk.Progressbar(card, style="Side.Horizontal.TProgressbar", maximum=1, value=0)
        self.setup_bar.pack(fill="x", pady=(6, 4))
        ttk.Button(card, text="Open setup check", style="SideLink.TButton",
                   command=lambda: app.show_page("setup")).pack(anchor="w")
        ttk.Button(bottom, textvariable=app.theme_button_text, style="Nav.TButton",
                   command=app.toggle_theme).pack(fill="x", pady=(10, 0))

    def select(self, key):
        for k, btn in self.buttons.items():
            btn.configure(style="NavOn.TButton" if k == key else "Nav.TButton")

    def set_setup(self, passed: int, total: int, running=False):
        if running:
            self.setup_text.set("Checking...")
            return
        self.setup_bar.configure(maximum=max(total, 1), value=passed)
        self.setup_text.set("All checks passed" if total and passed == total
                            else f"{passed} of {total} passed")


def page_header(parent, title, subtitle=None, subtitle_var=None):
    """Title row of a page. Returns the frame on the right for buttons."""
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(0, 14))
    left = ttk.Frame(row)
    left.pack(side="left", fill="x", expand=True)
    ttk.Label(left, text=title, style="H1.TLabel").pack(anchor="w")
    if subtitle_var is not None:
        ttk.Label(left, textvariable=subtitle_var, style="Muted.TLabel").pack(anchor="w")
    elif subtitle:
        ttk.Label(left, text=subtitle, style="Muted.TLabel", wraplength=700).pack(anchor="w")
    right = ttk.Frame(row)
    right.pack(side="right", anchor="n")
    return right


def card(parent, title=None, padding=14, style="Card.TFrame"):
    """An outlined block. Returns the frame to put widgets in."""
    frame = ttk.Frame(parent, style=style, padding=padding)
    if title:
        ttk.Label(frame, text=title, style="H3.TLabel").pack(anchor="w", pady=(0, 8))
    return frame


def badge(parent, text="", kind="unknown"):
    label = tk.Label(parent, text=text, font=(FONT, 9), padx=8, pady=1, bd=0)
    set_badge(label, text, kind)
    return label


def set_badge(label, text, kind):
    colors = getattr(label.winfo_toplevel(), "colors", None)
    if colors is None:
        from provisioning.theme import LIGHT
        colors = LIGHT
    bg, fg = colors["badge"].get(kind, colors["badge"]["unknown"])
    label.configure(text=text, bg=bg, fg=fg)
    label.kind = kind


def rebadge(widget):
    """Re-apply badge colours under a widget after a theme switch."""
    for child in widget.winfo_children():
        if isinstance(child, tk.Label) and hasattr(child, "kind"):
            set_badge(child, child.cget("text"), child.kind)
        rebadge(child)


def tree_box(parent, columns, height=6, selectmode="extended"):
    """A Treeview with a vertical scrollbar. columns: [(id, label, width, stretch)]."""
    box = ttk.Frame(parent)
    tree = ttk.Treeview(box, columns=[c[0] for c in columns], show="headings", height=height,
                        selectmode=selectmode)
    for col, label, width, stretch in columns:
        tree.heading(col, text=label)
        tree.column(col, width=width, minwidth=50, anchor="w", stretch=stretch)
    bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    return box, tree


class TargetChips(ttk.Frame):
    """'Targets: pi-01, pi-02 ...  Change in Devices' row used by pages that act on the selection."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        ttk.Label(self, text="Targets", style="Muted.TLabel").pack(side="left")
        self.text = tk.StringVar()
        ttk.Label(self, textvariable=self.text, font=(FONT, 10, "bold"), wraplength=560).pack(
            side="left", padx=(8, 8))
        ttk.Button(self, text="Change in Devices", style="Link.TButton",
                   command=lambda: app.show_page("devices")).pack(side="left")
        app.selection_listeners.append(self.refresh)
        self.refresh()

    def refresh(self):
        names = self.app.selected_names()
        if not names:
            self.text.set("none selected")
        elif len(names) == len(self.app.device_names) and len(names) > 3:
            self.text.set(f"all {len(names)} Pis")
        else:
            self.text.set(", ".join(names))


def autowrap(label, margin=4):
    """Let a label wrap its text to the width it actually gets."""
    label.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - margin, 50)))
    return label
