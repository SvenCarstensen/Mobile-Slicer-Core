# macOS Helper installer app

This Apple Silicon installer runs on macOS 13 or later. It installs and opens Mobile Slicer Helper from the current user's `~/Applications`. It asks before replacing an existing Helper and verifies both copies against the Apple Developer ID chain and the installer's signing team. Cancel before installation to leave the existing app in place.

## Build and sign

Use Xcode and Python 3.12 or later on a Mac. Start with the Developer ID Application-signed and stapled Helper app for the current `VERSION`. Use the same Apple Developer team for the Helper and installer.

```sh
/usr/bin/ditto -c -k --sequesterRsrc --keepParent \
  '/path/to/Mobile Slicer Helper.app' Build/helper-stapled.zip
packaging/macos/build-installer.sh Build/helper-stapled.zip Build/installer-release
```

The output directory must be new. It receives a hardened ad-hoc `.app` and an `.xcarchive`. The build copies the ZIP as a sealed resource and hashes the exact bytes that the installer later extracts. The installer uses the Helper's icon.

Export the `.xcarchive` for Developer ID distribution using Xcode or `xcodebuild -exportArchive`. Use the company's team and automatic signing for Xcode-managed Developer ID signing. Verify the exported app, notarize a ZIP containing it, then staple the exported installer app and create a fresh distribution ZIP using `ditto -c -k --sequesterRsrc --keepParent`. [Apple packaging documentation](https://developer.apple.com/documentation/xcode/packaging-mac-software-for-distribution).

## Verify the install flow

From the repository root, build the test harness with the production installation code.

```sh
xcrun swiftc -swift-version 5 -target arm64-apple-macos13.0 \
  packaging/macos/InstallCore.swift packaging/macos/InstallCoreTests.swift \
  -o Build/installer-core-tests
Build/installer-core-tests
Build/installer-core-tests --signed-installer '/path/to/signed/Mobile Slicer Helper Installer.app'
```

The harness uses a fresh temporary installation directory. The signed test verifies the actual Installer and Helper signatures and commits the Helper with the production installation code. It does not launch the Helper. The fixture tests exercise checksum rejection, symlink rejection, cancellation, confirmation and concurrent destination changes. Use a clean test Mac or VM for Gatekeeper, first launch and the graphical flow.
