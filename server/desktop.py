"""Run the Mobile Slicer desktop helper and its isolated native worker."""

import argparse
from contextlib import closing, contextmanager, ExitStack
from functools import partial
from http.client import HTTPSConnection
from ipaddress import IPv4Address
import os
from pathlib import Path
import signal
import socket
from socketserver import TCPServer
import ssl
import subprocess
import sys
import tempfile
import threading
from urllib.parse import quote, urlencode

import psutil
from zeroconf import Error as DiscoveryError
from zeroconf import IPVersion, ServiceInfo, Zeroconf

from desktop_pairing import HEX_SECRET, Pairings, private_ipv4, state_directory, state_lease, tls_identity
from protocol import RequestError
from service import IO_TIMEOUT, Jobs, SlicerHandler, SlicerHTTPServer

SERVICE_TYPE = "_mobileslicer._tcp.local."


class Payload:
    def __init__(self, path):
        engine = path / "engine"
        name = {"darwin": "libplate_bambu.dylib", "win32": "plate_bambu.dll"}.get(
            sys.platform, "libplate_bambu.so",
        )
        self.library = engine / name
        # PyInstaller can link package data from Frameworks to Resources on macOS.
        self.resources = (engine / "resources").resolve()
        self.font = (engine / "font.ttf").resolve()
        self.assets = (path / "slicer-assets").resolve()
        self.source = (path / "slicer-source.tar.gz").resolve()
        if (not self.resources.is_dir() or not self.assets.is_dir()
                or any(not item.is_file() for item in (self.library, self.font, self.source,
                                                       self.assets / "p1s.json", self.assets / "catalog.json",
                                                       self.assets / "sources.json"))):
            raise RuntimeError("The helper is missing part of the slicing engine or its assets.")

    def worker_env(self, root):
        preserve = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "SYSTEMROOT", "WINDIR")
        env = {key: os.environ[key] for key in preserve if key in os.environ}
        scratch = str(root / "scratch")
        env.update(
            HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root),
            XDG_CONFIG_HOME=str(root), XDG_DATA_HOME=str(root), XDG_CACHE_HOME=str(root),
            TMPDIR=scratch, TEMP=scratch, TMP=scratch, LANG="C.UTF-8", LC_ALL="C.UTF-8",
            ORCA_TEXT_FONT=str(self.font), MOBILE_SLICER_RESOURCES=str(self.resources),
        )
        if os.name == "nt":
            env.update(HOMEDRIVE=root.drive, HOMEPATH=root.anchor[len(root.drive):] + str(root.relative_to(root.anchor)))
        return env


class DesktopHandler(SlicerHandler):
    def _accepts_token(self, token):
        return self.server.pairings.authorized(token)

    def _route(self):
        path = self.requestline.split()[1]
        if self.command == "POST" and path == "/v1/pair/start":
            if (self.headers.get_all("Content-Length", []) not in ([], ["0"])
                    or any(name in self.headers for name in ("Transfer-Encoding", "Content-Encoding",
                                                            "Authorization"))):
                raise RequestError("Pairing requires an empty, unauthenticated request.")
            identifier = self.server.pairings.start(self.client_address[0])
            self._json(200, {"id": identifier})
            return
        if self.command == "GET" and path == "/v1/pair/status":
            credentials = self.headers.get_all("Authorization", [])
            if len(credentials) != 1:
                raise RequestError("Pairing denied or expired.", 403)
            scheme, _, identifier = credentials[0].partition(" ")
            if scheme.lower() != "bearer" or not HEX_SECRET.fullmatch(identifier):
                raise RequestError("Pairing denied or expired.", 403)
            token = self.server.pairings.poll(identifier)
            if token is None:
                self._json(202, {"state": "pending"})
            else:
                self._json(200, {"token": token})
            return
        super()._route()


class DesktopServer(SlicerHTTPServer):
    handler = DesktopHandler
    daemon_threads = False
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, address, jobs, payload, pairings, tls):
        self.pairings = pairings
        self.tls = tls
        self.active = set()
        self.active_lock = threading.Lock()
        self.loopback_only = address[0] == "127.0.0.1"
        super().__init__(address, jobs, None, payload.source, payload.assets)

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer performs a reverse DNS lookup here. The helper manages discovery explicitly.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def verify_request(self, request, address):
        if self.loopback_only:
            return address[0] == "127.0.0.1"
        return private_ipv4(address[0]) and private_ipv4(request.getsockname()[0])

    def process_request(self, request, address):
        secured = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
        with self.active_lock:
            self.active.add(secured)
        try:
            super().process_request(secured, address)
        except BaseException:
            self.shutdown_request(secured)
            raise

    def process_request_thread(self, request, address):
        try:
            request.settimeout(IO_TIMEOUT)
            request.do_handshake()
        except OSError:
            try:
                self.shutdown_request(request)
            finally:
                self.slots.release()
            return
        super().process_request_thread(request, address)

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self.active_lock:
                self.active.discard(request)

    def server_close(self):
        # Interrupt uploads, downloads and TLS handshakes before joining requests.
        with self.active_lock:
            for request in self.active:
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        super().server_close()


