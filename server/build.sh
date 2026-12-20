#!/bin/sh
# Build the engine and API from the same checkout without starting a service.
set -eu
cd "$(dirname "$0")/.."
for path in Vendor/OrcaSlicer/version.inc Vendor/BambuStudio/src/libslic3r/PrintConfig.cpp; do
  if [ ! -f "$path" ]; then
    echo "Initialize the pinned Vendor/OrcaSlicer and Vendor/BambuStudio submodules first." >&2
    exit 1
  fi
done

# An archive provided by /v1/source has no Git metadata.
if [ -e .git ]; then
  for vendor in Vendor/OrcaSlicer Vendor/BambuStudio; do
    expected=$(git rev-parse "HEAD:$vendor")
    if [ "$(git -C "$vendor" rev-parse HEAD)" != "$expected" ]; then
      echo "Check out the pinned submodule revision for $vendor before building." >&2
      exit 1
    fi
  done
fi

platform=${SLICER_PLATFORM:-$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')}
case "$platform" in
  linux/amd64|linux/arm64) ;;
  *) echo "Use a linux/amd64 or linux/arm64 Docker engine." >&2; exit 1 ;;
esac
jobs=${BUILD_JOBS:-4}
case "$jobs" in
  *[!0-9]*|0*|'') echo "BUILD_JOBS must be a positive integer." >&2; exit 1 ;;
esac
release=$(tr "+" "-" < VERSION)
test -n "$release"
engine="mobile-slicer-engine:$release-linux-${platform#linux/}"
image=${SLICER_BUILD_TAG:-mobile-slicer-server:local}

docker build --platform "$platform" --build-arg "BUILD_JOBS=$jobs" \
  -t "$engine" -f server/Engine.Dockerfile .
docker build --platform "$platform" --build-arg "ENGINE_IMAGE=$engine" \
  --build-arg "SERVER_VERSION=$release" -t "$image" -f server/Dockerfile .
test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")" = "$platform"
printf 'Built %s for %s.\n' "$image" "$platform"
