"""Run one native slicer job inside a service-owned working directory."""

import array
import ctypes
import math
import os
from pathlib import Path
import re
import stat
import sys
import threading
import zipfile

from protocol import (
    MAX_INPUT_FILE, MAX_MESH_TRIANGLES, MAX_METADATA, MAX_OBJECTS, MAX_OUTPUT, MAX_RESULT,
    MESH_TRIANGLE_LIMIT_ERROR, MIB, SLICE_TRIANGLE_BYTES, RequestError, check_settings,
    decode_json, encode_json,
)

ENGINE_PREFIX = "OrcaSlicer 2.5.4"
MAX_ARCHIVE_ENTRIES = 4096
MAX_ARCHIVE_EXPANDED = 256 * MIB


class NativeError(Exception):
    pass


class Engine:
    def __init__(self, path):
        if os.name == "nt":
            # Dependencies are bundled next to the library, outside the job directory.
            self.dll_directory = os.add_dll_directory(str(Path(path).parent))
        library = ctypes.CDLL(path)
        definitions = {
            "bs_engine_version": (ctypes.c_void_p, []),
            "bs_workspace": (ctypes.c_void_p, [ctypes.c_char_p]),
            "bs_job_create": (ctypes.c_void_p, []),
            "bs_job_run": (
                ctypes.c_int,
                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t,
                 ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p],
            ),
            "bs_job_progress": (ctypes.c_float, [ctypes.c_void_p]),
            "bs_job_result": (ctypes.c_void_p, [ctypes.c_void_p]),
            "bs_job_error": (ctypes.c_void_p, [ctypes.c_void_p]),
            "bs_job_destroy": (None, [ctypes.c_void_p]),
        }
        for name, (result, arguments) in definitions.items():
            function = getattr(library, name)
            function.restype = result
            function.argtypes = arguments
        self.library = library
        if os.name == "nt":
            self._memchr = ctypes.CDLL("ucrtbase.dll").memchr
            self._memchr.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t]
            self._memchr.restype = ctypes.c_void_p
        else:
            self._strlen = ctypes.CDLL(None).strnlen
            self._strlen.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            self._strlen.restype = ctypes.c_size_t

    def _read(self, pointer, limit):
        if not pointer:
            raise NativeError("The engine returned an empty response.")
        if os.name == "nt":
            end = self._memchr(pointer, 0, limit + 1)
            size = end - pointer if end is not None else limit + 1
        else:
            size = self._strlen(pointer, limit + 1)
        if size > limit:
            raise NativeError("The engine response exceeds the size limit.")
        return ctypes.string_at(pointer, size)

    def version(self):
        version = self._read(self.library.bs_engine_version(), 256).decode("utf-8")
        if not (version == ENGINE_PREFIX or version.startswith(ENGINE_PREFIX + " ")):
            raise NativeError("The engine must report OrcaSlicer 2.5.4.")
        return version

    def workspace(self, request):
        pointer = self.library.bs_workspace(encode_json(request))
        try:
            response = decode_json(self._read(pointer, MAX_RESULT))
        except (ValueError, RecursionError) as error:
            raise NativeError("The engine returned invalid result metadata.") from error
        if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
            error = response.get("error") if isinstance(response, dict) else None
            raise NativeError(error if isinstance(error, str) else "The workspace operation failed.")
        return response["result"]

    def slice(self, request, output, progress_file):
        vertices = array.array("f", [0.0])
        if vertices.itemsize != 4:
            raise NativeError("This worker needs a 32-bit native float.")
        with open(request["vertices"], "rb") as file:
            size = os.fstat(file.fileno()).st_size
            triangle_count, extra_bytes = divmod(size, SLICE_TRIANGLE_BYTES)
            if not triangle_count or extra_bytes:
                raise NativeError("Invalid triangle buffer.")
            if triangle_count > MAX_MESH_TRIANGLES:
                raise NativeError(MESH_TRIANGLE_LIMIT_ERROR)
            # Read directly into the native float array, avoiding a second full-size buffer.
            vertices *= size // vertices.itemsize
            if file.readinto(vertices) != size:
                raise NativeError("Incomplete triangle buffer.")
        if sys.byteorder == "big":
            vertices.byteswap()
        buffer = (ctypes.c_float * len(vertices)).from_buffer(vertices)
        options = encode_json(request["options"])
        job = self.library.bs_job_create()
        if not job:
            raise NativeError("The engine could not allocate a slicing job.")
        finished = threading.Event()

        def report_progress():
            while not finished.wait(0.15):
                progress = self.library.bs_job_progress(job)
                if math.isfinite(progress):
                    try:
                        _write_atomic(progress_file, str(max(0.0, min(progress, 0.98))).encode())
                    except OSError:
                        return

        reporter = threading.Thread(target=report_progress)
        try:
            reporter.start()
            code = self.library.bs_job_run(
                job, buffer, triangle_count, os.fsencode(request["profile"]),
                options, os.fsencode(output),
            )
            if code:
                error = self._read(self.library.bs_job_error(job), 8192).decode("utf-8", "replace")
                raise NativeError(error or "Slicing failed.")
            result = decode_json(self._read(self.library.bs_job_result(job), 8192))
            if not isinstance(result, dict) or result.get("path") != str(output):
                raise NativeError("The engine returned an invalid slice path.")
        finally:
            finished.set()
            if reporter.ident is not None:
                reporter.join()
            self.library.bs_job_destroy(job)


