"""Light and dark themes for the Tkinter GUI.

The look follows the redesign wireframes: a white sidebar, a calm neutral page, outlined cards,
one blue accent, and red only for destructive actions.
"""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import ttk

FONT = "Segoe UI"

LIGHT = {
    "bg": "#f4f4f2", "side": "#ffffff", "surface": "#ffffff", "input": "#ffffff", "fg": "#1c1c1c",
    "muted": "#5c5c58", "border": "#d6d6d2", "accent": "#1d4ed8", "accent_hover": "#1e40af",
    "accent_fg": "#ffffff", "accent_soft": "#e8eefc", "danger": "#b91c1c", "danger_hover": "#991b1b",
    "sel_bg": "#dbe5fb", "sel_fg": "#1c1c1c", "warn": "#9a3412", "good": "#15803d", "bad": "#b91c1c",
    "btn_hover": "#ecece8", "bar": "#1c1c1c", "bar_fg": "#ffffff", "bar_muted": "#c8c8c8",
    "bar_border": "#6b6b6b", "bar_hover": "#33353a",
    # badge kind -> (background, text)
    "badge": {"online": ("#dcfce7", "#14532d"), "offline": ("#e5e5e5", "#404040"),
              "warning": ("#ffedd5", "#7c2d12"), "unknown": ("#dbeafe", "#1e3a8a"),
              "danger": ("#fee2e2", "#7f1d1d")},
}

DARK = {
    "bg": "#16171a", "side": "#1e2024", "surface": "#25282d", "input": "#1e2024", "fg": "#e8e8e6",
    "muted": "#a09f9a", "border": "#363940", "accent": "#5b8cff", "accent_hover": "#7aa2ff",
    "accent_fg": "#0d1426", "accent_soft": "#1f2b4a", "danger": "#e05252", "danger_hover": "#ea6a6a",
    "sel_bg": "#26365c", "sel_fg": "#ffffff", "warn": "#f0a35e", "good": "#58c28a", "bad": "#ff7a6b",
    "btn_hover": "#2e3238", "bar": "#2b2e34", "bar_fg": "#ffffff", "bar_muted": "#b4b4b0",
    "bar_border": "#55585f", "bar_hover": "#3a3e45",
    "badge": {"online": ("#173d28", "#8ee3b0"), "offline": ("#2c2e33", "#b8b8b4"),
              "warning": ("#4a2d15", "#f6c08a"), "unknown": ("#1f2b4a", "#a9c1ff"),
              "danger": ("#4a1c1c", "#ffb4b4")},
}

PALETTES = {"light": LIGHT, "dark": DARK}


def colors(mode: str) -> dict:
    return PALETTES.get(mode, LIGHT)


def system_prefers_dark() -> bool:
    """Read the Windows app theme setting. Return False if unknown."""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return value == 0
    except Exception:
        return False


def load_choice(path: Path) -> str:
    try:
        mode = json.loads(path.read_text(encoding="utf-8")).get("theme")
        if mode in PALETTES:
            return mode
    except (OSError, ValueError, AttributeError):
        pass
    return "dark" if system_prefers_dark() else "light"


def save_choice(path: Path, mode: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"theme": mode}), encoding="utf-8", newline="\n")
    except OSError:
        pass


def _dark_titlebar(window, dark: bool) -> None:
    """Best effort: ask Windows 10/11 for a dark title bar."""
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:
        pass


def style_text(widget, c, mono=False) -> None:
    """Colour a classic tk.Text widget."""
    widget.configure(bg=c["input"], fg=c["fg"], insertbackground=c["fg"],
                     selectbackground=c["sel_bg"], selectforeground=c["sel_fg"],
                     relief="flat", highlightthickness=1, highlightbackground=c["border"],
                     highlightcolor=c["accent"], padx=8, pady=6)
    widget.configure(font=("Consolas", 10) if mono else (FONT, 10))


