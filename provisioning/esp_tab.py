"""The 'ESP32 flashing' tab: flash ESP32 boards that are connected to the Pis over USB.

The work is done on the Pis by esptool, through the playbooks remote/esp_list.yml and
remote/esp_flash.yml. This module only collects and checks the input.
"""
from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

from provisioning.remote import to_wsl_path
from provisioning.widgets import RangeSelect

REMOTE_DIR = "/var/tmp/pimanager-esp"   # must match esp_dir in remote/esp_flash.yml
IMAGE_ROWS = 4
OFFSET_RE = re.compile(r"^0x[0-9a-fA-F]{1,8}$")
MAX_FLASH = 16 * 1024 * 1024
CHIPS = ("auto", "esp32", "esp32s2", "esp32s3", "esp32c2", "esp32c3", "esp32c6", "esp32h2", "esp8266")
BAUDS = ("115200", "230400", "460800", "921600")

# Flash layouts: name -> (offsets for the rows, hint shown under the rows).
LAYOUTS = {
    "Merged binary (one file at 0x0)": (
        ["0x0"],
        "One .bin that already holds bootloader, partition table and app. Arduino IDE: Sketch > Export "
        "compiled Binary (the *.merged.bin file). PlatformIO: pio run -t mergebin, or esptool merge_bin."),
    "Separate files, ESP32 (bootloader at 0x1000)": (
        ["0x1000", "0x8000", "0xe000", "0x10000"],
        "Rows: bootloader.bin, partitions.bin, boot_app0.bin (Arduino only, leave empty for ESP-IDF), "
        "firmware/app .bin. Check the offsets against your build output."),
    "Separate files, ESP32-S3/C3/C6 (bootloader at 0x0)": (
        ["0x0", "0x8000", "0xe000", "0x10000"],
        "Rows: bootloader.bin, partitions.bin, boot_app0.bin (Arduino only, leave empty for ESP-IDF), "
        "firmware/app .bin. Check the offsets against your build output."),
    "Custom": (None, "Type the offset (hex, for example 0x10000) and the file for every image."),
}