def _write_atomic(path, data):
    temporary = path.with_suffix(".temporary")
    temporary.write_bytes(data)
    temporary.replace(path)


def _check_archive(path):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ARCHIVE_ENTRIES:
                raise RequestError("The model archive contains too many entries.")
            expanded = 0
            for entry in entries:
                name = entry.orig_filename
                pieces = name.removesuffix("/").split("/")
                if ("\x00" in name or "\\" in name or ":" in name or
                        any(part in {"", ".", ".."} for part in pieces) or
                        stat.S_ISLNK(entry.external_attr >> 16)):
                    raise RequestError("The model archive contains an unsafe filename.")
                expanded += entry.file_size
                if entry.file_size > MAX_INPUT_FILE or expanded > MAX_ARCHIVE_EXPANDED:
                    raise RequestError("The model archive exceeds the expanded size limit.")
            if path.suffix == ".3mf":
                _check_project_settings(archive)
    except (RuntimeError, ValueError, zipfile.BadZipFile) as error:
        raise RequestError("Invalid model archive.") from error


def _check_project_settings(archive):
    for entry in archive.infolist():
        name = entry.filename.lower()
        if name == "metadata/ipad-studio.json" or name == "metadata/project_settings.config":
            if entry.file_size > MAX_METADATA:
                raise RequestError("Project settings exceed the size limit.")
            try:
                check_settings(decode_json(archive.read(entry)))
            except (ValueError, RecursionError) as error:
                raise RequestError("Invalid project settings.") from error


def _strip_obj_sidecars(path):
    # Orca follows mtllib references outside the model's directory. The job
    # accepts geometry without the external material library or textures.
    temporary = path.with_suffix(".temporary")
    changed = False
    with path.open(encoding="latin-1", newline="") as source, temporary.open(
        "x", encoding="latin-1", newline="",
    ) as target:
        for line in source:
            if len(line) > 65536:
                raise RequestError("The OBJ model contains an oversized line.")
            if line.lstrip(" \t").startswith("mtllib"):
                changed = True
                continue
            target.write(line)
    if changed:
        temporary.replace(path)
    else:
        temporary.unlink()


def _prepare_inputs(root):
    for path in (root / "inputs").iterdir():
        if path.suffix == ".json":
            with path.open("rb") as file:
                try:
                    data = file.read(MAX_METADATA + 1)
                    if len(data) > MAX_METADATA:
                        raise RequestError("Printer profile exceeds the size limit.")
                    profile = decode_json(data)
                    if not isinstance(profile, dict):
                        raise RequestError("Invalid printer profile.")
                    check_settings(profile)
                except (ValueError, RecursionError) as error:
                    raise RequestError("Invalid printer profile.") from error
        elif path.suffix == ".3mf":
            _check_archive(path)
        elif path.suffix == ".amf":
            with path.open("rb") as file:
                if file.read(2) != b"PK":
                    continue
            _check_archive(path)
        elif path.suffix == ".obj":
            _strip_obj_sidecars(path)


