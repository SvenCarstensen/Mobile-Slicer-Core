#!/usr/bin/env python3
"""Build the dependencies needed by the Linux bridge outside the system package set."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from build_engine import OPTIONS, SOURCES, fetch

PREFIX = "/opt/slicer-deps"
PACKAGES = ("Eigen", "CGAL", "libnoise", "Assimp")


def main():
    jobs = sys.argv[1]
    with ThreadPoolExecutor(max_workers=len(PACKAGES)) as pool:
        list(pool.map(fetch, PACKAGES))
    for name in PACKAGES:
        source = SOURCES / name
        build = ROOT / "Build" / "linux-dependencies" / name
        subprocess.run(
            [
                "cmake", "-S", source, "-B", build, "-G", "Ninja",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DCMAKE_CXX_FLAGS_RELEASE=-O1 -DNDEBUG",
                f"-DCMAKE_INSTALL_PREFIX={PREFIX}", f"-DCMAKE_PREFIX_PATH={PREFIX}",
                "-DCMAKE_INSTALL_LIBDIR=lib",
                "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
                "-DBUILD_SHARED_LIBS=OFF", "-DBUILD_TESTING=OFF",
                *("-D" + option for option in OPTIONS[name]),
            ],
            check=True,
        )
        subprocess.run(["cmake", "--build", build, "--parallel", jobs], check=True)
        subprocess.run(["cmake", "--install", build], check=True)


if __name__ == "__main__":
    main()
