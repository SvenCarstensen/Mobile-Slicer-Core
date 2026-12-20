import CryptoKit
import Darwin
import Foundation
import Security

let helperName = "Mobile Slicer Helper.app"
let helperID = "de.appcreation.mobileslicer.helper"
let installerID = helperID + ".installer"

enum InstallError: Error {
    case installerSignature, payload, helperSignature, unsafeLocation, conflict, helperRunning, failed
}

struct DeveloperID {
    let team: String

    init(installer: URL) throws {
        guard let team = Self.verify(installer, identifier: installerID, team: nil) else {
            throw InstallError.installerSignature
        }
        self.team = team
    }

    func verifyHelper(_ app: URL) throws {
        guard Self.verify(app, identifier: helperID, team: team) == team else {
            throw InstallError.helperSignature
        }
    }

    private static func verify(_ app: URL, identifier: String, team: String?) -> String? {
        var expression = """
            identifier "\(identifier)" and anchor apple generic
            and certificate 1[field.1.2.840.113635.100.6.2.6] exists
            and certificate leaf[field.1.2.840.113635.100.6.1.13] exists
            """
        if let team = team { expression += " and certificate leaf[subject.OU] = \"\(team)\"" }
        var requirement: SecRequirement?
        var code: SecStaticCode?
        let flags = SecCSFlags(rawValue: kSecCSCheckNestedCode | kSecCSStrictValidate | kSecCSCheckAllArchitectures)
        guard SecRequirementCreateWithString(expression as CFString, [], &requirement) == errSecSuccess,
              let requirement = requirement,
              SecStaticCodeCreateWithPath(app as CFURL, [], &code) == errSecSuccess,
              let code = code,
              SecStaticCodeCheckValidity(code, flags, requirement) == errSecSuccess else { return nil }
        var information: CFDictionary?
        guard SecCodeCopySigningInformation(code, SecCSFlags(rawValue: kSecCSSigningInformation), &information) == errSecSuccess,
              let info = information as? [String: Any],
              let plist = info[kSecCodeInfoPList as String] as? [String: Any],
              plist["CFBundleIdentifier"] as? String == identifier,
              let actualTeam = info[kSecCodeInfoTeamIdentifier as String] as? String,
              actualTeam.range(of: "^[A-Z0-9]{10}$", options: .regularExpression) != nil else { return nil }
        return actualTeam
    }
}

struct FileIdentity: Equatable {
    let volume: dev_t
    let inode: ino_t

    static func directory(_ url: URL) throws -> FileIdentity? {
        var status = stat()
        if lstat(url.path, &status) != 0 {
            if errno == ENOENT { return nil }
            throw InstallError.unsafeLocation
        }
        guard status.st_mode & S_IFMT == S_IFDIR else { throw InstallError.unsafeLocation }
        return FileIdentity(volume: status.st_dev, inode: status.st_ino)
    }
}

final class StagedInstall {
    private let applications: URL
    private let applicationsIdentity: FileIdentity
    private let scratch: URL
    private let source: URL
    private let sourceIdentity: FileIdentity
    private let existing: FileIdentity?
    private var cleanup = true
    let destination: URL

    var replacesHelper: Bool { existing != nil }

    init(archive: URL, digest: String, applications: URL, verify: (URL) throws -> Void,
         checkCancelled: () throws -> Void) throws {
        let files = FileManager.default
        self.applications = applications
        if try FileIdentity.directory(applications) == nil {
            do {
                try files.createDirectory(at: applications, withIntermediateDirectories: false)
            } catch {
                guard try FileIdentity.directory(applications) != nil else { throw error }
            }
        }
        guard let applicationsIdentity = try FileIdentity.directory(applications) else { throw InstallError.unsafeLocation }
        self.applicationsIdentity = applicationsIdentity
        destination = applications.appendingPathComponent(helperName, isDirectory: true)
        existing = try FileIdentity.directory(destination)
        if existing != nil {
            do { try verify(destination) } catch { throw InstallError.conflict }
        }
        try checkCancelled()
        let scratch = applications.appendingPathComponent(".mobile-slicer-\(UUID().uuidString)", isDirectory: true)
        self.scratch = scratch
        guard mkdir(scratch.path, S_IRWXU) == 0 else { throw InstallError.failed }
        let expansion = scratch.appendingPathComponent("payload", isDirectory: true)
        source = expansion.appendingPathComponent(helperName, isDirectory: true)
        var prepared = false
        defer { if !prepared { try? files.removeItem(at: scratch) } }
        let stagedArchive = scratch.appendingPathComponent("helper.zip")
        try Self.copyVerifiedArchive(from: archive, to: stagedArchive, digest: digest, checkCancelled: checkCancelled)
        try files.createDirectory(at: expansion, withIntermediateDirectories: false)
        try Self.expand(stagedArchive, in: expansion, checkCancelled: checkCancelled)
        let entries = try files.contentsOfDirectory(atPath: expansion.path)
        guard entries == [helperName], let sourceIdentity = try FileIdentity.directory(source) else {
            throw InstallError.payload
        }
        self.sourceIdentity = sourceIdentity
        try verify(source)
        try checkCancelled()
        prepared = true
    }