def computer_name():
    name = socket.gethostname()
    if sys.platform == "darwin":
        try:
            name = subprocess.check_output(
                ["/usr/sbin/scutil", "--get", "ComputerName"], stderr=subprocess.DEVNULL, timeout=1,
            ).decode("utf-8").strip()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    name = "".join(character for character in name if character.isprintable()).replace(".", " ").strip()
    # Leave room for Bonjour's suffix when a second computer uses the same name.
    return name.encode("utf-8")[:56].decode("utf-8", "ignore") or "Mobile Slicer Helper"


def lan_addresses():
    status = psutil.net_if_stats()
    addresses = {address.address for interface, entries in psutil.net_if_addrs().items()
                 if interface in status and status[interface].isup for address in entries
                 if address.family == socket.AF_INET and private_ipv4(address.address)}
    return tuple(sorted(addresses, key=IPv4Address))


def qr_uri(address, port, fingerprint, name):
    query = urlencode({"host": address, "port": port, "fp": fingerprint, "name": name}, quote_via=quote)
    return f"mobileslicer://pair?{query}"


class Discovery:
    def __init__(self, name, port, fingerprint):
        self.name = name
        self.port = port
        self.fingerprint = fingerprint
        self.addresses = ()
        self.advertised = False
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._refresh, daemon=True)
        self.thread.start()

    def _refresh(self):
        zeroconf = None
        try:
            while not self.stopping.is_set():
                try:
                    addresses = lan_addresses()
                    if addresses != self.addresses or (addresses and zeroconf is None):
                        self.addresses = addresses
                        self.advertised = False
                        if zeroconf is not None:
                            zeroconf.close()
                            zeroconf = None
                        if addresses:
                            zeroconf = Zeroconf(interfaces=list(addresses), ip_version=IPVersion.V4Only)
                            info = ServiceInfo(
                                SERVICE_TYPE, f"{self.name}.{SERVICE_TYPE}",
                                addresses=[IPv4Address(address).packed for address in addresses], port=self.port,
                                properties={"v": "1", "fp": self.fingerprint},
                                server=f"mobile-slicer-{self.fingerprint[:16]}.local.",
                            )
                            zeroconf.register_service(info, allow_name_change=True)
                            self.advertised = True
                except (OSError, RuntimeError, ValueError, DiscoveryError):
                    if zeroconf is not None:
                        zeroconf.close()
                        zeroconf = None
                self.stopping.wait(3)
        finally:
            if zeroconf is not None:
                zeroconf.close()

    def close(self):
        self.stopping.set()
        self.thread.join()


class Runtime:
    def __init__(self, payload, root, port, *, loopback_only=False):
        tls, self.fingerprint, self.certificate = tls_identity(root)
        self.pairings = Pairings(root / "devices.json", self.fingerprint)
        executable = [sys.executable]
        if not getattr(sys, "frozen", False):
            executable.extend(["-E", "-s", "-B", str(Path(__file__).resolve())])
        self.jobs = Jobs(payload.library, worker=[*executable, "--worker"], worker_environment=payload.worker_env)
        self.name = "Mobile Slicer Helper" if loopback_only else computer_name()
        bind = "127.0.0.1" if loopback_only else "0.0.0.0"
        try:
            self.server = DesktopServer((bind, port), self.jobs, payload, self.pairings, tls)
        except BaseException:
            self.jobs.close()
            raise
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        self.discovery = None if loopback_only else Discovery(self.name, self.port, self.fingerprint)

    def close(self):
        if self.discovery is not None:
            self.discovery.stopping.set()
        try:
            self.server.shutdown()
            self.thread.join()
            self.server.server_close()
        finally:
            try:
                self.jobs.close()
            finally:
                if self.discovery is not None:
                    self.discovery.close()

    def progress(self):
        with self.jobs.lock:
            return next((job.progress for job in self.jobs.jobs.values()
                         if job.state in {"uploading", "running"}), None)

    def pairing_uri(self, address):
        return qr_uri(address, self.port, self.fingerprint, self.name)


