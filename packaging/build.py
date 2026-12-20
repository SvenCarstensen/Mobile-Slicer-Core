"""Freeze the helper on the target OS and verify the assembled program before packaging."""
import argparse
import hashlib
import runpy
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "Mobile Slicer Helper"
BUNDLE = "de.appcreation.mobileslicer.helper"
SERVICE = "slicer-service"
EXE = ".exe" if os.name == "nt" else ""
VERSION = (ROOT / "VERSION").read_text().strip()
BUILD = ROOT / "Build"
ARTIFACTS = ROOT / "Artifacts"
RES = ROOT / "Vendor/OrcaSlicer/resources"


def copy_tree_files(source, dest, pattern):
    files = sorted(source.glob(pattern))
    if not files:
        raise FileNotFoundError(f"Missing packaged input {source}/{pattern}")
    dest.mkdir(parents=True, exist_ok=True)
    for item in files:
        if not item.is_file() or item.is_symlink() or (dest / item.name).exists():
            raise ValueError(f"Invalid or duplicate resource {item.name}")
        shutil.copyfile(item, dest / item.name)


def stage(dest, archive):
    assets = dest / "slicer-assets"
    for folder in ("profiles", "l10n"):
        copy_tree_files(ROOT / "resources/assets" / folder, assets, "*.json")
    shutil.copyfile(ROOT / "server/fields.json", assets / "fields.json")
    for folder, pattern in [("info", "*.json"), ("flush", "*.txt"),
                            ("filament_mixing", "standard_color_recipes.json")]:
        copy_tree_files(RES / folder, dest / "engine/resources" / folder, pattern)
    shutil.copyfile(RES / "fonts/NanumGothic-Bold.ttf", dest / "engine/font.ttf")
    licenses = dest / "licenses"
    copy_tree_files(ROOT / "resources/assets/licenses", licenses, "*.txt")
    shutil.copyfile(RES / "fonts/OFL.txt", licenses / "NanumGothic-OFL.txt")
    shutil.copyfile(ROOT / "LICENSE", licenses / "AGPL-3.0.txt")
    shutil.copyfile(ROOT / "LICENSING.md", licenses / "LICENSING.md")
    for folder in (Path(os.__file__).parent, Path(sys.base_prefix), Path(sys.base_prefix) / "lib"):
        if (folder / "LICENSE.txt").is_file():
            shutil.copyfile(folder / "LICENSE.txt", licenses / "Python.txt")
            break
    if sys.platform == "linux":
        for notice in Path("/usr/share/doc").glob("*/copyright"):
            if notice.is_file():
                shutil.copyfile(notice, licenses / ("ubuntu-" + notice.parent.name + ".txt"))
    inventory = {}
    for dist in distributions():
        name = dist.metadata["Name"]
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            raise ValueError("Invalid package name")
        inventory[name] = dist.version
        for file in dist.files or []:
            if (not file.name.lower().startswith(("license", "copying", "notice"))
                    or not any(p.endswith(".dist-info") for p in file.parts)):
                continue
            entry = Path(dist.locate_file(file))
            if entry.is_file():
                shutil.copyfile(entry, licenses / (name + "-" + file.name))
    (licenses / "python-environment.json").write_text(json.dumps(inventory, indent=2, sort_keys=True))
    shutil.copyfile(archive, dest / "slicer-source.tar.gz")


def check(executable, mode="--self-test"):
    """Run from a blank profile with no command-line tools on PATH."""
    with tempfile.TemporaryDirectory() as home:
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SYSTEMROOT", "LANG") if k in os.environ}
        for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR",
                  "XDG_DATA_HOME", "XDG_CONFIG_HOME", "PATH"):
            env[k] = home
        subprocess.run([executable, mode], env=env, cwd=home, stdin=subprocess.DEVNULL,
                       timeout=210, check=True)


def package_linux(app, output, arch):
    base = output / "deb"
    base.mkdir()
    folder = base / "opt/mobile-slicer-helper"
    shutil.copytree(app, folder, symlinks=True)
    shutil.copyfile(ROOT / "resources/desktop/helper.png", folder / "helper.png")
    meta = base / "DEBIAN"
    meta.mkdir()
    (meta / "control").write_text(
        f"Package: mobile-slicer-helper\nVersion: {VERSION.replace('+','-')}\nArchitecture: {arch}\n"
        "Maintainer: Mobile Slicer contributors\nSection: utils\nPriority: optional\n"
        "Description: Mobile Slicer Helper for your home network\n")
    desktop = base / "usr/share/applications"
    desktop.mkdir(parents=True)
    (desktop / "mobile-slicer-helper.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Mobile Slicer Helper\n"
        'Exec="/opt/mobile-slicer-helper/Mobile Slicer Helper"\n'
        "Icon=/opt/mobile-slicer-helper/helper.png\n"
        "Categories=Utility;\nTerminal=false\nStartupNotify=true\n")
    artifact = ARTIFACTS / f"Mobile-Slicer-Helper-{VERSION}-linux-{arch}.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "-z3", "--build", base, artifact], check=True)
    return artifact


