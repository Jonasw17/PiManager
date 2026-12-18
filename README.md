# Raspberry Pi Provisioning Manager (starter)

A Windows desktop app (Python and Tkinter, no third-party packages) for provisioning and managing
Raspberry Pi 4 devices. The default is six Pis (pi-01 to pi-06), but the count is configurable from 1 to 99.

It can:

- write Raspberry Pi OS Lite to USB drives with first-boot (cloud-init) settings,
- configure the running Pis over Ethernet with Ansible (through WSL),
- test SSH, open an SSH terminal, find the Pis on the network, and adopt Pis that already work,
- send, download and delete files, list folders and files, and manage packages on all Pis,
- install a health logger service (pi-health.service) on the Pis,
- change hostname or IP address of a running Pi,
- monitor RAM, CPU temperature, core voltage and power status, with CSV logging,
- flash ESP32 boards that are connected to the Pis over USB (esptool runs on the Pis),
- change the exposure of the RGB camera in `~/camera_config.json` on the Pis.

## Important scope and safety notes

- This is a starter implementation, not a validated production flasher.
- Flashing permanently erases the selected physical disk.
- The app only lists Windows disks whose BusType is USB. Disks that Windows marks as system/boot, and disks
  smaller than 8 GiB, are shown as BLOCKED and cannot be flashed.
- **Always verify the displayed disk number, model and capacity before flashing.** Flashing needs two
  confirmations (a Yes/No question and typing `ERASE`).
- Use a dedicated powered USB 3 hub. Start by testing one spare USB drive and one Pi.
- The CLI command uses Windows physical-drive notation (`\\.\PhysicalDriveN`). Confirm this works with your
  installed Raspberry Pi Imager build before a batch.
- The starter expects a current Raspberry Pi OS Lite Trixie image that supports Raspberry Pi Imager 2.x
  cloud-init customisation. Imager's CLI documents `--cloudinit-userdata`.
- Use Raspberry Pi Imager 2.x. Older Imager releases do not understand the newer `cloudinit-rpi` customisation
  format used by current Trixie images.
- The app flashes the selected drives one after the other for safer initial testing. Parallel flashing can be
  added after the hub is tested.

## Project layout

```
main.py               The app (start it with run.bat)
run.bat               Starts the app without a console window
.env                  Your settings (created on first start, never commit it)
env.example           Template for .env (the app also creates a default .env by itself)
config/
  profile.yaml        Package lists (install and remove) for all Pis
  ui.json             Remembered theme (light or dark)
  wslconfig_declined.txt  Only exists after you chose "never ask again" for WSL mirrored networking
  devices.yaml        Not read by the current code
provisioning/         The Python modules (see the sections below)
packaging/            Builds PiManager.exe and its installer (see section 9)
dist/                 Created by packaging\build.bat: dist/PiManager/PiManager.exe (see section 9)
remote/               Ansible playbooks: site.yml, packages.yml, transfer.yml, download.yml, remove.yml, pi_health.yml,
                      esp_list.yml, esp_flash.yml, camera_settings.yml
remote/files/         Files that playbooks copy to the Pis (pi_health_logger.py, esptool/ wheels)
downloads/            Created by the app: files downloaded from the Pis, one folder per Pi
generated/            Created by the app: inventory.ini and the per-Pi cloud-init files
logs/                 flash-<name>.log, ansible.log, crash.log, connect-debug.log, folders-debug.log,
                      metrics/<name>.csv
```

`downloads/`, `generated/`, `logs/`, `.venv/` and `.env` are listed in `.gitignore`.

Modules in `provisioning/`:

| Module | Purpose |
| --- | --- |
| `config.py` | Reads and writes `.env`, validates values, writes the Ansible inventory |
| `usb.py` | Detects USB disks, safe eject |
| `flasher.py`, `cloudinit.py` | Runs Raspberry Pi Imager and writes the cloud-init user-data |
| `ssh_test.py` | Port check, SSH login test, host keys, terminal windows |
| `remote.py` | Builds the `ansible-playbook` command and converts paths for WSL |
| `tools_tab.py`, `folders.py`, `profile.py` | Files and packages page, folder listing, package lists |
| `netconfig.py` | Hostname and static IP / DHCP changes |
| `adopt.py`, `adopt_dialog.py`, `netscan.py`, `winssh.py` | Adding running Pis, network scan, diagnosis |
| `metrics.py`, `monitor_tab.py`, `log_viewer.py`, `log_findings.py` | Monitoring, CSV logging, the log viewer and its findings |
| `esp_tab.py`, `esp_help.py` | ESP32 boards page (flashing the ESP32 boards on the Pis) and its help window |
| `camera_page.py`, `camera_settings.py` | RGB camera page (exposure in `~/camera_config.json`) and reading those settings from the Pis |
| `ui.py`, `devices_page.py`, `detail_page.py` | Sidebar and shared widgets, Devices page, Pi detail page |
| `provision_page.py`, `activity_page.py` | Provision wizard, Activity page with the job history |
| `ip_fields.py`, `help_tab.py`, `wslconfig.py`, `widgets.py`, `theme.py` | Settings fields, Setup check page, WSL setting, layout, light and dark theme |

## 1. Install prerequisites

1. Install Python 3.11+ on Windows (with the Tcl/Tk option, which is on by default).
2. Install Raspberry Pi Imager 2.x: https://www.raspberrypi.com/software/
3. Install WSL2 Ubuntu from an elevated PowerShell:
   `wsl --install -d Ubuntu`
4. In Ubuntu:
   `sudo apt update && sudo apt install ansible openssh-client -y`
