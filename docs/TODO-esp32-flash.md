# TODO: ESP32 flash, boards still to do

Temporary list, not committed. Run of 2026-12-15: `Thermal45-USB-app-0x10000.bin` at `0x10000`, chip `esp32s3`, 22 Pis.

**Result:** 11 OK, 10 failed, 1 not reached. rpi-20 was not in the run (not in the inventory?).

Done (flashed and verified): rpi-01, rpi-02, rpi-03, rpi-07, rpi-10, rpi-11, rpi-13, rpi-14, rpi-18, rpi-19, rpi-22
Done in the second run (2026-12-15, with BOOT): rpi-05, rpi-06, rpi-12, rpi-17, rpi-23
Done in the third run (2026-12-16): rpi-08, rpi-15, rpi-16, rpi-21

## Still to do

| Pi | Error | Likely cause | Action |
| --- | --- | --- | --- |
| [ ] rpi-04 | Third run: SSH OK, then `Failed to connect: No serial data received` | ESP not in download mode (firmware owns the USB port) | Hold BOOT while plugging in, flash again |
| [x] rpi-05 | `device reports readiness to read but returned no data (multiple access on port?)` | Another program has `/dev/ttyACM0` open (camera/IR service?) or the board disconnected | `sudo fuser -v /dev/ttyACM0`, stop that program, hold BOOT, flash again |
| [x] rpi-06 | `Failed to connect: No serial data received` | Running firmware has its own USB device (TinyUSB), esptool cannot reset the chip | Hold BOOT while plugging in, flash again |
| [x] rpi-08 | Second run: SSH `Connection reset by peer` | The Pi refused SSH (see below). Nothing was flashed | Fix SSH first, then hold BOOT and flash again |
| [ ] rpi-09 | Third run: SSH OK, then `Failed to connect: No serial data received` | ESP not in download mode (firmware owns the USB port) | Hold BOOT while plugging in, flash again |
| [x] rpi-12 | `Failed to connect: No serial data received` | Same as rpi-06 | Hold BOOT while plugging in, flash again |
| [x] rpi-15 | Second run: SSH `Connection reset by peer` | The Pi refused SSH (see below). Nothing was flashed | Fix SSH first, then hold BOOT and flash again |
| [x] rpi-16 | Second run: SSH `Connection reset by peer` | The Pi refused SSH (see below). Nothing was flashed | Fix SSH first, then hold BOOT and flash again |
| [x] rpi-17 | `Failed to connect: No serial data received` | Same as rpi-06 | Hold BOOT while plugging in, flash again |
| [x] rpi-21 | Second run: SSH `Connection reset by peer` | The Pi refused SSH (see below). Nothing was flashed | Fix SSH first, then hold BOOT and flash again |
| [x] rpi-23 | `Invalid head of packet (0x95): serial noise or corruption` | The running firmware is streaming thermal data on the port while esptool talks to it | Hold BOOT while plugging in, flash again |
| [ ] rpi-20 | not in this run | Missing from the Pi list / inventory? | Check the Devices page |

## SSH `Connection reset by peer` (rpi-04, 08, 09, 15, 16, 21)

The Pi accepts the network connection on port 22 but its SSH server closes it immediately. Check:
1. `ping 192.168.0.108`: does it answer at all?
2. SSH test in PiManager, or `ssh -v pi@192.168.0.108` from WSL: does it fail every time or only sometimes?
3. Sometimes: something else opens many SSH connections to these Pis at the same time (camera software?)
   and sshd drops new ones (MaxStartups). Try again with only these Pis selected.
4. Every time: the Pi is overloaded or still starting (after replugging the ESP?), or another device uses
   the same IP address. Power-cycle the Pi, or check `journalctl -u ssh -n 30` on it via a screen/keyboard.

## How to redo them

1. Hold BOOT on the ESP32 while plugging it into its Pi (rpi-05: first stop the program that has the port open).
2. On the Devices page select only the Pis above.
3. ESP32 boards page: same settings (`0x10000`, the same `.bin`, chip `esp32s3`), press Flash.
4. Afterwards check the IR dot in the camera viewer; restart the camera service on the Pi if IR stays red.
