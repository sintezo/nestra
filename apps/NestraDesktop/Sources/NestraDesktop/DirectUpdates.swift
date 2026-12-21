#if NESTRA_DIRECT && !NESTRA_SANDBOX
import AppKit
import NestraCore
import Sparkle
import SwiftUI

struct HostUpdateStatus: Decodable, Sendable {
    let enabled: Bool
    let state: String
    let version: String

    enum Action: String, Sendable { case status, enable, disable, check }

    func summary(running: NodeInfo?) -> String {
        if let running, running.capabilities?.contains("managed_host_updates") != true {
            return "Host \(running.version ?? "") · Start with the 0.47 or newer launcher to apply updates."
        }
        let label = switch state {
        case "checking": "Checking for updates…"
        case "ready": "Downloaded · Waiting for a break in work"
        case "restarting": "Verifying the new host…"
        case "rolled_back": "Restored the previous version"
        case "rejected": "Couldn’t verify update · Kept current version"
        case "offline": "Check unavailable · Will retry automatically"
        case "current": "Up to date"
        case "disabled": "Off"
        default: "Automatic checks enabled"
        }
        return running?.version.map { "\($0) · \(label)" } ?? label
    }

    static func run(_ action: Action, resources: URL?, home: String?) async throws -> Self {
        guard let resources, let home, home.hasPrefix("/") else { throw DesktopError("Missing Mac host.") }
        return try await Task.detached {
            let process = Process(), pipe = Pipe()
            let script = resources.appendingPathComponent("host/nestra_ui.py")
            process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            process.arguments = ["python3", "-B", script.path, "update", action.rawValue]
            process.environment = ["HOME": home, "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                                   "PYTHONNOUSERSITE": "1"]
            process.currentDirectoryURL = resources
            process.standardInput = FileHandle.nullDevice
            process.standardError = FileHandle.nullDevice
            process.standardOutput = pipe
            try process.run()
            let timeout = DispatchWorkItem { if process.isRunning { process.terminate() } }
            DispatchQueue.global().asyncAfter(deadline: .now() + 90, execute: timeout)
            defer { timeout.cancel() }
            let data = try pipe.fileHandleForReading.readToEnd() ?? Data()
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { throw DesktopError("Local updater unavailable.") }
            return try JSONDecoder().decode(Self.self, from: data)
        }.value
    }
}

extension Desktop {
    // All local editors and PTYs are owned by the tools sheet. Only accept
    // relaunch from Updates, never from a timer, another panel or an OS prompt.
    func readyToRestart(chat: Conversation?) -> Bool {
        guard case .updates = sheet, !busy, !refreshing, !updates.hostBusy,
              !runs.contains(where: \.isRunning), chat?.sending != true,
              chat?.activeTurn == nil, chat?.unconfirmed == nil,
              chat?.workspace?.jobs.contains(where: \.isBusy) != true else { return false }
        if activeID != nil && chat?.thread.id != activeID { return false }
        return true
    }

    func checkpointForRestart(chat: Conversation?) -> Bool {
        guard readyToRestart(chat: chat) else { return false }
        // Check the receipts of background conversations too. No submission is replayed.
        let preferences = defaults.dictionaryRepresentation()
        for (key, value) in preferences where key.hasPrefix("receipts.host.") {
            for prefix in value as? [String] ?? [] {
                if preferences[prefix] != nil || preferences[prefix + ".unconfirmed"] != nil { return false }
            }
        }
        // Draft writes are best effort during typing. Require a successful round trip
        // through the existing scoped store before handing control to Sparkle.
        var unchecked = compositions
        for thread in threads where !unchecked.isEmpty {
            guard let scope = draftScope(for: thread),
                  let draft = unchecked.removeValue(forKey: scope.storageKey) else { continue }
            guard continuity.loadDraft(for: scope) == draft else { return false }
        }
        guard unchecked.isEmpty else { return false }
        if let activeID { defaults.set(activeID, forKey: selectionKey) }
        persistOfflineSnapshot()
        return defaults.synchronize()
    }
}

@MainActor
final class DirectAppDelegate: NSObject, NSApplicationDelegate {
    weak var app: Desktop?
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let app else { return .terminateNow }
        if case .tools = app.sheet {
            app.issue = "Close the workspace before quitting to protect your edits and shell."
            return .terminateCancel
        }
        if app.updates.restarting && !app.updates.canFinishRestart() {
            app.updates.deferRestart()
            return .terminateCancel
        }
        return .terminateNow
    }
}

