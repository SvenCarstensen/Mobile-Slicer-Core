"""Authenticated local HTTP transport for the OrcaSlicer workspace engine."""

from dataclasses import dataclass, field
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from protocol import (
    CHUNK, FILE_NAME, MAX_METADATA, MAX_OBJECTS, MAX_OUTPUT, MAX_REQUEST, MAX_RESULT,
    MIB, RequestError, decode_json, encode_json, receive_job,
)

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{32,256}\Z")
JOB_PATH = re.compile(r"/v1/jobs/([a-f0-9]{32})(?:/files/([^/]+))?\Z")
ASSET_PATH = re.compile(r"/v1/assets/([A-Za-z0-9._-]{1,250}\.json)\Z")
WORKER_SCRIPT = Path(__file__).resolve().with_name("worker.py")
LIBRARY_PATH = "/opt/engine/libplate_bambu.so"
SOURCE_PATH = Path("/opt/slicer-source.tar.gz")
ASSET_DIRECTORY = Path("/opt/slicer-assets")
MAX_JOBS = 8
MAX_RETAINED = 640 * MIB
MAX_WORKSPACE = MAX_REQUEST + MAX_OUTPUT + MAX_RESULT + 256 * MIB
JOB_TIMEOUT = 15 * 60
RETENTION = 15 * 60
POLL_INTERVAL = 0.2
IO_TIMEOUT = 15


def _worker_env(root):
    env = {key: os.environ[key] for key in ("LD_LIBRARY_PATH", "ORCA_TEXT_FONT") if key in os.environ}
    env.update(HOME=str(root), TMPDIR=str(root / "scratch"), LANG="C.UTF-8", LC_ALL="C.UTF-8")
    return env


def _open_regular(path, *, dir_fd=None):
    if os.name == "nt":
        descriptor = _open_windows_file(path)
    else:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    file = os.fdopen(descriptor, "rb")
    info = os.fstat(file.fileno())
    if not _is_regular(info):
        file.close()
        raise OSError("Expected a regular file.")
    return file, info.st_size