5. Optional: `sudo apt install sshpass -y`. It is needed only for **Add existing Pi** when the Pi has to be
   logged in to once with a password. The app tries to install it automatically if it is missing.
6. Optional: the Windows OpenSSH Client (Settings > Apps > Optional features). It is needed only for Pis that
   have no IPv4 address (see section 11).

The **Setup check** page contains the same steps with copy buttons, and a **Run check again** button that
tests all of this for you.

## 2. Prepare SSH keys

Inside WSL Ubuntu:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/pi_manager
cat ~/.ssh/pi_manager.pub
```

Use an empty passphrase so Ansible can log in unattended. In the app, open the **Settings** page and click
**Load from WSL** next to SSH public key (or paste the **public** line yourself), then click Save.
Keep `~/.ssh/pi_manager` private. Do not share it or commit it to Git.

## 3. Install and run the app

The easiest way is to double-click `run.bat` (see section 9). From PowerShell in this folder:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python main.py
```

No third-party Python packages are required. The app asks for Administrator rights itself (UAC prompt) because
Raspberry Pi Imager cannot write to physical disks otherwise. If you decline, the status bar warns that
flashing will fail (WinError 740); everything except flashing and the temporary PC address still works.

On the first start the app creates a default `.env` and opens the Setup check page. Settings can be edited on
the Settings page or by hand in `.env`. The app notices changes to `.env` on disk within a couple of seconds and
reloads them. Real environment variables take precedence over the file.

If Windows cannot find `rpi-imager.exe`, set **Imager executable** on the Settings page (IMAGER_PATH) or add the
folder to PATH.

## How the app is laid out

The window has a sidebar on the left with these pages:

| Page | What you do there |
| --- | --- |
| **Devices** | See every Pi as a card (online, offline, SSH failed, warning, not checked) with CPU temperature, RAM and power. Tick the Pis you want to work on: that selection is used by every other page. The dark bar at the bottom runs Configure, Test SSH, Open terminal, Send file, Reboot and Forget host key on the selected Pis. **Find Pis on network**, **Add existing Pi** and **Provision new Pis** are at the top. |
| **Pi detail** | Click **Details** on a card. Shows one Pi: its connection, a history of what the app did with it, and the form to change its hostname or IP address. |
| **Provision** | A wizard in four steps: image, access (user and SSH key), drives (give every USB drive a Pi name) and flash (type `ERASE` to confirm). |
| **Files and packages** | Sub-tabs for browsing, sending, downloading and deleting files, the package lists, and services and time. |
| **ESP32 boards** | Flash ESP32 boards that are plugged into the selected Pis. |
| **RGB camera** | Read and change the exposure of the RGB camera on the selected Pis. |
| **Monitor** | Temperature, RAM, voltage and power status per Pi, with summary tiles and CSV logging. |
| **Activity** | Every job you ran (configure, flash, files, ...) with the result per Pi. **Retry failed Pis** runs the same job again on only the Pis that failed. |
| **Settings** | The values from `.env`. |
| **Setup check** | Opened from the card at the bottom of the sidebar. Shows what is installed and what is missing. |

The app checks port 22 on every Pi every 30 seconds, so the cards show by themselves when a Pi goes offline.
When port 22 answers it also tests the SSH login with the app's key (right away when a Pi comes up, then every
5 minutes). Each card shows both results, and the badge only says **Online** when both work. Port open but the
login fails shows **SSH failed** with the reason (for example *Key rejected* or *Host key problem*).
**Shift-click** a card's checkbox to select every Pi between it and the one you clicked before. The theme
button at the bottom of the sidebar switches between light and dark.

## 4. Flashing workflow

1. Download a current **Raspberry Pi OS Lite (64-bit)** image for Raspberry Pi 4.
2. Connect one test USB drive.
3. Start the app, open **Provision** and select the image file (step 1).
4. Check the Linux username and the SSH public key (step 2; both come from the Settings page).
5. The drive list in step 3 refreshes automatically when you plug a drive in. Give the drive the Pi name
   `pi-01` (or click **Auto-assign free names**).
6. In step 4, review the physical disk number, model and capacity, type `ERASE` and click **Flash**.
8. Boot the Pi with Ethernet connected. Give the first boot a few minutes.
9. Repeat for the other drives.

For every Pi the app writes `generated/<name>-user-data`. The cloud-init file sets the hostname, creates the
Linux user with passwordless sudo, installs the SSH public key, disables password SSH login, runs a package
update and upgrade, installs the packages from the **install list in `config/profile.yaml`** (a built-in
default list is used if that list is empty) and creates `~/projects`. Package names are validated before they
are written.

If your chosen image does not apply the supplied cloud-init user-data, stop and use Raspberry Pi Imager's GUI
customisation for the initial account/SSH setup, then use the app's Ansible workflow. Do not assume first-boot
configuration succeeded until SSH access is verified (Test SSH on the Devices page).

**Eject:** after flashing, select the drives in step 3 and click **Eject selected**. The app flushes cached writes and asks
Windows to eject each drive, the same request as the tray icon. When it says "Safe to unplug" the drive can be
removed. If something still uses the drive, the message names the program. Windows system/boot disks are refused.

Each flash writes its Imager output to `logs/flash-<name>.log`. The batch also shows up on the Activity page.

## 5. Ethernet and remote configuration

For reliable management, create DHCP reservations in your router for the Pis. This keeps addresses stable
without hardcoding static addresses on the Pis. Alternatively, use Windows Internet Connection Sharing on the
Ethernet adapter (addresses like 192.168.137.x) and the **Find Pis on network** button.

Put the addresses in `PI_IPS` (Settings page: one field per Pi, in order). The Ansible inventory is **generated
from `.env`** into `generated/inventory.ini` every time you run a playbook from the app, so there is no
`remote/inventory.ini` to edit.

