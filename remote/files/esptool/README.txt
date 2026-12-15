esptool for Pis without internet
================================

remote/tasks/esptool.yml copies these wheel files to /opt/pimanager/esptool/ on the Pi and
unpacks them with the Pi's python3. They are pure Python (py3-none-any), so they run on every
Pi OS version and CPU without apt or pip.

  esptool-4.14.0-py3-none-any.whl     Espressif esptool, GPL-2.0-or-later, https://github.com/espressif/esptool
  pyserial-3.5-py2.py3-none-any.whl   pyserial, BSD-3-Clause, https://github.com/pyserial/pyserial
  intelhex-2.3.0-py2.py3-none-any.whl IntelHex, BSD-3-Clause, https://github.com/python-intelhex/intelhex

The wheels contain the unmodified Python source of each project. The write_flash, erase_flash
and chip_id commands need only these three. esptool 5.x needs compiled extra libraries, so
stay on 4.x.

To update: pip wheel --no-deps -w . esptool==<4.x version> pyserial intelhex
and remove the old wheels. The Pis get the new files on the next ESP32 run.