    deinit { if cleanup { try? FileManager.default.removeItem(at: scratch) } }

    func install(approvedReplacement: Bool, verify: (URL) throws -> Void, checkCancelled: () throws -> Void) throws -> URL {
        guard try FileIdentity.directory(applications) == applicationsIdentity,
              try FileIdentity.directory(destination) == existing else { throw InstallError.conflict }
        if let existing = existing {
            guard approvedReplacement else { throw CancellationError() }
            do { try verify(destination) } catch { throw InstallError.conflict }
            guard try FileIdentity.directory(destination) == existing else { throw InstallError.conflict }
        }
        try verify(source)
        try checkCancelled()
        let descriptor = open(applications.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard descriptor >= 0 else { throw InstallError.unsafeLocation }
        defer { close(descriptor) }
        var directory = stat()
        guard fstat(descriptor, &directory) == 0,
              FileIdentity(volume: directory.st_dev, inode: directory.st_ino) == applicationsIdentity else {
            throw InstallError.unsafeLocation
        }
        let operation = existing == nil ? UInt32(RENAME_EXCL) : UInt32(RENAME_SWAP)
        guard try FileIdentity.directory(source) == sourceIdentity else { throw InstallError.payload }
        if renameatx_np(AT_FDCWD, source.path, descriptor, helperName, operation) != 0 {
            throw errno == EEXIST || errno == ENOENT ? InstallError.conflict : InstallError.failed
        }
        if let existing = existing, (try? FileIdentity.directory(source)) != existing {
            cleanup = false
            if (try? FileIdentity.directory(destination)) == sourceIdentity,
               renameatx_np(AT_FDCWD, source.path, descriptor, helperName, UInt32(RENAME_SWAP)) == 0 {
                cleanup = true
            }
            throw InstallError.conflict
        }
        return destination
    }

    private static func copyVerifiedArchive(from archive: URL, to copy: URL, digest: String,
                                            checkCancelled: () throws -> Void) throws {
        guard digest.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil else { throw InstallError.payload }
        let descriptor = open(archive.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK)
        guard descriptor >= 0 else { throw InstallError.payload }
        let input = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        var status = stat()
        guard fstat(descriptor, &status) == 0, status.st_mode & S_IFMT == S_IFREG,
              FileManager.default.createFile(atPath: copy.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
            throw InstallError.payload
        }
        let output = try FileHandle(forWritingTo: copy)
        defer { try? output.close() }
        var checksum = SHA256()
        while let chunk = try input.read(upToCount: 1024 * 1024), !chunk.isEmpty {
            try checkCancelled()
            checksum.update(data: chunk)
            try output.write(contentsOf: chunk)
        }
        let actual = checksum.finalize().map { String(format: "%02x", $0) }.joined()
        guard actual == digest else { throw InstallError.payload }
    }

    private static func expand(_ archive: URL, in output: URL, checkCancelled: () throws -> Void) throws {
        try checkCancelled()
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ditto")
        process.arguments = ["-x", "-k", "--rsrc", archive.path, output.path]
        process.environment = ["PATH": "/usr/bin", "LC_ALL": "C"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        while process.isRunning {
            do { try checkCancelled() } catch {
                process.terminate()
                process.waitUntilExit()
                throw error
            }
            Thread.sleep(forTimeInterval: 0.05)
        }
        guard process.terminationStatus == 0 else { throw InstallError.payload }
    }
}
