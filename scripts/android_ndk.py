#!/usr/bin/env python3
"""Shared Android NDK discovery and toolchain configuration for native builds."""
import hashlib
import os
from pathlib import Path
import platform


def space_free_root(root: Path) -> Path:
    """Return a space-free path (via /tmp symlink if needed) for Make/Autotools builds."""
    resolved = root.resolve()
    if " " not in str(resolved):
        return resolved
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:12]
    link = Path("/tmp") / f"mobile-slicer-{digest}"
    if link.is_symlink():
        if link.resolve() != resolved:
            link.unlink()
            link.symlink_to(resolved)
    elif not link.exists():
        link.symlink_to(resolved)
    return link

ANDROID_API = 26

ANDROID_SDKS = {
    "android-arm64": {
        "abi": "arm64-v8a",
        "triple": "aarch64-linux-android",
        "openssl_target": "android-arm64",
        "boost_arch": "arm64",
        "boost_abi": "aapcs",
        "processor": "aarch64",
    },
    "android-x86_64": {
        "abi": "x86_64",
        "triple": "x86_64-linux-android",
        "openssl_target": "android-x86_64",
        "boost_arch": "x86_64",
        "boost_abi": "sysv",
        "processor": "x86_64",
    },
}


def is_android_sdk(sdk: str) -> bool:
    return sdk in ANDROID_SDKS


def _version_key(name: str):
    parts = []
    for token in name.split("."):
        try:
            parts.append((0, int(token)))
        except ValueError:
            parts.append((1, token))
    return parts


def find_ndk() -> Path:
    for var in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "NDK_HOME"):
        val = os.environ.get(var)
        if val and (Path(val) / "build/cmake/android.toolchain.cmake").is_file():
            return Path(val)

    sdk_candidates = []
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        val = os.environ.get(var)
        if val:
            sdk_candidates.append(Path(val))
    sdk_candidates.extend([
        Path.home() / "Library/Android/sdk",
        Path.home() / "Android/Sdk",
    ])

    for sdk_root in sdk_candidates:
        ndk_dir = sdk_root / "ndk"
        if ndk_dir.is_dir():
            versions = [
                p for p in ndk_dir.iterdir()
                if p.is_dir() and (p / "build/cmake/android.toolchain.cmake").is_file()
            ]
            if versions:
                versions.sort(key=lambda p: _version_key(p.name), reverse=True)
                return versions[0]
        legacy = sdk_root / "ndk-bundle"
        if (legacy / "build/cmake/android.toolchain.cmake").is_file():
            return legacy

    raise RuntimeError(
        "Android NDK not found. Install NDK 27+ in Android Studio or set ANDROID_NDK_HOME."
    )


def host_prebuilt_dir(ndk: Path) -> Path:
    prebuilt_root = ndk / "toolchains/llvm/prebuilt"
    system = platform.system().lower()
    machine = platform.machine().lower()
    candidates = []
    if system == "darwin":
        candidates = ["darwin-arm64", "darwin-x86_64"] if machine in ("arm64", "aarch64") else ["darwin-x86_64", "darwin-arm64"]
    elif system == "linux":
        candidates = ["linux-x86_64", "linux-aarch64"]
    for name in candidates:
        path = prebuilt_root / name
        if path.is_dir():
            return path
    dirs = [p for p in prebuilt_root.iterdir() if p.is_dir()]
    if dirs:
        return dirs[0]
    raise RuntimeError(f"LLVM prebuilt toolchain missing in {prebuilt_root}")


def clang_bin(ndk: Path, sdk: str, cxx: bool = False) -> Path:
    spec = ANDROID_SDKS[sdk]
    suffix = "clang++" if cxx else "clang"
    return host_prebuilt_dir(ndk) / "bin" / f"{spec['triple']}{ANDROID_API}-{suffix}"


def cmake_common_args(ndk: Path, sdk: str, prefix: Path) -> list[str]:
    spec = ANDROID_SDKS[sdk]
    toolchain = ndk / "build/cmake/android.toolchain.cmake"
    return [
        "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain}",
        f"-DANDROID_ABI={spec['abi']}",
        f"-DANDROID_PLATFORM=android-{ANDROID_API}",
        "-DANDROID_STL=c++_static",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
        "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
        "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
        "-DCMAKE_CXX_STANDARD=17",
        "-DCMAKE_CXX_FLAGS=-Wno-deprecated-declarations",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_TESTING=OFF",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        f"-DCMAKE_PREFIX_PATH={prefix}",
        f"-DCMAKE_FIND_ROOT_PATH={prefix}",
        "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH",
        "-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=BOTH",
        "-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=BOTH",
    ]