def _button(s, name, bg, fg, border, hover, pressed=None, font=None, padding=(14, 7)):
    s.configure(name, background=bg, foreground=fg, bordercolor=border, lightcolor=bg, darkcolor=bg,
                relief="flat", padding=padding, focusthickness=0, anchor="center")
    if font:
        s.configure(name, font=font)
    s.map(name, background=[("disabled", bg), ("pressed", pressed or hover), ("active", hover)],
          lightcolor=[("active", hover)], darkcolor=[("active", hover)],
          foreground=[("disabled", "#8a8a85")])


def apply_theme(app, mode: str) -> None:
    """Style every ttk widget and the classic Tk widgets of the app."""
    c = colors(mode)
    app.theme_mode = mode
    app.colors = c
    if hasattr(app, "theme_button_text"):
        app.theme_button_text.set("Light mode" if mode == "dark" else "Dark mode")

    app.configure(bg=c["bg"])
    for pattern, value in (("*Frame.background", c["bg"]), ("*Label.background", c["bg"]),
                           ("*Label.foreground", c["fg"]), ("*Entry.background", c["input"]),
                           ("*Entry.foreground", c["fg"]), ("*Button.background", c["surface"]),
                           ("*Button.foreground", c["fg"]), ("*Dialog.background", c["bg"]),
                           ("*TCombobox*Listbox.background", c["input"]),
                           ("*TCombobox*Listbox.foreground", c["fg"]),
                           ("*TCombobox*Listbox.selectBackground", c["sel_bg"]),
                           ("*TCombobox*Listbox.selectForeground", c["sel_fg"])):
        app.option_add(pattern, value)

    s = ttk.Style(app)
    s.theme_use("clam")
    s.configure(".", background=c["bg"], foreground=c["fg"], fieldbackground=c["input"],
                bordercolor=c["border"], lightcolor=c["bg"], darkcolor=c["bg"],
                troughcolor=c["btn_hover"], focuscolor=c["accent"], insertcolor=c["fg"],
                selectbackground=c["sel_bg"], selectforeground=c["sel_fg"],
                font=(FONT, 10))

    # Frames and cards
    s.configure("TFrame", background=c["bg"])
    s.configure("Card.TFrame", background=c["bg"], bordercolor=c["border"], relief="solid", borderwidth=1)
    s.configure("CardSel.TFrame", background=c["bg"], bordercolor=c["accent"], relief="solid", borderwidth=2)
    s.configure("Warn.TFrame", background=c["bg"], bordercolor=c["warn"], relief="solid", borderwidth=1)
    s.configure("Danger.TFrame", background=c["bg"], bordercolor=c["danger"], relief="solid", borderwidth=2)
    s.configure("Side.TFrame", background=c["side"])
    s.configure("SideCard.TFrame", background=c["side"], bordercolor=c["border"], relief="solid",
                borderwidth=1)
    s.configure("Bar.TFrame", background=c["bar"])
    s.configure("StepDone.TFrame", background=c["accent"])
    s.configure("StepNow.TFrame", background=c["fg"])
    s.configure("StepTodo.TFrame", background=c["border"])

    # Labels
    s.configure("TLabel", background=c["bg"], foreground=c["fg"])
    s.configure("H1.TLabel", font=(FONT, 20, "bold"))
    s.configure("H2.TLabel", font=(FONT, 13, "bold"))
    s.configure("H3.TLabel", font=(FONT, 11, "bold"))
    s.configure("Big.TLabel", font=(FONT, 17, "bold"))
    s.configure("Title.TLabel", foreground=c["accent"])
    s.configure("Muted.TLabel", foreground=c["muted"])
    s.configure("Small.TLabel", foreground=c["muted"], font=(FONT, 9))
    s.configure("Warn.TLabel", foreground=c["warn"])
    s.configure("Ok.TLabel", foreground=c["good"])
    s.configure("Bad.TLabel", foreground=c["bad"])
    s.configure("DangerH3.TLabel", foreground=c["danger"], font=(FONT, 11, "bold"))
    s.configure("StepNow.TLabel", font=(FONT, 10, "bold"))
    s.configure("StepTodo.TLabel", foreground=c["muted"], font=(FONT, 10, "bold"))
    s.configure("Side.TLabel", background=c["side"], foreground=c["fg"])
    s.configure("SideTitle.TLabel", background=c["side"], foreground=c["fg"], font=(FONT, 13, "bold"))
    s.configure("SideMuted.TLabel", background=c["side"], foreground=c["muted"], font=(FONT, 9))
    s.configure("Bar.TLabel", background=c["bar"], foreground=c["bar_fg"], font=(FONT, 10, "bold"))
    s.configure("BarMuted.TLabel", background=c["bar"], foreground=c["bar_muted"], font=(FONT, 9))

    # Buttons
    _button(s, "TButton", c["surface"], c["fg"], c["border"], c["btn_hover"], c["border"])
    _button(s, "Accent.TButton", c["accent"], c["accent_fg"], c["accent"], c["accent_hover"],
            font=(FONT, 10, "bold"))
    _button(s, "Danger.TButton", c["danger"], "#ffffff", c["danger"], c["danger_hover"],
            font=(FONT, 10, "bold"))
    _button(s, "Link.TButton", c["bg"], c["accent"], c["bg"], c["bg"], padding=(4, 4))
    s.map("Link.TButton", foreground=[("active", c["accent_hover"]), ("disabled", c["muted"])])
    _button(s, "Chip.TButton", c["surface"], c["fg"], c["border"], c["btn_hover"], padding=(12, 4))
    _button(s, "ChipOn.TButton", c["fg"], c["bg"], c["fg"], c["fg"], padding=(12, 4))
    _button(s, "Bar.TButton", c["bar"], c["bar_fg"], c["bar_border"], c["bar_hover"])
    _button(s, "BarPrimary.TButton", c["bar_fg"], c["bar"], c["bar_fg"], c["bar_muted"],
            font=(FONT, 10, "bold"))
    _button(s, "Nav.TButton", c["side"], c["fg"], c["side"], c["btn_hover"], padding=(12, 9))
    s.configure("Nav.TButton", anchor="w")
    _button(s, "NavOn.TButton", c["accent_soft"], c["accent"], c["accent_soft"], c["accent_soft"],
            font=(FONT, 10, "bold"), padding=(12, 9))
    s.configure("NavOn.TButton", anchor="w")
    _button(s, "SideLink.TButton", c["side"], c["accent"], c["side"], c["side"], padding=(0, 2))
    s.configure("SideLink.TButton", anchor="w")
    for name in ("Link.TButton", "SideLink.TButton", "Chip.TButton", "ChipOn.TButton"):
        s.configure(name, width=0)

    # Inputs
    s.configure("TEntry", fieldbackground=c["input"], foreground=c["fg"], bordercolor=c["border"],
                lightcolor=c["input"], darkcolor=c["input"], padding=6)
    s.map("TEntry", bordercolor=[("focus", c["accent"])], lightcolor=[("focus", c["accent"])],
          fieldbackground=[("readonly", c["bg"])], foreground=[("readonly", c["fg"])])
    s.configure("TCombobox", fieldbackground=c["input"], background=c["surface"],
                foreground=c["fg"], arrowcolor=c["fg"], bordercolor=c["border"], padding=5)
    s.map("TCombobox", fieldbackground=[("readonly", c["input"])],
          selectbackground=[("readonly", c["input"])], selectforeground=[("readonly", c["fg"])],
          bordercolor=[("focus", c["accent"])])
    s.configure("TSpinbox", fieldbackground=c["input"], foreground=c["fg"], arrowcolor=c["fg"],
                bordercolor=c["border"], background=c["surface"], padding=5)
    for name, bg in (("TCheckbutton", c["bg"]), ("Side.TCheckbutton", c["side"])):
        s.configure(name, background=bg, foreground=c["fg"], indicatorbackground=c["input"],
                    indicatorforeground=c["accent_fg"], indicatorsize=14, indicatormargin=(0, 0, 6, 0),
                    upperbordercolor=c["muted"], lowerbordercolor=c["muted"])
        s.map(name, background=[("active", bg)],
              indicatorbackground=[("selected", c["accent"]), ("active", c["input"])],
              upperbordercolor=[("selected", c["accent"])], lowerbordercolor=[("selected", c["accent"])])
    s.configure("TRadiobutton", background=c["bg"], foreground=c["fg"], indicatorcolor=c["input"])
    s.map("TRadiobutton", background=[("active", c["bg"])],
          indicatorcolor=[("selected", c["accent"]), ("!selected", c["input"])])

    # Notebook used for sub pages (Files and packages)
    s.configure("TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
    s.configure("TNotebook.Tab", background=c["bg"], foreground=c["muted"], padding=(16, 8),
                borderwidth=0, font=(FONT, 10))
    s.map("TNotebook.Tab", background=[("selected", c["bg"]), ("active", c["btn_hover"])],
          foreground=[("selected", c["fg"]), ("active", c["fg"])],
          font=[("selected", (FONT, 10, "bold"))])

    s.configure("TLabelframe", background=c["bg"], bordercolor=c["border"], relief="solid",
                borderwidth=1, lightcolor=c["border"], darkcolor=c["border"])
    s.configure("TLabelframe.Label", background=c["bg"], foreground=c["fg"], font=(FONT, 11, "bold"))
    s.configure("TSeparator", background=c["border"])
    s.configure("TPanedwindow", background=c["bg"])
    s.configure("Sash", sashthickness=8, gripcount=0, background=c["border"])
    s.configure("Horizontal.TProgressbar", background=c["accent"], troughcolor=c["btn_hover"],
                bordercolor=c["btn_hover"], lightcolor=c["accent"], darkcolor=c["accent"], thickness=6)
    s.configure("Side.Horizontal.TProgressbar", background=c["accent"], troughcolor=c["btn_hover"],
                bordercolor=c["side"], lightcolor=c["accent"], darkcolor=c["accent"], thickness=6)

    s.configure("Treeview", background=c["input"], fieldbackground=c["input"], foreground=c["fg"],
                bordercolor=c["border"], rowheight=28, lightcolor=c["border"], darkcolor=c["border"])
    s.map("Treeview", background=[("selected", c["sel_bg"])], foreground=[("selected", c["sel_fg"])])
    s.configure("Treeview.Heading", background=c["bg"], foreground=c["muted"], relief="flat",
                font=(FONT, 9), padding=(8, 6), bordercolor=c["border"], lightcolor=c["bg"],
                darkcolor=c["bg"])
    s.map("Treeview.Heading", background=[("active", c["btn_hover"])])
    for orient in ("Vertical", "Horizontal"):
        s.configure(f"{orient}.TScrollbar", background=c["border"], troughcolor=c["bg"],
                    arrowcolor=c["muted"], bordercolor=c["bg"], lightcolor=c["border"],
                    darkcolor=c["border"], gripcount=0)

    for tree in getattr(app, "colored_trees", lambda: [])():
        tree.tag_configure("warn", foreground=c["warn"])
        tree.tag_configure("good", foreground=c["good"])
        tree.tag_configure("bad", foreground=c["bad"])

    for frame in getattr(app, "scroll_frames", []):
        frame.canvas.configure(bg=c["bg"])

    for widget, mono in getattr(app, "text_widgets", lambda: [])():
        style_text(widget, c, mono)

    hook = getattr(app, "retheme", None)
    if hook is not None:
        hook()
    _dark_titlebar(app, mode == "dark")
