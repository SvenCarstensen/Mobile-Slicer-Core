"""Installer tests using isolated deployment directories and a fake Docker CLI."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest


SERVER = Path(__file__).resolve().parents[1]
IMAGE = "mobile-slicer-server:0.4.2-17-linux-arm64"
IMAGE_ID = "sha256:" + "a" * 64
CONFIG_ID = "sha256:" + "b" * 64
WRONG_ID = "sha256:" + "c" * 64
TOKEN = "fixture-test-token-abcdefghijklmnopqrstuvwxyz_123"
BUNDLE_FILES = (
    "install.sh", "compose.yaml", "image.tar.gz", "image.ref", "image.id", "platform",
    "compose.macvlan.yaml.example",
)

DOCKER_FIXTURE = """\
#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
keys = ("SLICER_UID", "SLICER_GID", "SLICER_BIND", "SLICER_PORT", "SLICER_IMAGE", "SLICER_PLATFORM", "COMPOSE_PROJECT_NAME")
selected = {key: os.environ[key] for key in keys if key in os.environ}
with Path(os.environ["INSTALL_TEST_LOG"]).open("a") as log:
    print(json.dumps({"args": args, "settings": selected}), file=log)

if args[0] == "info":
    print(os.environ.get("INSTALL_TEST_DAEMON", "linux/aarch64"))
elif args[:2] == ["image", "inspect"]:
    if not Path(os.environ["INSTALL_TEST_LOADED"]).exists() and not os.environ.get("INSTALL_TEST_PRELOADED"):
        sys.exit(1)
    print(os.environ["INSTALL_TEST_IMAGE"])
elif args[:2] == ["image", "load"]:
    Path(os.environ["INSTALL_TEST_LOADED"]).touch()
elif args[:1] == ["compose"]:
    command_index = 7 if args[5:7] == ["-f", "compose.override.yaml"] else 5
    if args[-2:] == ["config", "--environment"]:
        settings = {}
        for line in Path(args[2]).read_text().splitlines():
            if line and not line.startswith("#"):
                key, value = line.split("=", 1)
                settings[key] = value
        settings.update(selected)
        for key, value in settings.items():
            print(f"{key}={value}")
    elif args[command_index] == "up":
        assert args[command_index + 1:] == ["-d", "--no-build", "--pull", "never", "--wait"]
        assert Path("slicer_token").is_file()
        if os.environ.get("INSTALL_TEST_UP_FAIL"):
            sys.exit(1)
    else:
        sys.exit(2)
else:
    sys.exit(2)
"""


class InstallerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.deployment = self.root / "deployment with spaces"
        self.deployment.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "docker.jsonl"
        self.built = self.root / "built"
        self.loaded = self.root / "loaded"
        self.chown_log = self.root / "chown.log"
        for name in ("install.sh", "compose.yaml", "compose.macvlan.yaml.example"):
            shutil.copy2(SERVER / name, self.deployment / name)
        self.executable("docker", DOCKER_FIXTURE)
        self.executable("id", """#!/bin/sh
case "$1" in
  -u) printf '%s\\n' "${INSTALL_TEST_UID:-501}" ;;
  -g) printf '%s\\n' 20 ;;
esac
""")
        self.executable("chown", """#!/bin/sh
