# Mobile Slicer Core

An independent, unofficial project. Not affiliated with or endorsed by OrcaSlicer or Bambu Lab.

This repository contains the AGPL-3.0 slicing engine integration, desktop helper builds, Docker service and Android engine for [Mobile Slicer](https://github.com/SvenCarstensen/Mobile-Slicer). The Flutter client has its own repository.

The desktop application is written in Rust. It manages the window, QR codes, pairing controls and the lifetime of a bundled service over private pipes. The HTTPS API and worker share Python code with Docker. The native OrcaSlicer engine and its integration remain in C++. Each installer includes the runtime and engine. You can build the service without checking out the client.

- **Desktop users** can run the engine directly on a computer on their home network. Choose an installer from [GitHub Releases](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases) and follow the [pairing guide](server/desktop-helpers.md). Each release lists the available platforms and verification status.
- **Server and NAS users** can follow the [Docker installation guide](server/README.md).
- **Android** uses the engine on the tablet. The client repository builds one APK with local slicing enabled by default.

## Building Core

Clone with `git clone --recurse-submodules https://github.com/SvenCarstensen/Mobile-Slicer-Core.git`. In an existing checkout run `git submodule update --init`. The two submodules pin OrcaSlicer 2.5.4 and Bambu Studio compatibility data. The [catalog manifest](resources/assets/profiles/sources.json) records the source revisions. The root `VERSION` sets the Core version independently from Flutter.

Run `python3 -B -m unittest discover -s server/tests` with a C compiler and Python 3.12 or newer on a POSIX build host. Build the Docker service with `sh server/build.sh`. The standalone helpers and Docker deployment use the same v1 job protocol.

Regenerate the reviewed catalogs with `python3 scripts/prepare_profiles.py`, `python3 scripts/prepare_translations.py` and `python3 scripts/prepare_profile_fields.py`. Coordinate field digest changes with the client. The Docker and desktop builds include their own source offer.

Original source was split from [Mobile-Slicer](https://github.com/SvenCarstensen/Mobile-Slicer/tree/98777d7badbfb10b0ef2cb8140d2a6ef01376b3a) with additional working-tree improvements. See [licensing and notices](LICENSING.md).