class Outputs:
    def __init__(self, root):
        self.native = root / "native"
        self.published = root / "files"
        self.entries = []
        self.total = 0

    def add(self, path, reported_path):
        expected = self.native / path
        if reported_path != str(expected):
            raise NativeError("The engine returned an invalid output path.")
        info = expected.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise NativeError("The engine returned an invalid output file.")
        self.total += info.st_size
        if self.total > MAX_OUTPUT or len(self.entries) >= MAX_OBJECTS:
            raise NativeError("The result exceeds the output file limits.")
        name = f"f{len(self.entries)}{expected.suffix}"
        expected.rename(self.published / name)
        self.entries.append({"name": name, "size": info.st_size})
        return name

    def localize(self, result, operation):
        if operation in {"preview", "project"}:
            expected = "preview.json" if operation == "preview" else "project.3mf"
            result["path"] = self.add(expected, result.get("path"))
        if operation in {"geometry", "import"}:
            objects = result.get("objects")
            if not isinstance(objects, list) or len(objects) > MAX_OBJECTS:
                raise NativeError("The engine returned an invalid object list.")
            prefix = "result" if operation == "geometry" else "object"
            for index, item in enumerate(objects):
                if not isinstance(item, dict):
                    raise NativeError("The engine returned invalid object metadata.")
                item["path"] = self.add(f"{prefix}-{index}.stl", item.get("path"))
                item.pop("localPath", None)
        return result


def _run_slice(request, engine, outputs, root):
    native = outputs.native
    gcode = native / "plate.gcode"
    package = native / "package.3mf"
    preview = native / "preview.json"
    if request.get("package"):
        request["options"]["package_path"] = str(package)
    progress_file = root / "progress"
    engine.slice(request, gcode, progress_file)
    result = {"path": outputs.add(gcode.name, str(gcode))}
    if request.get("package"):
        result["package"] = outputs.add(package.name, str(package))
    if request.get("preview"):
        _write_atomic(progress_file, b"0.99")
        value = engine.workspace({
            "operation": "preview", "output": str(preview),
            "path": str(outputs.published / result["path"]),
        })
        result["preview"] = outputs.add(preview.name, value.get("path"))
    return result


def _error_message(error, root):
    message = str(error).replace(f"{root}/inputs/", "")
    message = message.replace(str(root), "[job]")
    message = re.sub(r"[\x00-\x1f\x7f]+", " ", message).strip()
    return message[:2000] or "The engine could not finish the job."


def run_job(root, library):
    try:
        _prepare_inputs(root)
        request = decode_json((root / "request.json").read_bytes())
        engine = Engine(library)
        outputs = Outputs(root)
        if request["operation"] == "slice":
            result = _run_slice(request, engine, outputs, root)
        else:
            result = outputs.localize(engine.workspace(request), request["operation"])
        response = encode_json({"state": "done", "result": result, "files": outputs.entries})
        if len(response) > MAX_RESULT:
            raise NativeError("The result metadata exceeds 64 MiB.")
    except (NativeError, RequestError) as error:
        response = encode_json({"state": "failed", "error": _error_message(error, root)})
    except (OSError, ValueError, EOFError, RecursionError, MemoryError):
        response = encode_json({"state": "failed", "error": "The engine could not finish the job."})
    _write_atomic(root / "response.json", response)


def _windows_process_limits():
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.SetErrorMode(0x0001 | 0x0002 | 0x8000)  # Keep worker faults non-interactive.
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = BasicLimits(LimitFlags=0x00000008, ActiveProcessLimit=1)
        if (not kernel.SetInformationJobObject(job, 2, ctypes.byref(limits), ctypes.sizeof(limits))
                or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(job)


def main(arguments=None):
    if os.name == "nt":
        _windows_process_limits()
    else:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    command, library = sys.argv[1:] if arguments is None else arguments
    if command == "version":
        print(Engine(library).version())
    elif command == "version-file":
        with Path("engine-version.txt").open("xb") as file:
            file.write(Engine(library).version().encode("utf-8"))
    elif command == "run":
        run_job(Path.cwd(), library)
    else:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
