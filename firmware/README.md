# ESP32-S3 thermal firmware: backups and the "no BOOT button" version

Not committed (binaries). Source: `C:\TI3\Stage Onderzoek\Thermal45-USB-broncode` (Waveshare Thermal-ESP32-Demo,
modified by the team, ESP-IDF 5.4.1). Untouched copy of that source: `Thermal45-USB-broncode.backup-2026-12-16`.

## Files

| File | What |
| --- | --- |
| `backup/Thermal45-USB-app-0x10000.bin` | 2.24, what the boards ran until 16 Dec 2026. Write at `0x10000` |
| `backup/senxorESP32S3_merged.bin` | Older full image from 4 Dec (bootloader + partitions + app). Write at `0x0` |
| `Thermal45-USB-2.26-app-0x10000.bin` | 2.24 + flashing without BOOT. Backup: on all boards on 16 Dec 2026 until 2.31. Write at `0x10000`, chip `esp32s3` |
| `Thermal45-USB-2.31-app-0x10000.bin` | 2.26 + startup guard (see below). On all 22 boards 16–17 Dec 2026, until 2.32. Write at `0x10000` |
| `Thermal45-USB-2.32-app-0x10000.bin` | 2.31 + sensor settings restored after a sensor reset (see below). **On all 22 boards since 17 Dec 2026** (rpi-19 first as a test). Write at `0x10000` |

Checksums: `backup/SHA256SUMS.txt`, `SHA256SUMS-2.26.txt`, `SHA256SUMS-2.31.txt`, `SHA256SUMS-2.32.txt`.

## What changed in 2.32: no more drop to ~5.3 fps after a sensor error

Problem: some boards ran at ~5.3 instead of ~8.5 ESP fps until the next restart (17 Dec: rpi-08, 14, 19). On a sensor
error, the firmware resets the sensor (`WREG B0=3`) and restarts capture, but the sensor settings from
`Initialize_Filter()` were only written at boot. After the reset, register `0xB4` (frame averaging) was 4 instead of
2, so the sensor made 5.28 instead of 9.98 frames/s. Seen on all three boards (`recoveries=1`, `B4=04`); boards
without a recovery had `B4=02`.

Fix (source backup before it: `Thermal45-USB-broncode.backup-2.31`; patch: `wijzigingen-2.32.patch`), only in
`main/senxorTask.c` (+ one counter in `senxorTask.h` / `usbSerialTask.c`):
- `senxorTask_StartCapture` (boot and recovery after a sensor error) first writes `0xB4`, `0xD0`, `0xD1`, `0xD2`
  again, with the same values as `Initialize_Filter`, and reads `0xB4` back (up to 5 tries).
