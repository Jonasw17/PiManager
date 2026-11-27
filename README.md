# Raspberry Pi Provisioning Manager (starter)

A Windows desktop starter app for provisioning six Raspberry Pi 4 devices.
It supports USB image writing and remote configuration over Ethernet.

## Important scope and safety notes

- This is a starter implementation, not a validated production flasher.
- Flashing permanently erases the selected physical disk.
- The app only lists Windows disks whose BusType is USB and blocks disks Windows marks as system/boot.
- **Always verify the displayed disk number, model and capacity before flashing.**
- Use a dedicated powered USB 3 hub. Start by testing one spare USB drive and one Pi.
- The CLI command uses Windows physical-drive notation (`\\.\PhysicalDriveN`). Confirm this works with your installed Raspberry Pi Imager build before a six-drive batch.
- The starter expects a current Raspberry Pi OS Lite Trixie image that supports Raspberry Pi Imager 2.x cloud-init customisation. Imager's CLI documents `--cloudinit-userdata`.
- Use Raspberry Pi Imager 2.x. Older Imager releases do not understand the newer `cloudinit-rpi` customisation format used by current Trixie images.
- The app currently flashes selected drives sequentially for safer initial testing. Parallel flashing can be added after the hub is tested.

## 1. Install prerequisites

1. Install Python 3.11+ on Windows.
2. Install Raspberry Pi Imager 2.x: https://www.raspberrypi.com/software/
3. Install WSL2 Ubuntu from an elevated PowerShell:
   `wsl --install -d Ubuntu`
4. In Ubuntu:
   `sudo apt update && sudo apt install ansible openssh-client -y`

## 2. Prepare SSH keys

Inside WSL Ubuntu:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/pi_manager
cat ~/.ssh/pi_manager.pub
```

Copy the **public** key line into the app's SSH public key field.
Keep `~/.ssh/pi_manager` private. Do not share it or commit it to Git.

## 3. Install and run the app

From PowerShell in this folder:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python main.py
```

No third-party Python packages are required by the current GUI.

If Windows cannot find `rpi-imager.exe`, add its full executable path to PATH or adapt `find_imager()` in `provisioning/flasher.py`.

## 4. Flashing workflow

1. Download a current **Raspberry Pi OS Lite (64-bit)** image for Raspberry Pi 4.
2. Connect one test USB drive.
3. Start the app and refresh USB drives.
4. Assign the drive to `pi-01`.
5. Select the local image file and paste the WSL public SSH key.
6. Select the drive and choose **Flash selected**.
7. Review the physical disk number/model/capacity and type `ERASE`.
8. Boot the Pi with Ethernet connected.
9. Repeat for the other five drives.

The cloud-init file sets each hostname (`pi-01` through `pi-06`), creates the same Linux user, installs a common baseline and adds your SSH public key. Password SSH login is disabled.

If your chosen image does not apply the supplied cloud-init user-data, stop and use Raspberry Pi Imager's GUI customisation for the initial account/SSH setup, then use the app's Ansible workflow. Do not assume first-boot configuration succeeded until SSH access is verified.

**Eject:** after flashing, select the drives and click **Eject selected**. The app flushes cached writes and asks
Windows to eject each drive, the same request as the tray icon. When it says "Safe to unplug" the drive can be
removed. If something still uses the drive, the message names the program. Windows system/boot disks are refused.

## 5. Ethernet and remote configuration

For reliable management, create DHCP reservations in your router for the six Pis. This keeps addresses stable without hardcoding static addresses on the Pis.

Edit `remote/inventory.ini` with the actual reserved IP addresses. The sample `192.168.1.x` addresses are placeholders.

The app's remote tab calls Ansible inside WSL. The project directory must be accessible from WSL under `/mnt/<drive>/...`.

Test SSH manually from WSL first:

```bash
ssh -i ~/.ssh/pi_manager pi@<PI_IP>
```

Then test Ansible:

```bash
cd remote
ansible all -i inventory.ini -m ping
```

Run the playbook:

```bash
ansible-playbook -i inventory.ini site.yml --forks 6
```

## 6. Suggested next development steps

- Add proper device discovery (mDNS and router/DHCP lease integration).
- Add a live GUI log panel and per-device progress bars.
- Add profile-driven package/repository/service deployment.
- Add a dry-run mode and preflight validation for every target.
- Add per-device SSH reachability checks before running Ansible.
- Add parallel USB flashing only after testing hub/controller bandwidth and drive stability.

## Troubleshooting

- **No USB disks listed:** run PowerShell as Administrator and check `Get-Disk`.
- **Imager access denied:** close Explorer windows using the drive, run the app as Administrator, and retry.
- **WSL cannot find Ansible:** open Ubuntu and install it with `sudo apt install ansible`.
- **SSH fails:** confirm Ethernet link, DHCP lease, hostname/IP, SSH key and that first-boot setup completed.

