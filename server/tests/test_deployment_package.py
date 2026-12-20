"""Verify deployment artifacts using synthetic Docker archives without a daemon."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import package as deployment


def docker_export(path, tag):
    with tarfile.open(path, 'w') as archive:
        def add(data, name=None):
            blob = json.dumps(data).encode()
            digest = hashlib.sha256(blob).hexdigest()
            info = tarfile.TarInfo(name or "blobs/sha256/" + digest)
            info.size = len(blob)
            archive.addfile(info, BytesIO(blob))
            return {"digest": "sha256:" + digest}

        config = add({"architecture": "amd64", "os": "linux"})
        manifest = add({"config": config})
        index = add({"manifests": [manifest]})
        add({"manifests": [index]}, "index.json")
        add([{"Config": "blobs/sha256/" + config["digest"][7:],
              "RepoTags": [tag]}], "manifest.json")
        return [v["digest"] for v in (config, manifest, index)]


class DeploymentPackageTest(unittest.TestCase):
    def test_only_accept_matching_architecture_and_saved_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar"
            expected = docker_export(path, "example:local")
            for identity in expected:
                ids = deployment.image_ids(path, "example:local", "linux/amd64", identity)
                self.assertEqual(sorted(expected), ids)
            for tag, platform, identity in (
                ("other:local", "linux/amd64", expected[0]),
                ("example:local", "linux/arm64", expected[0]),
                ("example:local", "linux/amd64", "sha256:" + "0" * 64),
            ):
                with self.assertRaises(ValueError):
                    deployment.image_ids(path, tag, platform, identity)

    def test_bundle_is_allowlisted_and_has_checksums_and_no_host_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for filename in (*deployment.FILES, ".env", "slicer_token", "private.key"):
                (root / filename).write_text(filename)
            output = root / "release"
            tag = "mobile-slicer-server:0.4.2-17-linux-amd64"
            identity = docker_export(root / "test.tar", tag)[-1]

            def call(command, **_kwargs):
                if command[:3] == ["docker", "image", "save"]:
                    docker_export(Path(command[-2]), command[-1])

            with (patch.object(deployment, "SERVER", root),
                  patch.object(deployment, "release", return_value="0.4.2-17"),
                  patch.object(deployment.subprocess, "run", side_effect=call),
                  patch.object(deployment.subprocess, "check_output", return_value=identity)):
                archive = deployment.make_bundle("linux/amd64", output)
                with self.assertRaises(FileExistsError):
                    deployment.make_bundle("linux/amd64", output)

            self.assertEqual(archive.with_suffix(".tar.sha256").read_text().split()[0],
                             deployment.sha256(archive))
            with tarfile.open(archive) as tar:
                files = {Path(p.name).name: tar.extractfile(p).read() for p in tar}
                self.assertEqual(set(files), set(deployment.FILES) | {
                    "platform", "image.tar.gz", "image.ref", "image.id", "SHA256SUMS"})
                self.assertEqual(files["image.ref"].decode().strip(), tag)
                self.assertEqual(files["platform"], b"linux/amd64\n")
                checks = files.pop("SHA256SUMS").decode().splitlines()
                self.assertEqual(checks, [hashlib.sha256(files[f]).hexdigest() + "  " + f
                                          for f in sorted(files)])
                self.assertEqual(tar.getmember(archive.stem + "/install.sh").mode, 0o755)
