"""The 'Files and packages' tab: send files to all Pis and manage installs."""
from __future__ import annotations

import posixpath
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from pathlib import Path

from provisioning.profile import load_lists, save_lists, parse_names, ensure_profile
from provisioning.remote import to_wsl_path


class ToolsTab:
    def __init__(self, app, frame, profile_path: Path):
        self.app = app
        self.frame = frame
        self.profile_path = profile_path
        self.target_vars = {}
        self.source = tk.StringVar()
        self.dest = tk.StringVar(value="~/projects/")
        self.contents_only = tk.BooleanVar(value=False)
        self.quick = tk.StringVar()
        self.remove_path = tk.StringVar(value="")
        self._build()
        self.load_lists()

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        ttk.Label(f, text="Send files and manage installs on the Pis",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")

        targets = ttk.LabelFrame(f, text="Target Pis", padding=8)
        targets.pack(fill="x", pady=(8, 8))
        self.target_grid = ttk.Frame(targets)
        self.target_grid.pack(side="left", anchor="w")
        side = ttk.Frame(targets)
        side.pack(side="right")
        ttk.Button(side, text="All", width=6, command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(side, text="None", width=6, command=lambda: self._set_all(False)).pack(side="left", padx=4)
        self.rebuild_targets()

        send = ttk.LabelFrame(f, text="1. Send a file or folder to the Pis", padding=8)
        send.pack(fill="x", pady=(0, 8))
        send.columnconfigure(1, weight=1)
        ttk.Label(send, text="Source (on this PC):").grid(row=0, column=0, sticky="w")
        ttk.Entry(send, textvariable=self.source).grid(row=0, column=1, sticky="ew", padx=8)
        btns = ttk.Frame(send)
        btns.grid(row=0, column=2)
        ttk.Button(btns, text="File...", command=self._pick_file).pack(side="left")
        ttk.Button(btns, text="Folder...", command=self._pick_folder).pack(side="left", padx=(4, 0))
        ttk.Label(send, text="Destination folder on Pis:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(send, textvariable=self.dest).grid(row=1, column=1, sticky="ew", padx=8, pady=(8, 0))
        ttk.Button(send, text="Send", command=self.transfer, style="Accent.TButton").grid(row=1, column=2, pady=(8, 0), sticky="ew")
        ttk.Checkbutton(send, text="For a folder: copy only its contents (not the folder itself)",
                        variable=self.contents_only).grid(row=2, column=1, sticky="w", padx=8, pady=(6, 0))
        ttk.Label(send, text="Use ~/ for the home folder of the Pi user. Existing files with the same name are "
                             "overwritten; other files in the destination are left alone.",
                  style="Muted.TLabel", wraplength=900).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

        rm = ttk.LabelFrame(f, text="2. Remove a file or folder from the Pis", padding=8)
        rm.pack(fill="x", pady=(0, 8))
        rm.columnconfigure(1, weight=1)
        ttk.Label(rm, text="Path on the Pis:").grid(row=0, column=0, sticky="w")
        ttk.Entry(rm, textvariable=self.remove_path).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(rm, text="Delete from selected Pis", command=self.remove, style="Danger.TButton").grid(row=0, column=2)
        ttk.Label(rm, text="Example: ~/projects/myfolder. A folder is deleted with everything inside it. "
                           "Only paths inside the Pi user's home folder are allowed, and ~/.ssh is protected. "
                           "Deleted files cannot be recovered.",
                  style="Warn.TLabel", wraplength=900).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        pk = ttk.LabelFrame(f, text="3. Installed packages (config/profile.yaml)", padding=8)
        pk.pack(fill="both", expand=True)
        pk.columnconfigure(0, weight=1)
        pk.columnconfigure(1, weight=1)
        ttk.Label(pk, text="Install on every Pi (one per line):").grid(row=0, column=0, sticky="w")
        ttk.Label(pk, text="Remove from every Pi (one per line):").grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.install_text = tk.Text(pk, height=8, width=30, wrap="none")
        self.install_text.grid(row=1, column=0, sticky="nsew")
        self.remove_text = tk.Text(pk, height=8, width=30, wrap="none")
        self.remove_text.grid(row=1, column=1, sticky="nsew", padx=(8, 0))
        pk.rowconfigure(1, weight=1)

        row = ttk.Frame(pk)
        row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(row, text="Save lists", command=self.save).pack(side="left")
        ttk.Button(row, text="Reload", command=self.load_lists).pack(side="left", padx=6)
        ttk.Button(row, text="Save and apply to selected Pis", command=self.apply, style="Accent.TButton").pack(side="right")

        quick = ttk.Frame(pk)
        quick.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(quick, text="Quick add:").pack(side="left")
        ttk.Entry(quick, textvariable=self.quick).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(quick, text="Add and install now", command=self.quick_add, style="Accent.TButton").pack(side="left")
        ttk.Label(pk, text="Applying only installs what is missing and removes what is listed for removal. "
                           "Nothing already installed is reinstalled and no system upgrade is run. "
                           "Use the Remote configuration tab for a full baseline run.",
                  style="Muted.TLabel", wraplength=900).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))

    # ------------------------------------------------------------------
    def rebuild_targets(self):
        previous = {n: v.get() for n, v in self.target_vars.items()}
        for widget in self.target_grid.winfo_children():
            widget.destroy()
        self.target_vars = {}
        for i, name in enumerate(self.app.device_names):
            var = tk.BooleanVar(value=previous.get(name, True))
            self.target_vars[name] = var
            ttk.Checkbutton(self.target_grid, text=name, variable=var).grid(
                row=i // 6, column=i % 6, sticky="w", padx=(0, 20), pady=2)

    def _set_all(self, value):
        for var in self.target_vars.values():
            var.set(value)

    def targets(self):
        return [n for n in self.app.device_names if self.target_vars.get(n) and self.target_vars[n].get()]

    def _need_targets(self):
        names = self.targets()
        if not names:
            messagebox.showinfo("No Pis selected", "Tick at least one Pi above.")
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
