#!/usr/bin/env python3
"""Verify a native engine artifact in a child process using the bundled P1S profile."""
import argparse
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent


def suppress_native_crash_dialogs():
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None)
        handler = ctypes.cast(libc._exit, ctypes.c_void_p)
        libc.signal.argtypes = [ctypes.c_int, ctypes.c_void_p]
        libc.signal.restype = ctypes.c_void_p
        for fatal in (signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL, signal.SIGSEGV):
            libc.signal(fatal, handler)
    elif os.name == "nt":
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)


def check_engine(engine_path, dense):
    suppress_native_crash_dialogs()
    sys.path.insert(0, str(SERVER))
    from smoke_test import (
        DENSE_DIVISIONS, LAYER_HEIGHT, cube_vertices, validate_gcode,
        validate_plate_package, validate_preview,
    )
    from worker import Engine

    engine = Engine(str(engine_path))
    version = engine.version()
    release = (ROOT / "VERSION").read_text().strip().split("+")[0]
    if not version.endswith(f"Mobile Slicer {release}"):
        raise RuntimeError(f"Unexpected version {version}")
    engine.library.bs_job_cancel.argtypes = [ctypes.c_void_p]
    engine.library.bs_job_cancel.restype = None
    engine.library.bs_job_cancel(None)
    print(version, flush=True)

    with tempfile.TemporaryDirectory(prefix="Mobile Slicer ") as folder:
        work = Path(folder)
        profile = ROOT / "resources/assets/profiles/p1s.json"
        vertices = work / "cube.bin"
        gcode = work / "plate.gcode"
        package = work / "plate.3mf"
        preview = work / "preview.json"
        divisions = DENSE_DIVISIONS if dense else 1
        vertices.write_bytes(cube_vertices(divisions))
        engine.slice({
            "profile": str(profile), "vertices": str(vertices),
            "options": {"layer_height": LAYER_HEIGHT, "package_path": str(package)},
        }, gcode, work / "progress")
        data = gcode.read_bytes()
        validate_gcode(data)
        validate_plate_package(package.read_bytes(), data, expected_triangles=12 * divisions ** 2)
        engine.workspace({"operation": "preview", "path": str(gcode), "output": str(preview)})
        validate_preview(preview.read_bytes())
        geometry = engine.workspace({"operation": "geometry", "action": "text", "directory": str(work),
                                     "text": "ABC", "size": 20, "height": 1.5})
        if not Path(geometry["objects"][0]["path"]).is_file():
            raise RuntimeError("The engine did not generate the text geometry.")
    print("Validated the cube G-code, 3MF, 100-layer extrusion preview, and text geometry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path)
    parser.add_argument("--resources", type=Path, default=ROOT / "Vendor/OrcaSlicer/resources")
    parser.add_argument("--dense", action="store_true")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    engine = args.engine.resolve(strict=True)
    if args.child:
        check_engine(engine, args.dense)
        return
    env = dict(os.environ, MOBILE_SLICER_RESOURCES=str(args.resources.resolve(strict=True)))
    command = [sys.executable, __file__, str(engine), "--child"]
    if args.dense:
        command.append("--dense")
    subprocess.run(command, env=env, check=True, timeout=480 if args.dense else 120)


if __name__ == "__main__":
    main()
