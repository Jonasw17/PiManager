# PyInstaller spec for the Raspberry Pi Provisioning Manager.
# Build with packaging\build.bat (or: pyinstaller --noconfirm --clean packaging\PiManager.spec).
# Output: dist\PiManager\PiManager.exe plus its _internal folder (a folder build, not one file:
# it starts faster, gets fewer antivirus false alarms and keeps the playbooks on disk for WSL).
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    (os.path.join(ROOT, "remote"), "remote"),                       # playbooks + esptool wheels
    (os.path.join(ROOT, "config", "profile.yaml"), "config"),       # default package list
    (os.path.join(ROOT, "env.example"), "."),
]

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=["tkinter.simpledialog"],
    excludes=["unittest", "pydoc", "test", "lib2to3", "pip", "setuptools"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PiManager",
    console=False,                 # no console window, like pythonw
    icon=os.path.join(SPECPATH, "PiManager.ico") if os.path.isfile(os.path.join(SPECPATH, "PiManager.ico")) else None,
    version=os.path.join(SPECPATH, "version_info.txt"),
    upx=False,                     # UPX-packed exes are flagged by antivirus more often
)

coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="PiManager")
