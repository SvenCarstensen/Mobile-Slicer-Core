#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    printf 'Usage: %s <Helper ZIP> <new output directory>\n' "$0" >&2
    exit 2
fi

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
project_dir=$(CDPATH= cd -- "$script_dir/../.." && pwd -P)
zip_dir=$(CDPATH= cd -- "$(dirname -- "$1")" && pwd -P)
zip_path=$zip_dir/$(basename -- "$1")
output_parent=$(CDPATH= cd -- "$(dirname -- "$2")" && pwd -P)
output=$output_parent/$(basename -- "$2")
if [ ! -f "$zip_path" ] || [ -L "$zip_path" ]; then
    printf 'The Helper ZIP must be a regular file.\n' >&2
    exit 2
fi
mkdir "$output"

app_name='Mobile Slicer Helper Installer'
bundle_id=de.appcreation.mobileslicer.helper.installer
app="$output/$app_name.app"
resources="$app/Contents/Resources"
archive="$output/$app_name.xcarchive"
version=$(cat "$project_dir/VERSION")
release=${version%+*}
build=${version##*+}
mkdir -p "$app/Contents/MacOS" "$resources" "$archive/Products/Applications"
cp "$zip_path" "$resources/helper.zip"

python3 - "$resources/helper.zip" "$app/Contents/Info.plist" "$archive/Info.plist" \
    "$app_name" "$bundle_id" "$release" "$build" <<'PY'
import datetime
import hashlib
import pathlib
import plistlib
import posixpath
import re
import stat
import sys
import zipfile

payload, info, archive_info = map(pathlib.Path, sys.argv[1:4])
name, identifier, version, build = sys.argv[4:]
helper = "Mobile Slicer Helper.app"
if not re.fullmatch(r"\d+(?:\.\d+){1,2}", version) or not re.fullmatch(r"\d+", build):
    sys.exit("Invalid Helper version in VERSION.")
with zipfile.ZipFile(payload) as archive:
    entries = {}
    symlinks = set()
    for member in archive.infolist():
        parts = member.filename.rstrip("/").split("/")
        if any(part in ("", ".", "..") or "\\" in part for part in parts):
            sys.exit("Unsafe Helper ZIP path.")
        if parts[0] != helper and not (parts[0] == "__MACOSX" and (
            len(parts) == 1 or parts[1] in (helper, "._" + helper)
        )):
            sys.exit("The ZIP must contain a single Mobile Slicer Helper.app.")
        key = tuple(part.casefold() for part in parts)
        if key in entries:
            sys.exit("Duplicate Helper ZIP path.")
        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode):
            target = archive.read(member).decode("utf-8")
            destination = posixpath.normpath(posixpath.join(*parts[:-1], target)) if len(parts) > 1 else target
            if parts[0] != helper or not destination.startswith(helper + "/"):
                sys.exit("A Helper ZIP symlink leaves the app bundle.")
            symlinks.add(key)
        elif stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            sys.exit("Unexpected Helper ZIP entry type.")
        entries[key] = member
    if any(entry[:length] in symlinks for entry in entries for length in range(1, len(entry))):
        sys.exit("A Helper ZIP entry traverses a symlink.")
    helper_info = (helper.casefold(), "contents", "info.plist")
    if helper_info not in entries:
        sys.exit("Missing Helper Info.plist.")
    metadata = plistlib.loads(archive.read(entries[helper_info]))
    if (metadata.get("CFBundleIdentifier"), metadata.get("CFBundleShortVersionString"),
            metadata.get("CFBundleVersion")) != ("de.appcreation.mobileslicer.helper", version, build):
        sys.exit("The Helper ZIP identity or version differs from VERSION.")
    icon_name = metadata.get("CFBundleIconFile", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.icns", icon_name):
        sys.exit("Missing Helper icon name.")
    icon_path = (helper.casefold(), "contents", "resources", icon_name.casefold())
    if icon_path not in entries or icon_path in symlinks:
        sys.exit("Missing Helper icon in the ZIP.")
    icon = archive.read(entries[icon_path])
    if not icon.startswith(b"icns"):
        sys.exit("Invalid Helper icon.")
    (payload.parent / "Installer.icns").write_bytes(icon)

with payload.open("rb") as archive:
    digest = hashlib.file_digest(archive, "sha256").hexdigest()
payload.with_suffix(".sha256").write_text(digest + "\n", encoding="ascii")

plist = {
    "CFBundleDevelopmentRegion": "en",
    "CFBundleExecutable": name,
    "CFBundleIconFile": "Installer.icns",
    "CFBundleIdentifier": identifier,
    "CFBundleInfoDictionaryVersion": "6.0",
    "CFBundleName": name,
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": version,
    "CFBundleVersion": build,
    "LSMinimumSystemVersion": "13.0",
    "NSHighResolutionCapable": True,
}
info.write_bytes(plistlib.dumps(plist))
archive_info.write_bytes(plistlib.dumps({
    "ApplicationProperties": {
        "ApplicationPath": f"Applications/{name}.app",
        "Architectures": ["arm64"],
        "CFBundleIdentifier": identifier,
        "CFBundleShortVersionString": version,
        "CFBundleVersion": build,
    },
    "ArchiveVersion": 2,
    "CreationDate": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    "Name": name,
    "SchemeName": name,
}))
PY

for language in en de fr es; do
    /usr/bin/plutil -lint "$script_dir/$language.lproj/Localizable.strings"
    /usr/bin/ditto "$script_dir/$language.lproj" "$resources/$language.lproj"
done

xcrun swiftc -swift-version 5 -target arm64-apple-macos13.0 -O \
    "$script_dir/InstallCore.swift" "$script_dir/Installer.swift" \
    -o "$app/Contents/MacOS/$app_name"
/usr/bin/codesign --force --sign - --timestamp=none --options runtime "$app"
/usr/bin/codesign --verify --deep --strict "$app"
/usr/bin/ditto "$app" "$archive/Products/Applications/$app_name.app"
printf 'Created %s\nCreated %s\n' "$app" "$archive"
