#!/usr/bin/env python3
"""Verify Bonjour pairing and native slicing on a disposable iPad simulator."""

import argparse
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import runpy
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

CORE = Path(__file__).resolve().parents[2]


class Approval(BaseHTTPRequestHandler):
    def __init__(self, *args, runtime, peer, **kwargs):
        self.runtime = runtime
        self.peer = peer
        super().__init__(*args, **kwargs)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/confirm" or not 1 <= length <= 256:
                raise ValueError
            supplied = json.loads(self.rfile.read(length))
            code = supplied["code"]
            if (self.server.confirmed or not isinstance(code, str)
                    or not re.fullmatch(r"[0-9]{6}", code)
                    or supplied["pin"] != self.runtime.fingerprint):
                raise ValueError
            requests = self.runtime.pairings.requests()
            if len(requests) != 1 or requests[0][1:] != (code, self.peer):
                raise ValueError
            self.runtime.pairings.decide(requests[0][0], True)
            self.server.confirmed = True
            self.send_response(204)
        except (KeyError, TypeError, ValueError, OSError):
            self.send_response(403)
        self.end_headers()

    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, _format, *_args):
        pass


def fixture_interface(addresses):
    if not addresses:
        raise SystemExit("A private IPv4 interface is required.")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            # Ask the kernel which local interface it would use, without sending a datagram.
            route.connect(("192.0.2.1", 9))
            preferred = route.getsockname()[0]
            if preferred in addresses:
                return preferred
    except OSError:
        pass
    return addresses[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path, help="Staged independent iPad app with integration tests.")
    parser.add_argument("simulator", help="UUID of a booted, disposable iPad simulator.")
    payload_options = parser.add_mutually_exclusive_group(required=True)
    payload_options.add_argument("--payload", type=Path, help="Prepared macOS helper payload.")
    payload_options.add_argument("--engine", type=Path, help="Build a fixture payload from this dylib.")
    parser.add_argument("--source", type=Path, default=CORE / "Build/slicer-source.tar.gz",
                        help="Matching source archive, used with --engine.")
    args = parser.parse_args()
    test = "integration_test/discovered_slicing_test.dart"
    if not (args.client / test).is_file():
        parser.error("Stage the independent app with the discovery integration test.")
    simulators = json.loads(subprocess.check_output(["xcrun", "simctl", "list", "devices", "booted", "--json"]))
    if not any(device["udid"] == args.simulator and ".iPad" in device.get("deviceTypeIdentifier", "")
               for devices in simulators["devices"].values() for device in devices):
        parser.error("Specify the UUID of a disposable, booted iPad simulator.")

    sys.path.insert(0, str(CORE / "server"))
    import desktop

    host = fixture_interface(desktop.lan_addresses())

    class SameHostDesktopServer(desktop.DesktopServer):
        def __init__(self, address, *values):
            super().__init__((host, address[1]), *values)

        def verify_request(self, request, address):
            return address[0] == host and super().verify_request(request, address)

    desktop.DesktopServer = SameHostDesktopServer
    desktop.lan_addresses = lambda: (host,)
    desktop.computer_name = lambda: "Mobile Slicer Pairing QA " + secrets.token_hex(4)

    def stop(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    with tempfile.TemporaryDirectory(prefix="mobile-slicer-discovery-") as directory:
        work = Path(directory)
        payload = args.payload
        if args.engine:
            payload = work / "payload"
            stage = runpy.run_path(str(CORE / "packaging/build.py"))["stage"]
            stage(payload, args.source)
            shutil.copyfile(args.engine, payload / "engine/libplate_bambu.dylib")
        state = work / "state"
        state.mkdir(mode=0o700)
        with desktop.running(desktop.Payload(payload), state, 0) as runtime:
            handler = partial(Approval, runtime=runtime, peer=host)
            with HTTPServer(("127.0.0.1", 0), handler) as ipc:
                ipc.confirmed = False
                ipc_thread = threading.Thread(target=ipc.serve_forever, daemon=True)
                ipc_thread.start()
                try:
                    deadline = time.monotonic() + 15
                    while not runtime.discovery.advertised and time.monotonic() < deadline:
                        time.sleep(.1)
                    if not runtime.discovery.advertised:
                        raise SystemExit("The fixture could not advertise on the private interface.")
                    defines = work / "defines.json"
                    defines.write_text(json.dumps({
                        "MOBILE_SLICER_STORE_CLIENT": "true",
                        "ISOLATED_DISCOVERY_TEST": "true",
                        "DISCOVERY_TEST_FINGERPRINT": runtime.fingerprint,
                        "DISCOVERY_TEST_ORIGIN": f"https://{host}:{runtime.port}",
                        "DISCOVERY_TEST_APPROVAL_PORT": str(ipc.server_port),
                    }))
                    command = ["flutter", "test", "--no-pub", "-d", args.simulator,
                               f"--dart-define-from-file={defines}", test, "--reporter", "expanded"]
                    return subprocess.run(command, cwd=args.client, timeout=480).returncode
                finally:
                    ipc.shutdown()
                    ipc_thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
