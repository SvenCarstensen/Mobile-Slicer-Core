#!/usr/bin/env python3
"""Build and stage the Windows x64 OrcaSlicer bridge from an x64 MSVC developer shell."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

from build_engine import OPTIONS, ORCA, ROOT, SOURCES, UPSTREAM, fetch, run

MSVC_RUNTIME = "MultiThreadedDLL"
DEPENDENCY_RECIPES = ("build_desktop_windows.py", "build_engine.py", "build_network.py")


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def runtime_dlls(redist_root):
    return sorted((redist_root / "x64").glob("Microsoft.VC*.CRT/*.dll"))


def dependency_revisions(git):
    upstreams = {"Vendor/OrcaSlicer": ORCA, "Vendor/BambuStudio": UPSTREAM}
    if all((path / ".git").exists() for path in upstreams.values()):
        revisions = {
            name: subprocess.check_output([git, "-C", path, "rev-parse", "HEAD"], text=True).strip()
            for name, path in upstreams.items()
        }
    else:
        recorded = json.loads((ROOT / "revisions.json").read_bytes())
        catalog = json.loads((ROOT / "resources/assets/profiles/sources.json").read_bytes())
        revisions = {name: recorded.get(name) for name in upstreams}
        if (revisions["Vendor/OrcaSlicer"] != catalog["commit"]
                or revisions["Vendor/BambuStudio"] != catalog["supplementalSource"]["commit"]):
            raise RuntimeError("The source archive and catalog revisions do not match.")
    if any(not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
           for revision in revisions.values()):
        raise RuntimeError("Dependency revisions must be full Git commit hashes.")
    return revisions


def dependency_key(tools, redist_root):
    identities = {
        "target": "windows-x64",
        "host_arch": os.environ.get("VSCMD_ARG_HOST_ARCH", ""),
        "msvc_version": os.environ.get("VCToolsVersion", ""),
        "windows_sdk": os.environ.get("WindowsSDKVersion", ""),
        "ucrt_version": os.environ.get("UCRTVersion", ""),
        "runtime": MSVC_RUNTIME,
        "python_version": list(sys.version_info[:3]),
        "tools": {name: digest(Path(executable)) if executable else None
                  for name, executable in tools.items()},
        "runtime_dlls": {path.relative_to(redist_root).as_posix(): digest(path)
                         for path in runtime_dlls(redist_root)},
        "recipes": {name: digest(ROOT / "scripts" / name) for name in DEPENDENCY_RECIPES},
        "upstream": dependency_revisions(tools["git"]),
    }
    return "windows-x64-deps-" + hashlib.sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()


def build_dependencies(cmake, base, jobs):
    build = base / "deps"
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
        for path in runtime_dlls(redist_root)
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
    parser.add_argument("--stage", choices=("all", "upstream", "dependencies", "bridge", "cache-key"),
                        default="all")
    args = parser.parse_args()
    if platform.system() != "Windows" or os.environ.get("VSCMD_ARG_TGT_ARCH") != "x64":
        parser.error("Run from an x64 Native Tools Command Prompt or Developer PowerShell for Visual Studio.")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    tools = {name: shutil.which(name) for name in (
        "cl", "lib", "link", "ml64", "rc", "mt", "cmake", "ninja", "dumpbin", "nmake", "perl", "git",
    )}
    missing = [name for name, tool in tools.items() if not tool]
    if missing:
        parser.error(f"Required tools missing from PATH: {', '.join(missing)}")
    # libjpeg-turbo enables its optional SIMD implementations when NASM or Yasm is available.
    tools.update({name: shutil.which(name) for name in ("nasm", "yasm")})
    redist = os.environ.get("VCToolsRedistDir")
    if not redist or not runtime_dlls(Path(redist)):
        parser.error("Visual Studio's x64 C++ redistributable files must be installed.")
    redist_root = Path(redist)

    base = ROOT / "Build/windows-x64"
    key = dependency_key(tools, redist_root)
    if args.stage == "cache-key":
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a", encoding="utf-8") as file:
                file.write(f"key={key}\n")
        print(key)
        return

    cmake = tools["cmake"]
    prefix = base / "deps/install/usr/local"
    ssl_prefix = base / "prefix"
    stamp = base / "dependencies.sha256"
    installed = (stamp.is_file() and stamp.read_text(encoding="ascii").strip() == key
                 and prefix.is_dir() and ssl_prefix.is_dir())
    if args.stage in ("all", "upstream", "dependencies") and not installed:
        base.mkdir(parents=True, exist_ok=True)
        stamp.unlink(missing_ok=True)
        pending = base / "dependency-build.sha256"
        if not pending.is_file() or pending.read_text(encoding="ascii").strip() != key:
            for name in ("deps", "Assimp", "FREETYPE", "OpenSSL", "prefix"):
                directory = base / name
                if directory.is_dir():
                    shutil.rmtree(directory)
            pending.write_text(f"{key}\n", encoding="ascii")
        # Check source pins and patch compatibility before compiling Open CASCADE.
        for name in ("Assimp", "FREETYPE"):
            fetch(name)
        upstream_stamp = base / "upstream.sha256"
        if not (prefix.is_dir() and upstream_stamp.is_file()
                and upstream_stamp.read_text(encoding="ascii").strip() == key):
            build_dependencies(cmake, base, args.jobs)
            upstream_stamp.write_text(key, encoding="ascii")
        if args.stage == "upstream":
            return
        for name in ("Assimp", "FREETYPE"):
            build_bridge_dependency(cmake, base, prefix, name, args.jobs)
        run([sys.executable, "-X", "utf8", ROOT / "scripts/build_network.py", "--sdk", "windows-x64",
             "--openssl-only", "--jobs", args.jobs])
        stamp.write_text(f"{key}\n", encoding="ascii")
        installed = True
    if not installed:
        parser.error("The installed Windows dependencies do not match this build. Run --stage dependencies first.")
    if args.stage in ("upstream", "dependencies"):
        print(f"Windows engine dependencies: {prefix}")
        return

    run([sys.executable, "-X", "utf8", ROOT / "scripts/prepare_sources.py"])
    build = base / "orca-engine"
    run([cmake, "-G", "Ninja", "-S", ROOT / "Core", "-B", build,
         "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_MSVC_RUNTIME_LIBRARY={MSVC_RUNTIME}",
         "-DCMAKE_C_COMPILER=cl", "-DCMAKE_CXX_COMPILER=cl",
         f"-DCMAKE_INSTALL_PREFIX={prefix.as_posix()}", f"-DCMAKE_PREFIX_PATH={prefix.as_posix()}",
         f"-DOPENSSL_ROOT_DIR={ssl_prefix.as_posix()}", "-DOPENSSL_USE_STATIC_LIBS=ON"])
    run([cmake, "--build", build, "--parallel", args.jobs, "--target", "PlateBambuBridge"])
    runtime = base / "runtime"
    stage_runtime(build / "plate_bambu.dll", prefix, runtime, tools["dumpbin"], redist_root)
    print(f"Windows engine runtime: {runtime}")


if __name__ == "__main__":
    if os.name == "nt" and not sys.flags.utf8_mode:
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", __file__, *sys.argv[1:]]))
    main()