- Every time capture starts in any other way (for example the Pi client's `WREG B1=02` after "2 s no data"),
  `0xB4` is checked. If it is wrong: stop capture, write the settings, resume capture.
- New counter `configFixes` in word 11 of every frame's info row (how often the settings had to be restored).
- Version 2.32.

Test 17 Dec 2026 on rpi-19 (2.32, camera client paused): two forced sensor resets (`WREG B0=03`) followed by a capture
restart (`WREG B1=02`). Both times `B4` came back as `02`, the sensor ran at 9.98 frames/s and `configFixes` went up
by one. With 2.31 the same test left `B4=4` and 5.3 fps. The other path, the firmware's own recovery after a real
sensor error, could not be forced from outside; it uses the same `senxorTask_ApplySensorConfig`.

Quick fix without flashing (lasts until the next sensor reset): stop the camera client and send
`WREG B1=00`, `B4=02`, `D0=03`, `D1=0A`, `D2=00`, `B1=02`. RREG/WREG accept `XXXX` as checksum, e.g. `#000ARREGB4XXXX`.

## What changed in 2.31: the startup guard (no more pressing RESET)

Problem: sometimes a board doesn't start properly after a restart (purple light, the 1200-baud touch is ignored), or
it starts but delivers 0 frames ("handshake ok", esp=0). Until now that needed RESET, sometimes a few times. It
happened after Pi reboots, cold power-on and the no-BOOT flash (9 of 21 boards on 16 Dec).

Fix (source backup before it: `Thermal45-USB-broncode.backup-2.26`):
- `main/senxorTask.c` + `main/main.c`: at the start, `app_main` sets the **hardware RTC watchdog** to 20 s. It is
  only switched off once a checked frame has been handed on to USB **and** the USB task runs. Otherwise the chip resets
  itself (this also works when both CPUs are stuck). On that restart the sensor is first switched off for 1 s (LDO,
  reset and chip-select pins low). At most 5 times in a row (counter in RTC memory); after that it stops trying.
  A working board never notices it.
- `sdkconfig`: after a crash, reboot instead of halt (`PANIC_PRINT_REBOOT`). Halt also switched the RTC watchdog off.
- Version 2.31. The DATA_AV/GPIO code is identical to 2.26 again.

Intermediate versions (none were kept): 2.27's software timer didn't fire while the board hung. 2.28/2.29 also delayed
the DATA_AV interrupt until after sensor init: 2.28 stopped USB working (a 0 ms wait loop), and with 2.29 no frames
came at all. 2.30 counted rejected frames as OK.

Test 16 Dec 2026 on rpi-18 (4 soft restarts, the same path as the no-BOOT flash): **4/4 came back with frames by
themselves**, one of them after one guard reset. ESP fps went from 5.2 to 8.5 after the guard switched the sensor
off once, and stayed at 8.5.

Flashing 2.31 works without BOOT on a board that runs 2.26 or newer and whose USB task runs (handshake ok).

Check that the build is trustworthy: the untouched source, built here with ESP-IDF 5.4.1, gives a file of exactly
the same size as the 2.24 on the boards. Only 70 bytes differ, and those are the build date/time and the checksums
that depend on them. So the source is exactly what the boards run, and 2.26 differs only in the change below.

## What changed in 2.26 (4 files, nothing else)

- `main/usbSerialTask.c`: when the port is opened at **1200 baud**, start a restart into download mode.
  Any other baud rate does nothing (the camera client uses 921600, esptool 115200/460800).
- `components/drivers/src/DrvUSB.c` + `include/DrvUSB.h`: `Drv_USB_RestartIntoDownloadMode()`. It switches the
  USB pins from TinyUSB back to the chip's built-in USB-Serial/JTAG, disconnects it for 100 ms so the Pi sees
  a new device, and restarts with the ROM "force download boot" flag (same approach as Arduino-ESP32).
- Version 2.24 -> 2.26 (`version.c`, `sdkconfig`). 2.25 (tested on rpi-21, 16 Dec) left that USB port switched
  off after the restart, so the board disappeared from the Pi until RESET. Fixed in 2.26; the 2.25 file is deleted.

The playbook `remote/esp_flash.yml` now does the 1200-baud touch before flashing, and stops the camera service
during flashing (and starts it again). Boards with 2.24 ignore the touch and still need BOOT, as before.

## Test on ONE board first

**Done 16 Dec 2026 on rpi-21: passed.** Flashing 2.26 without BOOT worked from the ESP32 page; the board came back
by itself and the camera client reconnected (about 8.5 thermal frames per second).

1. Hold BOOT while plugging in (one last time) and flash `Thermal45-USB-2.26-app-0x10000.bin` at `0x10000`
   with only that Pi selected.
2. Check the camera still works (IR dot in the viewer, about 25 frames per second).
   A board flashed while BOOT was held stays in download mode afterwards: press RESET (or replug) once.
3. Flash the same file again on that Pi **without** BOOT. The Activity log should show
   `touched=1 in_download_mode=1` and `OK`.
4. Check the IR dot again (the playbook restarts the camera service).

If step 3 fails or the board seems stuck: unplug and replug the board. That always starts the normal firmware
(the download flag does not survive a power cycle). The ROM bootloader cannot be damaged, so holding BOOT and
flashing `backup/Thermal45-USB-app-0x10000.bin` always brings back 2.24.

Only when this works: flash the other boards (with BOOT, one last time). From then on, no BOOT.

## Do not

- Do not use "Erase flash only" or "erase the whole flash first". That also wipes `nvs` (BluFi name, op_mode) and
  the `meridian` partition (0x190000), which are not in any backup. Writing the app at `0x10000` leaves them alone.

## Building

In WSL: ESP-IDF 5.4.1 is in `/root/esp/esp-idf-v5.4.1`.
```
. ~/esp/esp-idf-v5.4.1/export.sh
cp -r "/mnt/c/TI3/Stage Onderzoek/Thermal45-USB-broncode" ~/fw/src && cd ~/fw/src && idf.py build
```
The app is `build/senxorESP32S3.bin`.
