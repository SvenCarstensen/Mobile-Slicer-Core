#!/usr/bin/env python3
"""Build a self-contained, single-platform Docker Compose deployment bundle."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

SERVER = Path(__file__).resolve().parent
PROJECT = SERVER.parent
PLATFORMS = ("linux/amd64", "linux/arm64")
FILES = (
    "compose.yaml", "compose.macvlan.yaml.example", "install.sh",
    "LICENSE", "README.md", "nginx.conf.example",
)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def release():
    metadata = (PROJECT / "VERSION").read_text(encoding="utf-8")
    match = re.search(r"^(\d+\.\d+\.\d+)\+(\d+)$", metadata, re.MULTILINE)
    if not match:
        raise ValueError("Expected a numeric app version and build number.")
    return "-".join(match.groups())


def image_ids(path, tag, platform, local_id):
    """Docker stores either the image config ID or an OCI descriptor digest."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", local_id):
        raise ValueError("Invalid local Docker image ID.")
    with tarfile.open(path, "r:") as archive:
        def read(name):
            entry = archive.getmember(name)
            if not entry.isfile() or entry.size > 4 * 1024 * 1024:
                raise ValueError("Unexpected image metadata.")
            return archive.extractfile(entry).read()

        manifest = json.loads(read("manifest.json"))
        if len(manifest) != 1 or not any(
            t in (tag, "docker.io/library/" + tag) for t in manifest[0]["RepoTags"]
        ):
            raise ValueError("Expected a single image with the requested tag.")
        raw = read(manifest[0]["Config"])
        config_id = "sha256:" + hashlib.sha256(raw).hexdigest()
        config = json.loads(raw)
        if f"{config['os']}/{config['architecture']}" != platform:
            raise ValueError("Saved image does not match the requested platform.")
        ids = {config_id}
        if "index.json" in archive.getnames():
            # Walk metadata only. Accept an index/manifest ID only if it leads
            # to this exact image config, excluding attestations and other tags.
            def visit(descriptor, depth=0):
                if depth > 3:
                    raise ValueError("Unexpected OCI index depth.")
                digest = descriptor["digest"]
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                    raise ValueError("Invalid OCI digest.")
                blob = read("blobs/sha256/" + digest[7:])
                if hashlib.sha256(blob).hexdigest() != digest[7:]:
                    raise ValueError("Invalid OCI descriptor.")
                data = json.loads(blob)
                if data.get("config", {}).get("digest") == config_id or any(
                    visit(item, depth + 1) for item in data.get("manifests", [])
                ):
                    ids.add(digest)
                    return True
                return False

            for descriptor in json.loads(read("index.json"))["manifests"]:
                visit(descriptor)
        if local_id not in ids:
            raise ValueError("The tag changed or the saved image identity could not be verified.")
        return sorted(ids)


def make_bundle(platform, output):
    suffix = f"{release()}-{platform.replace('/', '-')}"
    tag = "mobile-slicer-server:" + suffix
    name = "Mobile-Slicer-Server-" + suffix
    output.mkdir(parents=True, exist_ok=True)
    target = output / (name + ".tar")
    checksum = target.with_suffix(".tar.sha256")
    if target.exists() or checksum.exists():
        raise FileExistsError("Use a new output directory to preserve the existing release.")
    subprocess.run(
        ["sh", str(SERVER / "build.sh")], check=True,
        env=dict(os.environ, SLICER_PLATFORM=platform, SLICER_BUILD_TAG=tag),
    )
    local_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True,
    ).strip()
    with tempfile.TemporaryDirectory(dir=output) as temp:
        scratch = Path(temp)
        tree = scratch / name
        tree.mkdir()
        for filename in FILES:
            source = SERVER / filename
            if source.is_symlink() or not source.is_file():
                raise ValueError(f"Expected a regular release file: {filename}")
            shutil.copyfile(source, tree / filename)
        raw = scratch / "docker.tar"
        subprocess.run(["docker", "image", "save", "-o", str(raw), tag], check=True)
        ids = image_ids(raw, tag, platform, local_id)
        with raw.open("rb") as src, gzip.open(tree / "image.tar.gz", "wb", compresslevel=1) as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        raw.unlink()
        for filename, value in (("image.ref", tag), ("image.id", "\n".join(ids)), ("platform", platform)):
            (tree / filename).write_text(value + "\n", encoding="ascii")
        manifest = "".join(f"{sha256(p)}  {p.name}\n" for p in sorted(tree.iterdir()))
        (tree / "SHA256SUMS").write_text(manifest, encoding="ascii")
        bundle = scratch / "deployment.tar"
        with tarfile.open(bundle, "w", format=tarfile.USTAR_FORMAT) as tar:
            for path in sorted(tree.iterdir()):
                member = tarfile.TarInfo(f"{name}/{path.name}")
                member.size = path.stat().st_size
                member.mode = 0o755 if path.name == "install.sh" else 0o644
                with path.open("rb") as src:
                    tar.addfile(member, src)
        digest = sha256(bundle)
        bundle.rename(target)
        checksum.write_text(f"{digest}  {target.name}\n", encoding="ascii")
    print(f"{digest}  {target.name}")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=PLATFORMS)
    parser.add_argument("--output", type=Path, default=PROJECT / "Artifacts" / "docker")
    args = parser.parse_args()
    make_bundle(args.platform, args.output.resolve())
