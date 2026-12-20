"""Collect the locked Rust dependencies and original notices for this target."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "desktop/Cargo.toml"


def collect(dest):
    host = re.search(r"(?m)^host: (\S+)", subprocess.check_output(
        ["rustc", "-vV"], text=True)).group(1)
    metadata = json.loads(subprocess.check_output([
        "cargo", "metadata", "--locked", "--format-version", "1",
        "--manifest-path", MANIFEST, "--filter-platform", host,
    ]))
    dest.mkdir(exist_ok=True, parents=True)
    records = []
    for package in metadata["packages"]:
        if package["id"] == metadata["resolve"]["root"]:
            continue
        folder = Path(package["manifest_path"]).parent
        name = f"{package['name']}-{package['version']}"
        if not re.fullmatch(r"[a-zA-Z0-9._+-]+", name):
            raise ValueError("Invalid Rust dependency name")
        notices = []
        for path in folder.iterdir():
            if not path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT")):
                continue
            if path.is_file() and not path.is_symlink():
                notice = name + "-" + path.name
                shutil.copyfile(path, dest / notice)
                notices.append(notice)
        records.append(dict(package=name, license=package["license"],
                            notices=sorted(notices), source=f"https://crates.io/crates/{package['name']}/{package['version']}"))
    (dest / "crates.json").write_text(json.dumps(records, indent=2, sort_keys=True), encoding="utf-8")
    print("Bundled license inventory for", len(records), "Rust dependencies.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path)
    collect(parser.parse_args().dest)
