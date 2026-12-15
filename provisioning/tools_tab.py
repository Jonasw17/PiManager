"""The Files and packages page: send, fetch and delete files, packages, services and time on the Pis."""
from __future__ import annotations

import posixpath
import threading
import tkinter as tk
import re
from provisioning.config import update_env_file, TIMEZONE_RE, ENV_FILE
from tkinter import ttk, filedialog, messagebox, simpledialog
from pathlib import Path
from datetime import datetime
from provisioning import folders
from provisioning.profile import load_lists, save_lists, parse_names, ensure_profile
from provisioning.remote import to_wsl_path
from provisioning.ui import page_header, card, tree_box, TargetChips

DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "downloads"
# Pseudo file systems that tar cannot (or should not) pack.
BLOCKED_DOWNLOAD_ROOTS = ("proc", "sys", "dev", "run")


class ToolsTab:
    def __init__(self, app, frame, profile_path: Path):
        self.app = app
        self.frame = frame
        self.profile_path = profile_path
        self.source = tk.StringVar()
        self.dest = tk.StringVar(value="~/projects/")
        self.contents_only = tk.BooleanVar(value=False)
        self.quick = tk.StringVar()
        self.remove_path = tk.StringVar(value="")
        self.download_path = tk.StringVar(value="")
        self.download_dest = tk.StringVar(value=str(DOWNLOAD_DIR))
        self.timezone = tk.StringVar(value=app.settings.timezone)
        self.folder_path = tk.StringVar()
        self.show_hidden = tk.BooleanVar(value=False)
        self._folder_gen = 0
        self._folder_base = ""
        self._build()
        self.load_lists()

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        page_header(f, "Files and packages", "Send, fetch and manage files, packages and services on the selected Pis")
        TargetChips(f, self.app).pack(fill="x", pady=(0, 10))
        book = ttk.Notebook(f)
        book.pack(fill="both", expand=True)
        browse = ttk.Frame(book, padding=(0, 14, 0, 0))
        packages = ttk.Frame(book, padding=(0, 14, 0, 0))
        system = ttk.Frame(book, padding=(0, 14, 0, 0))
        book.add(browse, text="Browse")
        book.add(packages, text="Packages")
        book.add(system, text="Services and time")
        self.book = book
        self._build_browse(browse)
        self._build_packages(packages)
        self._build_system(system)

    def _build_browse(self, f):
        fl = card(f, "Look at a folder on the Pis")
        fl.pack(fill="x", pady=(0, 12))
        row = ttk.Frame(fl)
        row.pack(fill="x")
        ttk.Label(row, text="Folder on the Pis", style="Small.TLabel").pack(side="left")
        ttk.Entry(row, textvariable=self.folder_path).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(row, text="List folders and files", command=self.list_folders, style="Accent.TButton").pack(
            side="left")
        ttk.Checkbutton(fl, text="Show hidden folders and files", variable=self.show_hidden).pack(
            anchor="w", pady=(6, 0))
        box, self.folder_tree = tree_box(fl, [("pi", "Pi", 90, False), ("folder", "Name", 420, True),
                                              ("size", "Size", 90, False)], height=7, selectmode="browse")
        box.pack(fill="x", pady=(8, 0))
        self.folder_tree.bind("<Double-1>", self._folder_pick)
        ttk.Label(fl, text="Leave the folder empty for the home folder. Double-click a row to copy its path into "
                           "the download field (a folder also goes into the delete field). Nothing is changed on "
                           "the Pis.", style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(6, 0))

        cols = ttk.Frame(f)
        cols.pack(fill="x")
        cols.columnconfigure(0, weight=1, uniform="c")
        cols.columnconfigure(1, weight=1, uniform="c")

        send = card(cols, "Send a file or folder")
        send.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(send, text="Source on this PC", style="Small.TLabel").pack(anchor="w")
        r = ttk.Frame(send)
        r.pack(fill="x", pady=(2, 8))
        ttk.Entry(r, textvariable=self.source).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="File...", command=self._pick_file).pack(side="left", padx=(6, 0))
        ttk.Button(r, text="Folder...", command=self._pick_folder).pack(side="left", padx=(4, 0))
        ttk.Label(send, text="Destination folder on the Pis", style="Small.TLabel").pack(anchor="w")
        r = ttk.Frame(send)
        r.pack(fill="x", pady=(2, 4))
        ttk.Entry(r, textvariable=self.dest).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Send", command=self.transfer, style="Accent.TButton").pack(side="left", padx=(6, 0))
        ttk.Checkbutton(send, text="For a folder: copy only its contents",
                        variable=self.contents_only).pack(anchor="w", pady=(4, 0))
        ttk.Label(send, text="~/ is the home folder of the Pi user. Files with the same name are overwritten.",
                  style="Muted.TLabel", wraplength=420).pack(anchor="w", pady=(6, 0))

        dl = card(cols, "Download from the Pis")
        dl.grid(row=0, column=1, sticky="nsew")
        ttk.Label(dl, text="Path on the Pis", style="Small.TLabel").pack(anchor="w")
        r = ttk.Frame(dl)
        r.pack(fill="x", pady=(2, 8))
        ttk.Entry(r, textvariable=self.download_path).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Download", command=self.download, style="Accent.TButton").pack(side="left", padx=(6, 0))
        ttk.Label(dl, text="Save to on this PC", style="Small.TLabel").pack(anchor="w")
        r = ttk.Frame(dl)
        r.pack(fill="x", pady=(2, 4))
        ttk.Entry(r, textvariable=self.download_dest).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Folder...", command=self._pick_download_dest).pack(side="left", padx=(6, 0))
        ttk.Button(r, text="Open", command=self._open_download_dest).pack(side="left", padx=(4, 0))
        ttk.Label(dl, text="Every Pi gets its own folder, for example <save to>/pi-01/myfolder. Nothing is "
                           "changed on the Pis.", style="Muted.TLabel", wraplength=420).pack(anchor="w", pady=(6, 0))

        rm = card(f, "Delete from the Pis", style="Card.TFrame")
        rm.pack(fill="x", pady=(12, 0))
        r = ttk.Frame(rm)
        r.pack(fill="x")
        ttk.Label(r, text="Path on the Pis", style="Small.TLabel").pack(side="left")
        ttk.Entry(r, textvariable=self.remove_path).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(r, text="Delete from selected Pis", command=self.remove, style="Danger.TButton").pack(side="left")
        ttk.Label(rm, text="A folder is deleted with everything inside it. Only paths inside the Pi user's home "
                           "folder are allowed and ~/.ssh is protected. Deleted files cannot be recovered.",
                  style="Warn.TLabel", wraplength=900).pack(anchor="w", pady=(6, 0))

    def _build_packages(self, f):
        quick = card(f, padding=(14, 10))
        quick.pack(fill="x", pady=(0, 12))
        ttk.Label(quick, text="Add a package", font=("Segoe UI", 10, "bold")).pack(side="left")
        ttk.Entry(quick, textvariable=self.quick).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(quick, text="Add and install now", command=self.quick_add, style="Accent.TButton").pack(side="left")

        pk = card(f, "Package lists (config/profile.yaml)")
        pk.pack(fill="both", expand=True)
        grid = ttk.Frame(pk)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        ttk.Label(grid, text="Install on every Pi (one per line)", style="Small.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(grid, text="Remove from every Pi (one per line)", style="Small.TLabel").grid(
            row=0, column=1, sticky="w", padx=(12, 0))
        self.install_text = tk.Text(grid, height=10, width=30, wrap="none")
        self.install_text.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        self.remove_text = tk.Text(grid, height=10, width=30, wrap="none")
        self.remove_text.grid(row=1, column=1, sticky="nsew", padx=(12, 0), pady=(4, 0))
        grid.rowconfigure(1, weight=1)
        row = ttk.Frame(pk)
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="Save lists", command=self.save).pack(side="left")
        ttk.Button(row, text="Reload", command=self.load_lists).pack(side="left", padx=6)
        ttk.Button(row, text="Save and apply to selected Pis", command=self.apply, style="Accent.TButton").pack(
            side="right")
        ttk.Label(pk, text="Applying only installs what is missing and removes what is listed for removal. No "
                           "system upgrade is run; use Configure on the Devices page for a full baseline run.",
                  style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(8, 0))

    def _build_system(self, f):
        cols = ttk.Frame(f)
        cols.pack(fill="x")
        cols.columnconfigure(0, weight=1, uniform="s")
        cols.columnconfigure(1, weight=1, uniform="s")
        sv = card(cols, "Services")
        sv.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(sv, text="pi-health.service", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(sv, text="Logs temperature, voltage and throttling on the Pi itself, so you keep data while this "
                           "PC is off. Copies pi_health_logger.py and the unit file, then runs daemon-reload and "
                           "enable --now. Logs go to /home/pi_health_logs.",
                  style="Muted.TLabel", wraplength=420).pack(anchor="w", pady=(4, 10))
        ttk.Button(sv, text="Install and enable on selected Pis", command=self.enable_pi_health,
                   style="Accent.TButton").pack(anchor="w")

        tz = card(cols, "Time zone and clock")
        tz.grid(row=0, column=1, sticky="nsew")
        ttk.Label(tz, text="Time zone", style="Small.TLabel").pack(anchor="w")
        r = ttk.Frame(tz)
        r.pack(fill="x", pady=(2, 8))
        ttk.Combobox(r, textvariable=self.timezone, values=[
            "Europe/Brussels", "Europe/Amsterdam", "Europe/Paris", "Europe/Berlin",
            "Europe/London", "America/New_York", "America/Los_Angeles", "UTC"]).pack(
            side="left", fill="x", expand=True)
        ttk.Button(r, text="Apply", command=self.apply_timezone, style="Accent.TButton").pack(side="left", padx=(6, 0))
        r = ttk.Frame(tz)
        r.pack(fill="x")
        ttk.Button(r, text="Set time from this PC", command=self.set_time_from_pc).pack(side="left")
        ttk.Button(r, text="Check time", command=self.check_time).pack(side="left", padx=6)
        ttk.Label(tz, text="Applying a time zone also turns on network time sync (needs internet). Without "
                           "internet, use Set time from this PC. Check time writes each Pi's clock to the "
                           "Activity page.", style="Muted.TLabel", wraplength=420).pack(anchor="w", pady=(8, 0))

    # ------------------------------------------------------------------
    def rebuild_targets(self):
        """The Pi list changed. Targets come from the shared selection, so nothing to rebuild."""

    def targets(self):
        return self.app.selected_names()

    def _need_targets(self):
        names = self.targets()
        if not names:
            messagebox.showinfo("No Pis selected", "Select one or more Pis on the Devices page first.")
        return names

    # ------------------------------------------------------------------
    def _pick_file(self):
        path = filedialog.askopenfilename(title="Select a file to send")
        if path:
            self.source.set(path)

    def _pick_folder(self):
        path = filedialog.askdirectory(title="Select a folder to send")
        if path:
            self.source.set(path)

    def transfer(self):
        names = self._need_targets()
        if not names:
            return
        src = self.source.get().strip().strip('"')
        path = Path(src) if src else None
        if not path or not path.exists():
            messagebox.showerror("Source not found", "Choose an existing file or folder to send.")
            return
        try:
            wsl_src = to_wsl_path(str(path.resolve()))
        except ValueError as exc:
            messagebox.showerror("Unsupported path", str(exc))
            return
        if path.is_dir() and self.contents_only.get():
            wsl_src += "/"
        dest = self.dest.get().strip()
        if dest == "~" or dest.startswith("~/"):
            dest = f"/home/{self.app.settings.username}/" + dest[2:]
        if not dest.startswith("/"):
            messagebox.showerror("Invalid destination", "Use an absolute path or one starting with ~/")
            return
        if not dest.endswith("/"):
            dest += "/"
        extra = {"transfer_src": wsl_src, "transfer_dest": dest}
        self.app.run_playbook("transfer.yml", names, extra,
                              f"Copy {path.name} to {dest}")

    def _pick_download_dest(self):
        path = filedialog.askdirectory(title="Select the folder to save downloads in",
                                       initialdir=self.download_dest.get().strip() or str(DOWNLOAD_DIR))
        if path:
            self.download_dest.set(str(Path(path)))

    def _open_download_dest(self):
        path = Path(self.download_dest.get().strip().strip('"') or DOWNLOAD_DIR)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Could not open folder", str(exc))
            return
        self.app.open_file(path)

    def download(self):
        names = self._need_targets()
        if not names:
            return
        if not self.download_path.get().strip():
            messagebox.showerror("Invalid path", "Type the path of the file or folder on the Pis.")
            return
        try:
            path = folders.normalize_path(self.download_path.get(), self.app.settings.username)
        except ValueError as exc:
            messagebox.showerror("Invalid path", str(exc))
            return
        if path == "/" or path.split("/")[1] in BLOCKED_DOWNLOAD_ROOTS:
            messagebox.showerror("Path not allowed",
                                 "The whole file system and /proc, /sys, /dev and /run cannot be "
                                 "downloaded. Choose a smaller folder.")
            return
        raw_dest = self.download_dest.get().strip().strip('"')
        if not raw_dest:
            messagebox.showerror("No destination", "Choose the folder on this PC to save the download in.")
            return
        dest = Path(raw_dest)
        if not dest.is_absolute():
            messagebox.showerror("Invalid destination", "Use a full path, for example C:\\Pi downloads")
            return
        try:
            dest.mkdir(parents=True, exist_ok=True)
            wsl_dest = to_wsl_path(str(dest.resolve())).rstrip("/")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Invalid destination", str(exc))
            return
        extra = {"download_src": path, "download_dest": wsl_dest}
        base = posixpath.basename(path)
        if self.app.run_playbook("download.yml", names, extra,
                                 f"Download {path} to " + str(dest / "<pi-name>" / base)):
            self.app.log_message(f"Downloading {path} into {dest} (one folder per Pi)")

    def remove(self):
        names = self._need_targets()
        if not names:
            return
        user = self.app.settings.username
        home = f"/home/{user}"
        raw = self.remove_path.get().strip()
        if raw == "~" or raw.startswith("~/"):
            raw = home + "/" + raw[2:]
        if not raw.startswith("/"):
            messagebox.showerror("Invalid path", "Use an absolute path or one starting with ~/")
            return
        path = posixpath.normpath(raw)
        if not path.startswith(home + "/"):
            messagebox.showerror("Path not allowed",
                                 f"Only paths inside {home}/ can be deleted from here.")
            return
        first = path[len(home) + 1:].split("/", 1)[0]
        if first == ".ssh":
            messagebox.showerror("Path not allowed",
                                 "~/.ssh holds the key that lets you log in. It cannot be deleted from here.")
            return
        phrase = simpledialog.askstring(
            "Confirm deletion",
            f"This permanently deletes\n\n{path}\n\nfrom {len(names)} Pi(s):\n" + ", ".join(names) +
            "\n\nType DELETE to continue:")
        if phrase != "DELETE":
            messagebox.showinfo("Cancelled", "Confirmation did not match. Nothing was deleted.")
            return
        self.app.run_playbook("remove.yml", names, {"remove_path": path}, f"Delete {path}")

    # ------------------------------------------------------------------
    def list_folders(self):
        names = self._need_targets()
        if not names:
            return
        s = self.app.settings
        try:
            path = folders.normalize_path(self.folder_path.get(), s.username)
        except ValueError as exc:
            messagebox.showerror("Invalid path", str(exc))
            return
        self._folder_gen += 1
        gen = self._folder_gen
        self._folder_base = path
        for item in self.folder_tree.get_children():
            self.folder_tree.delete(item)
        hidden = bool(self.show_hidden.get())
        for name in names:
            ip = self.app._ip_for(name)
            if not ip:
                self.folder_tree.insert("", "end", iid=f"{name}|wait",
                                        values=(name, "No IP in .env (use Find IPs first)", ""))
                continue
            self.folder_tree.insert("", "end", iid=f"{name}|wait", values=(name, "working...", ""))
            threading.Thread(target=self._folder_worker, args=(gen, name, ip, path, hidden),
                             daemon=True).start()
        self.app.status.set(f"Listing {path} ...")

    def _folder_worker(self, gen, name, ip, path, hidden):
        s = self.app.settings
        folders._trace(f"worker start: {name}")
        try:
            ok, data = folders.list_folders(ip, s.username, s.ssh_private_key_path,
                                            s.wsl_distro, path, hidden)
        except Exception as exc:
            ok, data = False, f"{type(exc).__name__}: {exc}"
        folders._trace(f"worker done: {name} ok={ok}")
        self.app.events.put(("folders", (gen, name, ok, data)))

    def show_folders(self, gen, name, ok, data):
        folders._trace(f"show: {name} gen={gen} current={self._folder_gen} ok={ok}")
        if gen != self._folder_gen:
            return
        tree = self.folder_tree
        wait = f"{name}|wait"
        if not tree.exists(wait):
            return
        try:
            at = tree.index(wait)
            if not ok:
                tree.item(wait, values=(name, "FAILED: " + str(data), ""))
                self.app.log_message(f"Folders {name}: {data}")
            else:
                rows = data or [("(empty)", "")]
                for i, (folder, size) in enumerate(rows):
                    tree.insert("", at + i, iid=f"{name}|{i}", values=(name, folder, size))
                tree.delete(wait)
                self.app.log_message(f"Folders {name}: {len(data)} item(s) in {self._folder_base}")
        except Exception as exc:
            folders._trace(f"show error: {exc!r}")
            tree.item(wait, values=(name, f"ERROR: {exc}", ""))
        self.app.status.set("Folder listing finished")

    def _folder_pick(self, _event=None):
        sel = self.folder_tree.selection()
        if not sel:
            return
        if sel[0].endswith("|wait"):
            return
        name = str(self.folder_tree.item(sel[0], "values")[1])
        if not self._folder_base or not name or name == "(empty)":
            return
        full = posixpath.join(self._folder_base, name.rstrip("/"))
        self.download_path.set(full)
        if name.endswith("/"):
            self.remove_path.set(full)

    # ------------------------------------------------------------------
    def load_lists(self):
        ensure_profile(self.profile_path)
        lists = load_lists(self.profile_path)
        for widget, key in ((self.install_text, "packages"), (self.remove_text, "remove_packages")):
            widget.delete("1.0", "end")
            widget.insert("1.0", "\n".join(lists[key]))

    def _collect(self):
        install, bad1 = parse_names(self.install_text.get("1.0", "end"))
        remove, bad2 = parse_names(self.remove_text.get("1.0", "end"))
        bad = bad1 + bad2
        if bad:
            messagebox.showerror("Invalid package name",
                                 "Not a valid package name: " + ", ".join(bad) +
                                 "\n\nUse lowercase letters, digits, + . and - only.")
            return None
        overlap = sorted(set(install) & set(remove))
        if overlap:
            messagebox.showerror("Conflict", "Listed for both install and removal: " + ", ".join(overlap))
            return None
        return {"packages": install, "remove_packages": remove}

    def save(self):
        lists = self._collect()
        if lists is None:
            return False
        try:
            ensure_profile(self.profile_path)
            save_lists(self.profile_path, lists)
        except OSError as exc:
            messagebox.showerror("Could not save profile", str(exc))
            return False
        self.load_lists()
        self.app.log_message("Saved package lists to " + str(self.profile_path))
        return True

    def apply(self):
        names = self._need_targets()
        if names and self.save():
            self.app.run_playbook("packages.yml", names, {}, "Apply package lists")

    def quick_add(self):
        names = self._need_targets()
        if not names:
            return
        new, bad = parse_names(self.quick.get())
        if bad:
            messagebox.showerror("Invalid package name", "Not a valid package name: " + ", ".join(bad))
            return
        if not new:
            messagebox.showinfo("Nothing to add", "Type one or more package names first.")
            return
        lists = self._collect()
        if lists is None:
            return
        for name in new:
            if name not in lists["packages"]:
                lists["packages"].append(name)
            if name in lists["remove_packages"]:
                lists["remove_packages"].remove(name)
        try:
            save_lists(self.profile_path, lists)
        except OSError as exc:
            messagebox.showerror("Could not save profile", str(exc))
            return
        self.load_lists()
        self.quick.set("")
        self.app.run_playbook("packages.yml", names, {}, "Install " + ", ".join(new))

    def enable_pi_health(self):
        names = self._need_targets()
        if names:
            self.app.run_playbook("pi_health.yml", names, {},
                                  "Install and enable pi-health.service")


#   --------------------------TIMEZONE-------------------------------
    def _valid_timezone(self):
        tz = self.timezone.get().strip()
        if not TIMEZONE_RE.match(tz) or ".." in tz:
            messagebox.showerror("Invalid time zone",
                                 "Use a name like Europe/Brussels, America/New_York or UTC.")
            return None
        return tz

    def apply_timezone(self):
        names = self._need_targets()
        if not names:
            return
        tz = self._valid_timezone()
        if not tz:
            return
        try:
            update_env_file(ENV_FILE, {"PI_TIMEZONE": tz})
        except Exception as exc:
            messagebox.showerror("Could not save .env", str(exc))
            return
        self.app.run_playbook("timezone.yml", names, {"pi_timezone": tz},
                              f"Set time zone {tz}")

    def check_time(self):
        names = self._need_targets()
        if names:
            self.app.run_playbook("timecheck.yml", names, {}, "Check the time")

    def set_time_from_pc(self):
        names = self._need_targets()
        if names:
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.app.run_playbook("settime.yml", names, {},
                                  f"Set the clock to this PC's time ({stamp})")

    def app_env_path(self):
        from main import ENV_PATH
        return ENV_PATH