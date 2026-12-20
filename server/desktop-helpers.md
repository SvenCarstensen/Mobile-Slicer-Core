# Mobile Slicer Helper

Mobile Slicer is an independent, unofficial project. The helper lets an iPad use a computer on the home network for slicing. It runs OrcaSlicer 2.5.4 inside a local worker and returns the result to the tablet. You only need one helper or [Docker server](README.md) per trusted household.

Check [GitHub Releases](https://github.com/SvenCarstensen/Mobile-Slicer-Core/releases) for available installers and checksums. On the iPad, pairing requires Mobile Slicer **0.4.2 (18)** or later. Check your build number in TestFlight. The [client source](https://github.com/SvenCarstensen/Mobile-Slicer) may be ahead of the public beta.

## Connect an iPad

1. Install the package for your computer and open **Mobile Slicer Helper**. Allow access on your private network. Keep the computer awake.
2. Connect your iPad to the same home network. Choose **Find a computer**, allow local network access and tap the computer's name.
3. On the computer, open **Connect iPad**. Compare the six digits on both screens. Select the matching request and choose **Confirm matching code**. Decline unexpected requests. Codes expire after two minutes.
4. Choose a printer on the iPad, import a model and tap **Slice**. The computer displays the progress. Inspect the result on your tablet.

If the name is missing, open **Connect iPad** on the computer. Choose the address of the home network if several are listed. Tap **Scan pairing QR code** on your iPad and point the camera at the computer. Confirm the matching code as above. Guest Wi-Fi and client isolation can block both methods. Use a network that permits the two devices to communicate. No router port forwarding is required.

Closing the status window leaves the helper running. Restore it from the Dock or taskbar. **Start at login** is optional and applies to the signed-in user. Select **Stop helper and exit** before shutting down or uninstalling. To revoke access, choose a device under **Connected devices** and click **Remove device**. A new computer or a changed identity requires a fresh pairing.

## Installer targets

| Platform | Package | How to start |
| --- | --- | --- |
| macOS 13 or later on Apple Silicon | Installer app in a ZIP file | Unzip, open **Mobile Slicer Helper Installer**, then choose **Install and Open**. It installs in your user Applications folder |
| Windows x64 | `.exe` per-user installer | Use the Start menu or launch from the installer |
| Ubuntu 24.04 desktop, amd64 or arm64 | `.deb` | Install with the graphical package manager, then open the applications menu |

Each package contains its own engine, worker, runtime, native libraries, fonts, profiles, translations, notices and corresponding source archive. Installation and use require no additional slicer, Docker, separately installed Python or Rust, account or public server. An active desktop session and a reachable private IPv4 network are required for the graphical workflow. The CI workflow produces development packages for testing. Use the release notes to check signing and notarization for published downloads.

## Connection and storage

The helper advertises `_mobileslicer._tcp.local.` via Bonjour on private IPv4 interfaces. The advertisement carries the service endpoint, protocol version and SHA-256 TLS certificate fingerprint. A QR code carries equivalent connection information. Neither contains a bearer token. A new pairing uses `POST /v1/pair/start` and polls `GET /v1/pair/status` for one-time approval. The iPad checks the certificate fingerprint, saves the paired identity and token in Keychain, and can find the computer again after an address or port change.

The helper stores its private TLS identity and authorized device records under the signed-in user's application data. Keep them private. Revoke a lost device in the helper. Paired users share a trusted slicing service. Use a different installation for separate trust domains. The [job API](README.md#protocol-and-source) matches the Docker service. The helper exposes the corresponding source at `GET /v1/source`. Models, tokens and local identity files are excluded from that archive.

## Build and verification

Follow the [build instructions](../packaging/README.md) and the [isolated iPad integration test](tests/ipad-discovery.md). The optional `--headless` mode is for test hosts with an existing pairing. New users should pair in the graphical interface.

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
