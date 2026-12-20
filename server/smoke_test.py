"""Slice a 20 mm cube through the running Mobile Slicer HTTP service."""

import argparse
from functools import partial
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from io import BytesIO
import json
import math
import os
import re
import ssl
import struct
import sys
import time
from urllib.parse import urlsplit
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError


PROFILE_PATH = "/v1/assets/p1s.json"
CUBE_SIZE = 20
DENSE_DIVISIONS = 290
DENSE_TRIANGLES = 12 * DENSE_DIVISIONS ** 2
LAYER_HEIGHT = 0.2
CUBE_LAYERS = round(CUBE_SIZE / LAYER_HEIGHT)
MAX_RESPONSE = 8 * 1024 * 1024
MAX_PACKAGE_RESPONSE = 64 * 1024 * 1024
MAX_MODEL_XML = 128 * 1024 * 1024
JOB_TIMEOUT = 120
DENSE_JOB_TIMEOUT = 480


class SmokeError(Exception):
    pass


class ArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        super().error("Invalid arguments. Use --help for supported options.")


def connection_factory(port, origin, *, dense_cube=False):
    if origin is None:
        return partial(HTTPConnection, "127.0.0.1", 8080 if port is None else port, timeout=10)

    invalid = "Provide an HTTPS origin with only a host and an optional port or trailing slash."
    # Check before urlsplit, which strips some whitespace and control characters.
    if not re.fullmatch(r"https://(?:\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::[0-9]{1,5})?/?",
                        origin, flags=re.IGNORECASE | re.ASCII):
        raise SmokeError(invalid)
    try:
        target = urlsplit(origin)
        tls_port = target.port
    except ValueError:
        raise SmokeError(invalid) from None

    host = target.hostname
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if tls_port == 0 or (":" not in host and (
            len(host.removesuffix(".")) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*\.?", host))):
        raise SmokeError(invalid)
    try:
        context = ssl.create_default_context()
    except (OSError, ValueError):
        raise SmokeError("Could not load trusted TLS certificates.") from None
    return partial(HTTPSConnection, host, tls_port or 443, timeout=120 if dense_cube else 10, context=context)


def read_token():
    path = os.environ.get("MOBILE_SLICER_TOKEN_FILE")
    if not path:
        raise SmokeError("Set MOBILE_SLICER_TOKEN_FILE to a readable token file.")
    try:
        with open(path, encoding="ascii") as file:
            token = file.read(4097).strip()
    except (OSError, UnicodeError):
        raise SmokeError("Could not read the token file.") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise SmokeError("The token file does not contain a valid bearer token.")
    return token


def request(connect, method, path, status, step, *, token=None, body=None, media_type=None,
            max_response=MAX_RESPONSE):
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers["Content-Type"] = "application/octet-stream"
    connection = connect()
    try:
        connection.request(method, path, body=body, headers=headers)
        with connection.getresponse() as response:
            if response.status != status:
                raise SmokeError(f"{step} failed. Expected HTTP {status}, received HTTP {response.status}.")
            if media_type and response.getheader("Content-Type") != media_type:
                raise SmokeError(f"{step} failed. Unexpected response content type.")
            data = response.read(max_response + 1)
            length = response.getheader("Content-Length")
            if (len(data) > max_response or (length is not None and length != str(len(data)))
                    or (length is None and not response.chunked and status != 204)):
                raise SmokeError(f"{step} failed. Missing, truncated or oversized response body.")
            return data
    except ssl.SSLCertVerificationError:
        raise SmokeError(f"{step} failed. TLS certificate verification failed.") from None
    except (OSError, HTTPException):
        raise SmokeError(f"{step} failed. Could not complete the HTTP request.") from None
    finally:
        connection.close()


def json_object(data, step):
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise SmokeError(f"{step} failed. Invalid JSON response.") from None
    if not isinstance(value, dict):
        raise SmokeError(f"{step} failed. Expected a JSON object.")
    return value


def cube_vertices(divisions):
    offsets = [index * CUBE_SIZE / divisions for index in range(divisions + 1)]
    centered = [128 - CUBE_SIZE / 2 + offset for offset in offsets]
    axes = (centered, centered, offsets)
    pack_vertex = struct.Struct("<3f").pack
    vertices = bytearray()

    def row(fixed_axis, fixed, u):
        u_axis, v_axis = (fixed_axis + 1) % 3, (fixed_axis + 2) % 3
        point = [0.0, 0.0, 0.0]
        point[fixed_axis], point[u_axis] = fixed, u
        packed = []
        for v in axes[v_axis]:
            point[v_axis] = v
            packed.append(pack_vertex(*point))
        return packed

    for axis, coordinates in enumerate(axes):
        steps = axes[(axis + 1) % 3]
        for outward, fixed in enumerate((coordinates[0], coordinates[-1])):
            near = row(axis, fixed, steps[0])
            for u in steps[1:]:
                far = row(axis, fixed, u)
                for a, b, c, d in zip(near, far, far[1:], near[1:]):
                    # Wind triangles counterclockwise when viewed from outside.
                    quad = (a, b, c, a, c, d) if outward else (a, d, c, a, c, b)
                    vertices.extend(b"".join(quad))
                near = far
    return vertices


def cube_job(profile, dense_cube=False):
    vertices = cube_vertices(DENSE_DIVISIONS if dense_cube else 1)
    job = {"operation": "slice", "profile": "f0.json", "vertices": "f1.bin",
           "options": {"layer_height": LAYER_HEIGHT}}
    if dense_cube:
        job.update(package=True, preview=True)
    metadata = json.dumps({
        "request": job,
        "files": [{"name": "f0.json", "size": len(profile)},
                  {"name": "f1.bin", "size": len(vertices)}],
    }).encode("utf-8")
    body = bytearray(struct.pack(">I", len(metadata)) + metadata + profile)
    body.extend(vertices)
    return body


def wait_for_slice(connect, token, job_path, timeout=JOB_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = json_object(request(connect, "GET", job_path, 200, "Poll slice job", token=token,
                                  media_type="application/json"), "Poll slice job")
        if job.get("state") == "done":
            return job
        if job.get("state") == "failed":
            raise SmokeError("The engine failed to slice the 20 mm cube.")
        if job.get("state") != "running":
            raise SmokeError("The service returned an unknown slice job state.")
        time.sleep(0.25)
    raise SmokeError(f"The 20 mm cube did not finish slicing within {timeout} seconds.")


def validate_gcode(data):
    if not re.search(rb"^; generated by Mobile Slicer\b", data, re.MULTILINE):
        raise SmokeError("The download has no Mobile Slicer G-code header.")
    commands = re.search(rb"^; EXECUTABLE_BLOCK_START\r?\n(.*?)^; EXECUTABLE_BLOCK_END\r?$",
                         data, flags=re.MULTILINE | re.DOTALL)
    if not commands:
        raise SmokeError("The G-code lacks a complete executable block.")
    layers = re.split(rb"^; Z_HEIGHT: (\d+(?:\.\d+)?)\r?\n", commands[1], flags=re.MULTILINE)
    heights = layers[1::2]
    if len(heights) != CUBE_LAYERS or any(
        not math.isclose(float(height), index * LAYER_HEIGHT, abs_tol=0.005)
        for index, height in enumerate(heights, start=1)
    ):
        raise SmokeError("The G-code lacks the expected 0.2 mm layers through 20 mm.")
    extrusion = re.compile(rb"^G1[ \t]+[XY][^;\r\n]*?[ \t]E(\d+(?:\.\d*)?|\.\d+)(?=[ \t;\r\n]|$)",
                           re.MULTILINE)
    if any(not any(float(amount) > 0 for amount in extrusion.findall(layer)) for layer in layers[2::2]):
        raise SmokeError("The G-code lacks printing moves in one or more cube layers.")


def validate_preview(data):
    preview = json_object(data, "Read toolpath preview")
    layers = preview.get("layers")
    segments = preview.get("segments")
    if not isinstance(layers, list) or type(segments) is not int or segments < CUBE_LAYERS:
        raise SmokeError("The toolpath preview does not describe the cube layers.")

    extrusion_heights = set()
    segment_count = 0
    for layer in layers:
        z = layer.get("z") if isinstance(layer, dict) else None
        moves = layer.get("segments") if isinstance(layer, dict) else None
        if type(z) not in (int, float) or not 0 < z <= 1000 or not isinstance(moves, list):
            raise SmokeError("The toolpath preview contains an invalid layer.")
        segment_count += len(moves)
        for move in moves:
            if (not isinstance(move, list) or len(move) != 10 or type(move[7]) is not int
                    or not all(type(value) is int or (type(value) is float and math.isfinite(value))
                               for value in move)):
                raise SmokeError("The toolpath preview contains an invalid move.")
            if move[7] >= 0:
                index = round(z / LAYER_HEIGHT)
                if math.isclose(z, index * LAYER_HEIGHT, abs_tol=0.005):
                    extrusion_heights.add(index)
    if segments != segment_count or not all(i in extrusion_heights for i in range(1, CUBE_LAYERS + 1)):
        raise SmokeError("The toolpath preview lacks extrusion through all 100 cube layers.")
    return len(layers)


def validate_plate_package(data, gcode, expected_triangles=DENSE_TRIANGLES):
    parser = expat.ParserCreate(namespace_separator=" ")
    triangle_tag = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02 triangle"
    triangles = 0

    def count_triangle(tag, _attributes):
        nonlocal triangles
        if tag == triangle_tag:
            triangles += 1

    def reject_doctype(*_args):
        raise SmokeError("The 3MF plate model includes an unexpected document type declaration.")

    parser.StartElementHandler = count_triangle
    parser.StartDoctypeDeclHandler = reject_doctype
    try:
        with ZipFile(BytesIO(data)) as archive:
            model = archive.getinfo("3D/3dmodel.model")
            content_types = archive.getinfo("[Content_Types].xml")
            plate = archive.getinfo("Metadata/plate_1.gcode")
            if not 0 < model.file_size <= MAX_MODEL_XML or not content_types.file_size:
                raise SmokeError("The 3MF plate package has an invalid model or content type manifest size.")
            if plate.file_size != len(gcode) or archive.read(plate) != gcode:
                raise SmokeError("The 3MF plate package does not contain the downloaded G-code.")
            with archive.open(model) as source:
                parser.ParseFile(source)
    except (BadZipFile, EOFError, KeyError, RuntimeError, ZlibError, expat.ExpatError):
        raise SmokeError("The download is not a readable 3MF plate package with embedded G-code.") from None
    if triangles != expected_triangles:
        raise SmokeError(f"The 3MF plate model contains {triangles:,} of the expected {expected_triangles:,} triangles.")


def slice_files(job, dense_cube):
    result = job.get("result")
    entries = job.get("files")
    suffixes = {"path": "gcode"}
    if dense_cube:
        suffixes.update(preview="json", package="3mf")
    if not isinstance(result, dict) or not isinstance(entries, list) or len(entries) != len(suffixes):
        raise SmokeError("The finished slice did not describe the expected downloadable files.")
    sizes = {}
    for kind, suffix in suffixes.items():
        name = result.get(kind)
        if not isinstance(name, str) or not re.fullmatch(rf"f(?:0|[1-9][0-9]{{0,5}})\.{suffix}", name):
            raise SmokeError("The finished slice returned an invalid output filename.")
        matching = [entry for entry in entries if isinstance(entry, dict) and entry.get("name") == name]
        size = matching[0].get("size") if len(matching) == 1 else None
        if type(size) is not int or size <= 0:
            raise SmokeError("The finished slice returned an invalid output file size.")
        sizes[name] = size
    return sizes


def run(connect, token, dense_cube=False):
    health_path = "/v1/health"
    request(connect, "GET", health_path, 401, "Reject missing token")
    wrong_token = ("B" if token[0] == "A" else "A") + token[1:]
    request(connect, "GET", health_path, 401, "Reject incorrect token", token=wrong_token)
    health = json_object(request(connect, "GET", health_path, 200, "Read service health", token=token,
                                 media_type="application/json"), "Read service health")
    engine = health.get("engine")
    if (type(health.get("protocol")) is not int or health["protocol"] != 1
            or not isinstance(engine, str) or not re.match(r"OrcaSlicer 2\.5\.4(?: |$)", engine)):
        raise SmokeError("Expected protocol 1 and the OrcaSlicer 2.5.4 engine.")

    profile = request(connect, "GET", PROFILE_PATH, 200, "Download stock profile", token=token,
                      media_type="application/json")
    if json_object(profile, "Read stock profile").get("printer_settings_id") != "Bambu Lab P1S 0.4 nozzle":
        raise SmokeError("The stock profile is not the Bambu Lab P1S 0.4 mm profile.")
    submitted = json_object(request(connect, "POST", "/v1/jobs", 202, "Submit cube slice", token=token,
                                    body=cube_job(profile, dense_cube), media_type="application/json"), "Submit cube slice")
    identifier = submitted.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise SmokeError("The service returned an invalid slice job identifier.")
    job_path = f"/v1/jobs/{identifier}"
    verified = False
    try:
        job = wait_for_slice(connect, token, job_path, DENSE_JOB_TIMEOUT if dense_cube else JOB_TIMEOUT)
        files = slice_files(job, dense_cube)
        downloads = {}
        for name, size in files.items():
            path = f"{job_path}/files/{name}"
            suffix = name.rsplit(".", 1)[1]
            label = {"gcode": "G-code", "json": "toolpath preview", "3mf": "3MF plate package"}[suffix]
            request(connect, "GET", path, 401, f"Protect {label} download")
            data = request(connect, "GET", path, 200, f"Download {label}", token=token,
                           media_type="application/octet-stream",
                           max_response=MAX_PACKAGE_RESPONSE if suffix == "3mf" else MAX_RESPONSE)
            if len(data) != size:
                raise SmokeError(f"The {label} download does not match the advertised file size.")
            downloads[suffix] = data
        validate_gcode(downloads["gcode"])
        if dense_cube:
            preview_layers = validate_preview(downloads["json"])
            validate_plate_package(downloads["3mf"], downloads["gcode"])
        verified = True
    finally:
        try:
            request(connect, "DELETE", job_path, 204, "Delete slice job", token=token)
            request(connect, "GET", job_path, 404, "Verify deleted slice job", token=token)
            if verified:
                for name in files:
                    request(connect, "GET", f"{job_path}/files/{name}", 404, "Verify deleted slice file", token=token)
        except SmokeError as error:
            if verified:
                raise
            print(f"Cleanup failed. {error}", file=sys.stderr)
    if dense_cube:
        return len(downloads["gcode"]), preview_layers, len(downloads["3mf"])


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    endpoint = parser.add_mutually_exclusive_group()
    endpoint.add_argument("--port", type=int, help="loopback HTTP port (default: 8080)")
    endpoint.add_argument("--origin", help="HTTPS reverse-proxy origin")
    parser.add_argument("--dense-cube", action="store_true",
                        help=f"slice a {DENSE_TRIANGLES:,}-triangle cube and verify its preview and plate package")
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.exit(2, "--port must be between 1 and 65535.\n")
    try:
        connect = connection_factory(args.port, args.origin, dense_cube=args.dense_cube)
        result = run(connect, read_token(), args.dense_cube)
    except SmokeError as error:
        print(f"Smoke test failed. {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Smoke test interrupted.", file=sys.stderr)
        return 130
    message = "Smoke test passed. Authentication and OrcaSlicer 2.5.4 verified. "
    if args.dense_cube:
        gcode_bytes, preview_layers, package_bytes = result
        message += (f"Verified the 20 mm cube's 3MF plate package ({DENSE_TRIANGLES:,} triangles, "
                    f"{package_bytes:,} bytes), G-code ({gcode_bytes:,} bytes, extrusion on {CUBE_LAYERS} layers) "
                    f"and toolpath preview ({preview_layers:,} layers). Job and files deleted.")
    else:
        message += "20 mm cube sliced, G-code downloaded and deleted."
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
