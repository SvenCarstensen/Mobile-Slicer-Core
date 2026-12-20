import AppKit

private func text(_ key: String) -> String { NSLocalizedString(key, comment: "") }

@MainActor
private final class Installer: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 500, height: 190),
                                  styleMask: [.titled, .closable], backing: .buffered, defer: false)
    private let message = NSTextField(wrappingLabelWithString: text("welcome"))
    private let progress = NSProgressIndicator()
    private lazy var cancel = NSButton(title: text("cancel"), target: self, action: #selector(stop))
    private lazy var install = NSButton(title: text("install"), target: self, action: #selector(begin))
    private var work: Task<Void, Never>?
    private var opening = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = text("title")
        window.delegate = self
        window.isReleasedWhenClosed = false
        install.keyEquivalent = "\r"
        cancel.keyEquivalent = "\u{1b}"
        progress.style = .spinning
        progress.controlSize = .small
        progress.isDisplayedWhenStopped = false

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let buttons = NSStackView(views: [progress, spacer, cancel, install])
        buttons.alignment = .centerY
        let heading = NSTextField(labelWithString: text("title"))
        heading.font = .systemFont(ofSize: 20, weight: .semibold)
        let content = NSStackView(views: [heading, message, NSView(), buttons])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 12
        content.translatesAutoresizingMaskIntoConstraints = false
        guard let view = window.contentView else { return }
        view.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: view.leadingAnchor, constant: 24),
            content.trailingAnchor.constraint(equalTo: view.trailingAnchor, constant: -24),
            content.topAnchor.constraint(equalTo: view.topAnchor, constant: 22),
            content.bottomAnchor.constraint(equalTo: view.bottomAnchor, constant: -20),
            message.widthAnchor.constraint(equalTo: content.widthAnchor),
            buttons.widthAnchor.constraint(equalTo: content.widthAnchor),
        ])
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if opening { return false }
        guard work != nil else { return true }
        stop()
        return false
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard work != nil else { return .terminateNow }
        stop()
        return .terminateCancel
    }

    @objc private func stop() {
        guard let work = work else { window.close(); return }
        work.cancel()
        cancel.isEnabled = false
        message.stringValue = text("cancelling")
    }

    @objc private func begin() {
        install.isEnabled = false
        message.stringValue = text("verifying")
        progress.startAnimation(nil)
        work = Task {
            do {
                let preparation = Task.detached(priority: .userInitiated) {
                    let bundle = Bundle.main
                    let trust = try DeveloperID(installer: bundle.bundleURL)
                    guard let archive = bundle.url(forResource: "helper", withExtension: "zip"),
                          let checksum = bundle.url(forResource: "helper", withExtension: "sha256") else {
                        throw InstallError.payload
                    }
                    let digest = try String(contentsOf: checksum, encoding: .utf8).trimmingCharacters(in: .newlines)
                    let applications = FileManager.default.homeDirectoryForCurrentUser
                        .appendingPathComponent("Applications", isDirectory: true)
                    let staged = try StagedInstall(archive: archive, digest: digest, applications: applications,
                                                   verify: trust.verifyHelper, checkCancelled: Task.checkCancellation)
                    return (trust, staged)
                }
                let (trust, staged) = try await withTaskCancellationHandler(operation: {
                    try await preparation.value
                }, onCancel: { preparation.cancel() })
                try Task.checkCancellation()
                if NSWorkspace.shared.runningApplications.contains(where: { $0.bundleIdentifier == helperID }) {
                    showFailure(InstallError.helperRunning)
                    return
                }
                if staged.replacesHelper && !confirmReplacement() { throw CancellationError() }
                try Task.checkCancellation()
                message.stringValue = text("installing")
                let commit = Task.detached(priority: .userInitiated) {
                    try staged.install(approvedReplacement: staged.replacesHelper, verify: trust.verifyHelper,
                                       checkCancelled: Task.checkCancellation)
                }
                let installed = try await withTaskCancellationHandler(operation: {
                    try await commit.value
                }, onCancel: { commit.cancel() })
                cancel.isEnabled = false
                message.stringValue = text("launching")
                work = nil
                opening = true
                launch(installed)
            } catch is CancellationError {
                work = nil
                window.close()
            } catch {
                showFailure(error)
            }
        }
    }

    private func confirmReplacement() -> Bool {
        let confirmation = NSAlert()
        confirmation.messageText = text("replace_title")
        confirmation.informativeText = text("replace_message")
        confirmation.addButton(withTitle: text("cancel"))
        confirmation.addButton(withTitle: text("replace"))
        return confirmation.runModal() == .alertSecondButtonReturn
    }

    private func launch(_ app: URL) {
        NSWorkspace.shared.openApplication(at: app, configuration: NSWorkspace.OpenConfiguration()) { _, error in
            DispatchQueue.main.async {
                self.opening = false
                if error != nil {
                    self.progress.stopAnimation(nil)
                    self.message.stringValue = text("launch_failed")
                    self.cancel.title = text("close")
                    self.cancel.isEnabled = true
                } else {
                    self.window.close()
                }
            }
        }
    }

    private func showFailure(_ error: Error) {
        work = nil
        progress.stopAnimation(nil)
        let key: String
        switch error {
        case InstallError.installerSignature: key = "installer_signature"
        case InstallError.helperSignature: key = "helper_signature"
        case InstallError.payload: key = "invalid_payload"
        case InstallError.helperRunning: key = "quit_first"
        case InstallError.unsafeLocation, InstallError.conflict: key = "destination_conflict"
        default: key = "install_failed"
        }
        message.stringValue = text(key)
        cancel.title = text("close")
        cancel.isEnabled = true
    }
}

@main
enum Main {
    @MainActor static func main() {
        let application = NSApplication.shared
        let installer = Installer()
        application.setActivationPolicy(.regular)
        application.delegate = installer
        application.run()
        withExtendedLifetime(installer) {}
    }
}
