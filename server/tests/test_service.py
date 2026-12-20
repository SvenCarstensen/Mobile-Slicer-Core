"""Loopback HTTP tests using a compiled fixture with the production C ABI."""

import gzip
import http.client
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import protocol
from service import Jobs, SlicerHTTPServer, configured_token

TOKEN = "fixture-test-token-abcdefghijklmnopqrstuvwxyz_123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BINARY = {**AUTH, "Content-Type": "application/octet-stream"}


def framed(request, files=None):
    files = {} if files is None else files
    metadata = json.dumps({
        "request": request,
        "files": [{"name": name, "size": len(data)} for name, data in files.items()],
    }).encode()
    return struct.pack(">I", len(metadata)) + metadata + b"".join(files.values())


def model_zip(name="3D/3dmodel.model", content=b"<model/>"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(name, content)
    return stream.getvalue()


class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.fixture.cleanup)
        cls.root = Path(cls.fixture.name)
        cls.library = cls.root / "engine-fixture.so"
        source = Path(__file__).with_name("engine_fixture.c")
        subprocess.run(["cc", "-shared", "-fPIC", "-o", cls.library, source], check=True)

    def setUp(self):
        with patch.dict(os.environ, {"MOBILE_SLICER_TOKEN": TOKEN, "MOBILE_SLICER_TOKEN_FILE": "/fixture"}):
            self.jobs = Jobs(self.library, timeout=1.6, retention=1.4)
        self.addCleanup(self.jobs.close)
        self.source = self.root / "source.tar.gz"
        self.source.write_bytes(gzip.compress(b"source fixture"))
        assets = self.root / "assets"
        assets.mkdir(exist_ok=True)
        for name in ("catalog.json", "sources.json", "presets-test.json", "test-printer.json", "orca_de.json"):
            (assets / name).write_bytes(b'{ "a": 1 }\n')
        symlink = assets / "link.json"
        if not symlink.is_symlink():
            symlink.symlink_to(assets / "catalog.json")
        self.server = SlicerHTTPServer(("127.0.0.1", 0), self.jobs, TOKEN, self.source, assets)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .03})
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request(method, path, body, AUTH if headers is None else headers)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def status(self, identifier):
        status, body, _ = self.request("GET", f"/v1/jobs/{identifier}")
        return status, json.loads(body)

    def submit(self, request, files=None):
        status, body, _ = self.request("POST", "/v1/jobs", framed(request, files), BINARY)
        self.assertEqual(status, 202, body)
        identifier = json.loads(body)["id"]
        self.assertRegex(identifier, r"^[a-f0-9]{32}$")
        return identifier

    def wait(self, identifier, *, progress=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            status, state = self.status(identifier)
            self.assertEqual(status, 200, state)
            if state["state"] != "running":
                return state
            if progress is not None:
                progress.append(state["progress"])
            time.sleep(.025)
        self.fail("Job did not reach a terminal state")

    def remove(self, identifier):
        self.assertEqual(self.request("DELETE", f"/v1/jobs/{identifier}")[0], 204)
        self.assertEqual(self.status(identifier)[0], 404)
        self.assertFalse((self.jobs.root / identifier).exists())

    def test_auth_health_and_source(self):
        for path in ("/v1/health", "/v1/jobs", "/admin", "/v1/source?query", "//v1/source"):
            self.assertEqual(self.request("GET", path, headers={})[0], 401)
        self.assertEqual(self.request("GET", "/v1/health", headers={"Authorization": "Bearer bad"})[0], 401)
        status, body, _ = self.request("GET", "/v1/health")
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertEqual(health["protocol"], 1)
        self.assertIn("layer_events", health["features"])
        self.assertIn("dense_facet_paint", health["features"])
        self.assertTrue(health["engine"].startswith("OrcaSlicer 2.5.4 "))
        status, body, headers = self.request("GET", "/v1/source", headers={})
        self.assertEqual((status, gzip.decompress(body)), (200, b"source fixture"))
        self.assertEqual(headers["Content-Length"], str(len(body)))
        self.source.unlink()
        self.assertEqual(self.request("GET", "/v1/source", headers={})[0], 404)

    def test_assets_authenticated_and_constrained_to_json_files(self):
        for name in ("catalog.json", "sources.json", "presets-test.json", "test-printer.json", "orca_de.json"):
            url = f"/v1/assets/{name}"
            self.assertEqual(self.request("GET", url, headers={})[0], 401)
            status, body, headers = self.request("GET", url)
            self.assertEqual((status, body), (200, b'{ "a": 1 }\n'))
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertEqual(headers["Content-Length"], str(len(body)))
        for name in ("link.json", "absent.json", "../catalog.json", "%2e%2e/catalog.json",
                     "catalog.json?name=2", "presets-test.json/extra", "source.tar.gz", ""):
            with self.subTest(name=name):
                self.assertEqual(self.request("GET", f"/v1/assets/{name}")[0], 404)

    def test_boolean_and_model_import(self):
        identifier = self.submit(
            {"operation": "geometry", "action": "difference", "path": "f0.stl", "other": "f1.stl"},
            {"f0.stl": b"mesh1", "f1.stl": b"mesh2"},
        )
        result = self.wait(identifier)
        self.assertEqual(result["result"]["objects"][0]["path"], "f0.stl")
        self.assertEqual(result["files"], [{"name": "f0.stl", "size": 4}])
        self.assertEqual(self.request("GET", f"/v1/jobs/{identifier}/files/f0.stl")[0:2], (200, b"mesh"))
        self.assertEqual(self.request("GET", f"/v1/jobs/{identifier}/files/..%2fresponse.json")[0], 404)
        self.remove(identifier)
        identifier = self.submit({"operation": "import", "path": "f0.3mf"}, {"f0.3mf": model_zip()})
        self.assertEqual(self.wait(identifier)["result"]["objects"][0]["path"], "f0.stl")
        self.remove(identifier)

    def test_tablet_project_and_preview(self):
        identifier = self.submit(
            {
                "operation": "project", "profile": "f0.json",
                "objects": [{"path": "f1.stl", "localPath": "f2.stl", "settings": {}}],
                "tablet": {"version": 2, "objects": [{"name": "model", "position": [1, 2, 3]}]},
            },
            {"f0.json": b"{}", "f1.stl": b"world", "f2.stl": b"local"},
        )
        result = self.wait(identifier)
        self.assertEqual(result["result"], {"path": "f0.3mf"})
        self.assertEqual(self.request("GET", f"/v1/jobs/{identifier}/files/f0.3mf")[1], b"project")
        self.remove(identifier)
        identifier = self.submit({"operation": "preview", "path": "f0.gcode"}, {"f0.gcode": b"G28\n"})
        result = self.wait(identifier)
        self.assertEqual(result["result"], {"path": "f0.json", "segments": 0})
        self.assertEqual(self.request("GET", f"/v1/jobs/{identifier}/files/f0.json")[1], b'{"layers":[]}')
        self.remove(identifier)

    def test_slice_progress_package_and_preview(self):
        with patch.dict(os.environ, {"MOBILE_SLICER_TOKEN": TOKEN, "MOBILE_SLICER_TOKEN_FILE": "/fixture"}):
            identifier = self.submit(
                {"operation": "slice", "profile": "f0.json", "vertices": "f1.bin",
                 "options": {"objects": [{"start": 0, "count": 1}]}, "package": True, "preview": True},
                {"f0.json": b"{}", "f1.bin": struct.pack("<9f", 3.25, *([0] * 8))},
            )
            progress = []
            result = self.wait(identifier, progress=progress)
        self.assertEqual(result["result"], {"path": "f0.gcode", "package": "f1.3mf", "preview": "f2.json"})
        self.assertTrue(any(0 < value < 1 for value in progress), progress)
        for filename, body in (("f0.gcode", b"G0 X3.25\n"), ("f1.3mf", b"package"), ("f2.json", b'{"layers":[]}')):
            self.assertEqual(self.request("GET", f"/v1/jobs/{identifier}/files/{filename}")[0:2], (200, body))
        self.assertFalse((self.jobs.root / identifier / "inputs").exists())
        self.remove(identifier)

    def test_active_admission_cancel_timeout_expiry_and_worker_exit_recovery(self):
        slow = {"operation": "geometry", "action": "cylinder"}
        job = self.submit(slow)
        self.assertEqual(self.request("POST", "/v1/jobs", framed(slow), BINARY)[0], 503)
        self.assertEqual(self.status(job)[1]["state"], "running")
        self.remove(job)
        job = self.submit(slow)
        self.assertEqual(self.wait(job), {"state": "failed", "error": "The job timed out."})
        self.assertFalse((self.jobs.root / job).exists())
        deadline = time.monotonic() + 3
        while self.status(job)[0] == 200 and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(self.status(job)[0], 404)
        job = self.submit({"operation": "geometry", "action": "sphere"})
        self.assertEqual(self.wait(job), {"state": "failed", "error": "The native engine worker stopped unexpectedly."})
        self.assertFalse((self.jobs.root / job).exists())
        healthy = self.submit({"operation": "geometry", "action": "cube"})
        self.assertEqual(self.wait(healthy)["state"], "done")
        self.assertEqual(self.request("GET", f"/v1/jobs/{healthy}/files/f0.stl")[:2], (200, b"mesh"))
        self.remove(healthy)
        self.remove(job)

    def test_paths_and_post_processing_are_rejected(self):
        cases = [
            ({"operation": "upload"}, {}),
            ({"operation": "geometry", "action": "cube", "directory": "/invalid"}, {}),
            ({"operation": "preview", "path": "f0.gcode", "output": "/invalid"}, {"f0.gcode": b""}),
            ({"operation": "geometry", "action": "split", "path": "f0.obj"}, {"f0.obj": b""}),
            ({"operation": "orient", "path": "f0.3mf"}, {"f0.3mf": b""}),
            ({"operation": "import", "path": "/invalid.obj"}, {"f0.obj": b""}),
            ({"operation": "import", "path": "f0.obj"}, {"../f0.obj": b""}),
            ({"operation": "project", "objects": [{"path": "f0.stl", "localPath": "/invalid"}],
              "tablet": {}}, {"f0.stl": b""}),
            ({"operation": "capture_preset", "profile": "f0.json",
              "settings": {"post_process": "external-program"}}, {"f0.json": b"{}"}),
            ({"operation": "slice", "profile": "f0.json", "vertices": "f1.bin",
              "options": {"package_path": "/invalid"}}, {"f0.json": b"{}", "f1.bin": bytes(36)}),
            ({"operation": "schema"}, {"f0.json": b"{}"}),
        ]
        for request, files in cases:
            with self.subTest(request=request):
                self.assertEqual(self.request("POST", "/v1/jobs", framed(request, files), BINARY)[0], 400)
        for profile in (b'{"post_process":["external-program"]}', b'{"bed_custom_model":"/invalid.stl"}'):
            identifier = self.submit({"operation": "schema", "profile": "f0.json"}, {"f0.json": profile})
            self.assertEqual(self.wait(identifier)["state"], "failed")
            self.remove(identifier)
        identifier = self.submit(
            {"operation": "import", "path": "f0.3mf"}, {"f0.3mf": model_zip("Metadata/../invalid.stl")},
        )
        self.assertEqual(self.wait(identifier)["state"], "failed")
        self.remove(identifier)
        identifier = self.submit({"operation": "geometry", "action": "text", "text": "invalid-path"})
        self.assertEqual(self.wait(identifier)["error"], "The engine returned an invalid output path.")
        self.remove(identifier)

    def test_wire_limits_and_content_length(self):
        body = framed({"operation": "schema"})
        status, _, _ = self.request("POST", "/v1/jobs", body, AUTH)
        self.assertEqual(status, 415)
        self.assertEqual(self.request("POST", "/v1/jobs", b"\x00\x00\x00\x00", BINARY)[0], 400)
        too_big = {**BINARY, "Content-Length": str(protocol.MAX_REQUEST + 1)}
        self.assertEqual(self.request("POST", "/v1/jobs", b"", too_big)[0], 413)
        metadata_size = struct.pack(">I", protocol.MAX_METADATA + 1)
        self.assertEqual(self.request("POST", "/v1/jobs", metadata_size, BINARY)[0], 413)
        incorrect = body + b"trailing data"
        self.assertEqual(self.request("POST", "/v1/jobs", incorrect, BINARY)[0], 400)
        self.assertEqual(self.request("POST", "/v1/jobs", body, {**BINARY, "Transfer-Encoding": "chunked"})[0], 400)
        self.assertEqual(self.jobs.jobs, {})


class TokenTest(unittest.TestCase):
    def test_configuration_from_environment_or_file(self):
        with patch.dict(os.environ, {"MOBILE_SLICER_TOKEN": TOKEN}, clear=True):
            self.assertEqual(configured_token(), TOKEN)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "token"
            path.write_text(f"  {TOKEN}\n")
            with patch.dict(os.environ, {"MOBILE_SLICER_TOKEN_FILE": str(path)}, clear=True):
                self.assertEqual(configured_token(), TOKEN)
        for value in ("", "short", "?" * 40, "a" * 31 + ".", "a" * 257):
            with patch.dict(os.environ, {"MOBILE_SLICER_TOKEN": value}, clear=True):
                with self.assertRaises(ValueError):
                    configured_token()


if __name__ == "__main__":
    unittest.main()
