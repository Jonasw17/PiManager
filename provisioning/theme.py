"""Light and dark themes for the Tkinter GUI."""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import ttk

LIGHT = {
    "bg": "#f3f5f8", "surface": "#e6eaf0", "input": "#ffffff", "fg": "#1f2933",
    "muted": "#5f6c7b", "border": "#cdd5df", "accent": "#c51a4a", "accent_hover": "#a8153e",
    "accent_fg": "#ffffff", "danger": "#b3261e", "danger_hover": "#8f1d17",
    "sel_bg": "#fbd9e2", "sel_fg": "#1f2933", "warn": "#9a4b00", "good": "#1f7a4d",
    "bad": "#c0392b", "btn_hover": "#d8dee7",
}

DARK = {
    "bg": "#15171c", "surface": "#1f232b", "input": "#252a33", "fg": "#e6e9ee",
    "muted": "#9aa5b1", "border": "#363d49", "accent": "#e0446c", "accent_hover": "#ee5a80",
    "accent_fg": "#ffffff", "danger": "#d0453b", "danger_hover": "#e05a50",
    "sel_bg": "#4a2634", "sel_fg": "#ffffff", "warn": "#f0a35e", "good": "#58c28a",
    "bad": "#ff7a6b", "btn_hover": "#2c323d",
}

PALETTES = {"light": LIGHT, "dark": DARK}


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


def apply_theme(app, mode: str) -> None:
    """Style every ttk widget and the classic Tk widgets of the app."""
    c = PALETTES.get(mode, LIGHT)
    app.theme_mode = mode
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
                troughcolor=c["surface"], focuscolor=c["accent"], insertcolor=c["fg"],
                selectbackground=c["sel_bg"], selectforeground=c["sel_fg"],
                font=("Segoe UI", 10))
    s.configure("TFrame", background=c["bg"])
    s.configure("TLabel", background=c["bg"], foreground=c["fg"])
    s.configure("Title.TLabel", foreground=c["accent"])
    s.configure("Muted.TLabel", foreground=c["muted"])
    s.configure("Warn.TLabel", foreground=c["warn"])
    s.configure("Ok.TLabel", foreground=c["good"])

    s.configure("TButton", background=c["surface"], foreground=c["fg"], bordercolor=c["border"],
                relief="flat", padding=(12, 6), focusthickness=1)
    s.map("TButton", background=[("disabled", c["surface"]), ("pressed", c["border"]),
                                 ("active", c["btn_hover"])],
          foreground=[("disabled", c["muted"])])
    s.configure("Accent.TButton", background=c["accent"], foreground=c["accent_fg"],
                bordercolor=c["accent"])
    s.map("Accent.TButton", background=[("pressed", c["accent_hover"]), ("active", c["accent_hover"])],
          foreground=[("disabled", c["muted"])])
    s.configure("Danger.TButton", background=c["danger"], foreground="#ffffff",
                bordercolor=c["danger"])
    s.map("Danger.TButton", background=[("pressed", c["danger_hover"]), ("active", c["danger_hover"])],
          foreground=[("disabled", c["muted"])])

    s.configure("TEntry", fieldbackground=c["input"], foreground=c["fg"], bordercolor=c["border"],
                padding=5)
    s.map("TEntry", bordercolor=[("focus", c["accent"])],
          fieldbackground=[("readonly", c["input"])], foreground=[("readonly", c["fg"])])
    s.configure("TCombobox", fieldbackground=c["input"], background=c["surface"],
                foreground=c["fg"], arrowcolor=c["fg"], bordercolor=c["border"], padding=4)
    s.map("TCombobox", fieldbackground=[("readonly", c["input"])],
          selectbackground=[("readonly", c["input"])], selectforeground=[("readonly", c["fg"])],
          bordercolor=[("focus", c["accent"])])

    s.configure("TCheckbutton", background=c["bg"], foreground=c["fg"], indicatorbackground=c["input"],
                indicatorforeground=c["fg"])
    s.map("TCheckbutton", background=[("active", c["bg"])],
          indicatorcolor=[("selected", c["input"]), ("!selected", c["input"])])

    s.configure("TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 4, 0, 0))
    s.configure("TNotebook.Tab", background=c["surface"], foreground=c["muted"],
                padding=(16, 8), borderwidth=0)
    s.map("TNotebook.Tab", background=[("selected", c["bg"]), ("active", c["btn_hover"])],
          foreground=[("selected", c["accent"]), ("active", c["fg"])])

    s.configure("TLabelframe", background=c["bg"], bordercolor=c["border"])
    s.configure("TLabelframe.Label", background=c["bg"], foreground=c["muted"],
                font=("Segoe UI", 10, "bold"))
    s.configure("TSeparator", background=c["border"])
    s.configure("TPanedwindow", background=c["bg"])
    s.configure("Sash", sashthickness=8, gripcount=0, background=c["border"])

    s.configure("Treeview", background=c["input"], fieldbackground=c["input"], foreground=c["fg"],
                bordercolor=c["border"], rowheight=26)
    s.map("Treeview", background=[("selected", c["sel_bg"])], foreground=[("selected", c["sel_fg"])])
    s.configure("Treeview.Heading", background=c["surface"], foreground=c["fg"], relief="flat",
                font=("Segoe UI", 10, "bold"), padding=(6, 5))
    s.map("Treeview.Heading", background=[("active", c["btn_hover"])])
    for orient in ("Vertical", "Horizontal"):
        s.configure(f"{orient}.TScrollbar", background=c["border"], troughcolor=c["bg"],
                    arrowcolor=c["fg"], bordercolor=c["bg"])

    for name in ("tree", "ssh_tree", "check_tree", "monitor_tree"):
        tree = getattr(app, name, None)
        if tree is not None:
            tree.tag_configure("warn", foreground=c["warn"])
            tree.tag_configure("good", foreground=c["good"])
            tree.tag_configure("bad", foreground=c["bad"])

    for name in ("flash_tab", "remote_tab", "tools_tab", "ssh_tab", "settings_tab", "help_tab", "monitor_tab"):
        tab = getattr(app, name, None)
        if tab is not None and hasattr(tab, "canvas"):
            tab.canvas.configure(bg=c["bg"])

    texts = [getattr(app, "log_text", None)]
    tools = getattr(app, "tools", None)
    if tools is not None:
        texts += [tools.install_text, tools.remove_text]
    for widget in texts:
        if widget is not None:
            widget.configure(bg=c["input"], fg=c["fg"], insertbackground=c["fg"],
                             selectbackground=c["sel_bg"], selectforeground=c["sel_fg"],
                             relief="flat", highlightthickness=1, highlightbackground=c["border"],
                             highlightcolor=c["accent"], padx=6, pady=4)
    if getattr(app, "log_text", None) is not None:
        app.log_text.configure(font=("Consolas", 10))

    _dark_titlebar(app, mode == "dark")
