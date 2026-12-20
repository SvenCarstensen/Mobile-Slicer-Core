# syntax=docker/dockerfile:1
FROM ubuntu:24.04 AS dependencies

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates ccache clang-18 cmake curl g++ lld-18 ninja-build patch pkg-config python3 unzip \
    libboost-date-time-dev libboost-filesystem-dev libboost-iostreams-dev libboost-locale-dev \
    libboost-log-dev libboost-nowide-dev libboost-regex-dev libboost-system-dev libboost-thread-dev \
    libcereal-dev libdraco-dev libexpat1-dev libfreetype-dev libgmp-dev libjpeg-dev libmpfr-dev \
    libnlopt-cxx-dev libocct-data-exchange-dev libocct-visualization-dev libopencv-dev \
    libpng-dev libssl-dev libtbb-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

ENV CC=clang-18 CXX=clang++-18
ARG TARGETARCH
ARG BUILD_JOBS=4
WORKDIR /src

COPY scripts/build_engine.py scripts/android_ndk.py scripts/
COPY Vendor/BambuStudio/deps/Assimp/ Vendor/BambuStudio/deps/Assimp/
COPY Vendor/BambuStudio/deps/libnoise/libnoise.cmake Vendor/BambuStudio/deps/libnoise/
COPY Vendor/OrcaSlicer/deps/CGAL/CGAL.cmake Vendor/OrcaSlicer/deps/CGAL/
COPY Vendor/OrcaSlicer/deps/Eigen/Eigen.cmake Vendor/OrcaSlicer/deps/Eigen/
COPY server/native/build_dependencies.py server/native/
RUN --mount=type=cache,id=mobile-slicer-downloads,target=/src/Build/downloads,sharing=locked \
    python3 server/native/build_dependencies.py "${BUILD_JOBS}"

FROM dependencies AS build
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libfontconfig-dev \
 && rm -rf /var/lib/apt/lists/*
COPY scripts/prepare_sources.py scripts/
COPY Vendor/BambuStudio/src/libslic3r/PrintConfig.cpp Vendor/BambuStudio/src/libslic3r/
COPY Vendor/OrcaSlicer/version.inc Vendor/OrcaSlicer/
COPY Vendor/OrcaSlicer/src/ Vendor/OrcaSlicer/src/
COPY Vendor/OrcaSlicer/cmake/ Vendor/OrcaSlicer/cmake/
COPY Vendor/OrcaSlicer/deps_src/ Vendor/OrcaSlicer/deps_src/
ARG ORCA_REVISION=74449c731fb5ebcbb13dd950aa2016feef83a76c
RUN python3 scripts/prepare_sources.py --upstream-commit "${ORCA_REVISION}"

COPY Core/ Core/
COPY VERSION ./
COPY server/native/exports.map server/native/
RUN --mount=type=cache,id=mobile-slicer-build-${TARGETARCH},target=/build,sharing=locked \
    cmake -S Core -B /build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS_RELEASE="-O1 -DNDEBUG" \
        -DCMAKE_INSTALL_PREFIX=/opt/slicer-deps -DCMAKE_SHARED_LINKER_FLAGS=-fuse-ld=lld \
 && cmake --build /build --parallel "${BUILD_JOBS}" --target PlateBambuBridge \
 && install -D -m 755 /build/libplate_bambu.so /out/libplate_bambu.so \
 && strip --strip-unneeded /out/libplate_bambu.so

FROM dependencies AS source-archives
RUN --mount=type=cache,id=mobile-slicer-downloads,target=/src/Build/downloads,sharing=locked \
    PYTHONPATH=/src/scripts python3 -c 'from build_engine import fetch; [fetch(name) for name in ("Assimp", "CGAL", "Eigen", "libnoise")]' \
 && mkdir -p /out/sources \
 && cp Build/downloads/Assimp.tar.gz Build/downloads/CGAL.zip Build/downloads/Eigen.zip Build/downloads/libnoise.zip /out/sources/

FROM ubuntu:24.04 AS runtime
ENV LANG=C.UTF-8
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates fonts-dejavu-core python3 python3-venv python-is-python3 \
    libboost-atomic1.83.0 libboost-chrono1.83.0 libboost-date-time1.83.0 libboost-filesystem1.83.0 libboost-iostreams1.83.0 \
    libboost-locale1.83.0 libboost-log1.83.0 libboost-nowide1.83.0 libboost-regex1.83.0 libboost-thread1.83.0 \
    libdraco8 libexpat1 libfreetype6 libgmp10 libgmpxx4ldbl libjpeg-turbo8 libmpfr6 libnlopt0 libnlopt-cxx0 \
    libocct-data-exchange-7.6 libopencv-imgcodecs406t64 libopencv-imgproc406t64 \
    libpng16-16t64 libssl3t64 libtbb12 libtbbmalloc2 zlib1g \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /out/libplate_bambu.so /opt/engine/libplate_bambu.so
COPY --from=source-archives /out/sources/ /opt/engine/sources/
COPY Vendor/OrcaSlicer/resources/info/ /opt/engine/resources/info/
COPY Vendor/OrcaSlicer/resources/flush/ /opt/engine/resources/flush/
COPY Vendor/OrcaSlicer/resources/filament_mixing/ /opt/engine/resources/filament_mixing/
COPY LICENSE /opt/engine/licenses/Mobile-Slicer-AGPL-3.0.txt
COPY resources/assets/licenses/OrcaSlicer-AGPL-3.0.txt resources/assets/licenses/BambuStudio-AGPL-3.0.txt \
     resources/assets/licenses/Native-Dependencies.txt /opt/engine/licenses/
RUN python3 -c 'from ctypes import CDLL, c_char_p; engine = CDLL("/opt/engine/libplate_bambu.so"); engine.bs_engine_version.restype = c_char_p; print(engine.bs_engine_version().decode())'
