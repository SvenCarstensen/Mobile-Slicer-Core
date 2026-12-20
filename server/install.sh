#!/bin/sh
set -eu
umask 077
CDPATH= cd -P -- "$(dirname -- "$0")"

fail() {
  printf '%s\n' "$*" >&2
  exit 1
}

file_stat() {
  stat -c "$1" "$3" 2>/dev/null || stat -f "$2" "$3"
}

require_regular_file() {
  [ ! -L "$1" ] && [ -f "$1" ] && [ -r "$1" ] &&
    [ "$(file_stat '%h' '%l' "$1")" = 1 ] ||
    fail "$1 must be a readable regular file with one link."
}

compose() {
  env_file=$1
  shift
  if [ -n "$override" ]; then
    require_regular_file "$override"
    set -- -f "$override" "$@"
  fi
  docker compose --env-file "$env_file" -f compose.yaml "$@"
}

verify_bundle() {
  require_regular_file SHA256SUMS
  bundle_files=$(LC_ALL=C awk '
    BEGIN {
      split("compose.yaml install.sh image.tar.gz image.ref image.id platform", names)
      for (i in names) required[names[i]] = 1
      split("LICENSE README.md nginx.conf.example compose.macvlan.yaml.example", names)
      for (i in names) optional[names[i]] = 1
    }
    {
      file = substr($0, 67)
      if (length($1) != 64 || $1 ~ /[^0-9a-f]/ || substr($0, 65, 2) != "  " ||
          (!(file in required) && !(file in optional)) || files[file]++) exit 1
    }
    END {
      for (file in required)
        if (!(file in files)) exit 1
      for (file in files) print file
    }
  ' SHA256SUMS) || fail "Invalid bundle checksum manifest."
  for bundle_file in $bundle_files; do
    require_regular_file "$bundle_file"
  done
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c SHA256SUMS >/dev/null || fail "Bundle checksum verification failed."
  else
    shasum -a 256 -c SHA256SUMS >/dev/null || fail "Bundle checksum verification failed."
  fi

  bundle_platform=$(cat platform)
  case "$bundle_platform" in
    linux/arm64|linux/amd64) ;;
    *) fail "Unsupported bundle platform." ;;
  esac

  image=$(cat image.ref)
  tag=${image#mobile-slicer-server:}
  case "$tag" in
    "$image"|*[!A-Za-z0-9._-]*) fail "Invalid offline image tag." ;;
    [0-9]*-linux-"${bundle_platform#linux/}") ;;
    *) fail "The offline image tag must match the bundle platform." ;;
  esac
  [ "${#tag}" -le 128 ] || fail "Invalid offline image tag."

  LC_ALL=C awk '
    length != 71 || $0 !~ /^sha256:[0-9a-f]+$/ { exit 1 }
    END { if (!NR) exit 1 }
  ' image.id || fail "Invalid bundle image ID."

  [ "$bundle_platform" = "$platform" ] ||
    fail "Bundle platform $bundle_platform does not match $platform. Set SLICER_PLATFORM=$bundle_platform to opt in to emulation."
}

image_matches_bundle() {
  inspected=$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' "$image" 2>/dev/null) ||
    return 1
  [ "${inspected%% *}" = "$platform" ] &&
    grep -Fqx "${inspected#* }" image.id
}

validate_settings() {
  compose "$stage/env" config --environment | LC_ALL=C awk -v image="$image" -v platform="$platform" '
    function integer(value, minimum, maximum) {
      return value ~ /^(0|[1-9][0-9]*)$/ && value + 0 >= minimum && value + 0 <= maximum
    }
    function private_bind(address, bytes, i) {
      if (address == "::1") return 1
      if (split(address, bytes, /[.]/) != 4) return 0
      for (i = 1; i <= 4; i++)
        if (!integer(bytes[i], 0, 255)) return 0
      return bytes[1] + 0 == 10 || bytes[1] + 0 == 127 ||
        (bytes[1] + 0 == 172 && bytes[2] + 0 >= 16 && bytes[2] + 0 <= 31) ||
        (bytes[1] + 0 == 192 && bytes[2] + 0 == 168)
    }
    BEGIN {
      settings["SLICER_UID"] = 10001
      settings["SLICER_GID"] = 10001
      settings["SLICER_BIND"] = "127.0.0.1"
      settings["SLICER_PORT"] = 8080
      settings["SLICER_IMAGE"] = ""
      settings["SLICER_PLATFORM"] = ""
    }
    {
      separator = index($0, "=")
      key = substr($0, 1, separator - 1)
      if (key in settings) {
        if (seen[key]++) exit 1
        value = substr($0, separator + 1)
        if (value != "") settings[key] = value
      }
    }
    END {
      uid = settings["SLICER_UID"]
      gid = settings["SLICER_GID"]
      bind = settings["SLICER_BIND"]
      port = settings["SLICER_PORT"]
      if (settings["SLICER_IMAGE"] != image || settings["SLICER_PLATFORM"] != platform ||
          !integer(uid, 1, 4294967294) ||
          !integer(gid, 0, 4294967294) || !private_bind(bind) || !integer(port, 1, 65535))
        exit 1
      print uid, gid, bind, port
    }
  '
}