**Configure** in the bar on the Devices page runs `remote/site.yml` through WSL on the selected Pis: apt
update, a full `dist` upgrade, the package lists from `config/profile.yaml`, and the `~/projects` folder.
**Select all** and **Select none** select or clear every Pi. Shift-click a Pi to select or clear every Pi
between it and the Pi clicked before. **Reboot** restarts the selected Pis (`remote/reboot.yml`) and waits until each
one answers over SSH again (up to 10 minutes); the Activity page shows how long each Pi took. Every playbook
run from the app asks for a confirmation first. Ansible output is shown on
the Activity page (one job per run, with the result per Pi) and appended to `logs/ansible.log`. Only one Ansible run can be active at a time. The project
folder must be on a local drive, because WSL reaches it under `/mnt/<drive>/...` (network UNC paths are not
supported).

Test SSH manually from WSL first if you like:

```bash
ssh -i ~/.ssh/pi_manager pi@<PI_IP>
```

Command line equivalent (after the app has generated the inventory at least once):

```bash
cd remote
ansible all -i ../generated/inventory.ini -m ping
ansible-playbook -i ../generated/inventory.ini site.yml -e @../config/profile.yaml --forks 6
```

## 6. Testing SSH and finding the Pis

These actions are on the Devices page.

- **Test SSH** checks port 22 from Windows, then logs in through WSL with the same key and
  options Ansible uses, and reports hostname, cloud-init status and whether the Pi has internet.
- **Find Pis on network** looks up `<name>.mshome.net`, the names Windows Internet Connection Sharing registers.
  A banner shows what was found; **Save to .env** stores them in `PI_IPS` (it asks for the missing ones if some were not found).
  On the Settings page, **Fill from Find Pis** copies the same results into the IP fields.
- **Open terminal** opens a new console window with an interactive SSH session (through WSL) to
  every selected Pi. The app asks first when more than 4 are selected. If ssh exits with an error, the window
  waits for Enter so you can read the message.
- **Forget host key** is needed after a Pi was re-flashed, because it gets a new host key. When a test finds a
  changed key, the Pi detail page offers **Forget host key and test again**.
- **Trust unknown host keys on first connection** (Settings page) stores new host keys for Ansible.
- When this PC has an address in the same /24 as a Pi, the app passes `-o BindAddress=...` to ssh so the right
  adapter address is used (useful with several addresses on one adapter or with mirrored WSL networking).

## 7. Files and packages page

The page has three sub-tabs: **Browse** (sections 1 to 4 below), **Packages** and **Services and time**. All of
them act on the Pis selected on the Devices page; the **Targets** line at the top shows which ones.

- **1. Send a file or folder** to every selected Pi (default destination `~/projects/`). Uses Ansible `copy`
  through WSL, so no extra tools are needed. Existing files with the same name are overwritten. For a folder,
  tick the option to copy only its contents instead of the folder itself.
