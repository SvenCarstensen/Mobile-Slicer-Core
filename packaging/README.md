# Build standalone installers

These are build-host instructions. End users only install the finished package and [connect an iPad](../server/desktop-helpers.md). The [manual GitHub Actions workflow](../.github/workflows/helpers.yml) builds test artifacts with SHA-256 files. It does not publish releases.

## Inputs

Use a clean checkout of Mobile-Slicer-Core and the two pinned submodules. Build dependencies may need internet access. Create the source offer from the revision you are packaging, with Python 3.12 or 3.13.

```sh
git submodule update --init --depth 1
python3 packaging/source.py
```

This creates `Build/slicer-source.tar.gz`. The archive contains the committed sources and upstream inputs selected by [source.py](source.py), with revisions in `revisions.json`. To rebuild an existing unmodified source download, extract it, enter the `Mobile-Slicer-Core` directory and copy the original archive to `Build/slicer-source.tar.gz`. Skip the two Git-based input steps. For changes, use the matching Git revision, commit the changes and regenerate the archive. Keep the upstream pins and catalog provenance in sync.

For macOS or Windows use a clean Python virtual environment and install Rust 1.99.1 with Cargo, Git, CMake, Ninja, Perl and a native C++ toolchain. Install build dependencies into the virtual environment only.

```sh
python -m pip install -r packaging/requirements.txt
```

## macOS on Apple Silicon

Use Xcode and its command line tools. Run the following in a graphical login session.

```sh
python scripts/build_engine.py --sdk macos-arm64 --jobs 4
python server/tests/desktop_engine_smoke.py Build/macos-arm64/orca-engine/libplate_bambu.dylib
python packaging/build.py --engine Build/macos-arm64/orca-engine/libplate_bambu.dylib
```

The Rust executable uses eframe and the package includes its service and C++ engine. The test app is signed ad hoc and checked locally. A public release requires separate Developer ID signing for the application and installer, notarization and clean-machine verification.

For the per-user release installer, follow the [macOS installer instructions](macos/README.md) with a signed, notarized and stapled copy of the Helper.

## Windows x64

Use the x64 Native Tools Command Prompt for Visual Studio 2022 with the C++ workload and redistributables. Put Inno Setup 6's ISCC on PATH. Use a short build path and UTF-8 Python mode.

```bat
set PYTHONUTF8=1
python scripts/build_desktop_windows.py --jobs 4
python server/tests/desktop_engine_smoke.py Build/windows-x64/runtime/plate_bambu.dll
python packaging/build.py --engine Build/windows-x64/runtime/plate_bambu.dll
```

The installer targets the current user. Release signing and verification of the signed binaries are separate steps.

## Ubuntu 24.04 amd64 or arm64

Use Docker BuildKit on the target architecture. The build reuses the service's engine image. The resulting desktop package runs directly on the host.

```sh
docker build --build-arg BUILD_JOBS=4 -t mobile-slicer-engine:local -f server/Engine.Dockerfile .
docker build -f packaging/Linux.Dockerfile --output type=local,dest=Artifacts/ .
```

A fresh Ubuntu stage installs the package and runs an offline test. A subsequent stage provides the test display for the window controls. Neither the virtual display nor Docker is installed by the package.

## Acceptance checks

Installers and checksums are written under `Artifacts/`. The installed executable supports `--self-test` for temporary loopback pairing, engine verification, a 20 mm cube, source access and revocation. Run `--ui-test` in a graphical session for the QR and approval controls. Both tests are isolated from regular pairing records. Run the [iPad integration test](../server/tests/ipad-discovery.md) on a Mac. See [the release checklist](../server/desktop-helpers.md#release-checks) before distribution.
