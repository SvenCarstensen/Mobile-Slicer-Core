#!/usr/bin/env python3
"""Package the Android engine and FTPS helper or the iPad FTPS helper."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from android_ndk import ANDROID_SDKS, clang_bin, find_ndk, host_prebuilt_dir, is_android_sdk

ROOT = Path(__file__).resolve().parents[1]


def collect_archives(base: Path):
    roots = [
        base / "orca-engine",
        base / "prefix/lib",
        base / "prefix/sdk/native/staticlibs",
        base / "prefix/sdk/native/3rdparty/libs",
    ]
    libraries = []
    for folder in roots:
        if folder.is_dir():
            libraries.extend(sorted(folder.rglob("*.a")))
    libraries = [
        p for p in libraries
        if "CMakeFiles" not in p.parts
        and "_deps" not in p.parts
    ]
    assert any(p.name == "libPlateBambuBridge.a" for p in libraries), "Build the engine first"
    # Previous Bambu OCCT archives live directly in lib; Orca OCCT lives in lib/occt.
    libraries = [p for p in libraries if not (p.parent == base / "prefix/lib" and p.name.startswith("libTK"))]
    return libraries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", choices=["iphoneos", "iphonesimulator", "android-arm64", "android-x86_64"], required=True)
    args = parser.parse_args()
    base = ROOT / "Build" / args.sdk
    subprocess.run([sys.executable, ROOT / "scripts/build_network.py", "--sdk", args.sdk], check=True)
    if not is_android_sdk(args.sdk):
        return

    libraries = collect_archives(base)
    ndk = find_ndk()
    spec = ANDROID_SDKS[args.sdk]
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

    jni_dir = ROOT / "Build/android-package/jniLibs" / spec["abi"]
    jni_dir.mkdir(parents=True, exist_ok=True)
    installed = jni_dir / "libplate_bambu.so"
    shutil.copy2(output, installed)
    print(f"{output} -> {installed}")


if __name__ == "__main__":
    main()
