"""Exercise the desktop pairing and HTTPS transport with synthetic state."""

from contextlib import closing
import gzip
from http.client import HTTPSConnection
import importlib.util
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if not all(importlib.util.find_spec(package) for package in ("cryptography", "zeroconf", "psutil")):
    raise unittest.SkipTest("Desktop helper dependencies are optional in the Docker service environment.")

from desktop import Payload, qr_uri, running
from desktop_pairing import MAX_STARTS_PER_ADDRESS, PAIR_LIFETIME, Pairings, confirmation_code, state_lease
from protocol import RequestError
from test_service import framed


class PairingTest(unittest.TestCase):
    def test_code_and_qr(self):
        fingerprint = "0" * 64
        self.assertEqual(confirmation_code(fingerprint, "1" * 64), "787906")
        uri = urlsplit(qr_uri("192.168.10.2", 9174, fingerprint, "Ordinateur de Léa"))
        self.assertEqual((uri.scheme, uri.netloc, uri.path), ("mobileslicer", "pair", ""))
        self.assertEqual(parse_qs(uri.query), {
            "host": ["192.168.10.2"], "port": ["9174"], "fp": [fingerprint], "name": ["Ordinateur de Léa"],
        })

    def test_expiry_rate_limit_and_exclusive_state(self):
        now = [0]
        with tempfile.TemporaryDirectory() as temporary, state_lease(Path(temporary)):
            with self.assertRaises(RuntimeError), state_lease(Path(temporary)):
                self.fail("The helper state lock must prevent concurrent writers.")
            pairing = Pairings(Path(temporary) / "devices.json", "0" * 64, clock=lambda: now[0])
            address = "192.168.10.2"
            identifiers = [pairing.start(address) for _ in range(MAX_STARTS_PER_ADDRESS)]
            with self.assertRaises(RequestError) as error:
                pairing.start(address)
            self.assertEqual(error.exception.status, 429)
            pairing.decide(identifiers[0], True)
            now[0] += PAIR_LIFETIME
            self.assertEqual(pairing.requests(), [])
            with self.assertRaises(RequestError) as error:
                pairing.poll(identifiers[0])
            self.assertEqual(error.exception.status, 403)
            self.assertIsNone(pairing.poll(pairing.start(address)))

    def test_device_grants_are_tied_to_the_tls_identity(self):
        with tempfile.TemporaryDirectory() as temporary, state_lease(Path(temporary)):
            path = Path(temporary) / "devices.json"
            pairing = Pairings(path, "0" * 64)
            identifier = pairing.start("192.168.10.2")
            pairing.decide(identifier, True)
            token = pairing.poll(identifier)
            self.assertTrue(Pairings(path, "0" * 64).authorized(token))
            self.assertFalse(Pairings(path, "1" * 64).authorized(token))
            self.assertFalse(Pairings(path, "0" * 64).authorized(token))


@unittest.skipUnless(os.name != "nt" and shutil.which("cc"), "The POSIX engine fixture needs a C compiler.")
class DesktopTransportTest(unittest.TestCase):
    def test_persistent_identity_approved_job_and_revocation(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            engine = path / "engine"
            engine.mkdir()
            (engine / "resources").mkdir()
            (engine / "font.ttf").touch()
            source = gzip.compress(b"Desktop source archive fixture")
            (path / "slicer-source.tar.gz").write_bytes(source)
            assets = path / "slicer-assets"
            assets.mkdir()
            for name in ("p1s.json", "catalog.json", "sources.json"):
                (assets / name).write_bytes(b"{}")
            library = engine / ("libplate_bambu.dylib" if sys.platform == "darwin" else "libplate_bambu.so")
            subprocess.run(["cc", "-shared", "-fPIC", "-o", library, Path(__file__).with_name("engine_fixture.c")],
                           check=True)
            payload = Payload(path)
            state = path / "state"

            def request(runtime, method, endpoint, expected, *, token=None, body=None):
                context = ssl.create_default_context(cadata=runtime.certificate.decode("ascii"))
                with closing(HTTPSConnection("127.0.0.1", runtime.port, context=context, timeout=5)) as connection:
                    headers = {"Authorization": f"Bearer {token}"} if token else {}
                    if body is not None:
                        headers["Content-Type"] = "application/octet-stream"
                    connection.request(method, endpoint, body=body, headers=headers)
                    with connection.getresponse() as response:
                        self.assertEqual(response.status, expected)
                        data = response.read()
                        if response.getheader("Content-Type") == "application/json":
                            return json.loads(data)
                        return data

            with (
                patch("socket.getfqdn", side_effect=AssertionError("Desktop bind must not reverse-resolve the address")),
                running(payload, state, 0, loopback_only=True) as runtime,
            ):
                fingerprint = runtime.fingerprint
                self.assertEqual(runtime.server.server_name, "127.0.0.1")
                request(runtime, "GET", "/v1/health", 401)
                self.assertEqual(request(runtime, "GET", "/v1/source", 200), source)
                request(runtime, "POST", "/v1/pair/start", 400, body=b"unexpected")
                request(runtime, "GET", "/v1/pair/status", 403)
                denied = request(runtime, "POST", "/v1/pair/start", 200)["id"]
                runtime.pairings.decide(denied, False)
                request(runtime, "GET", "/v1/pair/status", 403, token=denied)
                identifier = request(runtime, "POST", "/v1/pair/start", 200)["id"]
                self.assertRegex(identifier, r"^[0-9a-f]{64}$")
                self.assertEqual(request(runtime, "GET", "/v1/pair/status", 202, token=identifier), {"state": "pending"})
                self.assertEqual(runtime.pairings.requests(), [(identifier, confirmation_code(fingerprint, identifier),
                                                               "127.0.0.1")])
                runtime.pairings.decide(identifier, True)
                token = request(runtime, "GET", "/v1/pair/status", 200, token=identifier)["token"]
                self.assertRegex(token, r"^[0-9a-f]{64}$")
                request(runtime, "GET", "/v1/pair/status", 403, token=identifier)
                request(runtime, "GET", "/v1/health", 401, token=identifier)
                self.assertNotIn(token.encode(), (state / "devices.json").read_bytes())
                self.assertEqual(request(runtime, "GET", "/v1/health", 200, token=token)["protocol"], 1)
                job = request(runtime, "POST", "/v1/jobs", 202, token=token,
                              body=framed({"operation": "geometry", "action": "cube"}))["id"]
                deadline = time.monotonic() + 10
                endpoint = f"/v1/jobs/{job}"
                while True:
                    result = request(runtime, "GET", endpoint, 200, token=token)
                    if result["state"] != "running" or time.monotonic() >= deadline:
                        break
                    time.sleep(.05)
                self.assertEqual(result["state"], "done", result)
                self.assertEqual(request(runtime, "GET", endpoint + "/files/f0.stl", 200, token=token), b"mesh")
                request(runtime, "DELETE", endpoint, 204, token=token)

            with running(payload, state, 0, loopback_only=True) as runtime:
                self.assertEqual(runtime.fingerprint, fingerprint)
                request(runtime, "GET", "/v1/health", 200, token=token)
                runtime.pairings.revoke(runtime.pairings.paired()[0][0])
                request(runtime, "GET", "/v1/health", 401, token=token)
            with running(payload, state, 0, loopback_only=True) as runtime:
                request(runtime, "GET", "/v1/health", 401, token=token)


if __name__ == "__main__":
    unittest.main()
