"""Exercise login settings with synthetic filesystem paths and registry values."""

from contextlib import nullcontext
import os
from pathlib import Path
import plistlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import desktop_login


class DesktopLoginTest(unittest.TestCase):
    def test_macos_launch_agent_round_trip(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(sys, "platform", "darwin"),
            patch.object(sys, "executable", str(Path(temporary) / "MacOS" / "SlicerService")),
            patch.object(sys, "frozen", True, create=True),
            patch.object(Path, "home", return_value=Path(temporary)),
        ):
            executable = Path(temporary) / "MacOS" / "Mobile Slicer Helper"
            executable.parent.mkdir()
            executable.touch()
            agents = Path(temporary) / "Library" / "LaunchAgents"
            target = agents / f"{desktop_login.LABEL}.plist"
            self.assertFalse(desktop_login.enabled())
            desktop_login.configure(True)
            self.assertTrue(desktop_login.enabled())
            self.assertEqual(plistlib.loads(target.read_bytes()), {
                "Label": desktop_login.LABEL, "RunAtLoad": True,
                "ProgramArguments": [str(executable), "--background"],
            })
            other = agents / "other-app.fixture"
            other.write_text("unrelated", encoding="utf-8")
            desktop_login.configure(True)
            self.assertCountEqual(agents.iterdir(), (target, other))
            desktop_login.configure(False)
            desktop_login.configure(False)
            self.assertFalse(desktop_login.enabled())
            self.assertEqual(other.read_text(encoding="utf-8"), "unrelated")

    def test_linux_desktop_file_round_trip(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"XDG_CONFIG_HOME": temporary}),
            patch.object(sys, "platform", "linux"),
            patch.object(sys, "executable", str(Path(temporary) / "Mobile Slicer % Portable" / "SlicerService")),
            patch.object(sys, "frozen", True, create=True),
        ):
            executable = Path(temporary) / "Mobile Slicer % Portable" / "Mobile Slicer Helper"
            executable.parent.mkdir()
            executable.touch()
            directory = Path(temporary) / "autostart"
            target = directory / f"{desktop_login.LABEL}.desktop"
            self.assertFalse(desktop_login.enabled())
            desktop_login.configure(True)
            self.assertTrue(desktop_login.enabled())
            self.assertEqual(target.read_text(encoding="utf-8").splitlines(), [
                "[Desktop Entry]", "Type=Application", "Name=Mobile Slicer Helper",
                f'Exec="{str(executable).replace("%", "%%")}" --background',
            ])
            self.assertEqual(list(directory.iterdir()), [target])
            desktop_login.configure(False)
            self.assertFalse(desktop_login.enabled())

    def test_windows_uses_only_its_own_current_user_value(self):
        values = {"OtherApp": r"C:\other.exe"}

        def open_key(user, key, *_):
            self.assertEqual((user, key), ("fixture-current-user", desktop_login.RUN))
            return nullcontext(values)

        def get_value(key, name):
            if name not in key:
                raise FileNotFoundError(name)
            return key[name], "REG_SZ"

        def set_value(key, name, reserved, value_type, value):
            self.assertEqual((reserved, value_type), (0, "REG_SZ"))
            key[name] = value

        def delete_value(key, name):
            if name not in key:
                raise FileNotFoundError(name)
            del key[name]

        registry = SimpleNamespace(
            HKEY_CURRENT_USER="fixture-current-user", KEY_SET_VALUE=2, REG_SZ="REG_SZ",
            OpenKey=open_key, CreateKeyEx=open_key, QueryValueEx=get_value, SetValueEx=set_value,
            DeleteValue=delete_value,
        )
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(sys.modules, {"winreg": registry}),
            patch.object(sys, "platform", "win32"),
            patch.object(sys, "executable", str(Path(temporary) / "SlicerService.exe")),
            patch.object(sys, "frozen", True, create=True),
        ):
            executable = Path(temporary) / "Mobile Slicer Helper.exe"
            executable.touch()
            self.assertFalse(desktop_login.enabled())
            desktop_login.configure(True)
            self.assertTrue(desktop_login.enabled())
            self.assertEqual(values[desktop_login.LABEL], f'"{executable}" --background')
            desktop_login.configure(False)
            desktop_login.configure(False)
            self.assertFalse(desktop_login.enabled())
            self.assertEqual(values, {"OtherApp": r"C:\other.exe"})

    def test_development_build_cannot_change_login(self):
        with patch.object(sys, "frozen", False, create=True), patch.object(desktop_login, "_file") as path:
            with self.assertRaises(RuntimeError):
                desktop_login.configure(True)
            path.assert_not_called()

    def test_missing_public_executable_cannot_enable_login(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(sys, "executable", str(Path(temporary) / "SlicerService")),
            patch.object(sys, "frozen", True, create=True),
            patch.object(desktop_login, "_file") as path,
        ):
            self.assertFalse(desktop_login.available())
            with self.assertRaises(RuntimeError):
                desktop_login.configure(True)
            path.assert_not_called()


if __name__ == "__main__":
    unittest.main()