@Observable @MainActor
final class DirectUpdates: NSObject, SPUUpdaterDelegate, SPUUserDriver {
    private weak var app: Desktop?
    private let resources: URL?
    private let home: String?

    init(resources: URL? = Bundle.main.resourceURL, home: String? = ProcessInfo.processInfo.environment["HOME"]) {
        self.resources = resources
        self.home = home
        super.init()
    }

    weak var chat: Conversation?
    private var updater: SPUUpdater?
    private var install: (() -> Void)?
    private(set) var restarting = false
    private(set) var enabled = false
    private(set) var host: HostUpdateStatus?
    private(set) var hostBusy = false
    private(set) var hostError = false
    private(set) var message = "Off"
    var staged: Bool { install != nil }

    func start(_ app: Desktop) {
        guard self.app == nil else { return }
        self.app = app
        if !app.defaults.bool(forKey: "updates.offered"), app.sheet == nil {
            app.sheet = .updates
        }
        if app.defaults.bool(forKey: "updates.enabled") { setEnabled(true) }
    }

    func setEnabled(_ value: Bool) {
        if value && updater == nil {
            let engine = SPUUpdater(hostBundle: .main, applicationBundle: .main, userDriver: self, delegate: self)
            _ = engine.clearFeedURLFromUserDefaults()
            do { try engine.start() }
            catch { message = "Can’t start updates. Try again."; return }
            updater = engine
        }
        enabled = value
        app?.defaults.set(value, forKey: "updates.enabled")
        updater?.sendsSystemProfile = false
        updater?.automaticallyDownloadsUpdates = value
        updater?.automaticallyChecksForUpdates = value
        if !staged { message = value ? "Checks every six hours" : "Off" }
    }

    func runHost(_ action: HostUpdateStatus.Action) async {
        guard !hostBusy else { return }
        hostBusy = true
        hostError = false
        defer { hostBusy = false }
        do { host = try await HostUpdateStatus.run(action, resources: resources, home: home) }
        catch {
            // A failed download still leaves a usable local preference.
            if action == .check, let status = try? await HostUpdateStatus.run(.status, resources: resources, home: home) {
                host = status
                hostError = !["checking", "offline", "rejected"].contains(status.state)
            } else {
                hostError = true
                host = nil
            }
        }
    }

    func updater(_ updater: SPUUpdater, mayPerform updateCheck: SPUUpdateCheck) throws {
        guard enabled else { throw DesktopError("Automatic updates are off.") }
        message = "Checking for updates…"
    }

    func updater(_ updater: SPUUpdater, shouldProceedWithUpdate item: SUAppcastItem, updateCheck: SPUUpdateCheck) throws {
        guard enabled, item.signingValidationStatus == .succeeded, item.fileURL?.scheme == "https"
        else { throw DesktopError("Couldn’t verify update.") }
        message = "Downloading \(item.displayVersionString)…"
    }

    func updater(_ updater: SPUUpdater, willInstallUpdateOnQuit item: SUAppcastItem,
                 immediateInstallationBlock handler: @escaping () -> Void) -> Bool {
        stage(version: item.displayVersionString, install: handler)
        return true
    }

    func stage(version: String, install: @escaping () -> Void) {
        self.install = install
        message = "\(version) downloaded · Installs on quit"
    }

    func restart() {
        guard let install, !restarting else { return }
        restarting = true
        guard canFinishRestart() else { deferRestart(); return }
        install()
    }

    func canFinishRestart() -> Bool {
        restarting && NSApp?.modalWindow == nil && NSApp?.windows.contains(where: { $0.attachedSheet != nil }) != true
            && app?.checkpointForRestart(chat: chat) == true
    }

    func deferRestart() {
        restarting = false
        message = "Finish active work and save drafts first. You can also update on quit."
    }

    func updaterShouldRelaunchApplication(_ updater: SPUUpdater) -> Bool {
        guard canFinishRestart() else { deferRestart(); return false }
        return true
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        restarting = false
        install = nil
        guard enabled else { message = "Off"; return }
        if let error = error as NSError? {
            message = error.domain == SUSparkleErrorDomain && error.code == SUError.noUpdateError.rawValue
                ? "Up to date" : "Check failed. We’ll retry automatically."
        }
    }