printf '%s\\n' "$*" > "$INSTALL_TEST_CHOWN"
""")
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("SLICER_", "COMPOSE_", "INSTALL_TEST_"))
        }
        self.env.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "INSTALL_TEST_LOG": str(self.log),
            "INSTALL_TEST_BUILT": str(self.built),
            "INSTALL_TEST_LOADED": str(self.loaded),
            "INSTALL_TEST_IMAGE": f"linux/arm64 {IMAGE_ID}",
            "INSTALL_TEST_CHOWN": str(self.chown_log),
            "COMPOSE_PROJECT_NAME": "mobile-slicer-install-fixture",
        })

    def executable(self, name, contents):
        path = self.bin / name
        path.write_text(contents)
        path.chmod(0o700)

    def prepare_source(self):
        build = self.deployment / "build.sh"
        build.write_text('#!/bin/sh\nprintf "%s\\n" "$SLICER_PLATFORM" > "$INSTALL_TEST_BUILT"\n')
        build.chmod(0o700)

    def prepare_bundle(self):
        (self.deployment / "image.tar.gz").write_bytes(b"fixture image archive")
        (self.deployment / "image.ref").write_text(IMAGE + "\n")
        (self.deployment / "image.id").write_text(f"{CONFIG_ID}\n{IMAGE_ID}\n")
        (self.deployment / "platform").write_text("linux/arm64\n")
        self.checksum_bundle()

    def checksum_bundle(self):
        manifest = self.deployment / "SHA256SUMS"
        manifest.write_text("".join(
            f"{hashlib.sha256((self.deployment / name).read_bytes()).hexdigest()}  {name}\n"
            for name in BUNDLE_FILES
        ))

    def install(self, *args, **overrides):
        result = subprocess.run(
            [self.deployment / "install.sh", *args],
            cwd=self.root, env=self.env | overrides,
            capture_output=True, text=True, timeout=10,
        )
        self.assertFalse((self.deployment / ".install.lock").exists())
        return result

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def ups(self):
        return [call for call in self.calls() if "up" in call["args"]]

    def test_source_install_and_reinstall_preserve_local_settings(self):
        self.prepare_source()
        result = self.install(SLICER_BIND="192.168.10.31", SLICER_PORT="18880")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.built.read_text(), "linux/arm64\n")
        token_file = self.deployment / "slicer_token"
        config = self.deployment / ".env"
        token = token_file.read_bytes()
        settings = config.read_text()
        self.assertEqual(len(token.strip()), 64)
        self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertIn("SLICER_IMAGE=mobile-slicer-server:local\n", settings)
        self.assertIn("SLICER_PLATFORM=linux/arm64\n", settings)
        config.write_text("# existing settings\n" + settings)
        mtime = config.stat().st_mtime_ns

        result = self.install(SLICER_PORT="1", SLICER_BIND="0.0.0.0", SLICER_IMAGE="unwanted")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(token_file.read_bytes(), token)
        self.assertEqual(config.read_text(), "# existing settings\n" + settings)
        self.assertEqual(config.stat().st_mtime_ns, mtime)
        self.assertNotIn(token.decode().strip(), result.stdout + result.stderr)
        runtime = self.ups()[-1]["settings"]
        self.assertEqual(runtime["COMPOSE_PROJECT_NAME"], self.env["COMPOSE_PROJECT_NAME"])
        self.assertEqual(runtime["SLICER_PORT"], "18880")
        self.assertEqual(runtime["SLICER_BIND"], "192.168.10.31")
        self.assertEqual(runtime["SLICER_IMAGE"], "mobile-slicer-server:local")

    def test_offline_install_persists_image_and_accepts_all_listed_ids(self):
        self.prepare_bundle()
        result = self.install("--offline", INSTALL_TEST_IMAGE=f"linux/arm64 {CONFIG_ID}")
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = (self.deployment / ".env").read_text()
        self.assertIn(f"SLICER_IMAGE={IMAGE}\n", settings)
        self.assertIn("SLICER_PLATFORM=linux/arm64\n", settings)
        self.assertTrue(self.loaded.exists())
        self.assertFalse(self.built.exists())
        self.assertNotIn("compose.override.yaml", self.ups()[0]["args"])
        result = self.install("--offline")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum(call["args"][:2] == ["image", "load"] for call in self.calls()), 1)
        self.assertEqual(len(self.ups()), 2)

    def test_offline_architecture_checks_allow_only_explicit_emulation(self):
        self.prepare_bundle()
        result = self.install("--offline", INSTALL_TEST_DAEMON="linux/x86_64")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SLICER_PLATFORM=linux/arm64", result.stderr)
        self.assertFalse(self.loaded.exists())
        self.assertFalse(self.ups())
        result = self.install("--offline", INSTALL_TEST_DAEMON="linux/x86_64", SLICER_PLATFORM="linux/arm64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ups()[-1]["settings"]["SLICER_PLATFORM"], "linux/arm64")

    def test_checksum_failures_precede_image_loading(self):
        self.prepare_bundle()
        (self.deployment / "image.tar.gz").write_bytes(b"modified archive")
        result = self.install("--offline")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum verification failed", result.stderr)
        self.assertFalse(self.loaded.exists())
        self.assertFalse(self.ups())

        self.checksum_bundle()
        with (self.deployment / "SHA256SUMS").open("a") as manifest:
            manifest.write("0" * 64 + "  ../outside\n")
        result = self.install("--offline")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid bundle checksum manifest", result.stderr)
        self.assertFalse(self.loaded.exists())

    def test_wrong_image_identity_or_platform_prevents_service_start(self):
        self.prepare_bundle()
        for inspection in (f"linux/arm64 {WRONG_ID}", f"linux/amd64 {IMAGE_ID}"):
            with self.subTest(inspection=inspection):
                result = self.install("--offline", INSTALL_TEST_IMAGE=inspection)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("does not match the bundle", result.stderr)
                self.assertFalse(self.ups())
                self.assertFalse((self.deployment / ".env").exists())
                self.assertFalse((self.deployment / "slicer_token").exists())

    def test_unsafe_local_files_prevent_loading_and_preserve_target(self):
        self.prepare_bundle()
        outside = self.root / "outside"
        outside.write_text("untouched")
        outside.chmod(0o644)
        for name in (".env", "slicer_token", "image.tar.gz", "compose.override.yaml"):
            with self.subTest(name=name):
                file = self.deployment / name
                original = file.read_bytes() if file.exists() else None
                if original is not None:
                    file.unlink()
                file.symlink_to(outside)
                result = self.install("--offline")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{name} must be a readable regular file", result.stderr)
                file.unlink()
                if original is not None:
                    file.write_bytes(original)
        (self.deployment / "slicer_token").hardlink_to(outside)
        result = self.install("--offline")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("one link", result.stderr)
        self.assertEqual(outside.read_text(), "untouched")
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o644)
        self.assertFalse(self.loaded.exists())
        self.assertFalse(self.ups())

    def test_public_bind_bad_port_and_invalid_token_fail_before_start(self):
        self.prepare_source()
        for parameters in (
            {"SLICER_BIND": "0.0.0.0"},
            {"SLICER_BIND": "8.8.8.8"},
            {"SLICER_BIND": "192.168.0.256"},
            {"SLICER_BIND": "0177.0.0.1"},
            {"SLICER_BIND": "172.32.0.1"},
            {"SLICER_PORT": "65536"},
            {"SLICER_PORT": "123\nCOMPOSE_PROJECT_NAME=unsafe"},
        ):
            with self.subTest(parameters=parameters):
                result = self.install(**parameters)
                self.assertNotEqual(result.returncode, 0)
        token = self.deployment / "slicer_token"
        bad_token = "malformed fixture token with whitespace"
        token.write_text(bad_token)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("32 to 256 URL-safe characters", result.stderr)
        self.assertNotIn(bad_token, result.stdout + result.stderr)
        self.assertEqual(token.read_text(), bad_token)
        self.assertFalse(self.built.exists())
        self.assertFalse(self.ups())

    def test_failed_upgrade_keeps_previous_configuration_and_token(self):
        self.prepare_bundle()
        config = self.deployment / ".env"
        settings = "SLICER_UID=501\nSLICER_PORT=28080\nSLICER_IMAGE=mobile-slicer-server:older\n"
        config.write_text(settings)
        token = self.deployment / "slicer_token"
        token.write_text(TOKEN + "\n")
        result = self.install("--offline", INSTALL_TEST_UP_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config.read_text(), settings)
        self.assertEqual(token.read_text(), TOKEN + "\n")

    def test_root_uses_unprivileged_service_user_and_repairs_token_permissions(self):
        self.prepare_source()
        token = self.deployment / "slicer_token"
        token.write_text(TOKEN + "\n")
        token.chmod(0o644)
        result = self.install(INSTALL_TEST_UID="0", SLICER_BIND="::1")
        self.assertEqual(result.returncode, 0, result.stderr)
        runtime = self.ups()[0]["settings"]
        self.assertEqual(runtime["SLICER_UID"], "10001")
        self.assertEqual(runtime["SLICER_GID"], "10001")
        self.assertEqual(runtime["SLICER_BIND"], "::1")
        self.assertEqual(self.chown_log.read_text(), "10001:10001 slicer_token\n")
        self.assertEqual(stat.S_IMODE(token.stat().st_mode), 0o600)

    def test_operator_override_is_applied_to_validation_and_startup(self):
        self.prepare_bundle()
        shutil.copyfile(
            self.deployment / "compose.macvlan.yaml.example",
            self.deployment / "compose.override.yaml",
        )
        result = self.install("--offline")
        self.assertEqual(result.returncode, 0, result.stderr)
        compose_calls = [call["args"] for call in self.calls() if call["args"][0] == "compose"]
        self.assertEqual(len(compose_calls), 2)
        for args in compose_calls:
            self.assertEqual(args[3:7], ["-f", "compose.yaml", "-f", "compose.override.yaml"])
        self.assertIn("Use the address configured in compose.override.yaml.", result.stdout)

    def test_macvlan_override_config_removes_published_ports(self):
        docker = shutil.which("docker")
        if docker is None:
            self.skipTest("Docker CLI unavailable")
        version = subprocess.run([docker, "compose", "version"], capture_output=True, timeout=10)
        if version.returncode != 0:
            self.skipTest("Docker Compose unavailable")
        shutil.copyfile(
            self.deployment / "compose.macvlan.yaml.example",
            self.deployment / "compose.override.yaml",
        )
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("COMPOSE_", "SLICER_"))}
        configs = []
        for files in ([], ["-f", "compose.yaml", "-f", "compose.override.yaml"]):
            result = subprocess.run(
                [docker, "compose", *files, "config", "--format", "json"],
                cwd=self.deployment, env=environment, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            configs.append(json.loads(result.stdout))
        automatic, explicit = configs
        self.assertEqual(automatic, explicit)
        slicer = explicit["services"]["slicer"]
        self.assertFalse(slicer.get("ports"))
        self.assertEqual(set(slicer["networks"]), {"lan"})
        self.assertEqual(slicer["networks"]["lan"]["ipv4_address"], "192.168.1.30")
        self.assertEqual(set(explicit["networks"]), {"lan"})
        self.assertEqual(explicit["networks"]["lan"]["name"], "lan")
        self.assertIs(explicit["networks"]["lan"]["external"], True)


if __name__ == "__main__":
    unittest.main()
