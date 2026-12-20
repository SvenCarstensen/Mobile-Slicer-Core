# Mobile Slicer desktop helpers

Mobile Slicer is an independent, unofficial project. This document defines the
planned desktop packages for people who want to install an ordinary application
and slice on their home network. The helper runs the engine directly on the
computer. The existing [Docker service](README.md) remains an alternative for
people who manage a server or NAS. A household only needs one of these options.

## What users should be able to do

1. Install one complete package on a supported Mac, Windows PC or Linux host.
   The installer starts the local slicing service and shows when it is ready.
2. Open Mobile Slicer on the iPad. Select the discovered computer and confirm
   the connection once. If several computers are present, choose one by name.
3. Pick a printer profile, import a model, tap **Slice** and inspect the layers
   on the iPad. The computer runs the job in the background. Users can close
   the helper window and leave the computer unattended.

The host must be awake and reachable from the iPad on the local network.
Neither installation from the complete package nor first use may require
internet access, a cloud account, a connected printer, a command line or
separately installed software. No router changes, domain name, manually
installed certificate or configuration file should be necessary. Explain
any operating system prompt for local network access in the app.

## First use and everyday controls

- Offer **Connect a computer** first. Show the Mac, Windows and Linux download
  choices and use the computer's familiar name in the list. Keep manual server
  settings under **Advanced** for existing Docker installations.
- On the computer, show **Ready to connect** with a **Connect iPad** button.
  Let both devices display the same short confirmation code. Once the user
  approves the match, reconnect automatically on later visits. Never ask
  the user to enter an IP address, port, access token or certificate.
- Show **Ready**, **Slicing** with progress, and **Connected devices** in a
  small status window. Make it clear that closing the window keeps the helper
  running. Provide separate actions to stop the service and remove a device.
- If the computer is unreachable, offer **Try again** and **Scan QR code**.
  Explain how to wake the computer, check the home network or grant local
  network access. Preserve unsaved work when the connection drops.
- Provide the setup, status and recovery text in English, German, French
  and Spanish, matching the app's language choices.

## Packaging contract

Build each installer from Mobile-Slicer-Core alone. Keep the service version,
native engine, resources, dependency manifests, license notices, test models
and package build recipes in Core. The mobile app repository is a protocol
client and is unnecessary for building or running the helper.

| Target | Installer and background operation |
| --- | --- |
| macOS | Signed and notarized package with a background service and a menu bar control |
| Windows | Signed installer with a background service and a notification area control |
| Linux | Complete packages for explicitly supported distribution versions and architectures, with a service that can run without a desktop session |

Include the OrcaSlicer engine, isolated job worker, transitive libraries,
runtime, fonts, printer, filament and process catalogs, translations and
setting definitions. Resolve resources relative to the installed package.
Use only OS components available by default on each supported target.
Include a private runtime if the implementation uses Python. Never invoke
a system Python, Docker, OrcaSlicer desktop, a package manager or a download
to complete the installation or process a job.

The service starts again after a reboot, retains authorized devices across
updates and reports readiness only after loading the engine and required
assets. A sleeping or disconnected host must produce a clear message on
the iPad. Never redirect jobs to an internet service.

## Local connections

Use the existing versioned HTTP API over locally terminated TLS. Include
service discovery in the package where the OS does not provide it. Advertise
only the service name, protocol and endpoint on local interfaces. Discovery
alone never authorizes a client.

Provide a one-time pairing flow that verifies the helper identity and lets the
user confirm a new device. Support a QR code from the helper for networks
where discovery is unavailable. A headless installation needs an equivalent
local pairing option. Keep credentials out of advertisements, URLs and logs.
Remember the paired identity across address changes, support revocation and
require new confirmation after an unexpected identity change.

The iPad client needs discovery, pairing and server identity verification in
addition to the current manual server settings. Preserve existing Docker
connections. Keep local slicing available in the single Android app.

## Release checks

Run these checks for every advertised OS version and architecture. Record
the package hash, OS version, engine version, client version and outcome.

- Use a clean machine with no developer tools, extra runtimes, Docker or
  slicer. Disable internet access before installation and keep LAN access.
  Run the shipped installer. Verify first launch, pairing, restart and update
  without downloading any dependencies or profiles.
- Ask a first-time user to install, pair and slice a sample without a terminal,
  configuration guide or technical help. Check that the normal flow never
  requires the advanced settings. Repeat with automatic discovery unavailable.
- From a separate device on that LAN, verify discovery, pairing, reconnection
  after an address change, rejection of unpaired and revoked devices and
  refusal to trust an unexpected server identity.
- Check the authenticated API v1 health response, compatible engine version,
  feature flags and profile downloads. Import a model and reopen a project
  from the iPad. Check the source offer at `/v1/source` against the release.
- Independently verify a 20 mm cube at 0.2 mm with the bundled P1S profile.
  Check all 100 extrusion layers, the preview and the G-code in the 3MF.
  Repeat with the 1,009,200-triangle fixture. Use the existing
  [smoke test](smoke_test.py) on a separate test machine for the HTTP checks.
- Cancel a long job, confirm cleanup and run a second slice. Verify the
  service remains available when the helper window closes and after reboot.
  Confirm that no test initiates a physical print.
