# syntax=docker/dockerfile:1
ARG ENGINE_IMAGE=mobile-slicer-engine:local
FROM ${ENGINE_IMAGE} AS tools
USER root
WORKDIR /work
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-tk python3-dev binutils file xz-utils \
 && python3 -m venv /venv
COPY packaging/requirements.txt packaging/
RUN /venv/bin/pip install --no-cache-dir -r packaging/requirements.txt
FROM tools AS package
COPY VERSION LICENSE LICENSING.md ./
COPY packaging/ packaging/
COPY resources/assets/ resources/assets/
COPY Vendor/OrcaSlicer/resources/fonts/OFL.txt Vendor/OrcaSlicer/resources/fonts/NanumGothic-Bold.ttf Vendor/OrcaSlicer/resources/fonts/
RUN cp -R /opt/engine/resources/. Vendor/OrcaSlicer/resources/
COPY server/*.py server/fields.json server/
COPY Build/slicer-source.tar.gz Build/
RUN --network=none /venv/bin/python packaging/build.py --engine /opt/engine/libplate_bambu.so
FROM ubuntu:24.04 AS verify
COPY --from=package /work/Artifacts/ /check/
RUN --network=none dpkg -i /check/*.deb && "/opt/mobile-slicer-helper/Mobile Slicer Helper" --self-test
FROM scratch
COPY --from=verify /check/ /