## 7. Files and packages tab

- **Send a file or folder** to every ticked Pi (default destination `~/projects/`). Uses Ansible `copy`
  through WSL, so no extra tools are needed. Existing files with the same name are overwritten.
- **Remove a file or folder** from every ticked Pi. Limited to the Pi user's home folder, `~/.ssh` is
  protected, and you must type DELETE to confirm. Uses `remote/remove.yml`.
- **Look at folders** lists the folders inside a path on every ticked Pi (default `~/`, with sizes, optional
  hidden folders). It is read only. Double-click a folder to copy its path into the delete field.
- **Package lists** live in `config/profile.yaml` (`packages` and `remove_packages`). Edit them on the tab,
  or use **Quick add** to add one or more packages and install them at once.
- Applying the lists only installs what is missing and removes what is listed for removal. Nothing that is
  already installed is reinstalled and no system upgrade is run (that stays in the full baseline run on the
  Remote configuration tab).
- New files: `provisioning/profile.py`, `provisioning/remote.py`, `provisioning/tools_tab.py`,
  `remote/packages.yml`, `remote/transfer.yml`. Changed: `main.py`, `provisioning/cloudinit.py`, `remote/site.yml`.
- Command line equivalent: `cd remote && ansible-playbook -i ../generated/inventory.ini packages.yml -e @../config/profile.yaml`

## 8. Appearance

The header has a Dark mode / Light mode button. The first start follows the Windows app theme, and
your choice is remembered in `config/ui.json`. Colours and styles live in `provisioning/theme.py`.

## 9. Running without PyCharm

Double-click `run.bat`. It asks for Administrator rights (UAC) and opens only the app window, no console.
If something fails at start, an error dialog appears and the details go to `logs/crash.log`.
The window resizes freely: tabs scroll when it is small, the lists grow when it is large, and the divider
above the activity log can be dragged.

## 10. Settings tab and Help tab

- The Settings tab is grouped into sections. Each Pi has its own IP field, labelled with its hostname, and
  each field shows ok, invalid or duplicate. The values are still saved as one comma separated `PI_IPS`
  line in `.env`. Saving is blocked when only some of the Pis have an address. **Fill from Find IPs**
  copies the addresses found on the SSH test tab.
- The **Help and setup** tab is the first-use guide (WSL, Ansible, SSH key, flashing, finding the Pis) with
  copy buttons for the commands. **Run setup check** tests administrator rights, Imager, WSL, Ansible,
  the SSH client and key, and whether WSL can see the project folder. The tab opens by itself the first
  time the app creates a `.env`.
- New files: `provisioning/ip_fields.py`, `provisioning/help_tab.py`, `provisioning/folders.py`.
  Changed: `main.py`, `provisioning/config.py`, `provisioning/theme.py`, `provisioning/tools_tab.py`.

## 11. Adding a running Pi and monitoring

- **Add existing Pi...** (SSH test tab) connects to a Pi that already works, shows its hostname, model and
  addresses and adds it to `PI_COUNT`, `PI_HOSTNAMES` and `PI_IPS`. If the app's key is not on that Pi, enter the
  password once: the key is installed through `sshpass` in WSL (`sudo apt install sshpass -y`). The password is
  passed through stdin only and is never stored or logged. It warns when the key, passwordless sudo or the user
  name do not match what Ansible needs.
- The Add existing Pi dialog accepts an IP address or a name (`name`, `name.local`, `name.mshome.net`). **Find Pis on
  the network** scans the /24 networks of this PC for devices with port 22 open and marks Raspberry Pi hardware
  addresses. **Diagnose connection** shows the addresses of the PC's adapters and any Raspberry Pi hardware that
  answers on the cable (also with only an IPv6 link-local address), and says what to fix. A Pi that only has an IPv6 link-local address (`fe80::...%12`) cannot be reached from WSL. For that case the
  app uses Windows' own `ssh.exe` (password through SSH_ASKPASS in that one process, never on a command line or
  on disk), reads the Pi's details, can install the key, and **Switch Pi to DHCP** sets the wired connection to
  automatic so it gets a 192.168.137.x address. Needs the Windows OpenSSH Client. New files:
  `provisioning/netscan.py`, `provisioning/winssh.py`.
- **Monitoring** tab: RAM, CPU temperature, core voltage and the Pi's own power status (under-voltage,
  throttling) per Pi. Start logging writes one CSV per Pi to `logs/metrics/<hostname>.csv` (files over 5 MB are
  rolled to `<hostname>.old.csv`). The Pi 4 has no sensor for the 5 V input, so the core voltage and the
  under-voltage flag are the available power indicators.
- New files: `provisioning/adopt.py`, `provisioning/adopt_dialog.py`, `provisioning/metrics.py`,
  `provisioning/monitor_tab.py`.