@contextmanager
def running(payload, root, port, *, loopback_only=False):
    with state_lease(root):
        runtime = Runtime(payload, root, port, loopback_only=loopback_only)
        try:
            yield runtime
        finally:
            runtime.close()


def self_test(payload):
    import hashlib
    import smoke_test

    with tempfile.TemporaryDirectory(prefix="mobile-slicer-self-test-") as temporary:
        with running(payload, Path(temporary), 0, loopback_only=True) as runtime:
            context = ssl.create_default_context(cadata=runtime.certificate.decode("ascii"))
            connect = partial(HTTPSConnection, "127.0.0.1", runtime.port, timeout=10, context=context)
            with closing(connect()) as test_connection:
                test_connection.connect()
                leaf = test_connection.sock.getpeercert(binary_form=True)
                if hashlib.sha256(leaf).hexdigest() != runtime.fingerprint:
                    raise smoke_test.SmokeError("The TLS leaf fingerprint did not match.")

            def request(method, path, status, *, token=None):
                return smoke_test.request(connect, method, path, status, "Verify pairing", token=token)

            start = request("POST", "/v1/pair/start", 200)
            identifier = smoke_test.json_object(start, "Start pairing")["id"]
            request("GET", "/v1/pair/status", 202, token=identifier)
            runtime.pairings.decide(identifier, True)
            response = request("GET", "/v1/pair/status", 200, token=identifier)
            token = smoke_test.json_object(response, "Retrieve pairing token")["token"]
            request("GET", "/v1/pair/status", 403, token=identifier)
            smoke_test.run(connect, token)
            with closing(connect()) as source_connection:
                source_connection.request("GET", "/v1/source")
                with source_connection.getresponse() as response:
                    if (response.status != 200 or response.getheader("Content-Type") != "application/gzip"
                            or response.read(2) != b"\x1f\x8b"):
                        raise smoke_test.SmokeError("The bundled source offer is invalid.")
            runtime.pairings.revoke(runtime.pairings.paired()[0][0])
            request("GET", "/v1/health", 401, token=token)


def control_mode(payload, root, port, *, synthetic=False):
    from desktop_control import serve, standard_streams

    with ExitStack() as stack:
        stdin, stdout = stack.enter_context(standard_streams())
        if synthetic:
            temporary = stack.enter_context(tempfile.TemporaryDirectory(prefix="mobile-slicer-control-test-"))
            root = Path(temporary)
        runtime = stack.enter_context(running(payload, root, port, loopback_only=synthetic))
        return serve(runtime, stdin, stdout, synthetic=synthetic)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        from worker import main as worker_main

        worker_main(sys.argv[2:])
        return 0

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--control", action="store_true", help="run under the local graphical controller")
    modes.add_argument("--control-test", action="store_true", help="exercise the control pipe with temporary state")
    modes.add_argument("--self-test", action="store_true", help="run a private loopback HTTPS test")
    modes.add_argument("--headless", action="store_true", help="run without a graphical interface")
    parser.add_argument("--payload", type=Path, help="use a staged payload for development")
    parser.add_argument("--state-dir", type=Path, help="use a separate helper state directory")
    parser.add_argument("--port", type=int, default=0, help="HTTPS port (default: an available port)")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("The port must be between 0 and 65535.")
    payload = (args.payload or Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "payload").resolve()
    if args.self_test:
        from smoke_test import SmokeError

        try:
            self_test(Payload(payload))
        except SmokeError as error:
            if sys.stderr is not None:
                print(f"Mobile Slicer Helper self-test failed. {error}", file=sys.stderr)
            return 1
        if sys.stdout is not None:
            print("Mobile Slicer Helper self-test passed.", flush=True)
        return 0
    if args.control_test:
        return control_mode(Payload(payload), None, 0, synthetic=True)
    root = args.state_dir or state_directory()
    if args.control:
        return control_mode(Payload(payload), root, args.port)
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    with running(Payload(payload), root, args.port) as runtime:
        if sys.stdout is not None:
            print(f"Mobile Slicer Helper listening on port {runtime.port}.", flush=True)
        stopping.wait()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError):
        if sys.stderr is not None:
            print("Mobile Slicer Helper could not start or complete the test.", file=sys.stderr)
        sys.exit(1)