- **2. Download a file or folder** from every selected Pi to this PC. Every Pi gets its own folder named after
  the Pi, so `~/projects/myfolder` from pi-01 and pi-02 ends up in `<save to>\pi-01\myfolder` and
  `<save to>\pi-02\myfolder`. The default save folder is `downloads\` in the app folder (choose another with
  **Folder...**, **Open** shows it in Explorer). The path is packed with `tar` on the Pi (in `/var/tmp`), copied
  with Ansible `fetch` and unpacked on this PC, so file dates are kept; the archives are removed afterwards.
  Existing local files with the same name are overwritten. Nothing is changed on the Pis. The whole file system
  and `/proc`, `/sys`, `/dev` and `/run` are refused. Uses `remote/download.yml`.
- **3. Remove a file or folder** from every selected Pi. Limited to the Pi user's home folder, `~/.ssh` is
  protected, and you must type DELETE to confirm. Uses `remote/remove.yml`.
- **4. Look at the folder's content** (button **List folders and files**) lists what is inside a path on every
  selected Pi (default `~/`). Folders come first (shown with a trailing `/`), then files, each with its size.
  Tick **Show hidden folders and files** to include names that start with a dot. It is read only and nothing
  is changed on the Pis. The result of each Pi appears as soon as that Pi answers. Double-click a file or
  folder to copy its path into the download field; a folder also goes into the delete field. A folder is
  sized with a 2 second limit, so a very large folder can show a blank size. A debug trace is written to `logs/folders-debug.log`.
- **Services on the Pis** installs the health logger, see section 7a.
- **5. Installed packages** are the package lists in `config/profile.yaml` (`packages` and
  `remove_packages`). Edit them on the Packages sub-tab, or use **Quick add** to add one or more packages and install them
  at once.
- Applying the lists only installs what is missing and removes what is listed for removal. Nothing that is
  already installed is reinstalled and no system upgrade is run (that stays in the full baseline run with
  Configure on the Devices page).
- The `git_repositories` and `services` keys in `profile.yaml` are placeholders: nothing reads them yet.
- Files: `provisioning/profile.py`, `provisioning/remote.py`, `provisioning/tools_tab.py`,
  `provisioning/folders.py`, `remote/packages.yml`, `remote/transfer.yml`, `remote/download.yml`, `remote/remove.yml`,
  `remote/pi_health.yml`.
- Command line equivalent: `cd remote && ansible-playbook -i ../generated/inventory.ini packages.yml -e @../config/profile.yaml`

### 7a. Pi health logger (pi-health.service)

**Install and enable pi-health.service** runs `remote/pi_health.yml` on the selected Pis. The playbook:

1. copies `remote/files/pi_health_logger.py` to `~/pi_health_logger.py` on the Pi,
2. creates `~/pi_health_logs/`,
3. writes `/etc/systemd/system/pi-health.service` (runs the script with `/usr/bin/python3` as the Pi user,
   `Restart=always`),
4. does a daemon-reload, enables the service and starts it. The service is restarted when the script or the
   unit file changed, so running the button again after editing the script updates the Pis.

What the logger does (standard library only, no extra packages):

- Every 5 seconds it appends one row to `~/pi_health_logs/health_YYYY-MM-DD.csv` (a new file per day, older than
  14 days are deleted). Every row is flushed and fsynced, so the last data survives a sudden power loss.
- Columns include CPU and GPU temperature, ARM clock, core voltage, throttle flags, CPU load, RAM, swap, disk
  use, whether a chosen process is running (PID, memory, threads, file descriptors), whether chosen USB
  devices are present, serial ports and the IP address.
- `~/pi_health_logs/events.log` only holds changes and warnings: throttling or under-voltage changes, the
  watched process starting or disappearing, USB devices connecting or disconnecting, IP changes, temperature
  of 80 C or more, less than 200 MB RAM available, and kernel messages about under-voltage, USB, memory, SD
  card, network link and camera problems.
- The settings are constants at the top of `pi_health_logger.py`: `INTERVAL_S`, `KEEP_DAYS`, `PROCESS_MATCH`
  (default `rpi_client.py`) and `USB_WATCH` (default OpenMV `37c5:124a` and ESP32 `0416:b002`). Adjust them
  for your own project before installing. The comments in that script are in Dutch.
- The kernel log is read with `journalctl -k`. The cloud-init profile puts the Pi user in the `adm` group,
  which normally allows this. If no kernel lines appear in `events.log`, check that the user can run
  `journalctl -k`.

Look at the logs with Open terminal on the Devices page with, for example:

```bash
tail -f ~/pi_health_logs/events.log
systemctl status pi-health.service
```

## 8. Appearance

The header has a Dark mode / Light mode button. The first start follows the Windows app theme, and
your choice is remembered in `config/ui.json`. Colours and styles live in `provisioning/theme.py`.

## 9. Running without PyCharm

Double-click `run.bat`. It asks for Administrator rights (UAC) and opens only the app window, no console.
It uses `.venv\Scripts\pythonw.exe` when a virtual environment exists, otherwise `pyw`.
If something fails at start, an error dialog appears and the details go to `logs/crash.log`.
The window resizes freely: pages scroll when it is small, the Pi cards reflow to the width of the window, and
the lists grow when it is large.

### PiManager.exe (the app as a Windows program)

The app can also be built into a normal Windows program, so the PC that runs it needs no Python.

**Where to find the exe:** `dist\PiManager\PiManager.exe` in the project folder. Double-click it and click
**Yes** on the UAC prompt. The `_internal` folder next to it belongs to the exe: to use the app on another PC,
copy the whole `dist\PiManager` folder (or use the installer, see below), not only the exe.
The `build\` folder that may appear during a build holds intermediate files: its `PiManager.exe` does not run
("Failed to load Python DLL"). `build.bat` deletes that folder after a successful build.

**Build a new version** (after you or someone else changed the code):

1. Get the newest code: `git pull` on the branch you want to build (usually `main`).
2. Close PiManager.exe if it is open. Windows cannot replace the files of a running program.
3. Optional: raise the version number. It is in two files, keep them the same:
   - `packaging\version_info.txt`: `filevers`, `prodvers`, `FileVersion` and `ProductVersion`
     (shown in Explorer > Properties > Details),
   - `packaging\installer.iss`: `#define AppVersion` (the installer's file name and the version in
     Settings > Apps).