    // Never present a Sparkle window, force an installation or request elevation
    // during work. The automatic driver stages silent updates independently.
    func show(_ request: SPUUpdatePermissionRequest, reply: @escaping (SUUpdatePermissionResponse) -> Void) {
        reply(SUUpdatePermissionResponse(automaticUpdateChecks: enabled, sendSystemProfile: false))
    }
    func showUpdateFound(with item: SUAppcastItem, state: SPUUserUpdateState, reply: @escaping (SPUUserUpdateChoice) -> Void) {
        message = state.stage == .installing ? "Will install when you quit." : "Manual installation required."
        reply(.dismiss)
    }
    func showUserInitiatedUpdateCheck(cancellation: @escaping () -> Void) {}
    func showUpdateReleaseNotes(with downloadData: SPUDownloadData) {}
    func showUpdateReleaseNotesFailedToDownloadWithError(_ error: Error) {}
    func showUpdateNotFoundWithError(_ error: Error, acknowledgement: @escaping () -> Void) { acknowledgement() }
    func showUpdaterError(_ error: Error, acknowledgement: @escaping () -> Void) { acknowledgement() }
    func showDownloadInitiated(cancellation: @escaping () -> Void) {}
    func showDownloadDidReceiveExpectedContentLength(_ length: UInt64) {}
    func showDownloadDidReceiveData(ofLength length: UInt64) {}
    func showDownloadDidStartExtractingUpdate() {}
    func showExtractionReceivedProgress(_ progress: Double) {}
    func showReady(toInstallAndRelaunch reply: @escaping (SPUUserUpdateChoice) -> Void) { reply(.dismiss) }
    func showInstallingUpdate(withApplicationTerminated terminated: Bool, retryTerminatingApplication: @escaping () -> Void) {}
    func showUpdateInstalledAndRelaunched(_ relaunched: Bool, acknowledgement: @escaping () -> Void) { acknowledgement() }
    func dismissUpdateInstallation() {}
}

struct UpdatePreferences: View {
    let app: Desktop
    private var updates: DirectUpdates { app.updates }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(updates.staged ? "Download future Mac updates" : "Update Nestra for Mac").fontWeight(.semibold)
                            Spacer()
                            Toggle("Update Nestra for Mac", isOn: Binding(
                                get: { updates.enabled }, set: { updates.setEnabled($0) }
                            )).labelsHidden()
                        }
                        Text("Download signed updates from GitHub in the background. Install when you quit or choose to restart.")
                        HStack {
                            Text(updates.message).foregroundStyle(.secondary)
                            Spacer()
                            if updates.staged {
                                Button("Restart and install") { updates.restart() }
                                    .disabled(!app.readyToRestart(chat: updates.chat))
                            }
                        }
                    }.padding(16).insetSurface()
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("Update the local host").fontWeight(.semibold)
                            Spacer()
                            Toggle("Update the local host", isOn: Binding(
                                get: { updates.host?.enabled == true },
                                set: { value in Task { await updates.runHost(value ? .enable : .disable) } }
                            )).labelsHidden().disabled(updates.host == nil || updates.hostBusy)
                        }
                        Text("Download signed host updates and apply them between jobs. Paired Macs keep their own settings.")
                        HStack {
                            if updates.hostBusy { ProgressView().controlSize(.small) }
                            if updates.hostError {
                                Text(updates.host == nil ? "Local updater unavailable. Check Python 3 and retry." : "Check failed. Try again.")
                                    .foregroundStyle(.secondary)
                            } else if let host = updates.host {
                                Text(host.summary(running: app.local && app.online ? app.info : nil)).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if updates.hostError {
                                Button("Retry") { Task { await updates.runHost(updates.host == nil ? .status : .check) } }
                            } else if updates.host?.enabled == true {
                                Button("Check now") { Task { await updates.runHost(.check) } }.disabled(updates.hostBusy)
                            }
                        }
                    }.padding(16).insetSurface()
                }.padding(.horizontal, 26).padding(.bottom, 8)
            }.toggleStyle(.switch)
            DialogFooter {
                if app.local && !app.online {
                    Button("Start local host") {
                        app.perform {
                            try Bootstrap.launch(port: app.port)
                            try await Task.sleep(for: .seconds(1))
                            await app.refresh()
                            if !app.online { throw DesktopError("Couldn’t connect. Check Local connection settings in Manage hosts.") }
                        }
                    }.disabled(app.refreshing || updates.hostBusy)
                } else {
                    Text("Change these choices anytime in Software Updates.")
                        .font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
                Button("Done") { app.sheet = nil }.buttonStyle(DialogButton(primary: true))
            }
        }
        .disabled(updates.restarting)
        .task {
            app.defaults.set(true, forKey: "updates.offered")
            await updates.runHost(.status)
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(12)) } catch { return }
                if updates.host?.enabled == true && !updates.restarting && !updates.hostError {
                    await updates.runHost(.status)
                }
            }
        }
    }
}
#endif