def package_mac(app):
    info = app / "Contents/Info.plist"
    metadata = plistlib.loads(info.read_bytes())
    version, build = VERSION.split("+")
    metadata.update(CFBundleShortVersionString=version, CFBundleVersion=build,
                    CFBundleName=NAME, CFBundleDisplayName=NAME, CFBundleExecutable=NAME,
                    NSBonjourServices=["_mobileslicer._tcp"],
                    NSLocalNetworkUsageDescription="Connect your iPad to this computer for local slicing.")
    info.write_bytes(plistlib.dumps(metadata))
    # Local ad-hoc signature. A public release additionally needs Developer ID and notarization.
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    check(app / "Contents/MacOS" / NAME)
    check(app / "Contents/MacOS" / NAME, "--ui-test")
    artifact = ARTIFACTS / f"Mobile-Slicer-Helper-{VERSION}-macos-{platform.machine()}.pkg"
    subprocess.run(["pkgbuild", "--component", app, "--install-location", "/Applications",
                    "--identifier", BUNDLE, "--version", version + "." + build, artifact], check=True)
    return artifact


def build_frontend(output):
    manifest = ROOT / "desktop/Cargo.toml"
    if not re.search(r'(?m)^version = "' + re.escape(VERSION) + '"$', manifest.read_text()):
        raise ValueError("Desktop and Core package versions disagree.")
    env = dict(os.environ, CARGO_TARGET_DIR=str(BUILD / "rust-ui"))
    if sys.platform == "win32":
        from PyInstaller.building.icon import normalize_icon_type
        env["MOBILE_SLICER_WIN_ICON"] = str(normalize_icon_type(
            str(ROOT / "resources/desktop/helper.png"), ("ico",), "ico", str(output)))
    for mode in ("test", "build"):
        subprocess.run(["cargo", mode, "--manifest-path", manifest, "--release", "--locked"],
                       cwd=ROOT, env=env, check=True)
    collect = runpy.run_path(str(ROOT / "packaging/rust_notices.py"))["collect"]
    collect(output / "rust-notices")
    return BUILD / "rust-ui/release" / ("mobile-slicer-helper" + EXE)


def freeze(args):
    with tempfile.TemporaryDirectory(prefix="helper-", dir=BUILD) as temp:
        output = Path(temp)
        frontend = args.frontend or build_frontend(output)
        payload = output / "payload"
        stage(payload, args.source)
        notices = (BUILD if args.frontend else output) / "rust-notices"
        if not (notices / "crates.json").is_file():
            raise ValueError("Missing Rust component notices")
        shutil.copytree(notices, payload / "licenses/rust")
        binaries = [args.engine.resolve()]
        if sys.platform == "win32":
            binaries = sorted(args.engine.parent.resolve().glob("*.dll"))
        cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--clean",
               "--name", SERVICE, "--specpath", output, "--distpath", output / "dist", "--workpath", output / "work",
               "--paths", ROOT / "server", "--collect-all", "zeroconf",
               "--exclude-module", "tkinter", "--exclude-module", "PIL",
               "--add-data", f"{payload}:payload"]
        for binary in binaries:
            cmd.extend(["--add-binary", f"{binary}:payload/engine"])
        if sys.platform in ("win32", "darwin"):
            cmd.extend(["--icon", ROOT / "resources/desktop/helper.png"])
        if sys.platform == "linux":
            # PyInstaller assumes a desktop with system graphics libraries. The
            # OpenCV bridge needs these even when slicing with no display.
            libdir = Path("/usr/lib") / sysconfig.get_config_var("MULTIARCH")
            for name in ("libGL.so.1", "libGLX.so.0", "libGLdispatch.so.0", "libxcb.so.1",
                         "libXau.so.6", "libXdmcp.so.6", "libbsd.so.0", "libmd.so.0"):
                cmd.extend(["--add-binary", f"{libdir / name}:."])
        if sys.platform == "darwin":
            cmd.extend(["--windowed", "--osx-bundle-identifier", BUNDLE])
        if sys.platform == "win32":
            cmd.extend(["--console", "--manifest", ROOT / "packaging/windows.manifest"])
        cmd.append(ROOT / "server/desktop.py")
        subprocess.run(cmd, check=True, cwd=ROOT)
        app = output / "dist" / SERVICE
        if sys.platform == "darwin":
            bundle = output / "dist" / (NAME + ".app")
            app.with_suffix(".app").rename(bundle)
            shutil.copy2(frontend, bundle / "Contents/MacOS" / NAME)
            artifact = package_mac(bundle)
        elif sys.platform == "win32":
            shutil.copy2(frontend, app / (NAME + EXE))
            check(app / (NAME + ".exe"))
            check(app / (NAME + ".exe"), "--ui-test")
            prefix = "Mobile-Slicer-Helper-" + VERSION + "-windows-x64"
            subprocess.run(["iscc", f"/DInputDir={app}", f"/DRelease={VERSION.split('+')[0]}",
                            f"/O{ARTIFACTS}", f"/F{prefix}", ROOT / "packaging/helper.iss"], check=True)
            artifact = ARTIFACTS / (prefix + ".exe")
        elif sys.platform == "linux":
            shutil.copy2(frontend, app / NAME)
            check(app / NAME)
            arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
            artifact = package_linux(app, output, arch)
        else:
            raise ValueError("Unsupported operating system")
        with artifact.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        artifact.with_suffix(artifact.suffix + ".sha256").write_text(
            f"{digest}  {artifact.name}\n", encoding="utf-8", newline="\n",
        )
        print("Created", artifact)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--frontend", type=Path, help="Prebuilt Rust executable from the Linux packaging stage")
    parser.add_argument("--source", type=Path, default=BUILD / "slicer-source.tar.gz")
    args = parser.parse_args()
    if not args.engine.is_file() or not args.source.is_file():
        parser.error("Build the native engine and matching source archive first.")
    BUILD.mkdir(exist_ok=True)
    ARTIFACTS.mkdir(exist_ok=True)
    freeze(args)
