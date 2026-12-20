"""Create the source offer from the committed Core revision and pinned vendors."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = {
    "OrcaSlicer": ["LICENSE*", "version.inc", "cmake", "deps", "deps_src", "src/libslic3r",
                   "src/slic3r/Utils/ColorSpaceConvert.hpp", "resources/info", "resources/flush",
                   "resources/filament_mixing", "resources/fonts/OFL.txt", "resources/fonts/NanumGothic-Bold.ttf",
                   "resources/printers/bambu_filament_ids.json", "resources/profiles", "localization/i18n/de",
                   "localization/i18n/fr", "localization/i18n/es"],
    "BambuStudio": ["LICENSE*", "deps", "src/libslic3r/PrintConfig.cpp", "resources/profiles/BBL"]
}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode().strip()


def build(path):
    if git(ROOT, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit or restore modified Core inputs before packaging.")
    commits = {"Core": git(ROOT, "rev-parse", "HEAD")}
    with tarfile.open(path, "w:gz", compresslevel=3) as out:
        for folder, include in [(".", ["."]), *[("Vendor/" + k, v) for k, v in UPSTREAM.items()]]:
            checkout = ROOT / folder
            if folder != ".":
                revision = git(ROOT, "rev-parse", "HEAD:" + folder)
                if git(checkout, "rev-parse", "HEAD") != revision:
                    raise ValueError("Incorrect vendor checkout " + folder)
                commits[folder] = revision
            gitpath = "Mobile-Slicer-Core/" + (folder + "/" if folder != "." else "")
            command = ["git", "-C", str(checkout), "archive", "--prefix=" + gitpath, "HEAD", "--", *include]
            with subprocess.Popen(command, stdout=subprocess.PIPE) as stream:
                with tarfile.open(fileobj=stream.stdout, mode="r|") as archive:
                    for m in archive:
                        if not m.isfile():
                            continue
                        if m.name.endswith((".p12", ".pfx", ".key", "/slicer_token", "/.env")):
                            raise ValueError("Unexpected private file type in source inputs.")
                        m.uid = m.gid = 0
                        m.uname = m.gname = "root"
                        out.addfile(m, archive.extractfile(m))
                stream.stdout.read()
                if stream.wait():
                    raise RuntimeError("Unable to export " + folder)
        manifest = json.dumps(commits, indent=2).encode()
        info = tarfile.TarInfo("Mobile-Slicer-Core/revisions.json")
        info.size = len(manifest)
        out.addfile(info, io.BytesIO(manifest))
    with path.open("rb") as f:
        print(hashlib.file_digest(f, "sha256").hexdigest(), path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "Build/slicer-source.tar.gz")
    args = parser.parse_args()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    build(args.output)
