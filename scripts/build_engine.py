#!/usr/bin/env python3
"""Build OrcaSlicer with pinned dependencies for iPadOS, Android, and macOS."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from android_ndk import ANDROID_SDKS, clang_bin, cmake_common_args, find_ndk, host_prebuilt_dir, is_android_sdk, space_free_root

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "Vendor/BambuStudio"  # Retained, verified mobile dependency recipes.
ORCA = ROOT / "Vendor/OrcaSlicer"
ORCA_PACKAGES = {"CGAL", "Eigen", "JPEG", "Draco", "OCCT", "EXPAT", "PNG"}
CACHE = ROOT / "Build/downloads"
SOURCES = ROOT / "Build/dependency-sources"
TOOLS = ROOT / ".tools/bin"

def run(args, *, cwd=None, env=None, log=None):
    args = [str(x) for x in args]
    subprocess.run(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)

def recipe(name):
    source = ((ORCA if name in ORCA_PACKAGES else UPSTREAM) / "deps" / name / (name + ".cmake")).read_text()
    source = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    if name == "FREETYPE":
        return ("https://github.com/freetype/freetype/archive/refs/tags/VER-2-14-3.tar.gz",
                "dc49de6b01a266eef4876a4dd34d9842c475d3e28ff2eff63bd2fb760ab56261")
    if name == "MPFR":
        return ("https://www.mpfr.org/mpfr-3.1.6/mpfr-3.1.6.tar.bz2", "cf4f4b2d80abb79e820e78c8077b6725bbbb4e8f41896783c899087be0e94068")
    if name == "Assimp":
        return ("https://github.com/assimp/assimp/archive/refs/tags/v5.4.3.tar.gz",
                "66dfbaee288f2bc43172440a55d0235dfc7bf885dda6435c038e8000e79582cb")
    url = re.search(r'\bURL\s+"?(https?://[^\s"\)]+)', source).group(1)
    digest = re.search(r'SHA256[= ]([0-9a-fA-F]{64})', source).group(1).lower()
    return url, digest

PACKAGES = ["Boost", "TBB", "Cereal", "GMP", "MPFR", "Eigen", "CGAL", "NLopt", "libnoise", "FREETYPE", "OCCT", "OpenCV", "Assimp", "PNG", "Eigen", "JPEG", "Draco"]
PATCHES = {
    "GMP": ["0001-GMP_GCC15.patch", "0002-GMP_arm64_avoid_x18_reserved_on_darwin.patch"],
    "CGAL": [],
    "OCCT": ["0001-BRepMesh-seam-pcurve-selection.patch", "0002-BRepGraph-MSVC-ARM64-ICE-workaround.patch"],
    "OpenCV": ["0001-OpenCV-fix.patch", "0002-clang19-macos.patch"],
    "Assimp": ["0001-FBX-fix-negative-TypedIndex-OOB.patch", "0002-glTF1-fix-index-accessor-type-confusion-OOB.patch"],
}

def fetch(name):
    url, digest = recipe(name)
    CACHE.mkdir(parents=True, exist_ok=True)
    archive = CACHE / (name + (".zip" if url.endswith(".zip") else ".tar.gz"))
    if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        print(f"Downloading {name}", flush=True)
        partial = archive.with_suffix(archive.suffix + ".partial")
        with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        if hashlib.sha256(partial.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"SHA256 mismatch: {name}")
        partial.replace(archive)
    destination = SOURCES / name
    if not (destination / ".ipad-prepared").exists() or (destination / ".ipad-prepared").read_text() != digest:
        temporary = SOURCES / (name + ".extract")
        if temporary.exists(): shutil.rmtree(temporary)
        temporary.mkdir(parents=True)
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as z: z.extractall(temporary)
        else:
            with tarfile.open(archive) as t: t.extractall(temporary, filter="data")
        entries = list(temporary.iterdir())
        if len(entries) != 1: raise RuntimeError(f"Unexpected source archive: {name}")
        if destination.exists(): shutil.rmtree(destination)
        entries[0].rename(destination)
        temporary.rmdir()
        for patch in PATCHES.get(name, []):
            patch_file = (ORCA if name in ORCA_PACKAGES else UPSTREAM) / "deps" / name / patch
            if os.name == "nt":
                env = dict(os.environ, GIT_CEILING_DIRECTORIES=(ROOT / "Build").as_posix())
                # Windows Git may check out vendor patches as CRLF. Tar sources
                # use LF. Normalize only the patch stream and keep strict matching.
                subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "-"],
                               input=patch_file.read_bytes().replace(b"\r\n", b"\n"),
                               cwd=destination, env=env, check=True)
            else:
                run(["patch", "-p1", "--forward", "-i", patch_file], cwd=destination)
        (destination / ".ipad-prepared").write_text(digest)
    return name

OPTIONS = {
    "Boost": ["BOOST_INCLUDE_LIBRARIES=system;filesystem;thread;locale;regex;date_time;iostreams;nowide;log", "BOOST_CONTEXT_ARCHITECTURE=arm64", "BOOST_CONTEXT_ABI=aapcs", "BOOST_LOCALE_ENABLE_ICU=OFF", "BOOST_LOCALE_ENABLE_ICONV=OFF", "BOOST_IOSTREAMS_ENABLE_ZSTD=OFF", "BOOST_IOSTREAMS_ENABLE_LZMA=OFF", "BOOST_IOSTREAMS_ENABLE_BZIP2=OFF"],
    "TBB": ["TBB_TEST=OFF", "TBB_STRICT=OFF", "TBBMALLOC_BUILD=ON", "TBB_BUILD_SHARED=OFF"],
    "Cereal": ["JUST_INSTALL_CEREAL=ON", "SKIP_PERFORMANCE_COMPARISON=ON"],
    "GMP": ["--enable-cxx", "--disable-assembly"],
    "MPFR": [],
    "CGAL": ["WITH_GMP=ON", "WITH_MPFR=ON", "CGAL_HEADER_ONLY=ON"],
    "NLopt": ["NLOPT_PYTHON=OFF", "NLOPT_OCTAVE=OFF", "NLOPT_MATLAB=OFF", "NLOPT_GUILE=OFF", "NLOPT_SWIG=OFF", "NLOPT_TESTS=OFF"],
    "libnoise": [],
    "FREETYPE": ["FT_DISABLE_ZLIB=FALSE", "FT_DISABLE_BZIP2=TRUE", "FT_DISABLE_PNG=TRUE", "FT_DISABLE_HARFBUZZ=TRUE", "FT_DISABLE_BROTLI=TRUE"],
    "OCCT": ["BUILD_LIBRARY_TYPE=Static", "USE_TK=OFF", "USE_TBB=OFF", "USE_FFMPEG=OFF", "USE_VTK=OFF", "BUILD_DOC_Overview=OFF", "BUILD_MODULE_Draw=OFF", "BUILD_MODULE_Visualization=OFF", "BUILD_MODULE_ApplicationFramework=OFF", "BUILD_MODULE_FoundationClasses=OFF", "BUILD_MODULE_ModelingAlgorithms=OFF", "BUILD_MODULE_ModelingData=OFF", "INSTALL_DIR_LAYOUT=Unix", "USE_FREETYPE=ON"],
    "OpenCV": ["BUILD_LIST=core,imgcodecs,imgproc,world", "BUILD_opencv_world=ON", "BUILD_opencv_apps=OFF", "BUILD_opencv_objc=OFF", "BUILD_opencv_objc_bindings_generator=OFF", "BUILD_opencv_python2=OFF", "BUILD_opencv_python3=OFF", "BUILD_JAVA=OFF", "BUILD_TESTS=OFF", "BUILD_PERF_TESTS=OFF", "BUILD_EXAMPLES=OFF", "WITH_IPP=OFF", "WITH_ITT=OFF", "WITH_OPENCL=OFF", "WITH_FFMPEG=OFF", "WITH_AVFOUNDATION=OFF", "WITH_LAPACK=OFF", "WITH_EIGEN=OFF", "WITH_OPENEXR=OFF", "WITH_OPENJPEG=OFF", "WITH_JASPER=OFF", "WITH_WEBP=OFF", "WITH_JPEG=OFF", "WITH_TIFF=OFF", "WITH_PROTOBUF=OFF", "BUILD_PNG=OFF", "BUILD_ZLIB=OFF", "BUILD_JPEG=OFF", "ENABLE_PRECOMPILED_HEADERS=OFF", "OPENCV_SKIP_PYTHON_LOADER=ON"],
    "Assimp": ["ASSIMP_BUILD_TESTS=OFF", "ASSIMP_BUILD_SAMPLES=OFF", "ASSIMP_BUILD_ASSIMP_TOOLS=OFF", "ASSIMP_INSTALL_PDB=OFF", "ASSIMP_NO_EXPORT=ON", "ASSIMP_BUILD_ALL_IMPORTERS_BY_DEFAULT=OFF", "ASSIMP_BUILD_GLTF_IMPORTER=ON", "ASSIMP_BUILD_OBJ_IMPORTER=ON", "ASSIMP_BUILD_FBX_IMPORTER=ON", "ASSIMP_BUILD_ZLIB=OFF", "ASSIMP_WARNINGS_AS_ERRORS=OFF"],
    "PNG": ["PNG_SHARED=OFF", "PNG_TESTS=OFF", "PNG_TOOLS=OFF", "PNG_ARM_NEON=off", "CMAKE_C_FLAGS=-DPNG_ARM_NEON_OPT=0"],
}
OPTIONS["Eigen"] = ["EIGEN_BUILD_TESTING=OFF", "EIGEN_BUILD_BLAS=OFF", "EIGEN_BUILD_LAPACK=OFF"]
OPTIONS["JPEG"] = ["CMAKE_SYSTEM_PROCESSOR=arm64", "WITH_TOOLS=OFF", "WITH_TESTS=OFF", "ENABLE_SHARED=OFF", "ENABLE_STATIC=ON", "WITH_SIMD=OFF", "CMAKE_INSTALL_LIBDIR=lib"]
OPTIONS["Draco"] = ["DRACO_TESTS=OFF", "DRACO_EXAMPLES=OFF"]
OPTIONS["OCCT"] += ["USE_FREETYPE=OFF", "INSTALL_DIR_LIB=lib/occt", "INSTALL_DIR_INCLUDE=include/occt", "INSTALL_DIR_CMAKE=lib/cmake/occt"]
OPTIONS["OpenCV"] += ["BUILD_opencv_highgui=OFF", "WITH_QUIRC=OFF", "WITH_ADE=OFF", "BUILD_APPS_LIST="]
OPTIONS["EXPAT"] = ["EXPAT_SHARED_LIBS=OFF", "EXPAT_DTD=ON", "EXPAT_GE=ON", "EXPAT_BUILD_TOOLS=OFF", "EXPAT_BUILD_EXAMPLES=OFF", "EXPAT_BUILD_TESTS=OFF", "EXPAT_BUILD_DOCS=OFF", "EXPAT_BUILD_FUZZERS=OFF", "EXPAT_BUILD_PKGCONFIG=OFF", "EXPAT_ENABLE_INSTALL=ON"]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sdk", choices=["iphoneos", "iphonesimulator", "android-arm64", "android-x86_64", "macos-arm64"], default="iphonesimulator")
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--deps-only", action="store_true")
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()
    android = is_android_sdk(args.sdk)
    macos = args.sdk == "macos-arm64"
    if macos and (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        parser.error("macos-arm64 requires an Apple Silicon Mac")
    ndk = find_ndk() if android else None
    env = os.environ.copy()
    env["PATH"] = str(TOOLS) + os.pathsep + env["PATH"]
    env["ZERO_AR_DATE"] = "1"
    cmake = shutil.which("cmake", path=env["PATH"])
    if not cmake:
        parser.error("CMake is required on PATH")
    base = ROOT / "Build" / args.sdk
    prefix = base / "prefix"
    logs = base / "logs"
    if android and not args.deps_only:
        from package_engine import android_build_manifest, android_build_stamp, android_source_revision, collect_archives
        stamp = android_build_stamp(base)
        stamp.unlink(missing_ok=True)
        revision = android_source_revision(ROOT)
    logs.mkdir(parents=True, exist_ok=True)
    if android:
        common = cmake_common_args(ndk, args.sdk, prefix)
        sdk = None
    else:
        sdk = subprocess.check_output(["xcrun", "--sdk", "macosx" if macos else args.sdk, "--show-sdk-path"], text=True).strip()
        common = ["-G", "Ninja", f"-DCMAKE_SYSTEM_NAME={'Darwin' if macos else 'iOS'}", f"-DCMAKE_OSX_SYSROOT={sdk}", "-DCMAKE_OSX_ARCHITECTURES=arm64", f"-DCMAKE_OSX_DEPLOYMENT_TARGET={'13.0' if macos else '18.0'}", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_POLICY_VERSION_MINIMUM=3.5", "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON", "-DCMAKE_CXX_STANDARD=17", "-DCMAKE_CXX_FLAGS=-Wno-deprecated-declarations", "-DBUILD_SHARED_LIBS=OFF", "-DBUILD_TESTING=OFF", f"-DCMAKE_INSTALL_PREFIX={prefix}", f"-DCMAKE_PREFIX_PATH={prefix}", "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=BOTH"]
    default_packages = (["EXPAT"] + PACKAGES) if android or macos else PACKAGES
    packages = list(dict.fromkeys(args.only or default_packages))
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(fetch, packages))
    # CMake 4 validates source_group TREE containment; Boost 1.84 also lists locale.hpp.
    tbb_utils = SOURCES / "TBB/cmake/utils.cmake"
    if tbb_utils.exists():
        text = tbb_utils.read_text()
        text = text.replace(
            'string(REGEX REPLACE ${flag} "" CMAKE_CXX_FLAGS ${CMAKE_CXX_FLAGS})',
            'string(REGEX REPLACE "(^| )${flag}( |$)" "\\\\1\\\\2" CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS}")',
        )
        tbb_utils.write_text(text)
    locale_cmake = SOURCES / "Boost/libs/locale/CMakeLists.txt"
    if locale_cmake.exists():
        text = locale_cmake.read_text()
        text = text.replace('TREE "${CMAKE_CURRENT_SOURCE_DIR}/include/boost/locale"', 'TREE "${CMAKE_CURRENT_SOURCE_DIR}/include"')
        locale_cmake.write_text(text)
    world_cmake = SOURCES / "OpenCV/modules/world/CMakeLists.txt"
    if world_cmake.exists():
        text = world_cmake.read_text().replace('if(APPLE)', 'if(APPLE AND COMMAND ocv_highgui_configure_target)')
        world_cmake.write_text(text)
    jpeg_cmake = SOURCES / "JPEG/CMakeLists.txt"
    if jpeg_cmake.exists():
        text = jpeg_cmake.read_text()
        replacement = 'if(APPLE AND CMAKE_OSX_ARCHITECTURES)\n  string(TOLOWER "${CMAKE_OSX_ARCHITECTURES}" CMAKE_SYSTEM_PROCESSOR_LC)\nelse()\n  string(TOLOWER "${CMAKE_SYSTEM_PROCESSOR}" CMAKE_SYSTEM_PROCESSOR_LC)\nendif()'
        if 'if(APPLE AND CMAKE_OSX_ARCHITECTURES)' not in text:
            text = text.replace('string(TOLOWER ${CMAKE_SYSTEM_PROCESSOR} CMAKE_SYSTEM_PROCESSOR_LC)', replacement)
            text = text.replace('string(TOLOWER "${CMAKE_OSX_ARCHITECTURES}" CMAKE_SYSTEM_PROCESSOR_LC)', replacement)
            jpeg_cmake.write_text(text)
    # PNG and JPEG precede OpenCV. FreeType precedes OpenCASCADE.
    ordered = ["EXPAT", "Boost", "TBB", "Cereal", "GMP", "MPFR", "Eigen", "CGAL", "NLopt", "libnoise", "FREETYPE", "PNG", "OCCT", "JPEG", "OpenCV", "Assimp", "Draco"]
    for name in ordered:
        if name not in packages: continue
        build = base / name
        marker = build / ".installed"
        pkg_options = list(OPTIONS[name])
        if macos and name == "PNG":
            pkg_options += ["PNG_FRAMEWORK=OFF"]
        if macos and name == "OpenCV":
            pkg_options.remove("WITH_JPEG=OFF")
            pkg_options += ["WITH_JPEG=ON", f"PNG_LIBRARY_RELEASE={prefix / 'lib/libpng16.a'}"]
        if android:
            spec = ANDROID_SDKS[args.sdk]
            if name == "Boost":
                pkg_options = [
                    f"BOOST_CONTEXT_ARCHITECTURE={spec['boost_arch']}" if o.startswith("BOOST_CONTEXT_ARCHITECTURE=")
                    else f"BOOST_CONTEXT_ABI={spec['boost_abi']}" if o.startswith("BOOST_CONTEXT_ABI=")
                    else o for o in pkg_options
                ]
            elif name == "JPEG":
                pkg_options = [
                    f"CMAKE_SYSTEM_PROCESSOR={spec['processor']}" if o.startswith("CMAKE_SYSTEM_PROCESSOR=")
                    else o for o in pkg_options
                ]
            elif name == "OpenCV":
                pkg_options += [
                    "BUILD_ANDROID_PROJECTS=OFF",
                    "BUILD_ANDROID_EXAMPLES=OFF",
                    "INSTALL_ANDROID_EXAMPLES=OFF",
                    "BUILD_FAT_JAVA_LIB=OFF",
                    "WITH_TBB=OFF",
                    "WITH_CAROTENE=OFF",
                    "WITH_KLEIDICV=OFF",
                    "WITH_OPENMP=OFF",
                ]
        fingerprint = hashlib.sha256(json.dumps([recipe(name), common, pkg_options], sort_keys=True).encode()).hexdigest()
        if marker.exists() and marker.read_text() == fingerprint: continue
        if build.exists() and (name in {"FREETYPE", "PNG"} or (name in ORCA_PACKAGES and not (build / ".orca-source").exists())):
            shutil.rmtree(build)
        build.mkdir(parents=True, exist_ok=True)
        if name in ORCA_PACKAGES: (build / ".orca-source").touch()
        logfile = logs / (name + ".log")
        print(f"Building {name} for {args.sdk}; log: {logfile}", flush=True)
        with logfile.open("w") as log:
            if name in ["GMP", "MPFR"]:
                sf_root = space_free_root(ROOT)
                sf_sources = sf_root / "Build/dependency-sources"
                sf_base = sf_root / "Build" / args.sdk
                sf_prefix = sf_base / "prefix"
                staged_install = None
                if " " in str(ROOT.resolve()):
                    sf_build = Path("/tmp") / f"mobile-slicer-{args.sdk}-{name}"
                    if sf_build.exists():
                        shutil.rmtree(sf_build)
                    staged_install = Path("/tmp") / f"mobile-slicer-{args.sdk}-{name}-prefix"
                    if staged_install.exists():
                        shutil.rmtree(staged_install)
                    staged_install.mkdir(parents=True, exist_ok=True)
                    configure_prefix = staged_install
                    if name == "MPFR":
                        staged_gmp = Path("/tmp") / f"mobile-slicer-{args.sdk}-gmp-stage"
                        if staged_gmp.exists():
                            shutil.rmtree(staged_gmp)
                        (staged_gmp / "include").mkdir(parents=True, exist_ok=True)
                        (staged_gmp / "lib").mkdir(parents=True, exist_ok=True)
                        for f in (prefix / "include").glob("gmp*"):
                            shutil.copy2(f, staged_gmp / "include" / f.name)
                        for f in (prefix / "lib").glob("libgmp*"):
                            if f.is_file():
                                shutil.copy2(f, staged_gmp / "lib" / f.name)
                        extra = [f"--with-gmp={staged_gmp}"]
                    else:
                        extra = []
                else:
                    sf_build = sf_base / name
                    configure_prefix = sf_prefix
                    extra = [f"--with-gmp={sf_prefix}"] if name == "MPFR" else []
                sf_build.mkdir(parents=True, exist_ok=True)
                if android:
                    spec = ANDROID_SDKS[args.sdk]
                    prebuilt = host_prebuilt_dir(ndk) / "bin"
                    cc = clang_bin(ndk, args.sdk, cxx=False)
                    cxx = clang_bin(ndk, args.sdk, cxx=True)
                    flags = "-O2 -fPIC"
                    native_env = dict(
                        env,
                        CC=str(cc),
                        CXX=str(cxx),
                        AR=str(prebuilt / "llvm-ar"),
                        RANLIB=str(prebuilt / "llvm-ranlib"),
                        STRIP=str(prebuilt / "llvm-strip"),
                        CFLAGS=flags,
                        CXXFLAGS=flags,
                        LDFLAGS="",
                    )
                    host_arch = "aarch64" if platform.machine() == "arm64" else platform.machine()
                    build_triple = f"{host_arch}-apple-darwin24" if platform.system() == "Darwin" else f"{host_arch}-pc-linux-gnu"
                    run([sf_sources / name / "configure", f"--host={spec['triple']}", f"--build={build_triple}", f"--prefix={configure_prefix}", "--disable-shared", "--enable-static", *pkg_options, *extra], cwd=sf_build, env=native_env, log=log)
                elif macos:
                    flags = f"-target arm64-apple-macos13.0 -isysroot {sdk} -O2 -fPIC"
                    native_env = dict(env, CC="clang", CXX="clang++", CFLAGS=flags, CXXFLAGS=flags, LDFLAGS=flags)
                    run([sf_sources / name / "configure", f"--prefix={configure_prefix}", "--disable-shared", "--enable-static", *pkg_options, *extra], cwd=sf_build, env=native_env, log=log)
                else:
                    target = "arm64-apple-ios18.0" + ("-simulator" if args.sdk == "iphonesimulator" else "")
                    flags = f"-target {target} -isysroot {sdk} -O2 -fPIC"
                    native_env = dict(env, CC="clang", CXX="clang++", CFLAGS=flags, CXXFLAGS=flags, LDFLAGS=flags)
                    run([sf_sources / name / "configure", "--host=aarch64-apple-darwin", "--build=aarch64-apple-darwin24", f"--prefix={configure_prefix}", "--disable-shared", "--enable-static", *pkg_options, *extra], cwd=sf_build, env=native_env, log=log)
                run(["make", f"-j{args.jobs}"], cwd=sf_build, env=native_env, log=log)
                run(["make", "install"], cwd=sf_build, env=native_env, log=log)
                if staged_install is not None:
                    shutil.copytree(staged_install, prefix, dirs_exist_ok=True)
            else:
                run([cmake, "-S", SOURCES / name, "-B", build, *common, *["-D" + x for x in pkg_options]], env=env, log=log)
                run([cmake, "--build", build, "--parallel", args.jobs], env=env, log=log)
                run([cmake, "--install", build], env=env, log=log)
        marker.write_text(fingerprint)
        print(f"Installed {name}", flush=True)
    if args.deps_only: return
    # Boost's component install omits unrelated header-only libraries (geometry,
    # pool, polygon, spirit) used directly by the slicing sources.
    for include_dir in (SOURCES / "Boost/libs").rglob("include"):
        shutil.copytree(include_dir, prefix / "include", dirs_exist_ok=True)
    # Desktop and Android use this pinned OpenSSL for G-code hashing.
    if macos or not (prefix / "include/openssl/ssl.h").exists():
        run([sys.executable, ROOT / "scripts/build_network.py", "--sdk", args.sdk, "--jobs", args.jobs, "--openssl-only"], env=env)
    if macos:
        common += ["-DOPENSSL_USE_STATIC_LIBS=ON", f"-DOPENSSL_ROOT_DIR={prefix}",
                   f"-DPNG_LIBRARY_RELEASE={prefix / 'lib/libpng16.a'}"]
    run([sys.executable, ROOT / "scripts/prepare_sources.py"], env=env)
    with (logs / "engine.log").open("w") as log:
        run([cmake, "-S", ROOT / "Core", "-B", base / "orca-engine", *common], env=env, log=log)
        run([cmake, "--build", base / "orca-engine", "--parallel", args.jobs], env=env, log=log)
    if android:
        if android_source_revision(ROOT) != revision:
            raise ValueError("Core revision changed during the Android build.")
        manifest = android_build_manifest(base, revision, ANDROID_SDKS[args.sdk]["abi"], collect_archives(base))
        stamp.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    print(f"Engine built for {args.sdk}", flush=True)

if __name__ == "__main__":
    main()
