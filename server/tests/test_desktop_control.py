"""Verify framing, restricted commands and private handles on the local control pipe."""

from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop_control import Control, MAX_LINE_BYTES, TEST_ADDRESS, TEST_PEER, serve
from protocol import decode_json, encode_json

PAIRING = "a" * 64
DEVICE = "b" * 64


def fixture(*, requests=None, devices=None):
    pairings = Mock()
    pairings.requests.return_value = [] if requests is None else requests
    pairings.paired.return_value = [] if devices is None else devices
    return SimpleNamespace(
        name="Ordinateur de Léa", discovery=None, pairings=pairings,
        progress=lambda: None, pairing_uri=lambda address: f"mobileslicer://pair?host={address}",
    )


class ControlTest(unittest.TestCase):
    def test_snapshot_stays_private_and_handles_are_stable(self):
        runtime = fixture(requests=[(PAIRING, "012345", "192.168.10.2")], devices=[
            (DEVICE, SimpleNamespace(address="192.168.10.3", paired_at=0)),
        ])
        runtime.progress = lambda: 0.7
        runtime.discovery = SimpleNamespace(advertised=True, addresses=("192.168.10.1",))
        control = Control(runtime)
        with patch("desktop_login.available", return_value=True), patch("desktop_login.enabled", return_value=True):
            status = control.snapshot(None)
            self.assertEqual(status, control.snapshot(None))
        self.assertEqual(status.keys(), {"name", "advertised", "progress", "endpoints", "requests", "devices",
                                         "login", "login_available", "error"})
        self.assertEqual(status["name"], "Ordinateur de Léa")
        self.assertEqual((status["advertised"], status["progress"], status["login"]), (True, 70, True))
        self.assertEqual(status["endpoints"], [{"address": "192.168.10.1", "uri":
                                                 "mobileslicer://pair?host=192.168.10.1"}])
        self.assertEqual(status["requests"][0]["code"], "012345")
        self.assertTrue(status["devices"][0]["paired_at"])
        self.assertNotIn(PAIRING.encode(), encode_json(status))
        self.assertNotIn(DEVICE.encode(), encode_json(status))
        self.assertIsNone(control.apply({"op": "approve", "id": status["requests"][0]["id"]}))
        runtime.pairings.decide.assert_called_once_with(PAIRING, True)
        runtime.pairings.poll.assert_not_called()
        self.assertIsNone(control.apply({"op": "revoke", "id": status["devices"][0]["id"]}))
        runtime.pairings.revoke.assert_called_once_with(DEVICE)
        runtime.pairings.revoke.side_effect = OSError("Fixture save failure")
        self.assertEqual(control.apply({"op": "revoke", "id": status["devices"][0]["id"]}), "save")
        runtime.pairings.requests.return_value = []
        control.snapshot(None)
        self.assertIsNone(control.apply({"op": "deny", "id": status["requests"][0]["id"]}))
        runtime.pairings.decide.assert_called_once_with(PAIRING, True)

    def test_synthetic_mode_requires_approval_and_never_touches_login(self):
        runtime = fixture(requests=[(PAIRING, "012345", TEST_PEER)])
        with (
            patch("desktop_login.configure") as configure,
            patch("desktop_login.enabled") as enabled,
            patch("desktop_login.available") as available,
        ):
            control = Control(runtime, synthetic=True)
            runtime.pairings.start.assert_called_once_with(TEST_PEER)
            status = control.snapshot(None)
            self.assertFalse(status["advertised"])
            self.assertFalse(status["login_available"])
            self.assertEqual(status["endpoints"][0]["address"], TEST_ADDRESS)
            runtime.pairings.poll.assert_not_called()
            self.assertEqual(control.apply({"op": "login", "enabled": True}), "login")
            configure.assert_not_called()
            enabled.assert_not_called()
            available.assert_not_called()
            self.assertIsNone(control.apply({"op": "approve", "id": status["requests"][0]["id"]}))
            runtime.pairings.poll.assert_called_once_with(PAIRING)

    def test_status_flushes_one_reply_and_stop_or_eof_is_silent(self):
        expected = {"name": "Ordinateur de Léa", "advertised": False, "progress": None, "endpoints": [],
                    "requests": [], "devices": [], "login": False, "login_available": False, "error": None}
        with patch("desktop_login.available", return_value=False):
            for commands, count in ((b"", 0), (b'{"op":"stop"}\n', 0),
                                    (b'{"op":"status"}\n{"op":"status"}\n', 2),
                                    (b'{"op":"status"}\n{"op":"stop"}\n{"op":"status"}\n', 1)):
                with self.subTest(count=count):
                    output = BytesIO()
                    self.assertEqual(serve(fixture(), BytesIO(commands), output), 0)
                    self.assertEqual([decode_json(line) for line in output.getvalue().splitlines()], [expected] * count)

    def test_unrecognized_or_invalid_lines_fail_closed(self):
        invalid = [
            b'[]\n', b'{"op":[]}\n', b'{"op":"unknown"}\n', b'{"op":"status","op":"status"}\n',
            b'{"op":"approve","id":"not-a-handle"}\n', b'{"op":"login","enabled":1}\n',
            b'{"op":"login","enabled":true,"path":"/untrusted"}\n', b'{"op":"status","id":"\xff"}\n',
            b'{"op":"status"}', b' ' * MAX_LINE_BYTES + b'{"op":"status"}\n',
        ]
        for command in invalid:
            with self.subTest(length=len(command)):
                runtime = fixture()
                output = BytesIO()
                self.assertEqual(serve(runtime, BytesIO(command + b'{"op":"status"}\n'), output), 1)
                self.assertEqual(output.getvalue(), b"")
                self.assertEqual(runtime.pairings.mock_calls, [])
        self.assertEqual(serve(fixture(), BytesIO(b'{"op":"status"}'), BytesIO()), 1)


if __name__ == "__main__":
    unittest.main()
