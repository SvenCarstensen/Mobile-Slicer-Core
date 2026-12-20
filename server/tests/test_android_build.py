"""Verify Android package provenance and NDK selection without building the engine."""

import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import android_ndk
import package_engine


class AndroidBuildTest(unittest.TestCase):
    revision = "a" * 40
    abi = "arm64-v8a"

    def test_selects_pinned_toolchain_with_multiple_ndks_installed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sdk = root / "sdk"
            for version in (android_ndk.ANDROID_NDK_VERSION, "29.0.1"):
                ndk = sdk / "ndk" / version
                toolchain = ndk / "build/cmake/android.toolchain.cmake"
                toolchain.parent.mkdir(parents=True)
                toolchain.touch()
                (ndk / "source.properties").write_text(f"Pkg.Revision = {version}\n", encoding="utf-8")
            with patch.dict(os.environ, {"ANDROID_NDK_HOME": str(sdk / "ndk/29.0.1"),
                                         "ANDROID_HOME": str(sdk)}, clear=True):
                with patch.object(Path, "home", return_value=root):
                    self.assertEqual(android_ndk.find_ndk(), sdk / "ndk" / android_ndk.ANDROID_NDK_VERSION)
                    (sdk / "ndk" / android_ndk.ANDROID_NDK_VERSION / "source.properties").unlink()
                    with self.assertRaisesRegex(RuntimeError, android_ndk.ANDROID_NDK_VERSION):
                        android_ndk.find_ndk()

    def test_packaging_rejects_revised_or_modified_build_archives(self):
        with TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            archive = base / "orca-engine/libPlateBambuBridge.a"
            archive.parent.mkdir()
            archive.write_bytes(b"engine archive")
            stamp = package_engine.android_build_stamp(base)
            manifest = package_engine.android_build_manifest(base, self.revision, self.abi, [archive])
            stamp.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(package_engine.verify_android_build(base, self.revision, self.abi), [archive])
            with self.assertRaisesRegex(ValueError, "Android build inputs changed"):
                package_engine.verify_android_build(base, "b" * 40, self.abi)
            archive.write_bytes(b"changed archive")
            with self.assertRaisesRegex(ValueError, "Android build inputs changed"):
                package_engine.verify_android_build(base, self.revision, self.abi)

    def test_package_provenance_matches_installed_library(self):
        with TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            output = base / "libplate_bambu.so"
            output.write_bytes(b"engine library")
            package = base / "package"
            installed = package_engine.install_package(package, output, self.revision, self.abi)
            metadata = json.loads((package / "provenance/arm64-v8a.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata, {
                "core_revision": self.revision,
                "abi": self.abi,
                "ndk_version": android_ndk.ANDROID_NDK_VERSION,
                "sha256": hashlib.sha256(installed.read_bytes()).hexdigest(),
            })


if __name__ == "__main__":
    unittest.main()
