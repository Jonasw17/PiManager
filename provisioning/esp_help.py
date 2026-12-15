"""The 'How it works' window of the ESP32 boards page: what every step does, in detail."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from provisioning import theme

# (key, title, paragraphs). A paragraph that starts with "- " is shown as a bullet,
# one that starts with "$ " as a command.
STEPS = [
    ("basics", "New to ESP32?", [
        "An ESP32 is a small, cheap microcontroller board from Espressif: a tiny computer on one chip with "
        "Wi-Fi and Bluetooth, used to read sensors and switch things. Unlike a Raspberry Pi it has no "
        "operating system. It runs exactly one program, the firmware, which starts as soon as it gets power.",
        "To change what an ESP32 does, you write a program on a PC (in Arduino IDE, PlatformIO or ESP-IDF), "
        "compile it into a .bin file and write that file into the ESP32's flash memory. That writing is "
        "called flashing. Normally you do it with the board plugged into your PC. This page does it with the "
        "board plugged into a Pi, so you can update many boards on many Pis at once without touching them.",
        "Words used on this page:",
        "- Firmware: the program that runs on the ESP32, delivered as one or more .bin files.",
        "- Flash: the ESP32's built-in storage (usually 4 MB) that holds the firmware. Flashing = writing it.",
        "- Offset: the address in the flash where a file is written, in hex (0x0, 0x1000, 0x10000).",
        "- Serial port: the connection over the USB cable. The Pi calls it /dev/ttyUSB0 or /dev/ttyACM0.",
        "- Baud: the speed of the serial connection in bits per second (115200, 460800, ...).",
        "- esptool: Espressif's free command line tool that does the flashing. The app installs it on the Pis.",
        "- Dev board: an ESP32 on a small board with a USB connector and BOOT/EN (reset) buttons, for "
        "example an ESP32 DevKitC or an ESP32-S3 DevKit. This page is made for those.",
        "To try it: ask for the .bin file of the firmware (or export it from the Arduino IDE), plug a dev "
        "board into a Pi with a data USB cable, press List connected ESPs, then flash it.",
    ]),
    ("overview", "How it works", [
        "The PC never talks to the ESP32 boards directly. The app tells every selected Pi what to do over "
        "SSH (Ansible through WSL), and esptool on the Pi flashes the boards that are plugged into its "
        "USB ports.",
        "$ This PC (app)  --SSH/Ansible-->  Raspberry Pi (esptool)  --USB cable-->  ESP32",
        "You compile the firmware on this PC (Arduino IDE, PlatformIO or ESP-IDF). The Pis only flash it. "
        "The Pis selected on the Devices page are the targets for every button on this page.",
    ]),
    ("ports", "Step 1. Which boards", [
        "An ESP32 dev board that is plugged into a Pi shows up on the Pi as a serial port:",
        "- /dev/ttyUSB0, /dev/ttyUSB1, ... for boards with a USB-to-serial chip (CP2102, CH340).",
        "- /dev/ttyACM0, ... for boards with native USB (ESP32-S3, -C3, -C6).",
        "Linux also gives every port two stable names: /dev/serial/by-id/... (the USB chip and its serial "
        "number) and /dev/serial/by-path/... (the USB socket the board is plugged into).",
        "List connected ESPs runs remote/esp_list.yml on the selected Pis. It finds every ttyUSB and ttyACM "
        "port, looks up its by-id and by-path name and prints them in the Activity log. Nothing is changed.",
        "Also read chip type and MAC runs this for every port (it restarts the board for a moment, so the "
        "firmware on it starts again):",
        "$ esptool --port /dev/ttyUSB0 chip_id",
        "The port filter limits listing, flashing and erasing to the matching ports. Leave it empty to use "
        "every ESP on the selected Pis. Otherwise type part of a name:",
        "- ttyUSB0 or ttyACM0: one port.",
        "- CP2102 or CH340: every board with that USB chip.",
        "- usb-0:1.2: the board in that USB socket. Use this when two boards have the same USB chip and no "
        "serial number, because they then get the same by-id name.",
        "Nothing found? The board has no power or the cable is a charge-only cable without data lines. "
        "Run dmesg | tail on the Pi right after plugging the board in.",
    ]),
    ("firmware", "Step 2. Firmware", [
        "The flash of an ESP32 holds several parts at fixed addresses (offsets). Choose how your build "
        "output is split:",
        "- Merged binary: one .bin that already holds everything, written at 0x0. The easiest choice. "
        "Arduino IDE: Sketch > Export Compiled Binary, then use the *.merged.bin file. PlatformIO or "
        "ESP-IDF: esptool merge_bin.",
        "- Separate files, ESP32: bootloader at 0x1000, partition table at 0x8000, boot_app0.bin at 0xe000 "
        "(Arduino only) and your program at 0x10000.",
        "- Separate files, ESP32-S3/C3/C6: the same, but the bootloader goes to 0x0.",
        "- Custom: type the offset for every file yourself, for example from PlatformIO's verbose upload "
        "output (pio run -t upload -v shows the esptool command with all offsets).",
        "Leave a row empty when you do not have that file. Before anything runs, the app checks that every "
        "offset is hex and used once, and that every file exists, is not empty and is at most 16 MB.",
    ]),
    ("flash", "Step 3. Flash", [
        "Chip: auto lets esptool detect the chip. Choose the chip yourself only when detection fails.",
        "Speed: 460800 baud by default. Use 115200 when flashing fails on a long cable or through a USB hub.",
        "Erase the whole flash first also wipes saved Wi-Fi settings and other stored data (NVS). Without "
        "it, only the parts that are written are replaced.",
        "Flash the ESPs on the selected Pis runs remote/esp_flash.yml. On every selected Pi it:",
        "- copies esptool from this PC to /opt/pimanager/esptool on the Pi the first time. The Pis do not "
        "need internet: esptool comes with the app and only needs the Pi's own python3,",
        "- finds the USB serial ports and keeps the ones that match the port filter,",
        "- copies your .bin files from this PC to /var/tmp/pimanager-esp/ on the Pi,",
        "- flashes every matching board, one after the other, for example:",
        "$ esptool --chip auto --port /dev/ttyUSB0 --baud 460800 write_flash 0x0 /var/tmp/pimanager-esp/0-firmware.merged.bin",
        "- removes the copied files again,",
        "- writes OK or FAILED per board in the Activity log. The full esptool output is in "
        "logs/ansible.log. A Pi with a failed board is marked as failed.",
        "All selected Pis work at the same time. esptool runs as root on the Pi, so the Pi user does not "
        "need to be in the dialout group.",
        "Erase flash only runs esptool erase_flash on every matching board. The boards then do nothing "
        "until they are flashed again.",
    ]),
    ("esp", "What happens on the ESP32", [
        "Every ESP32 has a bootloader in its ROM that can never be erased. esptool uses it like this:",
        "- It toggles the DTR and RTS lines of the serial port. On dev boards these are wired to the EN "
        "(reset) and BOOT pins (on an S3/C3/C6 the native USB port does the same internally), so the chip "
        "restarts in download mode without pressing BOOT.",
        "- Exception: firmware that runs its own USB device (TinyUSB, for example the Waveshare Thermal "
        "demo) takes over the native USB port of an S3/C3/C6. esptool then cannot restart the chip, and "
        "BOOT must be held while plugging the board in. A board's separate UART USB port (CH343, CP2102, "
        "/dev/ttyUSB*) always works. Check with Also read chip type and MAC: if the chip answers, no BOOT "
        "is needed.",
        "- It loads a small helper program (the stub) into the chip's RAM to flash faster.",
        "- It erases the needed flash sectors and writes the firmware in compressed blocks.",
        "- It checks the written data (Hash of data verified) and resets the board, so the new firmware "
        "starts.",
    ]),
    ("problems", "When it does not work", [
        "- Failed to connect or Wrong boot mode: the board does not enter download mode by itself. Try "
        "115200 baud or another cable. If the firmware uses the native USB port itself (TinyUSB), connect "
        "the Pi to the board's UART port, or hold BOOT while plugging the board in.",
        "- Port is busy or Permission denied: another program on the Pi has the serial port open, for "
        "example a serial monitor or your own script. Stop it (sudo fuser -k /dev/ttyUSB0) and try again.",
        "- No USB serial port found: the board is not connected, or the port filter matches nothing. Use "
        "List connected ESPs without a filter.",
        "- Every matching board gets the same firmware. Use the port filter to give different boards "
        "different firmware.",
        "- Test by hand on a Pi (after the app has run once on it): ls -l /dev/serial/by-id/, then "
        "sudo PYTHONPATH=/opt/pimanager/esptool/lib python3 -m esptool --port /dev/ttyUSB0 chip_id.",
    ]),
]

# Short labels for the links at the top of the window.
NAV = {"basics": "Basics", "overview": "Overview", "ports": "1. Boards", "firmware": "2. Firmware",
       "flash": "3. Flash", "esp": "On the ESP32", "problems": "Problems"}


class EspHelp:
    """One help window per app. show(step) opens it, or raises it, at the given step."""

    def __init__(self, app):
        self.app = app
        self.win = None
        self.text = None

    def show(self, step: str = "basics"):
        if self.win is None or not self.win.winfo_exists():
            self._build()
        self.win.deiconify()
        self.win.lift()
        self.win.focus_set()
        self.text.yview(f"step-{step}")

    def _build(self):
        app = self.app
        c = getattr(app, "colors", None) or theme.LIGHT
        win = tk.Toplevel(app)
        win.title("ESP32 boards: how it works")
        win.transient(app)
        win.geometry(f"{min(820, win.winfo_screenwidth() - 80)}x{min(640, win.winfo_screenheight() - 120)}")
        win.minsize(420, 300)
        win.configure(bg=c["bg"])
        theme._dark_titlebar(win, getattr(app, "theme_mode", "light") == "dark")

        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        nav = ttk.Frame(frame)
        nav.pack(side="top", fill="x", pady=(0, 8))
        for key, _title, _ in STEPS:
            ttk.Button(nav, text=NAV[key], style="Link.TButton",
                       command=lambda k=key: self.text.yview(f"step-{k}")).pack(side="left", padx=(0, 6))
        bottom = ttk.Frame(frame)
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(bottom, text="Close", command=win.destroy).pack(side="right")

        box = ttk.Frame(frame)
        box.pack(side="top", fill="both", expand=True)
        text = tk.Text(box, wrap="word", width=20, height=10, cursor="arrow")
        theme.style_text(text, c)
        text.configure(padx=14, pady=10, spacing1=2, spacing3=4)
        bar = ttk.Scrollbar(box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

        text.tag_configure("h", font=(theme.FONT, 13, "bold"), spacing1=14, spacing3=6)
        text.tag_configure("p", font=(theme.FONT, 10))
        text.tag_configure("li", font=(theme.FONT, 10), lmargin1=12, lmargin2=26)
        text.tag_configure("cmd", font=("Consolas", 10), lmargin1=12, lmargin2=12,
                           background=c["bg"], spacing1=4, spacing3=6)
        for key, title, paragraphs in STEPS:
            text.mark_set(f"step-{key}", "end-1c")
            text.mark_gravity(f"step-{key}", "left")
            text.insert("end", title + "\n", "h")
            for para in paragraphs:
                if para.startswith("- "):
                    text.insert("end", "•  " + para[2:] + "\n", "li")
                elif para.startswith("$ "):
                    text.insert("end", para[2:] + "\n", "cmd")
                else:
                    text.insert("end", para + "\n", "p")
        text.configure(state="disabled")
        win.bind("<Escape>", lambda _e: win.destroy())
        self.win, self.text = win, text
