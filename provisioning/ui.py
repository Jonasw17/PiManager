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


# ----------------------------------------------------------------------
# Responsive Treeviews: columns sized to their content, full text on hover.

def _tree_fonts(tree):
    import tkinter.font as tkfont
    style = ttk.Style(tree)

    def get(name):
        spec = style.lookup(name, "font") or "TkDefaultFont"
        try:
            return tkfont.nametofont(spec)
        except tk.TclError:
            return tkfont.Font(tree, font=spec)
    return get("Treeview"), get("Treeview.Heading")


def fit_columns(tree, stretch=None, pad=26, sample=300, min_stretch=140):
    """Size every column of tree to its widest heading or value (the first `sample` rows), measured in the
    real font so it also fits with Windows display scaling. The `stretch` column takes the remaining width
    of the tree; when there is too little room it shrinks first, then the others shrink evenly. Without a
    stretch column the tree asks for exactly the width its content needs.
    Call tree.fit() after filling the tree; resizing the window refits by itself."""
    state = {"pending": False, "key": None}

    def measure():
        font, head = _tree_fonts(tree)
        cols = list(tree["columns"])
        need = {c: head.measure(str(tree.heading(c, "text"))) + pad for c in cols}
        for item in tree.get_children()[:sample]:
            for col, value in zip(cols, tree.item(item, "values")):
                width = font.measure(str(value)) + pad
                if width > need[col]:
                    need[col] = width
        return cols, need

    def apply():
        state["pending"] = False
        if not tree.winfo_exists():
            return
        cols, need = measure()
        total = tree.winfo_width() - 4
        if stretch is None or stretch not in need or total < 80:
            widths = need
        else:
            fixed = {c: w for c, w in need.items() if c != stretch}
            room = total - sum(fixed.values())
            if room >= min(need[stretch], min_stretch):
                widths = dict(fixed, **{stretch: room})
            else:
                keep = min(need[stretch], min_stretch)
                scale = max((total - keep) / max(sum(fixed.values()), 1), 0.3)
                widths = {c: int(w * scale) for c, w in fixed.items()}
                widths[stretch] = max(total - sum(widths.values()), 40)
        key = tuple(int(widths[c]) for c in cols)
        if key == state["key"]:
            return
        state["key"] = key
        for col in cols:
            tree.column(col, width=int(widths[col]), minwidth=20, stretch=False)

    def fit(_event=None):
        if not state["pending"]:
            state["pending"] = True
            tree.after_idle(apply)

    tree.bind("<Configure>", fit, add="+")
    tree.fit = fit
    return fit


class CellTip:
    """Shows the full text of a Treeview cell in a small popup when it does not fit in its column."""

    def __init__(self, tree, wrap=640):
        self.tree = tree
        self.wrap = wrap
        self.tip = None
        self.key = None
        tree.bind("<Motion>", self._motion, add="+")
        tree.bind("<Leave>", lambda e: self.hide(), add="+")
        tree.bind("<ButtonPress>", lambda e: self.hide(), add="+")
        tree.bind("<MouseWheel>", lambda e: self.hide(), add="+")

    def hide(self):
        if self.tip is not None:
            self.tip.destroy()
        self.tip = None
        self.key = None

    def _motion(self, event):
        tree = self.tree
        row, col = tree.identify_row(event.y), tree.identify_column(event.x)
        if not row or not col or tree.identify_region(event.x, event.y) != "cell":
            self.hide()
            return
        if (row, col) == self.key:
            return
        self.hide()
        index = int(col[1:]) - 1
        values = tree.item(row, "values")
        if index >= len(values):
            return
        text = str(values[index])
        font, _head = _tree_fonts(tree)
        column = tree["columns"][index]
        if not text or font.measure(text) + 20 <= tree.column(column, "width"):
            return
        self.key = (row, col)
        colors = getattr(tree.winfo_toplevel(), "colors", None) or getattr(
            tree.winfo_toplevel().master, "colors", None)
        if colors is None:
            from provisioning.theme import LIGHT
            colors = LIGHT
        tip = tk.Toplevel(tree)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        label = tk.Label(tip, text=text, justify="left", wraplength=self.wrap, font=font, padx=8, pady=5,
                         bg=colors["surface"], fg=colors["fg"], highlightthickness=1,
                         highlightbackground=colors["border"])
        label.pack()
        tip.update_idletasks()
        x = event.x_root + 14
        y = event.y_root + 18
        if x + tip.winfo_reqwidth() > tree.winfo_screenwidth():
            x = max(event.x_root - tip.winfo_reqwidth() - 8, 0)
        if y + tip.winfo_reqheight() > tree.winfo_screenheight():
            y = event.y_root - tip.winfo_reqheight() - 8
        tip.wm_geometry(f"+{x}+{y}")
        self.tip = tip


def select_all_key(tree):
    """Ctrl+A selects every row of an extended-selection Treeview."""
    def handler(_event):
        tree.selection_set(tree.get_children())
        return "break"
    tree.bind("<Control-a>", handler, add="+")
    tree.bind("<Control-A>", handler, add="+")


def wrap_to_width(label, container, margin=8, minimum=200):
    """Let a label wrap at the width of its container instead of a fixed number of pixels."""
    container.bind("<Configure>", lambda e: label.configure(wraplength=max(e.width - margin, minimum)), add="+")
