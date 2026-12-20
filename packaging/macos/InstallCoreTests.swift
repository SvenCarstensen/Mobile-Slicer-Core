import CryptoKit
import Foundation

private struct TestFailure: Error, CustomStringConvertible { let description: String }

@main
enum InstallCoreTests {
    static func main() {
        do {
            try run()
        } catch {
            FileHandle.standardError.write(Data("Installer test failed: \(error)\n".utf8))
            exit(EXIT_FAILURE)
        }
    }

    private static func run() throws {
        let files = FileManager.default
        let base = files.temporaryDirectory.appendingPathComponent("helper-installer-tests-\(UUID().uuidString)")
        try files.createDirectory(at: base, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: base) }
        let arguments = Array(CommandLine.arguments.dropFirst())
        switch arguments.first {
        case nil:
            try fixtures(in: base)
            print("Installer filesystem and cancellation checks passed.")
        case "--signed-installer" where arguments.count == 2:
            try signedInstaller(URL(fileURLWithPath: arguments[1]), in: base)
            print("The signed installer installed its same-team Helper into an isolated destination.")
        case "--reject-ad-hoc" where arguments.count == 2:
            try rejects("ad-hoc installer signature", when: { $0 is InstallError }) {
                _ = try DeveloperID(installer: URL(fileURLWithPath: arguments[1]))
            }
            print("Production verification rejected the ad-hoc installer.")
        default:
            throw TestFailure(description: "Use --signed-installer or --reject-ad-hoc with an installer app path.")
        }
    }

    private static func require(_ condition: @autoclosure () throws -> Bool, _ label: String) throws {
        guard try condition() else { throw TestFailure(description: label) }
    }

    private static func rejects(_ label: String, when predicate: (Error) -> Bool,
                                _ body: () throws -> Void) throws {
        do { try body() } catch {
            if predicate(error) { return }
            throw error
        }
        throw TestFailure(description: "Expected rejection for \(label).")
    }

    private static func fixtures(in base: URL) throws {
        let files = FileManager.default
        let app = base.appendingPathComponent(helperName)
        try files.createDirectory(at: app, withIntermediateDirectories: false)
        let marker = "fixture-version"
        try Data("trusted new fixture".utf8).write(to: app.appendingPathComponent(marker))
        let archive = base.appendingPathComponent("fixture.zip")
        let ditto = Process()
        ditto.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        ditto.arguments = ["-c", "-k", "--sequesterRsrc", "--keepParent", app.path, archive.path]
        try ditto.run()
        ditto.waitUntilExit()
        try require(ditto.terminationStatus == 0, "Could not make fixture ZIP.")
        let digest = SHA256.hash(data: try Data(contentsOf: archive)).map { String(format: "%02x", $0) }.joined()
        func verify(_ candidate: URL) throws {
            let version = try String(contentsOf: candidate.appendingPathComponent(marker), encoding: .utf8)
            if !version.hasPrefix("trusted ") { throw InstallError.helperSignature }
        }
        let applications = base.appendingPathComponent("Applications")
        let destination = applications.appendingPathComponent(helperName)
        let installedMarker = destination.appendingPathComponent(marker)
        func stage(archive file: URL = archive, checksum: String = digest,
                   cancellation: () throws -> Void = {}) throws -> StagedInstall {
            try StagedInstall(archive: file, digest: checksum, applications: applications,
                              verify: verify, checkCancelled: cancellation)
        }
        func fixtureText() throws -> String { try String(contentsOf: installedMarker, encoding: .utf8) }
        let validationError = { (error: Error) in error is InstallError }
        try rejects("incorrect archive checksum", when: validationError) { _ = try stage(checksum: String(repeating: "0", count: 64)) }
        let linkedArchive = base.appendingPathComponent("linked.zip")
        try files.createSymbolicLink(at: linkedArchive, withDestinationURL: archive)
        try rejects("symlinked archive", when: validationError) { _ = try stage(archive: linkedArchive) }
        var cancellationChecks = 0
        try rejects("cancellation while preparing", when: { $0 is CancellationError }) {
            _ = try stage(cancellation: {
                cancellationChecks += 1
                if cancellationChecks == 2 { throw CancellationError() }
            })
        }
        try require(try files.contentsOfDirectory(atPath: applications.path).isEmpty, "Cancelled preparation left files.")

        do {
            let initial = try stage()
            try require(!initial.replacesHelper, "A first installation requested confirmation.")
            try rejects("cancellation before commit", when: { $0 is CancellationError }) {
                _ = try initial.install(approvedReplacement: false, verify: verify, checkCancelled: { throw CancellationError() })
            }
            try require(!files.fileExists(atPath: destination.path), "The cancelled install created an app.")
            _ = try initial.install(approvedReplacement: false, verify: verify, checkCancelled: {})
        }
        try require(try fixtureText() == "trusted new fixture", "First installation did not copy the verified app.")
        try Data("unrelated fixture".utf8).write(to: installedMarker)
        try rejects("unrelated existing app", when: validationError) { _ = try stage() }
        try require(try fixtureText() == "unrelated fixture", "The unrelated app was changed.")
        try Data("trusted prior fixture".utf8).write(to: installedMarker)
        do {
            let update = try stage()
            try require(update.replacesHelper, "An update did not request confirmation.")
            try rejects("unapproved update", when: { $0 is CancellationError }) {
                _ = try update.install(approvedReplacement: false, verify: verify, checkCancelled: {})
            }
            try require(try fixtureText() == "trusted prior fixture", "The unapproved update replaced the app.")
            _ = try update.install(approvedReplacement: true, verify: verify, checkCancelled: {})
        }
        try require(try fixtureText() == "trusted new fixture", "Approved update failed to replace the app.")
        do {
            let update = try stage()
            try files.moveItem(at: destination, to: base.appendingPathComponent("displaced"))
            try files.createDirectory(at: destination, withIntermediateDirectories: false)
            try Data("trusted concurrent fixture".utf8).write(to: installedMarker)
            try rejects("changed destination", when: validationError) {
                _ = try update.install(approvedReplacement: true, verify: verify, checkCancelled: {})
            }
        }
        try require(try fixtureText() == "trusted concurrent fixture", "The concurrent replacement was overwritten.")
        try files.removeItem(at: destination)
        try files.createSymbolicLink(at: destination, withDestinationURL: app)
        try rejects("symlinked destination", when: validationError) { _ = try stage() }
    }

    private static func signedInstaller(_ installer: URL, in base: URL) throws {
        let trust = try DeveloperID(installer: installer)
        guard let bundle = Bundle(url: installer),
              let archive = bundle.url(forResource: "helper", withExtension: "zip"),
              let checksum = bundle.url(forResource: "helper", withExtension: "sha256") else { throw InstallError.payload }
        let digest = try String(contentsOf: checksum, encoding: .utf8).trimmingCharacters(in: .newlines)
        let applications = base.appendingPathComponent("Applications")
        let staged = try StagedInstall(archive: archive, digest: digest, applications: applications,
                                       verify: trust.verifyHelper, checkCancelled: {})
        let installed = try staged.install(approvedReplacement: false, verify: trust.verifyHelper, checkCancelled: {})
        try trust.verifyHelper(installed)
    }
}
