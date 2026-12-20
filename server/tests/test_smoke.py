"""Exercise smoke-test fixtures and failure paths without a native engine."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection, HTTPSConnection
from io import BytesIO, StringIO
import json
from pathlib import Path
import secrets
import ssl
import struct
import sys
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smoke_test
from protocol import SLICE_TRIANGLE_BYTES, decode_envelope


class SmokeTest(unittest.TestCase):
    def test_selects_loopback_http_or_verified_https(self):
        for port, expected in ((None, 8080), (8888, 8888)):
            with self.subTest(port=port):
                connect = smoke_test.connection_factory(port, None)
                connection = connect()
                self.assertIs(type(connection), HTTPConnection)
                self.assertEqual((connection.host, connection.port), ("127.0.0.1", expected))

        for origin, address in (("https://slicer.example.org", ("slicer.example.org", 443)),
                                ("https://slicer.example.org:8443/", ("slicer.example.org", 8443)),
                                ("https://[::1]:8443", ("::1", 8443))):
            with self.subTest(origin=origin):
                connect = smoke_test.connection_factory(None, origin)
                self.assertIs(connect.func, HTTPSConnection)
                self.assertEqual(connect.args, address)
                context = connect.keywords["context"]
                self.assertTrue(context.check_hostname)
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                self.assertEqual(connect.keywords["timeout"], 10)

        connect = smoke_test.connection_factory(None, "https://slicer.example.org", dense_cube=True)
        self.assertEqual(connect.keywords["timeout"], 120)
        connect = smoke_test.connection_factory(None, None, dense_cube=True)
        self.assertEqual(connect().timeout, 10)

    def test_cube_slice_envelopes_use_the_complete_mesh(self):
        profile = b'{"printer_settings_id":"Bambu Lab P1S 0.4 nozzle"}'
        root = Path("/fixture")
        for dense_cube, triangles in ((False, 12), (True, 1_009_200)):
            with self.subTest(dense_cube=dense_cube):
                body = smoke_test.cube_job(profile, dense_cube)
                metadata_size, = struct.unpack_from(">I", body)
                payload_offset = 4 + metadata_size
                metadata = body[4:payload_offset]
                request, files = decode_envelope(metadata, len(body) - payload_offset, root)
                self.assertEqual(request["operation"], "slice")
                self.assertEqual(request["options"], {"layer_height": 0.2})
                self.assertEqual(request.get("package", False), dense_cube)
                self.assertEqual(request.get("preview", False), dense_cube)
                self.assertEqual(files, {"f0.json": len(profile), "f1.bin": triangles * SLICE_TRIANGLE_BYTES})
                self.assertEqual(body[payload_offset:payload_offset + len(profile)], profile)

    def test_subdivided_cube_edges_match_and_faces_wind_outward(self):
        points = list(struct.iter_unpack("<3f", smoke_test.cube_vertices(3)))
        self.assertEqual(len(points), 3 * 12 * 3 ** 2)
        self.assertEqual(tuple(map(min, zip(*points))), (118, 118, 0))
        self.assertEqual(tuple(map(max, zip(*points))), (138, 138, 20))
        edges = Counter()
        for index in range(0, len(points), 3):
            a, b, c = points[index:index + 3]
            edges.update(((a, b), (b, c), (c, a)))
            u = [end - start for start, end in zip(a, b)]
            v = [end - start for start, end in zip(a, c)]
            normal = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            self.assertGreater(sum((position - center) * direction
                                   for position, center, direction in zip(a, (128, 128, 10), normal)), 0)
        self.assertTrue(all(count == edges[b, a] == 1 for (a, b), count in edges.items()))

    def test_invalid_origin_fails_before_reading_token_or_connecting(self):
        for origin in (
            "http://slicer.example.org", "//slicer.example.org", "https:///", "https://slicer.example.org/api",
            "https://slicer.example.org?", "https://slicer.example.org/#", "https://slicer.example.org:0",
            "https://slicer.example.org:65536", "https://slicer.example.org:", "https://[:::1]",
            "https://a..example.org", "https://slicer.example.org\\other.example.org",
            "https://fixture-secret@slicer.example.org", "https://fixture-secret%40slicer.example.org",
            "https://slicer.\nexample.org", "https://slicer.example.org\x7f", " https://slicer.example.org",
        ):
            with (self.subTest(origin=origin), patch.object(sys, "argv", ["smoke_test.py", "--origin", origin]),
                  patch.object(smoke_test, "read_token") as read_token,
                  patch.object(smoke_test, "HTTPSConnection") as connect, redirect_stderr(StringIO()) as stderr):
                self.assertEqual(smoke_test.main(), 1)
                read_token.assert_not_called()
                connect.assert_not_called()
                self.assertNotIn(origin, stderr.getvalue())
                self.assertNotIn("fixture-secret", stderr.getvalue())

    def test_port_and_origin_are_mutually_exclusive(self):
        argv = ["smoke_test.py", "--origin", "https://slicer.example.org", "--port", "8080"]
        with (patch.object(sys, "argv", argv), patch.object(smoke_test, "read_token") as read_token,
              redirect_stderr(StringIO()), self.assertRaises(SystemExit) as result):
            smoke_test.main()
        self.assertEqual(result.exception.code, 2)
        read_token.assert_not_called()

    def test_tls_failure_and_redirect_stop_without_retrying_or_echoing_details(self):
        token = secrets.token_urlsafe(32)
        for failed_tls in (False, True):
            with (self.subTest(failed_tls=failed_tls), patch.object(smoke_test, "HTTPSConnection") as https,
                  patch.object(smoke_test, "HTTPConnection") as http):
                connection = https.return_value
                if failed_tls:
                    connection.request.side_effect = ssl.SSLCertVerificationError(token)
                else:
                    response = connection.getresponse.return_value.__enter__.return_value
                    response.status = 302
                    response.getheader.return_value = f"https://{token}.example.org/"

                connect = smoke_test.connection_factory(None, "https://slicer.example.org")
                detail = "TLS certificate verification failed" if failed_tls else "received HTTP 302"
                with self.assertRaisesRegex(smoke_test.SmokeError, detail) as result:
                    smoke_test.request(connect, "GET", "/v1/health", 200, "Read service health", token=token)
                self.assertNotIn(token, str(result.exception))
                https.assert_called_once()
                connection.request.assert_called_once()
                http.assert_not_called()
                connection.close.assert_called_once()

    def test_allows_proxy_to_omit_length_for_no_content_or_chunked_body(self):
        for status, data, chunked in ((204, b"", False), (200, b"{}", True)):
            with self.subTest(status=status):
                connect = MagicMock()
                response = connect.return_value.getresponse.return_value.__enter__.return_value
                response.status, response.chunked = status, chunked
                response.getheader.return_value = None
                response.read.return_value = data
                self.assertEqual(smoke_test.request(connect, "GET", "/fixture", status, "Read fixture"), data)

    def test_gcode_requires_extrusion_in_each_of_the_expected_layers(self):
        header = b"; generated by Mobile Slicer 2.5.4\n; EXECUTABLE_BLOCK_START\n"
        footer = b"; EXECUTABLE_BLOCK_END\n"
        layers = [f"; Z_HEIGHT: {index / 5:.1f}\nG1 X118.5 Y119 E.003\n".encode()
                  for index in range(1, 101)]
        smoke_test.validate_gcode(header + b"".join(layers) + footer)
        with self.assertRaisesRegex(smoke_test.SmokeError, "complete executable block"):
            smoke_test.validate_gcode(header + b"".join(layers))
        with self.assertRaisesRegex(smoke_test.SmokeError, "expected 0.2 mm layers"):
            smoke_test.validate_gcode(header + b"".join(layers[:-1]) + footer)
        layers[-1] = b"; Z_HEIGHT: 20\nG1 X118.5 Y119 E0\nG1 X118.5 Y119 E-0.003\n"
        with self.assertRaisesRegex(smoke_test.SmokeError, "lacks printing moves"):
            smoke_test.validate_gcode(header + b"".join(layers) + footer)

    def test_preview_requires_extrusion_on_every_cube_layer(self):
        layers = [
            {"z": index / 5, "segments": [[118, 118, index / 5, 120, 118, index / 5, 0.4, 1, 0, 40]]}
            for index in range(1, 101)
        ]
        layers.append({"z": 20.4, "segments": [[120, 118, 20, 200, 200, 20.4, 0, -1, 0, 40]]})
        preview = {"layers": layers, "segments": 101}
        self.assertEqual(smoke_test.validate_preview(json.dumps(preview)), 101)
        layers[-2]["segments"][0][7] = -1
        with self.assertRaisesRegex(smoke_test.SmokeError, "lacks extrusion"):
            smoke_test.validate_preview(json.dumps(preview))

    def test_plate_package_requires_exact_gcode_and_triangle_count(self):
        gcode = b"G1 X118 E0.03\n"
        model = ('<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
                 '<resources><object><mesh><triangles><triangle v1="0" v2="1" v3="2"/>'
                 '</triangles></mesh></object></resources></model>')
        package = BytesIO()
        with ZipFile(package, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("3D/3dmodel.model", model)
            archive.writestr("Metadata/plate_1.gcode", gcode)
        smoke_test.validate_plate_package(package.getvalue(), gcode, expected_triangles=1)
        with self.assertRaisesRegex(smoke_test.SmokeError, "does not contain the downloaded G-code"):
            smoke_test.validate_plate_package(package.getvalue(), gcode.replace(b"03", b"05"), expected_triangles=1)
        with self.assertRaisesRegex(smoke_test.SmokeError, "contains 1 of the expected 2 triangles"):
            smoke_test.validate_plate_package(package.getvalue(), gcode, expected_triangles=2)

    def test_failed_slice_is_deleted_without_echoing_server_error(self):
        token = secrets.token_urlsafe(32)
        job_path = f"/v1/jobs/{'a' * 32}"
        replies = {
            ("GET", "/v1/health", 401): {},
            ("GET", "/v1/health", 200): {"protocol": 1, "engine": "OrcaSlicer 2.5.4"},
            ("GET", smoke_test.PROFILE_PATH, 200): {"printer_settings_id": "Bambu Lab P1S 0.4 nozzle"},
            ("POST", "/v1/jobs", 202): {"id": job_path.rsplit("/", 1)[1]},
            ("GET", job_path, 200): {"state": "failed", "error": f"private detail {token}"},
            ("DELETE", job_path, 204): {},
            ("GET", job_path, 404): {},
        }

        def respond(_connect, method, path, status, _step, **_kwargs):
            return json.dumps(replies[method, path, status]).encode()

        stdout, stderr = StringIO(), StringIO()
        with (patch.object(sys, "argv", ["smoke_test.py"]),
              patch.object(smoke_test, "read_token", return_value=token),
              patch.object(smoke_test, "request", side_effect=respond) as request,
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(smoke_test.main(), 1)

        self.assertEqual([call.args[1:4] for call in request.call_args_list[-2:]],
                         [("DELETE", job_path, 204), ("GET", job_path, 404)])
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("The engine failed to slice the 20 mm cube.", stderr.getvalue())
        self.assertNotIn("private detail", stderr.getvalue())
        self.assertNotIn(token, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
