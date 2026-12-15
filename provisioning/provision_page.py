"""The Provision page: a four step wizard to write Raspberry Pi OS to USB drives."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog

from provisioning import ssh_test
from provisioning.flasher import find_imager
from provisioning.theme import FONT
from provisioning.ui import page_header, card, tree_box, autowrap

STEPS = [("1 Image", "Pick the OS image"), ("2 Access", "User and SSH key"),
         ("3 Drives", "Assign drives to Pi names"), ("4 Flash", "Confirm and write")]


class ProvisionPage:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.step = 0
        self.confirm = tk.StringVar()
        self.confirm.trace_add("write", lambda *_: self._update_flash_button())
        self.step_note = tk.StringVar()
        self.imager_note = tk.StringVar()
        self.key_note = tk.StringVar()
        self.summary_note = tk.StringVar()
        self.progress_text = tk.StringVar(value="")
        self._build()
        self.go(0)

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        page_header(f, "Provision new Pis", "Write Raspberry Pi OS Lite with first-boot settings to USB drives")

        steps = ttk.Frame(f)
        steps.pack(fill="x", pady=(0, 16))
        self.step_widgets = []
        for i, (title, sub) in enumerate(STEPS):
            steps.columnconfigure(i, weight=1, uniform="st")
            cell = ttk.Frame(steps)
            cell.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0))
            line = ttk.Frame(cell, height=4)
            line.pack(fill="x")
            t = ttk.Label(cell, text=title)
            t.pack(anchor="w", pady=(6, 0))
            s = ttk.Label(cell, text=sub, style="Small.TLabel")
            s.pack(anchor="w")
            self.step_widgets.append((line, t, s))

        self.body = ttk.Frame(f)
        self.body.pack(fill="both", expand=True)
        self.pages = [self._image_step(), self._access_step(), self._drives_step(), self._flash_step()]

        foot = ttk.Frame(f)
        foot.pack(fill="x", pady=(16, 0))
        ttk.Separator(foot).pack(fill="x", pady=(0, 12))
        self.back_btn = ttk.Button(foot, text="Back", command=lambda: self.go(self.step - 1))
        self.back_btn.pack(side="left")
        ttk.Label(foot, textvariable=self.step_note, style="Bad.TLabel", wraplength=520).pack(side="left", padx=12)
        self.next_btn = ttk.Button(foot, text="Next", style="Accent.TButton", command=self.next)
        self.next_btn.pack(side="right")

    def _image_step(self):
        page = ttk.Frame(self.body)
        img = card(page, "Raspberry Pi OS image")
        img.pack(fill="x")
        row = ttk.Frame(img)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.app.image_path).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse...", command=self.app.choose_image).pack(side="left", padx=(8, 0))
        ttk.Label(img, text=".img or .img.xz · Raspberry Pi OS Lite 64-bit, Trixie or newer (cloud-init ready).",
                  style="Muted.TLabel").pack(anchor="w", pady=(6, 0))

        im = card(page, "Raspberry Pi Imager")
        im.pack(fill="x", pady=(12, 0))
        row = ttk.Frame(im)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.app.imager_path).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse...", command=self._browse_imager).pack(side="left", padx=(8, 0))
        ttk.Label(im, textvariable=self.imager_note, style="Muted.TLabel", wraplength=700).pack(anchor="w", pady=(6, 0))
        ttk.Label(im, text="Use Imager 2.x. Older versions cannot apply first-boot settings to Trixie images.",
                  style="Muted.TLabel").pack(anchor="w")
        return page

    def _access_step(self):
        page = ttk.Frame(self.body)
        acc = card(page, "Login on every new Pi")
        acc.pack(fill="x")
        ttk.Label(acc, text="Linux username", style="Small.TLabel").pack(anchor="w")
        ttk.Entry(acc, textvariable=self.app.username, width=24).pack(anchor="w", pady=(2, 10))
        top = ttk.Frame(acc)
        top.pack(fill="x")
        ttk.Label(top, text="SSH public key", style="Small.TLabel").pack(side="left")
        ttk.Button(top, text="Load from WSL", command=lambda: self.app.load_pubkey_from_wsl(
            target=self.app.ssh_public_key)).pack(side="right")
        ttk.Entry(acc, textvariable=self.app.ssh_public_key).pack(fill="x", pady=(4, 4))
        ttk.Label(acc, textvariable=self.key_note, style="Muted.TLabel", wraplength=700).pack(anchor="w")
        self.app.ssh_public_key.trace_add("write", lambda *_: self._check_key())

        names = card(page, "Names and settings")
        names.pack(fill="x", pady=(12, 0))
        self.names_text = tk.StringVar()
        ttk.Label(names, textvariable=self.names_text, wraplength=700, justify="left").pack(anchor="w")
        ttk.Button(names, text="Change in Settings", style="Link.TButton",
                   command=lambda: self.app.show_page("settings")).pack(anchor="w", pady=(6, 0))
        return page

    def _drives_step(self):
        page = ttk.Frame(self.body)
        box = card(page)
        box.pack(fill="both", expand=True)
        head = ttk.Frame(box)
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="USB drives", style="H3.TLabel").pack(side="left")
        ttk.Label(head, text="Updates when you plug in a drive", style="Muted.TLabel").pack(side="left", padx=10)
        ttk.Button(head, text="Refresh", command=self.app.refresh_disks).pack(side="right")
        ttk.Button(head, text="Auto-assign free names", command=self.auto_assign).pack(side="right", padx=6)
        tb, self.app.tree = tree_box(box, [("disk", "Drive", 120, False), ("model", "Model", 260, True),
                                           ("size", "Size", 90, False), ("pi", "Pi name", 110, False),
                                           ("safety", "Safety", 200, True)], height=6)
        tb.pack(fill="both", expand=True)
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(10, 0))
        ttk.Label(row, text="Give the selected drive the Pi name").pack(side="left")
        self.app.assign_target = tk.StringVar(value=self.app.device_names[0])
        self.app.assign_combo = ttk.Combobox(row, textvariable=self.app.assign_target,
                                             values=self.app.device_names, state="readonly", width=12)
        self.app.assign_combo.pack(side="left", padx=8)
        ttk.Button(row, text="Assign", command=self.app.assign_selected).pack(side="left")
        ttk.Button(row, text="Clear", command=self.app.unassign_selected).pack(side="left", padx=6)
        ttk.Button(row, text="Eject selected", command=self.app.eject_selected).pack(side="right")
        ttk.Label(box, text="System, boot and drives under 8 GiB are blocked. Check model and size before you "
                            "flash.", style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        return page

    def _flash_step(self):
        page = ttk.Frame(self.body)
        row = ttk.Frame(page)
        row.pack(fill="x")
        row.columnconfigure(0, weight=3, uniform="f")
        row.columnconfigure(1, weight=2, uniform="f")
        danger = card(row, style="Danger.TFrame", padding=16)
        danger.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        ttk.Label(danger, text="These drives will be erased completely", style="DangerH3.TLabel").pack(anchor="w")
        self.erase_list = ttk.Frame(danger)
        self.erase_list.pack(fill="x", pady=(8, 8))
        autowrap(ttk.Label(danger, textvariable=self.summary_note, style="Muted.TLabel", justify="left")).pack(anchor="w", fill="x")
        ttk.Label(danger, text="Type ERASE to confirm", font=(FONT, 10, "bold")).pack(anchor="w", pady=(12, 4))
        line = ttk.Frame(danger)
        line.pack(fill="x")
        ttk.Entry(line, textvariable=self.confirm, width=16, font=(FONT, 11)).pack(side="left")
        self.flash_btn = ttk.Button(line, text="Flash", style="Danger.TButton", command=self.flash)
        self.flash_btn.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(danger, mode="indeterminate")
        autowrap(ttk.Label(danger, textvariable=self.progress_text, justify="left")).pack(anchor="w", fill="x", pady=(10, 0))

        after = card(row, "After flashing")
        after.grid(row=0, column=1, sticky="nsew")
        for i, text in enumerate(("Eject each drive (step 3) and put it in the Pi with the same name.",
                                  "Connect Ethernet and power. The first boot takes a few minutes.",
                                  "The new Pis appear on Devices. Select them and press Configure."), 1):
            r = ttk.Frame(after)
            r.pack(fill="x", pady=3)
            ttk.Label(r, text=str(i), font=(FONT, 10, "bold"), style="Title.TLabel", width=2).pack(side="left", anchor="n")
            autowrap(ttk.Label(r, text=text, justify="left")).pack(side="left", fill="x", expand=True)
        return page

    # ------------------------------------------------------------------
    def go(self, step):
        step = max(0, min(step, len(self.pages) - 1))
        self.step = step
        self.step_note.set("")
        for i, page in enumerate(self.pages):
            if i == step:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        for i, (line, title, sub) in enumerate(self.step_widgets):
            line.configure(style="StepDone.TFrame" if i < step else
                           ("StepNow.TFrame" if i == step else "StepTodo.TFrame"))
            title.configure(style="StepNow.TLabel" if i <= step else "StepTodo.TLabel")
        self.back_btn.state(["disabled"] if step == 0 else ["!disabled"])
        if step == len(self.pages) - 1:
            self.next_btn.pack_forget()
        elif not self.next_btn.winfo_manager():
            self.next_btn.pack(side="right")
        self.next_btn.configure(text="Next: " + STEPS[min(step + 1, 3)][0].split(" ", 1)[1].lower())
        if step == 0:
            self._check_imager()
        elif step == 1:
            self._check_key()
            self._show_names()
        elif step == 3:
            self.confirm.set("")
            self._show_summary()

    def next(self):
        problem = self._problem(self.step)
        if problem:
            self.step_note.set(problem)
            return
        self.go(self.step + 1)

    def _problem(self, step):
        if step == 0:
            if not Path(self.app.image_path.get().strip().strip('"')).is_file():
                return "Choose an existing image file first."
            if not find_imager(self.app.imager_path.get().strip() or None):
                return "Raspberry Pi Imager was not found. Install it or choose its executable."
        if step == 1:
            if not self.app.username.get().strip():
                return "Enter a Linux username."
            if not self.app.ssh_public_key.get().strip().startswith(ssh_test.KEY_PREFIXES):
                return "Paste a valid SSH public key, or use Load from WSL."
        if step == 2:
            if not [d for d in self.app.disks if d.get("assigned")]:
                return "Give at least one drive a Pi name."
        return ""

    def _browse_imager(self):
        path = filedialog.askopenfilename(title="Select rpi-imager executable",
                                          filetypes=[("Executable", "*.exe"), ("All files", "*.*")])
        if path:
            self.app.imager_path.set(path)
            self._check_imager()

    def _check_imager(self):
        found = find_imager(self.app.imager_path.get().strip() or None)
        self.imager_note.set(f"Using {found}" if found else "Not found. Install Imager 2.x or choose rpi-imager.exe.")

    def _check_key(self):
        key = self.app.ssh_public_key.get().strip()
        if not key:
            self.key_note.set("Paste the contents of your .pub file. Password login stays off.")
        elif key.startswith(ssh_test.KEY_PREFIXES):
            self.key_note.set("Valid " + key.split()[0] + " key · password login stays off")
        else:
            self.key_note.set("This does not look like an SSH public key.")

    def _show_names(self):
        s = self.app.settings
        names = self.app.device_names
        self.names_text.set(
            f"Pi names: {names[0]} to {names[-1]} ({len(names)} Pis)\n"
            f"Time zone: {s.timezone}\n"
            "Packages from config/profile.yaml are installed on first boot.")

    def auto_assign(self):
        free = [n for n in self.app.device_names if n not in {d.get("assigned") for d in self.app.disks}]
        count = 0
        for disk in self.app.disks:
            if disk["blocked"] or disk.get("assigned") or not free:
                continue
            self.app.assign_disk(disk, free.pop(0))
            count += 1
        self.app.status.set(f"Assigned {count} drive(s)" if count else "No free drives or names left")

    def _show_summary(self):
        for widget in self.erase_list.winfo_children():
            widget.destroy()
        disks = [d for d in self.app.disks if d.get("assigned")]
        for d in disks:
            c = card(self.erase_list, padding=(12, 8))
            c.pack(fill="x", pady=3)
            ttk.Label(c, text=f"PhysicalDrive{d['number']} · {d['model']}", font=(FONT, 10, "bold")).pack(anchor="w")
            ttk.Label(c, text=f"{d['size_label']} · Pi name {d['assigned']}", style="Muted.TLabel").pack(anchor="w")
        if not disks:
            ttk.Label(self.erase_list, text="No drives have a Pi name yet. Go back to step 3.",
                      style="Warn.TLabel").pack(anchor="w")
        self.summary_note.set("Unplug any USB drive you want to keep. Drives are written one after another "
                              "and verified after writing.")
        self.flash_btn.configure(text=f"Flash {len(disks)} drive(s)")
        self._update_flash_button()

    def _update_flash_button(self):
        if not hasattr(self, "flash_btn"):
            return
        ok = (self.confirm.get().strip() == "ERASE" and not self.app.flashing
              and any(d.get("assigned") for d in self.app.disks))
        self.flash_btn.state(["!disabled"] if ok else ["disabled"])

    def flash(self):
        disks = [d for d in self.app.disks if d.get("assigned")]
        if self.app.start_flash(disks, confirmed=self.confirm.get().strip() == "ERASE"):
            self.confirm.set("")
            self.progress.pack(fill="x", pady=(12, 0))
            self.progress.start(12)

    def flash_finished(self):
        self.progress.stop()
        self.progress.pack_forget()
        self._update_flash_button()

    def set_progress(self, text):
        self.progress_text.set(text)

    def names_changed(self):
        self.app.assign_combo.configure(values=self.app.device_names)
        if self.app.assign_target.get() not in self.app.device_names:
            self.app.assign_target.set(self.app.device_names[0])