class EspTab:
    def __init__(self, app, frame):
        self.app = app
        self.frame = frame
        self.target_vars = {}
        self.target_range = RangeSelect()
        self.layout = tk.StringVar(value=next(iter(LAYOUTS)))
        self.offsets = [tk.StringVar() for _ in range(IMAGE_ROWS)]
        self.files = [tk.StringVar() for _ in range(IMAGE_ROWS)]
        self.chip = tk.StringVar(value="auto")
        self.baud = tk.StringVar(value="460800")
        self.port_filter = tk.StringVar()
        self.erase_all = tk.BooleanVar(value=False)
        self.probe = tk.BooleanVar(value=False)
        self.layout_hint = tk.StringVar()
        self._build()
        self._apply_layout()

    # ------------------------------------------------------------------
    def _build(self):
        f = self.frame
        ttk.Label(f, text="Flash ESP32 boards that are connected to the Pis over USB",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")

        targets = ttk.LabelFrame(f, text="Target Pis", padding=8)
        targets.pack(fill="x", pady=(8, 8))
        self.target_grid = ttk.Frame(targets)
        self.target_grid.pack(side="left", anchor="w")
        side = ttk.Frame(targets)
        side.pack(side="right")
        ttk.Button(side, text="All", width=6, command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(side, text="None", width=6, command=lambda: self._set_all(False)).pack(side="left", padx=4)
        ttk.Label(side, text="Shift-click: range", style="Muted.TLabel").pack(side="left", padx=(6, 0))
        self.rebuild_targets()

        ports = ttk.LabelFrame(f, text="1. Which boards", padding=8)
        ports.pack(fill="x", pady=(0, 8))
        ports.columnconfigure(1, weight=1)
        ttk.Label(ports, text="Port filter:").grid(row=0, column=0, sticky="w")
        ttk.Entry(ports, textvariable=self.port_filter).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(ports, text="List connected ESPs", command=self.list_ports,
                   style="Accent.TButton").grid(row=0, column=2, sticky="ew")
        ttk.Checkbutton(ports, text="Also read chip type and MAC (restarts the boards)",
                        variable=self.probe).grid(row=1, column=1, sticky="w", padx=8, pady=(6, 0))
        ttk.Label(ports, text="Leave the filter empty to use every ESP on the ticked Pis. Otherwise type part of "
                              "a port name to use only the matching boards, for example ttyUSB0, CP2102, "
                              "CH340 or a USB socket such as usb-0:1.2. The list shows every port with its "
                              "id and USB socket in the Activity log.",
                  style="Muted.TLabel", wraplength=900).grid(row=2, column=0, columnspan=3, sticky="w",
                                                             pady=(6, 0))

        fw = ttk.LabelFrame(f, text="2. Firmware", padding=8)
        fw.pack(fill="x", pady=(0, 8))
        fw.columnconfigure(2, weight=1)
        ttk.Label(fw, text="Layout:").grid(row=0, column=0, sticky="w")
        combo = ttk.Combobox(fw, textvariable=self.layout, values=list(LAYOUTS), state="readonly")
        combo.grid(row=0, column=1, columnspan=2, sticky="ew", padx=8)
        combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_layout())
        ttk.Label(fw, text="Offset", style="Muted.TLabel").grid(row=1, column=1, sticky="w", padx=8, pady=(8, 0))
        ttk.Label(fw, text="File (on this PC)", style="Muted.TLabel").grid(row=1, column=2, sticky="w",
                                                                         padx=8, pady=(8, 0))
        self.offset_entries = []
        self.file_widgets = []
        for i in range(IMAGE_ROWS):
            row = i + 2
            ttk.Label(fw, text=f"Image {i + 1}:").grid(row=row, column=0, sticky="w", pady=2)
            off = ttk.Entry(fw, textvariable=self.offsets[i], width=10)
            off.grid(row=row, column=1, sticky="w", padx=8, pady=2)
            ent = ttk.Entry(fw, textvariable=self.files[i])
            ent.grid(row=row, column=2, sticky="ew", padx=8, pady=2)
            btn = ttk.Button(fw, text="File...", command=lambda n=i: self._pick_file(n))
            btn.grid(row=row, column=3, pady=2)
            self.offset_entries.append(off)
            self.file_widgets.append((ent, btn))
        ttk.Label(fw, textvariable=self.layout_hint, style="Muted.TLabel", wraplength=900).grid(
            row=IMAGE_ROWS + 2, column=0, columnspan=4, sticky="w", pady=(6, 0))

        opts = ttk.LabelFrame(f, text="3. Flash", padding=8)
        opts.pack(fill="x", pady=(0, 8))
        ttk.Label(opts, text="Chip:").grid(row=0, column=0, sticky="w")
        ttk.Combobox(opts, textvariable=self.chip, values=CHIPS, state="readonly", width=10).grid(
            row=0, column=1, sticky="w", padx=8)
        ttk.Label(opts, text="Speed (baud):").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Combobox(opts, textvariable=self.baud, values=BAUDS, width=10).grid(row=0, column=3, sticky="w",
                                                                                padx=8)
        ttk.Checkbutton(opts, text="Erase the whole flash first (also clears saved Wi-Fi and NVS data)",
                        variable=self.erase_all).grid(row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))
        btns = ttk.Frame(opts)
        btns.grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Button(btns, text="Flash the ESPs on the selected Pis", command=self.flash,
                   style="Accent.TButton").pack(side="left")
        ttk.Button(btns, text="Erase flash only", command=self.erase,
                   style="Danger.TButton").pack(side="left", padx=(8, 0))
        ttk.Label(opts, text="esptool is installed on the Pis when needed (needs internet the first time). "
                             "The Pis work in parallel, the boards on one Pi one after the other. "
                             "Close anything on the Pi that keeps the serial port open (a serial monitor or "
                             "your own script), or the port is busy. Most dev boards switch to flash mode by "
                             "themselves. Boards that need the BOOT button held cannot be flashed remotely. "
                             "Use 115200 baud if flashing fails at higher speeds.",
                  style="Muted.TLabel", wraplength=900).grid(row=3, column=0, columnspan=4, sticky="w",
                                                             pady=(6, 0))

    # ------------------------------------------------------------------
    def rebuild_targets(self):
        previous = {n: v.get() for n, v in self.target_vars.items()}
        for widget in self.target_grid.winfo_children():
            widget.destroy()
        self.target_vars = {}
        self.target_range.clear()
        for i, name in enumerate(self.app.device_names):
            var = tk.BooleanVar(value=previous.get(name, True))
            self.target_vars[name] = var
            check = ttk.Checkbutton(self.target_grid, text=name, variable=var)
            check.grid(row=i // 6, column=i % 6, sticky="w", padx=(0, 20), pady=2)
            self.target_range.add(check, var)

    def _set_all(self, value):
        for var in self.target_vars.values():
            var.set(value)

    def _need_targets(self):
        names = [n for n in self.app.device_names if self.target_vars.get(n) and self.target_vars[n].get()]
        if not names:
            messagebox.showinfo("No Pis selected", "Tick at least one Pi above.")
        return names

    def _apply_layout(self):
        offsets, hint = LAYOUTS[self.layout.get()]
        self.layout_hint.set(hint)
        custom = offsets is None
        for i in range(IMAGE_ROWS):
            used = custom or i < len(offsets)
            if not custom:
                self.offsets[i].set(offsets[i] if used else "")
            self.offset_entries[i].configure(state="normal" if custom else "disabled")
            for widget in self.file_widgets[i]:
                widget.configure(state="normal" if used else "disabled")
            if not used:
                self.files[i].set("")

    def _pick_file(self, row):
        path = filedialog.askopenfilename(title=f"Select the file for image {row + 1}",
                                          filetypes=[("Firmware", "*.bin"), ("All files", "*.*")])
        if path:
            self.files[row].set(str(Path(path)))

    # ------------------------------------------------------------------
    def _filter(self):
        text = self.port_filter.get().strip()
        if text and not re.fullmatch(r"[A-Za-z0-9_.:\-]+", text):
            messagebox.showerror("Invalid port filter",
                                 "Use only letters, digits and . _ : - in the port filter.")
            return None
        return text

    def _common(self):
        port = self._filter()
        if port is None:
            return None
        baud = self.baud.get().strip()
        if not baud.isdigit() or not 9600 <= int(baud) <= 2000000:
            messagebox.showerror("Invalid speed", "The speed must be a number such as 115200 or 460800.")
            return None
        return {"esp_chip": self.chip.get(), "esp_baud": int(baud), "esp_port_filter": port}

    def _images(self):
        """Return (esp_files, esp_flash_args, summary) for the filled rows, or None after an error."""
        files, args, summary, seen = [], [], [], set()
        for i in range(IMAGE_ROWS):
            raw = self.files[i].get().strip().strip('"')
            offset = self.offsets[i].get().strip().lower()
            if not raw:
                continue
            if not OFFSET_RE.match(offset):
                messagebox.showerror("Invalid offset",
                                     f"Image {i + 1}: the offset must be hex, for example 0x10000.")
                return None
            if int(offset, 16) in seen:
                messagebox.showerror("Invalid offset", f"Image {i + 1}: offset {offset} is used twice.")
                return None
            seen.add(int(offset, 16))
            path = Path(raw)
            if not path.is_file():
                messagebox.showerror("File not found", f"Image {i + 1}: {raw} does not exist.")
                return None
            if path.stat().st_size == 0 or path.stat().st_size > MAX_FLASH:
                messagebox.showerror("Wrong file", f"Image {i + 1}: {path.name} is empty or larger than 16 MB.")
                return None
            try:
                wsl = to_wsl_path(str(path.resolve()))
            except ValueError as exc:
                messagebox.showerror("Unsupported path", str(exc))
                return None
            name = f"{i}-" + re.sub(r"[^A-Za-z0-9._-]", "_", path.name)
            files.append({"src": wsl, "name": name})
            args += [offset, f"{REMOTE_DIR}/{name}"]
            summary.append(f"{offset} {path.name}")
        if not files:
            messagebox.showerror("No firmware", "Choose at least one firmware file.")
            return None
        return files, args, summary

    def list_ports(self):
        names = self._need_targets()
        port = self._filter() if names else None
        if port is None:
            return
        self.app.run_playbook("esp_list.yml", names,
                              {"esp_port_filter": port, "esp_probe": bool(self.probe.get())},
                              "List the connected ESP32 boards")

    def flash(self):
        names = self._need_targets()
        if not names:
            return
        common = self._common()
        images = self._images() if common else None
        if not images:
            return
        files, args, summary = images
        extra = dict(common, esp_action="flash", esp_files=files, esp_flash_args=args,
                     esp_erase_all=bool(self.erase_all.get()))
        which = f"ESPs matching '{common['esp_port_filter']}'" if common["esp_port_filter"] else "every ESP"
        title = f"Flash {', '.join(summary)} to {which}"
        if self.erase_all.get():
            title += " (erase whole flash first)"
        self.app.run_playbook("esp_flash.yml", names, extra, title)

    def erase(self):
        names = self._need_targets()
        if not names:
            return
        common = self._common()
        if not common:
            return
        which = f"ESPs matching '{common['esp_port_filter']}'" if common["esp_port_filter"] else "EVERY ESP"
        if not messagebox.askyesno("Erase flash",
                                   f"This erases the firmware and all saved data of {which} connected to "
                                   f"the selected Pis. The boards do nothing until they are flashed again."
                                   "\n\nContinue?", icon="warning"):
            return
        self.app.run_playbook("esp_flash.yml", names, dict(common, esp_action="erase"),
                              f"Erase the flash of {which}")