case "$#:$*" in
  0:) offline=false ;;
  1:--offline) offline=true ;;
  *) fail "Usage: $0 [--offline]" ;;
esac

require_regular_file compose.yaml
override=
if [ -e compose.override.yaml ] || [ -L compose.override.yaml ]; then
  # This override is trusted operator configuration.
  override=compose.override.yaml
  require_regular_file "$override"
fi
for file in .env slicer_token; do
  if [ -e "$file" ] || [ -L "$file" ]; then
    require_regular_file "$file"
  fi
done
stage=.install.lock
mkdir "$stage" || fail "Unable to acquire the install lock in $PWD."
trap 'rm -f "$stage/env" "$stage/token"; rmdir "$stage"' 0
trap 'exit 1' HUP INT TERM

image=mobile-slicer-server:local
daemon_platform=$(docker info --format '{{.OSType}}/{{.Architecture}}')
case "$daemon_platform" in
  linux/aarch64) daemon_platform=linux/arm64 ;;
  linux/x86_64) daemon_platform=linux/amd64 ;;
  linux/*) ;;
  *) fail "Use a Docker daemon running Linux containers." ;;
esac
platform=${SLICER_PLATFORM:-$daemon_platform}
case "$platform" in
  linux/arm64|linux/amd64) ;;
  *) fail "SLICER_PLATFORM must be linux/arm64 or linux/amd64." ;;
esac
if "$offline"; then
  verify_bundle
else
  require_regular_file build.sh
  [ -x build.sh ] || fail "build.sh must be executable."
fi

host_uid=$(id -u)
if [ -f .env ]; then
  # Update the managed lines at the end and preserve user settings.
  awk '
    /^SLICER_IMAGE=[-a-zA-Z0-9_.:]+$/ || /^SLICER_PLATFORM=linux\/(arm64|amd64)$/ {
      managed = managed $0 "\n"
      next
    }
    { printf "%s%s\n", managed, $0; managed = "" }
  ' .env > "$stage/env"
else
  uid=$host_uid
  gid=$(id -g)
  if [ "$host_uid" = 0 ]; then
    uid=10001
    gid=10001
  fi
  bind=${SLICER_BIND:-127.0.0.1}
  port=${SLICER_PORT:-8080}
  case "$bind" in *[!0-9.:]*) fail "SLICER_BIND must be a private or loopback address." ;; esac
  case "$port" in *[!0-9]*) fail "SLICER_PORT must be a TCP port from 1 to 65535." ;; esac
  printf 'SLICER_UID=%s\nSLICER_GID=%s\nSLICER_BIND=%s\nSLICER_PORT=%s\n' \
    "$uid" "$gid" "$bind" "$port" > "$stage/env"
fi
printf 'SLICER_IMAGE=%s\nSLICER_PLATFORM=%s\n' "$image" "$platform" >> "$stage/env"
# Compose gives shell variables precedence over the deployment file.
unset SLICER_UID SLICER_GID SLICER_BIND SLICER_PORT SLICER_IMAGE SLICER_PLATFORM
settings=$(validate_settings) ||
  fail "Check the UID, GID, private or loopback bind address and TCP port in the deployment settings."
read -r SLICER_UID SLICER_GID SLICER_BIND SLICER_PORT <<EOF
$settings
EOF
SLICER_IMAGE=$image
SLICER_PLATFORM=$platform
export SLICER_UID SLICER_GID SLICER_BIND SLICER_PORT SLICER_IMAGE SLICER_PLATFORM
if [ "$host_uid" != 0 ] && [ "$SLICER_UID" != "$host_uid" ]; then
  fail "Run the installer as the user configured in SLICER_UID so the service can read its token."
fi
if [ -f slicer_token ]; then
  LC_ALL=C awk '
    {
      gsub(/^[[:space:]]+|[[:space:]]+$/, "")
      if ($0 == "") next
      if (++tokens != 1 || length < 32 || length > 256 || $0 ~ /[^A-Za-z0-9_-]/) exit 1
    }
    END { if (tokens != 1) exit 1 }
  ' slicer_token || fail "slicer_token must contain a bearer token with 32 to 256 URL-safe characters."
fi

if "$offline"; then
  if ! image_matches_bundle; then
    docker image load -i image.tar.gz
    image_matches_bundle || fail "The loaded image ID or platform does not match the bundle."
  fi
else
  ./build.sh
fi

if [ ! -f slicer_token ]; then
  openssl rand -hex 32 > "$stage/token"
  ln "$stage/token" slicer_token
  rm "$stage/token"
fi
require_regular_file slicer_token
chmod 600 slicer_token
if [ "$host_uid" = 0 ]; then
  chown "$SLICER_UID:$SLICER_GID" slicer_token
fi
if [ -f .env ]; then
  chmod 600 .env
fi
compose "$stage/env" up -d --no-build --pull never --wait
if ! cmp -s "$stage/env" .env; then
  mv -f "$stage/env" .env
fi

printf 'Mobile Slicer is running. Use the address configured in %s.\n' "${override:-.env}"
printf '%s\n' 'Enter the value in slicer_token in the app. Keep it private.'