4. Double-click `packaging\build.bat` (or run it from any folder). It takes about a minute. It creates `.venv`
   if needed, installs PyInstaller into it, and replaces `dist\PiManager\` with the new build. The last lines
   say `Built: dist\PiManager\PiManager.exe`, or `Build failed.`
5. If Inno Setup 6 is installed (`winget install JRSoftware.InnoSetup`), it also builds the installer
   `dist\PiManager-Setup-<version>.exe`, with a Start menu entry and an uninstaller. Its last page asks whether
   to put a shortcut on the desktop (and whether to start the app). Without Inno Setup that step is skipped and the `dist\PiManager` folder is all you need.

Your settings are not in `dist\`, so a rebuild or reinstall keeps them (see the table below).
`build\` and `dist\` are in `.gitignore`: commit the code, not the exe.

**How the exe differs from run.bat:** it works the same (UAC prompt, no console), but it keeps its files
elsewhere:

| What | Run from source | PiManager.exe |
| --- | --- | --- |
| Playbooks (`remote/`), default package list | project folder | `_internal\` next to the exe (read-only) |
| `.env`, `config/`, `logs/`, `generated/`, `downloads/` | project folder | `%LOCALAPPDATA%\PiManager\` |

- Put an empty file `portable.txt` next to `PiManager.exe` to keep the data next to the exe instead
  (for example on a USB stick).
- The environment variable `PIMANAGER_HOME` overrides the data folder in both modes.
- On the first start the exe copies the shipped `config/profile.yaml` into the data folder. Settings from an
  existing project folder are not taken over: copy `.env` into `%LOCALAPPDATA%\PiManager\` once if you want them.
  After that the exe and `run.bat` each have their own `.env`.
- The exe replaces only Python. Raspberry Pi Imager 2.x, WSL2 with Ubuntu and Ansible, and the SSH key in
  WSL are still needed (sections 1 and 2); the Setup check page tests them as before.
- The exe is not code-signed, so Windows SmartScreen may show "Windows protected your PC" the first time.
  Click **More info** and **Run anyway**.
- The installer installs for all users under Program Files and leaves `%LOCALAPPDATA%\PiManager` in place on
  uninstall, so the settings survive a reinstall.
- The build files are in `packaging\`: `PiManager.spec` (what goes into the exe), `build.bat`,
  `installer.iss` and `version_info.txt`.

## 10. Settings page and Setup check

- The Settings page is grouped into sections: Account and SSH, Raspberry Pis, Static IP defaults and
  Image and tools. Each Pi has its own IP field, labelled with its hostname, and each field shows ok, invalid
  or duplicate. The values are still saved as one comma separated `PI_IPS` line in `.env`. Saving is blocked
  when only some of the Pis have an address. **Fill from Find Pis** copies the addresses found with
  Find Pis on network.
- Other keys: `PI_HOSTNAMES` (optional explicit names, used only when the number of names equals `PI_COUNT`,
  otherwise `<prefix>-01 ...` is used), and `PI_GATEWAY`, `PI_DNS`, `PI_PREFIX_LEN` (defaults for the static
  IP form, see section 12). **Restore defaults** only fills the form; nothing is written until you click Save.
- The **Setup check** page is the first-use guide (WSL, Ansible, SSH key, flashing, finding the Pis) with
  copy buttons for the commands. **Run check again** tests administrator rights, Imager, WSL, Ansible,
  the SSH client and key, the public key in the settings, whether WSL can see the project folder, and
  (optionally) sshpass. The check runs at every start and its result is shown in the card at the bottom of
  the sidebar. The page opens by itself the first time the app creates a `.env`.
- Files: `provisioning/config.py`, `provisioning/ip_fields.py`, `provisioning/help_tab.py`.

## 11. Adding a running Pi

- **Add existing Pi** (Devices page) connects to Pis that already work, shows their hostname, model and
  addresses and can add them to `PI_COUNT`, `PI_HOSTNAMES` and `PI_IPS`. You can select several devices
  (Ctrl or Shift click, Ctrl+A) and connect to them in parallel (up to 4 at a time) with the same user name and
  password. Results stay while the dialog is open.
- If the app's key is not on a Pi, enter the password once: the key is installed through `sshpass` in WSL.
  The password is passed through stdin only and is never stored or logged. The dialog warns when the key,
  passwordless sudo or the user name do not match what Ansible needs.
- The address field accepts an IP address or a name (`name`, `name.local`, `name.mshome.net`). **Find Pis on
  the network** scans the /24 networks of this PC for devices with port 22 open and marks Raspberry Pi hardware
  addresses.
- **Temporary: only for this session, do not save to .env** (ticked by default) adds the Pis to the list for
  the current session only. They are gone when the app closes and `.env` is not touched. This needs the other
  Pis to have addresses in `PI_IPS` already. Untick it to save the Pis to `.env` (when no addresses are stored
  yet, the placeholder list is replaced by the added Pis).
- **Diagnose connection** shows the addresses of the PC's adapters and any Raspberry Pi hardware that
  answers on the cable (also with only an IPv6 link-local address), and says what to fix.
- A Pi on another subnet (for example a fixed 192.168.0.x address) cannot be reached by this PC: use
  **Add temporary PC address**, which adds an extra address to the PC's adapter (not persistent, gone after a
  Windows restart, needs Administrator rights, removable with the same button). The Pis are not changed.
- A Pi that only has an IPv6 link-local address (`fe80::...%12`) cannot be reached from WSL. For that case the
  app uses Windows' own `ssh.exe` (password through SSH_ASKPASS in that one process, never on a command line or
  on disk), reads the Pi's details, can install the key, and **Switch Pi to DHCP** sets the wired connection to
  automatic so it gets a 192.168.137.x address. Needs the Windows OpenSSH Client.
- Files: `provisioning/adopt.py`, `provisioning/adopt_dialog.py`, `provisioning/netscan.py`,
  `provisioning/winssh.py`. A debug trace of the connect steps is written to `logs/connect-debug.log`.

## 12. Hostname and IP address (Pi detail page)

Open a Pi with **Details** on its card. The **Name and address** card changes the hostname or IP settings of one running Pi at a time, over SSH through WSL (needs passwordless sudo
and NetworkManager, which current Raspberry Pi OS uses).

- **Apply hostname** renames the Pi, updates `/etc/hosts` and tells cloud-init to keep the name. The new name is
  saved to `PI_HOSTNAMES` in `.env`.
- **Apply static IP** sets a fixed address, prefix length, gateway and DNS on the wired connection. The new
  connection is activated a few seconds later so the SSH session can finish. The app then waits up to 60
  seconds for the new address, tests the login and saves the address to `PI_IPS`. Gateway, DNS and prefix
  defaults come from the Settings page.
- **Switch back to DHCP** switches the wired connection back to automatic. Use Find Pis on network afterwards and save the new
  address.
- Pis added only for this session are not saved to `.env`.
- Try one Pi first. A wrong or duplicate address can make the Pi unreachable over the network.
- File: `provisioning/netconfig.py`.

## 13. WSL networking (mirrored mode)

Pis on another subnet can be reached from Windows but not from WSL, so the SSH test, Ansible and monitoring
time out for them. On Windows 11 22H2 or newer the app offers once (a few seconds after start) to add
`networkingMode=mirrored` to `%UserProfile%\.wslconfig`. An existing file is saved as `.wslconfig.bak`, and
nothing changes without your consent. Choose Yes to enable it (the app can restart WSL for you), No to be asked
again next time, or Cancel to never ask again (remembered in `config/wslconfig_declined.txt`). If the file
already sets a `networkingMode`, your choice is respected and nothing is offered. The setting applies to every
WSL distro on this PC. File: `provisioning/wslconfig.py`.

## 14. Monitoring

- The **Monitor** page shows RAM, CPU temperature, core voltage and the Pi's own power status
  (under-voltage, throttling) per Pi. Tiles at the top show the hottest Pi, the average temperature, power problems and Pis that do
  not report. **Read all now** and **Read selected Pis** take a single reading and do not
  write a file. Select several rows with Ctrl-click or Shift-click (Ctrl+A for all); **Read selected Pis**
  reads the rows selected in the table, or the Pis selected on the Devices page when no row is selected.
  Columns size themselves to the window, and hovering over a cut-off cell shows its full text.
- **Start logging** reads every Pi at the chosen interval (10 to 3600 seconds) and writes one CSV per Pi to
  `logs/metrics/<hostname>.csv` on this PC, one row per reading, also when a Pi does not answer. Files over
  5 MB are rolled to `<hostname>.old.csv`.
- Temperatures from 70 C are shown in orange and from 80 C in red. Only worsening problems are written to the
  Activity page, so a long run does not flood it.
- **View logs** opens the log viewer: every Pi with a log file in `logs/metrics/` is listed, and all of them are
  selected when it opens, or only the rows selected on the Monitor page when you selected two or more
  (Ctrl-click or Shift-click to pick a few, **Select all** or Ctrl+A to show all again). Drag the divider
  between the chart and the lists to give either more room. A
  chart shows temperature, RAM or core volt over the chosen period (last hour up to everything) with one
  line per Pi; hover over it to read the values of every Pi at that moment, highest first, and to pick out the
  line under the mouse. Up to eight Pis each get their own colour (eight colours checked for colour-blind
  readers, in light and dark) with their name at the end of the line. With more than eight Pis the lines are
  grey and you click a line to give that Pi a colour (up to eight; click again or **clear colours** to undo). Red marks below the chart are
  readings where the Pi did not answer, orange marks are readings with a power problem right now. The
  rolled `<hostname>.old.csv` is read too, and the window rereads changed files every 15 seconds, so a
  running log shows up as it grows.
- **Findings** points out what looks unusual in the selected Pis and period, in plain words, newest first,
  with a count in red or orange at the top of the window: Pis that stopped answering (and whether they came
  back rebooted), several Pis dropping out or reporting under-voltage at the same time (a shared power supply,
  cable or switch), all Pis dropping out at once (network or this PC), Pis that never answered, power
  problems right now and between two readings, reboots (the since-boot power flags cleared), 70 C and 80 C,
  temperature spikes, RAM above 80 or 90 % or slowly climbing (a memory leak), a Pi that runs 8 C or more
  hotter than the others, and holes in the log when the Monitor page was not logging. A single missed
  reading is listed as information only. The findings are written out in full under a short summary of the
  period (readings, temperature range, RAM, core volt). Click a finding to mark it on the chart, double-click
  it to jump to its readings. **Readings** is the table of all rows, newest first, optionally
  only problems and warnings. The rules are in `provisioning/log_findings.py`.
- The Pi 4 has no sensor for the 5 V input, so the core voltage and the under-voltage flag are the available
  power indicators.
- This is separate from the health logger in section 7a: the Monitor page logs on this PC over SSH, the
  health logger runs on each Pi and keeps logging when the PC or the network is gone.
- Files: `provisioning/metrics.py`, `provisioning/monitor_tab.py`, `provisioning/log_viewer.py`,
  `provisioning/log_findings.py`.

## Troubleshooting

- **App does not start:** an error dialog appears and details are in `logs/crash.log`. A message about
  `init.tcl` means Tcl/Tk is missing from the Python install; reinstall Python with the tcl/tk option.
- **No USB disks listed:** start the app as Administrator and check `Get-Disk` in PowerShell.
- **WinError 740 or Imager access denied:** the app is not elevated. Start it with `run.bat`, close Explorer
  windows using the drive, and retry.
- **WSL cannot find Ansible:** open Ubuntu (wsl -d Ubuntu) and install it with `sudo apt install ansible`. Check the
  **WSL distro** setting against `wsl -l -v`.
- **Run check again** on the Setup check page shows what is missing.
- **SSH fails:** confirm Ethernet link, DHCP lease, hostname/IP, SSH key and that first-boot setup completed.
  After re-flashing a Pi use **Forget host key**.
- **Port 22 not reachable:** the Pi is off, still booting, has another IP, or SSH is not running.
- **Key rejected:** the Pi was flashed with a different public key. Flash again with the key shown on the
  Settings page, or use Add existing Pi to install the key with the password.
- **Find Pis finds nothing:** click Diagnose connection in the Add existing Pi dialog. A Pi on a bare cable
  with no DHCP server gets no normal address. Turn on Internet Connection Sharing for the Ethernet adapter, or use
  your router.
- **Timeouts only for some Pis:** they are probably on another subnet; see section 13 or the temporary PC
  address in section 11.
- **Folder listing shows FAILED for a Pi:** the message says why (for example the folder does not exist, or the
  key is rejected). Check `logs/folders-debug.log` for the raw answer of that Pi.
- **pi-health.service installed but no logs:** open a terminal to the Pi and run
  `systemctl status pi-health.service` and `journalctl -u pi-health.service -n 50`. Check that
  `remote/files/pi_health_logger.py` exists on this PC, because the playbook copies it from there.
- **List connected ESPs shows 0 ports:** the board is not powered, or the USB cable is a charge-only cable
  without data lines. Run `dmesg | tail` on the Pi right after plugging it in.
- **ESP flashing fails with "Failed to connect" or "Wrong boot mode":** the board does not enter flash mode by
  itself. Try 115200 baud, another cable, or hold BOOT on the board while it connects.
- **ESP flashing fails with "port is busy" or "Permission denied":** another program on the Pi has the serial
  port open. Stop it (for example `sudo fuser -k /dev/ttyUSB0`) and try again.

## 15. ESP32 boards page

ESP32 boards that are plugged into a Pi with a USB cable show up on that Pi as a serial port: `/dev/ttyUSB0`,
`/dev/ttyUSB1`, ... for boards with a USB-to-serial chip (CP2102, CH340) and `/dev/ttyACM0`, ... for boards with
native USB (ESP32-S3, -C3, -C6). The **ESP32 boards** page sends a firmware file from this PC to the selected Pis
and flashes it with [esptool](https://docs.espressif.com/projects/esptool/) on the Pi itself, so the boards
never have to be connected to the PC. Compiling stays on the PC (Arduino IDE, PlatformIO or ESP-IDF).

New to ESP32? The **How it works** button at the top of the page opens a help window that explains what an
ESP32 is, the words used on the page, every step in detail, what happens on the board and what to do when it
fails. The **More info** link on every card opens it at that step.

How it works:

1. **Which boards.** **List connected ESPs** shows every USB serial port on every selected Pi in the Activity page,
   with its `/dev/serial/by-id` name (USB chip and serial number) and its `/dev/serial/by-path` name (the USB
   socket it is plugged into). Tick **Also read chip type and MAC** to ask every board for its chip with
   `esptool chip_id`; this restarts the boards. Nothing else is changed. Uses `remote/esp_list.yml`.
   The **Port filter** limits every action to matching ports, for example `ttyUSB0`, `CP2102`, `CH340` or a
   USB socket such as `usb-0:1.2`. Leave it empty to use every ESP on the selected Pis. Two boards with the same
   USB chip and no serial number get the same by-id name, so use the USB socket (by-path) to tell them apart.
2. **Firmware.** Choose a layout:
   - **Merged binary (one file at 0x0)**, the easiest. One `.bin` that holds the bootloader, partition table
     and app. Arduino IDE: *Sketch > Export Compiled Binary* (the `*.merged.bin` file). PlatformIO or ESP-IDF:
     `esptool merge_bin`.
   - **Separate files** for the classic ESP32 (bootloader at `0x1000`) or the ESP32-S3/C3/C6 (bootloader at
     `0x0`): bootloader, partitions (`0x8000`), `boot_app0.bin` (`0xe000`, Arduino only) and the app (`0x10000`).
     Leave a row empty when you do not have that file.
   - **Custom**: type the offset (hex) for every file, for example from PlatformIO's verbose upload output.
3. **Flash.** Choose the chip (`auto` detects it) and the speed (460800 baud by default; use 115200 if a long
   USB cable or a hub makes it fail). **Erase the whole flash first** also clears saved Wi-Fi settings and
   other NVS data. **Flash the ESPs on the selected Pis** runs `remote/esp_flash.yml`:
   - copies esptool from this PC to the Pi the first time (`/opt/pimanager/esptool`, see below). The Pis
     do not need internet,
   - copies the files to `/var/tmp/pimanager-esp/` on the Pi,
   - stops the camera client (`rpi-camera-client` or `rpi_client`), because it keeps the ESP's port open,
   - opens every Thermal45 port (`usb-Meridian_…`) at 1200 baud. Firmware 2.26 and newer then restarts into flash
     mode by itself; older firmware ignores it,
   - runs `esptool --chip <chip> --port <port> --baud <speed> write_flash <offset> <file> ...` for every
     matching port, one board after the other (the Pis work in parallel). esptool verifies the written data
     and restarts the board afterwards,
   - removes the files again and reports `OK` or `FAILED` per board in the Activity page (the full esptool
     output is in `logs/ansible.log`). A Pi with a failed board is marked as failed,
   - waits until the firmware's own USB device is back and starts the camera client again (also when
     flashing failed).

   **Erase flash only** wipes the firmware and all data of the matching boards (`esptool erase_flash`).

Notes:

- esptool runs as root on the Pi, so the Pi user does not have to be in the `dialout` group.
- **No internet needed on the Pis.** esptool 4.14 and the two libraries it needs (pyserial, intelhex) are kept
  in the app as plain-Python wheel files in `remote/files/esptool/`. `remote/tasks/esptool.yml` copies them to
  `/opt/pimanager/esptool/` on the Pi over SSH and unpacks them with the Pi's own `python3` (no apt or pip), so
  it works on every Pi OS version and CPU. This happens once per Pi; later runs only check the files. To use
  another esptool version, replace the wheels in that folder (`pip wheel --no-deps esptool==<version>
  pyserial intelhex`); esptool 5 needs extra compiled libraries, so stay on 4.x.
- **When is the BOOT button needed?** esptool switches the board to flash mode by itself (it toggles DTR/RTS)
  when the board has a USB-to-serial chip (CP2102, CH340/CH343, `/dev/ttyUSB*`), and for an ESP32-S3/C3/C6 on
  its native USB port (`/dev/ttyACM*`) as long as the running firmware leaves that port alone. Firmware that
  runs its own USB device (TinyUSB, for example the Waveshare Thermal demo) takes the native port over, and
  then BOOT must be held while plugging the board in, so it cannot be re-flashed remotely. Use the board's
  "UART" USB port for the Pi when it has one, or have the firmware offer a "reboot to download mode" command.
  Test it with **Also read chip type and MAC**: if the chip answers, flashing works without BOOT.
  The Thermal45-USB firmware does this from version 2.26 (opening its port at 1200 baud restarts it into flash
  mode, see `firmware/README.md`, kept outside git). Boards on 2.24 or older still need BOOT once to get 2.26.
- **After flashing with BOOT held, press RESET** (or replug the board). The chip remembers the BOOT state from
  power-up, so esptool's restart lands in flash mode again and the camera stays offline. Then restart the
  camera client, because it does not reconnect to the ESP by itself.
- Never use **Erase flash only** or **Erase the whole flash first** on the Thermal45 boards: that also wipes
  their settings and the `meridian` data partition, which is in no backup.
- Only one program can use a serial port. Stop a serial monitor or your own script on the Pi that reads the
  ESP, or esptool reports that the port is busy.
- All matching boards get the same firmware. Use the port filter to give different boards different firmware.
- Files: `provisioning/esp_tab.py`, `provisioning/esp_help.py` (help window), `remote/esp_list.yml`,
  `remote/esp_flash.yml`.
- Command line equivalent: `cd remote && ansible-playbook -i ../generated/inventory.ini esp_list.yml --limit pi-01`
- By hand on a Pi (after the app has run once on it): `ls -l /dev/serial/by-id/`, then
  `sudo PYTHONPATH=/opt/pimanager/esptool/lib python3 -m esptool --port /dev/ttyUSB0 chip_id`.

## 16. RGB camera page

The camera client on the Pis (`rpi_client.py`) reads `~/camera_config.json` when it starts. The libcamera
controls of the RGB camera (RPi NoIR) are under `cameras.rpi_noir.controls`. The **RGB camera** page changes
them without editing JSON by hand. It has two modes:

- **Fixed** (the setting on all Pis since 18 Dec 2026): auto exposure and auto white balance are off, and every
  camera uses the same exposure time, gain and colour gains:
  `{"AeEnable": false, "ExposureTime": 40000, "AnalogueGain": 5.0, "AwbEnable": false, "ColourGains": [0.82, 2.0]}`.
  The same surface then looks the same in every camera. With auto exposure, cameras that see more bright floor
  came out up to 3x darker than cameras that see more curtain, and a person filling the frame changed it again.
  The brightness no longer follows the light, so set it again when the lamps change.
- **Auto**: every camera measures the light itself; `ExposureValue` (EV) shifts the brightness it aims for.
  EV does nothing while auto exposure is off.

1. **Current settings on the Pis**: **Read from the selected Pis** shows per Pi the mode and exposure, the white
   balance, any other camera controls in the file, and which camera client service is running. When all Pis
   have the same settings, the page is set to them.
2. **Exposure**: pick the mode, then the brightness with the slider or the number box, in steps of 0.1. Each
   step of 1.0 halves (-1) or doubles (+1) the brightness.
   - Fixed: from -4 to +1 stops. 0 = 40 ms x gain 5.0. The exposure time stays at 40 ms (the camera runs at
     47 ms a frame, and a longer time blurs people who move) and only the gain changes, from 1.0 at -2.3 to 10.0
     at +1. Darker than -2.3 shortens the time. The line under the slider shows the time and gain. Lower it when
     shoulders, chest or other skin come out white. The white balance boxes set the red and blue colour gains
     (default 0.82 / 2.0, the median of what auto white balance chose).
   - Auto: EV from -4 to +4.
3. **Save**: shows the exact block that is written, and which controls of the other mode are removed.
   **Save and send to the selected Pis** runs `remote/camera_settings.yml`, which on every Pi:
   - checks the values (EV -8..8, exposure time 100..100000 us, gain 1..16, colour gains 0.1..8, true/false for
     `AeEnable`/`AwbEnable`).
   - sets these controls and removes the ones of the other mode. The rest of the file and other controls stay
     as they are, in the same order. The old file is kept next to it as `camera_config.json.<number>.<date>@<time>~`.
   - restarts the camera client (`rpi-camera-client`, or `rpi_client` on some Pis) so it loads the new values.
     This stops a capture or livestream for a few seconds. Only a client that is running is restarted, so
     nothing starts a second client.
   - waits until the client logs that the camera took the values (`vaste controls uit config`). The Pi fails in
     the Activity page when the camera refused them or did not confirm them within 40 seconds.

   A Pi that already has these values is left alone: nothing is written and nothing is restarted.

- Files: `provisioning/camera_page.py`, `provisioning/camera_settings.py` (reading, and the stops to
  time/gain conversion), `remote/camera_settings.yml`.
- Command line equivalent (fixed, 1 stop darker):
  `cd remote && ansible-playbook -i ../generated/inventory.ini camera_settings.yml --limit pi-01 -e '{"rpi_controls": {"AeEnable": false, "ExposureTime": 40000, "AnalogueGain": 2.5, "AwbEnable": false, "ColourGains": [0.82, 2.0]}, "rpi_remove_controls": ["ExposureValue"]}'`
- Undo: set the old values with the page, or copy the dated backup back over `camera_config.json` and restart
  the camera client. The settings from before the fixed exposure are in `~/camera_config.json.bak-before-fixed-exposure`.

## 17. Possible next implementation steps if I got time

- Add a dry-run mode and preflight validation for every target before an Ansible run.
- Add per-device progress bars for flashing and Ansible runs.
- Implement the `git_repositories` and `services` parts of the profile once you know what the Pis run.
- Make the health logger settings (watched process, USB devices) configurable from the profile instead of
  editing the script.
- Add parallel USB flashing only after testing hub/controller bandwidth and drive stability.
- Add proper mDNS discovery and router/DHCP lease integration (the current discovery uses Windows name lookups,
  a port 22 scan and the ARP table).