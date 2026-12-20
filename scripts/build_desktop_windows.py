#!/usr/bin/env python3
"""Build and stage the Windows x64 OrcaSlicer bridge from an x64 MSVC developer shell."""
import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

from build_engine import OPTIONS, ORCA, ROOT, SOURCES, fetch, run


def build_dependencies(cmake, base, jobs):
    build = base / "deps"
    prefix = build / "install/usr/local"
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=(ROOT / "Build").as_posix(),
               CMAKE_BUILD_PARALLEL_LEVEL=str(jobs))
    run([cmake, "-G", "Ninja", "-S", ORCA / "deps", "-B", build,
         "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_C_COMPILER=cl",
         "-DCMAKE_CXX_COMPILER=cl", "-DSLIC3R_CAD=OFF",
         f"-DDESTDIR={(build / 'install').as_posix()}",
         f"-DDEP_DOWNLOAD_DIR={(ROOT / 'Build/windows-dependency-downloads').as_posix()}"],
        cwd=base, env=env)
    dependencies = ["ZLIB", "PNG", "EXPAT", "Boost", "TBB", "Cereal", "CGAL", "NLopt",
                    "libnoise", "Draco", "JPEG", "OCCT", "OpenCV"]
    # ExternalProject parallelizes each build. Serialize the projects that share
    # an install prefix, so consumers see a complete installation.
    run([cmake, "--build", build, "--parallel", 1, "--target",
         *(f"dep_{name}" for name in dependencies)], cwd=base, env=env)
    return prefix


def build_bridge_dependency(cmake, base, prefix, name, jobs):
    fetch(name)
    build = base / name
    extra = ["-DASSIMP_BUILD_USE_CCACHE=OFF", "-DBUILD_WITH_STATIC_CRT=OFF"] if name == "Assimp" else []
    run([cmake, "-G", "Ninja", "-S", SOURCES / name, "-B", build,
         "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_POLICY_VERSION_MINIMUM=3.10",
         "-DCMAKE_C_COMPILER=cl", "-DCMAKE_CXX_COMPILER=cl", "-DBUILD_SHARED_LIBS=OFF",
         f"-DCMAKE_INSTALL_PREFIX={prefix.as_posix()}", f"-DCMAKE_PREFIX_PATH={prefix.as_posix()}",
         *["-D" + option for option in OPTIONS[name]], *extra])
    run([cmake, "--build", build, "--parallel", jobs])
    run([cmake, "--install", build])


def stage_runtime(bridge, prefix, runtime, dumpbin, redist_root):
    available = {path.name.lower(): path for path in (prefix / "bin").rglob("*.dll")}
    available.update({
        path.name.lower(): path
        for path in (redist_root / "x64").glob("Microsoft.VC*.CRT/*.dll")
    })
    system = Path(os.environ["SystemRoot"]) / "System32"
    files = {bridge.name.lower(): bridge}
    pending = [bridge]
    while pending:
        library = pending.pop()
        imports = subprocess.check_output([dumpbin, "/dependents", library], text=True, errors="replace")
        for match in re.finditer(r"^\s*([^\s]+\.dll)\s*$", imports, re.MULTILINE | re.IGNORECASE):
            name = match[1].lower()
            if name in files:
                continue
            if name in available:
                files[name] = available[name]
                pending.append(available[name])
            elif name.startswith(("msvcp140", "vcruntime140", "concrt140", "vccorlib140")):
                raise RuntimeError(f"MSVC redistributable DLL missing from x64 toolchain: {name}")
            elif not name.startswith(("api-ms-win-", "ext-ms-win-")) and not (system / name).is_file():
                raise RuntimeError(f"Missing dependency {name} required by {library.name}")

    runtime.mkdir(exist_ok=True)
    for path in runtime.glob("*.dll"):
        if path.name.lower() not in files:
            path.unlink()
    for path in files.values():
        shutil.copy2(path, runtime / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    if platform.system() != "Windows" or os.environ.get("VSCMD_ARG_TGT_ARCH") != "x64":
        parser.error("Run from an x64 Native Tools Command Prompt or Developer PowerShell for Visual Studio.")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    tools = {name: shutil.which(name) for name in ("cl", "ninja", "cmake", "dumpbin", "nmake", "perl", "git")}
    missing = [name for name, tool in tools.items() if not tool]
    if missing:
        parser.error(f"Required tools missing from PATH: {', '.join(missing)}")
    redist = os.environ.get("VCToolsRedistDir")
    if not redist:
        parser.error("Visual Studio's x64 C++ redistributable files must be installed.")

    base = ROOT / "Build/windows-x64"
    base.mkdir(parents=True, exist_ok=True)
    cmake = tools["cmake"]
    prefix = build_dependencies(cmake, base, args.jobs)
    for name in ("Assimp", "FREETYPE"):
        build_bridge_dependency(cmake, base, prefix, name, args.jobs)
    run([sys.executable, ROOT / "scripts/build_network.py", "--sdk", "windows-x64",
         "--openssl-only", "--jobs", args.jobs])
    run([sys.executable, ROOT / "scripts/prepare_sources.py"])
    build = base / "orca-engine"
    run([cmake, "-G", "Ninja", "-S", ROOT / "Core", "-B", build, "-DCMAKE_BUILD_TYPE=Release",
         "-DCMAKE_C_COMPILER=cl", "-DCMAKE_CXX_COMPILER=cl",
         f"-DCMAKE_INSTALL_PREFIX={prefix.as_posix()}", f"-DCMAKE_PREFIX_PATH={prefix.as_posix()}",
         f"-DOPENSSL_ROOT_DIR={(base / 'prefix').as_posix()}", "-DOPENSSL_USE_STATIC_LIBS=ON"])
    run([cmake, "--build", build, "--parallel", args.jobs, "--target", "PlateBambuBridge"])
    runtime = base / "runtime"
    stage_runtime(build / "plate_bambu.dll", prefix, runtime, tools["dumpbin"], Path(redist))
    print(f"Windows engine runtime: {runtime}")


if __name__ == "__main__":
    main()
