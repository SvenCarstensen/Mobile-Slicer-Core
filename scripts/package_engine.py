#!/usr/bin/env python3
"""Package the Android engine and FTPS helper or the iPad FTPS helper."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from android_ndk import ANDROID_NDK_VERSION, ANDROID_SDKS, clang_bin, find_ndk, host_prebuilt_dir, is_android_sdk

ROOT = Path(__file__).resolve().parents[1]


def android_source_revision(root):
    def git(directory, *args):
        return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()

    if (root / ".git").exists():
        if git(root, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=untracked"):
            raise ValueError("Commit or restore tracked Core inputs before building Android.")
        if git(root, "ls-files", "--others", "--exclude=.DS_Store", "--", "Core", "resources/native"):
            raise ValueError("Remove untracked Core engine inputs before building Android.")
        for folder, inputs in (
            ("Vendor/BambuStudio", ("deps", "src/libslic3r")),
            ("Vendor/OrcaSlicer", ("cmake", "deps", "deps_src", "src")),
        ):
            vendor = root / folder
            if git(vendor, "rev-parse", "HEAD") != git(root, "rev-parse", f"HEAD:{folder}"):
                raise ValueError(f"Check out the pinned submodule at {folder} before building Android.")
            if git(vendor, "ls-files", "--others", "--exclude=.DS_Store", "--", *inputs):
                raise ValueError(f"Remove untracked engine inputs from {folder} before building Android.")
        revision = git(root, "rev-parse", "HEAD")
    else:
        revision = json.loads((root / "revisions.json").read_text(encoding="utf-8"))["Core"]
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Expected the full Core revision before building Android.")
    return revision


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def collect_archives(base: Path):
    roots = [
        base / "orca-engine",
        base / "prefix/lib",
        base / "prefix/sdk/native/staticlibs",
        base / "prefix/sdk/native/3rdparty/libs",
    ]
    libraries = {}
    for folder in roots:
        for path in sorted(folder.rglob("*.a")):
            if "CMakeFiles" in path.parts or "_deps" in path.parts:
                continue
            # Previous Bambu OCCT archives live directly in lib; Orca OCCT lives in lib/occt.
            if path.parent == base / "prefix/lib" and path.name.startswith("libTK"):
                continue
            archive = path.resolve()
            if not archive.is_relative_to(folder) or not archive.is_file():
                raise ValueError(f"Expected an Android archive under {folder}: {path.name}")
            libraries[archive] = None
    if base / "orca-engine/libPlateBambuBridge.a" not in libraries:
        raise ValueError("Build the engine first.")
    return list(libraries)


def android_build_manifest(base, revision, abi, libraries):
    archives = {}
    for path in libraries:
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Expected a regular Android archive at {path}.")
        archives[path.relative_to(base).as_posix()] = sha256_file(path)
    return {"core_revision": revision, "abi": abi, "ndk_version": ANDROID_NDK_VERSION, "archives": archives}


def android_build_stamp(base):
    return base / "android-build.json"


def verify_android_build(base, revision, abi):
    stamp = android_build_stamp(base)
    if not stamp.is_file():
        raise ValueError("Build the Android engine with scripts/build_engine.py before packaging.")
    libraries = collect_archives(base)
    recorded = json.loads(stamp.read_text(encoding="utf-8"))
    if recorded != android_build_manifest(base, revision, abi, libraries):
        raise ValueError("Android build inputs changed. Rebuild the engine before packaging.")
    return libraries


def install_package(package, output, revision, abi):
    installed = package / "jniLibs" / abi / "libplate_bambu.so"
    manifest = package / "provenance" / f"{abi}.json"
    installed.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=package) as directory:
        temporary = Path(directory)
        library = temporary / installed.name
        shutil.copy2(output, library)
        metadata = temporary / manifest.name
        metadata.write_text(json.dumps({
            "core_revision": revision,
            "abi": abi,
            "ndk_version": ANDROID_NDK_VERSION,
            "sha256": sha256_file(library),
        }) + "\n", encoding="utf-8")
        library.replace(installed)
        metadata.replace(manifest)
    return installed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", choices=["iphoneos", "iphonesimulator", "android-arm64", "android-x86_64"], required=True)
    args = parser.parse_args()
    base = ROOT / "Build" / args.sdk
    subprocess.run([sys.executable, ROOT / "scripts/build_network.py", "--sdk", args.sdk], check=True)
    if not is_android_sdk(args.sdk):
        return

    revision = android_source_revision(ROOT)
    ndk = find_ndk()
    spec = ANDROID_SDKS[args.sdk]
    libraries = verify_android_build(base, revision, spec["abi"])
    cxx = clang_bin(ndk, args.sdk, cxx=True)
    strip = host_prebuilt_dir(ndk) / "bin/llvm-strip"
    version_script = ROOT / "Core/Android/libplate_bambu.map"

    whole_names = {"libPlateBambuBridge.a"}
    whole_libs = [p for p in libraries if p.name in whole_names]
    other_libs = [p for p in libraries if p.name not in whole_names]

    unstripped = base / "libplate_bambu.unstripped.so"
    output = base / "libplate_bambu.so"

    cmd = [
        str(cxx),
        "-shared",
        "-o", str(unstripped),
        f"-Wl,--version-script={version_script}",
        "-Wl,-z,max-page-size=16384",
        "-Wl,--gc-sections",
        str(base / "printer_tls.o"),
        "-Wl,--whole-archive",
        *[str(p) for p in whole_libs],
        "-Wl,--no-whole-archive",
        "-Wl,--start-group",
        *[str(p) for p in other_libs],
        "-Wl,--end-group",
        "-static-libstdc++",
        "-llog",
        "-lz",
        "-lm",
        "-ldl",
        "-landroid",
    ]
    subprocess.run(cmd, check=True)
    shutil.copy2(unstripped, output)
    subprocess.run([str(strip), "--strip-unneeded", str(output)], check=True)

    installed = install_package(ROOT / "Build/android-package", output, revision, spec["abi"])
    print(f"{output} -> {installed}")


if __name__ == "__main__":
    main()
