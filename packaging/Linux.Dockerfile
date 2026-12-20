# syntax=docker/dockerfile:1
ARG ENGINE_IMAGE=mobile-slicer-engine:local
FROM rust:1.99-slim-bookworm@sha256:f2c004e3d2d8b547e8cf7ffbc29205385f4e71d23e53e4e383065db5e9f822cd AS rust-libs
WORKDIR /work
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 pkg-config libxkbcommon-dev libwayland-dev libgl-dev \
 && rm -rf /var/lib/apt/lists/*
COPY desktop/Cargo.toml desktop/Cargo.lock desktop/build.rs desktop/
RUN mkdir -p desktop/src && echo 'fn main() {}' >desktop/src/main.rs \
 && cargo build --manifest-path desktop/Cargo.toml --release --locked -j 4
FROM rust-libs AS native
COPY desktop/src/ desktop/src/
COPY resources/desktop/helper.png resources/desktop/
COPY packaging/rust_notices.py packaging/
RUN touch desktop/src/main.rs \
 && cargo test --manifest-path desktop/Cargo.toml --release --locked -j 4 \
 && cargo build --manifest-path desktop/Cargo.toml --release --locked -j 4 \
 && python3 packaging/rust_notices.py Build/rust-notices
FROM ${ENGINE_IMAGE} AS tools
USER root
WORKDIR /work
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-dev binutils file xz-utils \
 && python3 -m venv /venv
COPY packaging/requirements.txt packaging/
RUN /venv/bin/pip install --no-cache-dir -r packaging/requirements.txt
FROM tools AS package
COPY VERSION LICENSE LICENSING.md ./
COPY packaging/ packaging/
COPY resources/assets/ resources/assets/
COPY resources/desktop/helper.png resources/desktop/
COPY Vendor/OrcaSlicer/resources/fonts/OFL.txt Vendor/OrcaSlicer/resources/fonts/NanumGothic-Bold.ttf Vendor/OrcaSlicer/resources/fonts/
RUN cp -R /opt/engine/resources/. Vendor/OrcaSlicer/resources/
COPY server/*.py server/fields.json server/
COPY --from=native /work/desktop/target/release/mobile-slicer-helper Build/mobile-slicer-helper
COPY --from=native /work/Build/rust-notices/ Build/rust-notices/
COPY Build/slicer-source.tar.gz Build/
RUN --network=none /venv/bin/python packaging/build.py --engine /opt/engine/libplate_bambu.so --frontend Build/mobile-slicer-helper
FROM ubuntu:24.04 AS verify
COPY --from=package /work/Artifacts/ /check/
RUN --network=none dpkg -i /check/*.deb && "/opt/mobile-slicer-helper/Mobile Slicer Helper" --self-test
# Only this temporary build stage needs a virtual display.
FROM verify AS gui
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends xvfb xauth fonts-dejavu-core libgl1-mesa-dri libglx-mesa0 libegl1 libxkbcommon-x11-0 libxcursor1 libxi6 libxrandr2 libxinerama1
RUN --network=none xvfb-run -a "/opt/mobile-slicer-helper/Mobile Slicer Helper" --ui-test
FROM scratch
COPY --from=gui /check/ /
