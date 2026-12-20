"""Per-user opt-in. The packaged helper never edits machine-wide startup items."""
from pathlib import Path
import os
import plistlib
import subprocess
import sys
import tempfile

LABEL = "de.appcreation.mobileslicer.helper"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _public_executable():
    name = "Mobile Slicer Helper.exe" if sys.platform == "win32" else "Mobile Slicer Helper"
    return Path(sys.executable).absolute().with_name(name)


def available():
    if not getattr(sys, "frozen", False):
        return False
    executable = _public_executable()
    return executable.is_file() and not executable.is_symlink()


def _file():
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / (LABEL + ".desktop")


def enabled():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                return winreg.QueryValueEx(key, LABEL)[0] == _command()
        except FileNotFoundError:
            return False
    return _file().is_file()


def _command():
    return subprocess.list2cmdline([str(_public_executable()), "--background"])


def configure(enabled: bool):
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Start at login is available in installed builds only.")
    if enabled and not available():
        raise RuntimeError("The installed helper executable could not be found.")
    if sys.platform == "win32":
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, LABEL, 0, winreg.REG_SZ, _command())
            else:
                try:
                    winreg.DeleteValue(key, LABEL)
                except FileNotFoundError:
                    pass
        return
    target = _file()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    if sys.platform == "darwin":
        content = plistlib.dumps(dict(Label=LABEL, RunAtLoad=True,
                                      ProgramArguments=[str(_public_executable()), "--background"]))
    else:
        path = str(_public_executable())
        if any(c in path for c in '\r\n"\\$' + chr(96)):
            raise ValueError("Unsupported executable path")
        content = ('[Desktop Entry]\nType=Application\nName=Mobile Slicer Helper\n'
                   'Exec="' + path.replace('%', '%%') + '" --background\n').encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        handle.write(content)
    try:
        os.replace(handle.name, target)
    finally:
        Path(handle.name).unlink(missing_ok=True)