def _open_windows_file(path):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    absolute = str(Path(path).absolute())
    if not absolute.startswith("\\\\?\\"):
        absolute = "\\\\?\\UNC\\" + absolute[2:] if absolute.startswith("\\\\") else "\\\\?\\" + absolute
    read_access = 0x80000000
    shared_read_write_delete = 0x00000007
    open_existing = 3
    open_reparse_point = 0x00200000
    # Open the final component without following a reparse point. Allow a job
    # to be deleted while a stream still holds its own read handle.
    handle = kernel.CreateFileW(
        absolute, read_access, shared_read_write_delete, None, open_existing, open_reparse_point, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise


def _is_reparse_point(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_regular(info):
    return stat.S_ISREG(info.st_mode) and not _is_reparse_point(info)


def _workspace_size(root):
    """Count scratch files and temporary output before the worker publishes it."""
    size = 0
    count = 0
    for directory, folders, files in os.walk(root, followlinks=False):
        count += len(folders) + len(files)
        if count > 32768:
            return MAX_WORKSPACE + 1
        if os.name == "nt":
            folders[:] = [name for name in folders if not Path(directory, name).is_junction()]
        for name in files:
            try:
                size += (Path(directory) / name).lstat().st_size
            except FileNotFoundError:
                continue
            if size > MAX_WORKSPACE:
                return size
    return size


@dataclass
class Job:
    root: Path
    state: str = "uploading"
    process: subprocess.Popen | None = None
    deadline: float = 0
    completed: float = 0
    progress: float = 0
    error: str = ""
    files: dict = field(default_factory=dict)
    retained: int = 0


class Jobs:
    def __init__(self, library, *, timeout=JOB_TIMEOUT, retention=RETENTION,
                 worker=None, worker_environment=None):
        self.library = str(Path(library).resolve(strict=True))
        self.base = tempfile.TemporaryDirectory(prefix="mobile-slicer-")
        self.root = Path(self.base.name).resolve()
        self.timeout = timeout
        self.retention = retention
        self.worker = worker or [sys.executable, "-E", "-s", "-B", str(WORKER_SCRIPT)]
        self.worker_environment = worker_environment or _worker_env
        self.version_command = "version-file" if worker else "version"
        self.process_options = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if os.name == "nt" else {"start_new_session": True}
        )
        self.jobs = {}
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        try:
            self.engine = self._version()
        except BaseException:
            self.base.cleanup()
            raise
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _version(self):
        try:
            arguments = [*self.worker, self.version_command, self.library]
            options = {}
            if self.version_command == "version-file":
                options = self.process_options
            probe = subprocess.run(
                arguments, cwd=self.root, env=self.worker_environment(self.root),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=15, check=True, **options,
            )
            if self.version_command == "version-file":
                version_file = self.root / "engine-version.txt"
                with version_file.open("rb") as file:
                    raw = file.read(257)
                version_file.unlink()
            else:
                raw = probe.stdout
            version = raw.decode("utf-8").strip()
            if (not re.match(r"OrcaSlicer 2\.5\.4(?: |$)", version)
                    or len(version) > 256 or not version.isprintable()):
                raise ValueError("Invalid engine version.")
            return version
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise RuntimeError("Unable to load the OrcaSlicer 2.5.4 engine.") from error

    def close(self):
        self.stopping.set()
        self.monitor.join()
        with self.lock:
            for job in self.jobs.values():
                self._stop(job)
            self.jobs.clear()
        self.base.cleanup()

    def reserve(self):
        with self.lock:
            if (self.stopping.is_set() or len(self.jobs) >= MAX_JOBS
                    or any(job.state in {"uploading", "running"} for job in self.jobs.values())
                    or sum(job.retained for job in self.jobs.values()) > MAX_RETAINED - MAX_OUTPUT - MAX_RESULT):
                raise RequestError("The slicer server is busy. Please try again.", 503)
            identifier = uuid.uuid4().hex
            job = Job(self.root / identifier)
            job.root.mkdir(mode=0o700)
            self.jobs[identifier] = job
            return identifier, job.root

    def launch(self, identifier, request):
        with self.lock:
            job = self.jobs[identifier]
            for directory in ("scratch", "native", "files"):
                (job.root / directory).mkdir()
            localized = encode_json(request)
            # Absolute localized paths are larger than the wire filenames.
            if len(localized) > MAX_METADATA + 4 * MIB:
                raise RequestError("Localized job metadata exceeds the size limit.", 413)
            (job.root / "request.json").write_bytes(localized)
            job.process = subprocess.Popen(
                [*self.worker, "run", self.library], cwd=job.root,
                env=self.worker_environment(job.root), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **self.process_options,
            )
            job.deadline = time.monotonic() + self.timeout
            job.state = "running"

    def _stop(self, job):
        if job.process is None:
            return
        if job.process.poll() is None:
            try:
                if os.name == "nt":
                    job.process.kill()
                else:
                    os.killpg(job.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        job.process.wait()
        job.process = None

    def delete(self, identifier, *, uploading=False):
        with self.lock:
            job = self.jobs.get(identifier)
            if job is None or (job.state == "uploading" and not uploading):
                return False
            self._stop(job)
            shutil.rmtree(job.root, ignore_errors=True)
            del self.jobs[identifier]
            return True

    def _failed(self, job, message):
        job.state = "failed"
        job.error = message
        job.completed = time.monotonic()
        shutil.rmtree(job.root, ignore_errors=True)

    def _finish(self, job):
        try:
            file, size = _open_regular(job.root / "response.json")
            with file:
                if size > MAX_RESULT:
                    raise ValueError("Oversized worker result.")
                response = decode_json(file.read())
            if response["state"] == "failed":
                message = response["error"]
                if not isinstance(message, str):
                    raise ValueError("Invalid worker error.")
                self._failed(job, message[:2000])
                return
            if response["state"] != "done" or not isinstance(response["result"], dict):
                raise ValueError("Invalid worker result.")
            entries = response["files"]
            if not isinstance(entries, list) or len(entries) > MAX_OBJECTS:
                raise ValueError("Invalid worker file list.")
            files = {}
            total = 0
            if os.name == "nt" and _is_reparse_point((job.root / "files").lstat()):
                raise ValueError("Invalid worker output directory.")
            for entry in entries:
                name, length = entry["name"], entry["size"]
                if (not isinstance(name, str) or not FILE_NAME.fullmatch(name) or name in files
                        or type(length) is not int or length < 0):
                    raise ValueError("Invalid worker filename or size.")
                info = (job.root / "files" / name).lstat()
                if not _is_regular(info) or info.st_nlink != 1 or info.st_size != length:
                    raise ValueError("Invalid worker output file.")
                total += length
                files[name] = length
            if total > MAX_OUTPUT:
                raise ValueError("Oversized worker output.")
            for directory in ("inputs", "native", "scratch"):
                shutil.rmtree(job.root / directory)
            for name in ("request.json", "progress"):
                (job.root / name).unlink(missing_ok=True)
            job.files = files
            job.retained = total + size
            job.state = "done"
            job.completed = time.monotonic()
        except (KeyError, TypeError, OSError, ValueError, RecursionError):
            self._failed(job, "The engine returned an invalid job result.")

    def _monitor(self):
        while not self.stopping.wait(POLL_INTERVAL):
            now = time.monotonic()
            with self.lock:
                for identifier, job in list(self.jobs.items()):
                    if job.state in {"done", "failed"} and now - job.completed >= self.retention:
                        self.delete(identifier)
                    elif job.state == "running":
                        self._poll(job, now)

    def _poll(self, job, now):
        code = job.process.poll()
        if code is not None:
            job.process = None
            if code == 0:
                self._finish(job)
            else:
                self._failed(job, "The native engine worker stopped unexpectedly.")
            return
        if now >= job.deadline:
            self._stop(job)
            self._failed(job, "The job timed out.")
            return
        try:
            oversized = _workspace_size(job.root) > MAX_WORKSPACE
        except OSError:
            oversized = True
        if oversized:
            self._stop(job)
            self._failed(job, "The job exceeded the temporary storage limit.")
            return
        try:
            file, size = _open_regular(job.root / "progress")
            with file:
                if size <= 32:
                    progress = float(file.read(32))
                    if 0 <= progress <= 1:
                        job.progress = max(job.progress, progress)
        except (OSError, ValueError):
            pass

    def status(self, identifier):
        with self.lock:
            job = self.jobs.get(identifier)
            if job is None or job.state == "uploading":
                raise RequestError("Job not found.", 404)
            if job.state == "done":
                return _open_regular(job.root / "response.json")
            result = {"state": job.state}
            if job.state == "failed":
                result["error"] = job.error
            else:
                result["progress"] = job.progress
            return result

    def download(self, identifier, name):
        with self.lock:
            job = self.jobs.get(identifier)
            if job is None or job.state != "done" or name not in job.files:
                raise RequestError("Output file not found.", 404)
            file, size = _open_regular(job.root / "files" / name)
            if size != job.files[name]:
                file.close()
                raise RequestError("Output file not found.", 404)
            return file, size


class SlicerHandler(BaseHTTPRequestHandler):
    server_version = "MobileSlicer/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(IO_TIMEOUT)
        self.header_timer = threading.Timer(IO_TIMEOUT, self._stop_reading)
        self.header_timer.daemon = True
        self.header_timer.start()

    def finish(self):
        self.header_timer.cancel()
        super().finish()

    def _stop_reading(self):
        try:
            self.connection.shutdown(0)
        except OSError:
            pass

    def log_message(self, _format, *_args):
        pass

    def _headers(self, status, content_type, length):
        self.send_response(status)
        self.send_header("Content-Length", str(length))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if content_type:
            self.send_header("Content-Type", content_type)
        self.end_headers()

    def _json(self, status, result):
        data = encode_json(result)
        self._headers(status, "application/json", len(data))
        if self.command != "HEAD":
            self.wfile.write(data)

    def _stream(self, file, size, content_type="application/octet-stream"):
        with file:
            self._headers(200, content_type, size)
            deadline = time.monotonic() + 300
            remaining = size
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    return
                self.connection.settimeout(min(IO_TIMEOUT, budget))
                data = file.read(min(CHUNK, remaining))
                if not data:
                    return
                self.wfile.write(data)
                remaining -= len(data)

    def _authorized(self):
        authorization = self.headers.get_all("Authorization", [])
        if len(authorization) != 1:
            return False
        scheme, separator, token = authorization[0].partition(" ")
        return (separator and scheme.lower() == "bearer" and TOKEN_PATTERN.fullmatch(token)
                and self._accepts_token(token))

    def _accepts_token(self, token):
        return hmac.compare_digest(token, self.server.token)

    def _upload(self):
        if self.headers.get_all("Content-Type") != ["application/octet-stream"]:
            raise RequestError("Use application/octet-stream for job uploads.", 415)
        if "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers:
            raise RequestError("Unsupported job upload encoding.")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise RequestError("A valid Content-Length header is required.", 411)
        digits = lengths[0].lstrip("0") or "0"
        if len(digits) > len(str(MAX_REQUEST)) or int(digits) > MAX_REQUEST:
            raise RequestError("Job upload exceeds 256 MiB.", 413)
        length = int(digits)
        if length < 4:
            raise RequestError("Invalid job upload size.")
        jobs = self.server.jobs
        identifier, root = jobs.reserve()
        try:
            request = receive_job(self.rfile, self.connection, length, root)
            self.connection.settimeout(IO_TIMEOUT)
            jobs.launch(identifier, request)
            self._json(202, {"id": identifier})
        except BaseException:
            jobs.delete(identifier, uploading=True)
            raise

    def _asset(self, name):
        try:
            if os.name == "nt":
                directory = Path(self.server.asset_directory)
                info = directory.lstat()
                if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
                    raise OSError("Expected an asset directory.")
                file, size = _open_regular(directory / name)
            else:
                directory = os.open(self.server.asset_directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    file, size = _open_regular(name, dir_fd=directory)
                finally:
                    os.close(directory)
        except OSError as error:
            raise RequestError("Slicer asset not found.", 404) from error
        self._stream(file, size, "application/json")

    def _route(self):
        method = self.command
        path = self.requestline.split()[1]
        if method == "GET" and path == "/v1/source":
            try:
                file, size = _open_regular(self.server.source_path)
            except OSError as error:
                raise RequestError("Source archive not found.", 404) from error
            self._stream(file, size, "application/gzip")
            return
        if not self._authorized():
            raise RequestError("Bearer authorization required.", 401)
        if path == "/v1/health" and method == "GET":
            self._json(200, {
                "protocol": 1, "engine": self.server.jobs.engine,
                "features": ["layer_events", "dense_facet_paint"],
            })
            return
        if path == "/v1/jobs" and method == "POST":
            self._upload()
            return
        asset = ASSET_PATH.fullmatch(path)
        if method == "GET" and asset:
            self._asset(asset.group(1))
            return
        job_path = JOB_PATH.fullmatch(path)
        if job_path:
            identifier, name = job_path.groups()
            if method == "GET" and name is None:
                result = self.server.jobs.status(identifier)
                if isinstance(result, dict):
                    self._json(200, result)
                else:
                    self._stream(*result, "application/json")
                return
            if method == "GET" and name is not None and FILE_NAME.fullmatch(name):
                self._stream(*self.server.jobs.download(identifier, name))
                return
            if method == "DELETE" and name is None and self.server.jobs.delete(identifier):
                self._headers(204, None, 0)
                return
        raise RequestError("Endpoint or job not found.", 404)

    def _dispatch(self):
        self.header_timer.cancel()
        try:
            self._route()
        except RequestError as error:
            self._json(error.status, {"error": str(error)})
        except (ConnectionError, TimeoutError):
            pass
        except OSError:
            self._json(500, {"error": "The service could not complete the request."})

    do_GET = do_POST = do_DELETE = do_HEAD = do_PUT = do_OPTIONS = do_PATCH = _dispatch


class SlicerHTTPServer(ThreadingHTTPServer):
    request_queue_size = 24
    handler = SlicerHandler

    def __init__(self, address, jobs, token, source_path=SOURCE_PATH, asset_directory=ASSET_DIRECTORY):
        super().__init__(address, self.handler)
        self.jobs = jobs
        self.token = token
        self.source_path = source_path
        self.asset_directory = asset_directory
        self.slots = threading.BoundedSemaphore(12)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, _request, _address):
        # BaseHTTPServer prints request-related diagnostics to standard error.
        pass


def configured_token():
    token = os.environ.get("MOBILE_SLICER_TOKEN")
    token_path = os.environ.get("MOBILE_SLICER_TOKEN_FILE")
    if token_path and token is not None:
        raise ValueError("Set one of MOBILE_SLICER_TOKEN or MOBILE_SLICER_TOKEN_FILE.")
    if token_path:
        try:
            with open(token_path, "r", encoding="ascii") as file:
                token = file.read(4097).strip()
        except (OSError, UnicodeError) as error:
            raise ValueError("Unable to read MOBILE_SLICER_TOKEN_FILE.") from error
    if not token or not TOKEN_PATTERN.fullmatch(token):
        raise ValueError("Configure a bearer token with 32 to 256 URL-safe characters.")
    return token


def main():
    try:
        token = configured_token()
        jobs = Jobs(os.environ.get("MOBILE_SLICER_LIBRARY", LIBRARY_PATH))
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
    except OSError:
        raise SystemExit("Unable to open the native engine library.") from None
    try:
        with SlicerHTTPServer(("0.0.0.0", 8080), jobs, token) as server:
            signal.signal(
                signal.SIGTERM,
                lambda *_args: threading.Thread(target=server.shutdown, daemon=True).start(),
            )
            print("Mobile Slicer server listening on port 8080.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        jobs.close()


if __name__ == "__main__":
    main()
