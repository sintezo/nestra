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
        case "ready": "Downloaded · Checking compatibility or waiting for idle"
        case "deferred": "Waiting for free disk space"
        case "restarting": "Verifying the new host…"
        case "rolled_back": "Restored the previous version"
        case "rejected": "Couldn’t verify update · Kept current version"
        case "offline": "Check unavailable · Will retry automatically"
        case "current": "Up to date"
        case "disabled": "Off"
        default: "Automatic checks enabled"
        }
        if let gateway = running?.version, let worker = running?.hostUpdate?.workerVersion, worker != gateway {
            return "Host \(gateway) · New tasks \(worker) · \(label)"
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
    func restartBlocker(chat: Conversation?, automatic: Bool = false) -> String? {
        if automatic {
            guard sheet == nil, !refreshing, issue == nil, !updates.filtering,
                  chat?.loading != true, chat?.historyError == nil, chat?.workError == nil,
                  !runs.contains(where: { $0.ownerPriority == 0 }) else { return "Waiting for a safe break." }
            if let activeID {
                guard let chat, chat.thread.id == activeID, let scope = chat.scope,
                      scope == draftScope(for: chat.thread), chat.api === api,
                      online || restoredOffline else { return "Waiting for the conversation to load." }
            } else if chat != nil { return "Waiting for the conversation to close." }
        } else {
            guard case .updates = sheet else { return "Open Software Updates first." }
        }
        if let editor = updates.window?.firstResponder as? NSTextView, editor.hasMarkedText() {
            return "Finish composing text before restarting."
        }
        if !updates.sessions.isEmpty { return "End the shell session first." }
        if busy || updates.hostBusy { return "Waiting for the local operation to finish." }
        if chat?.sending == true || chat?.activeTurn != nil || chat?.unconfirmed != nil {
            return "Finish or confirm the current message before restarting."
        }
        if chat?.workspace?.jobs.contains(where: \.isBusy) == true {
            return "Waiting for the current plan to finish."
        }
        if activeID != nil && chat?.thread.id != activeID { return "Waiting for this conversation to load." }
        // A decision/plan may have only a pending request ID. Scan the records
        // themselves so even a missing or stale host index cannot hide one.
        for (key, value) in defaults.dictionaryRepresentation() where key.hasPrefix("turn.") {
            if key.hasSuffix(".pending"), (value as? [String: String])?.isEmpty == true { continue }
            return "Reopen the conversation with a pending message or decision, including on other Macs."
        }
        return nil
    }

    func checkpointForRestart(chat: Conversation?, automatic: Bool = false) -> Bool {
        guard restartBlocker(chat: chat, automatic: automatic) == nil else { return false }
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
        if automatic, let activeID {
            guard defaults.string(forKey: selectionKey) == activeID, let scope = chat?.scope,
                  let saved = continuity.loadSnapshot(origin: scope.origin, nodeId: scope.nodeId,
                      owner: scope.owner, scopes: scope.scopes, permissionsRevision: scope.permissionsRevision,
                      credentialGeneration: scope.credentialGeneration),
                  saved.threads.contains(where: { $0.id == activeID }),
                  !online || saved.activeThreadId == activeID else { return false }
        }
        return defaults.synchronize()
    }
}

@MainActor
final class DirectAppDelegate: NSObject, NSApplicationDelegate {
    weak var app: Desktop?
    func applicationWillFinishLaunching(_ notification: Notification) {
        if CommandLine.arguments.contains(HiddenLaunch.argument) {
            NSApp.hide(nil)
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let app else { return .terminateNow }
        if app.updates.restarting && !app.updates.confirmTermination() {
            app.updates.deferRestart()
            return .terminateCancel
        }
        if case .tools = app.sheet {
            app.issue = "Close the workspace before quitting to protect your edits and shell."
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
    var sessions = Set<UUID>()
    @ObservationIgnored var system = RestartSystem()
    @ObservationIgnored weak var window: NSWindow?
    @ObservationIgnored weak var history: NSView?
    @ObservationIgnored var filtering = false
    @ObservationIgnored private var interval = InvisibleInterval()
    @ObservationIgnored private var timer: Task<Void, Never>?
    @ObservationIgnored private var restore: RestartViewState?
    private var automatic = false
    private var stagedBuild: String?
    private var explicitRequested = false
    private(set) var whenHidden = false
    private var updater: SPUUpdater?
    private var install: (() -> Void)?
    private(set) var restarting = false
    private(set) var enabled = false
    private(set) var host: HostUpdateStatus?
    private(set) var hostBusy = false
    private(set) var hostError = false
    private(set) var message = "Off"
    private(set) var restartNotice: String?
    private(set) var needsManualInstall = false
    var staged: Bool { install != nil }

    func start(_ app: Desktop) {
        guard self.app == nil else { return }
        self.app = app
        whenHidden = app.defaults.bool(forKey: "updates.whenHidden")
        for event in [NSApplication.willUnhideNotification, NSApplication.didBecomeActiveNotification,
                      NSWindow.didDeminiaturizeNotification, NSWindow.didBecomeKeyNotification,
                      NSWindow.didChangeOcclusionStateNotification, NSWindow.willBeginSheetNotification,
                      NSWindow.willCloseNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(resetInterval), name: event, object: nil)
        }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(resetInterval),
                                                         name: NSWorkspace.didWakeNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(revisit),
            name: NSWindow.didBecomeKeyNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(revisit),
            name: NSApplication.didBecomeActiveNotification, object: nil)
        restore = RestartViewState.take(app.defaults, build: system.build)
        if let restore {
            app.showSidebar = restore.sidebar
            app.showWork = restore.work
            restoreFrame()
        }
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
        configureDownloads(value)
    }

    func configureDownloads(_ value: Bool) {
        enabled = value
        if !value { setWhenHidden(false) }
        app?.defaults.set(value, forKey: "updates.enabled")
        updater?.sendsSystemProfile = false
        updater?.automaticallyDownloadsUpdates = value
        updater?.automaticallyChecksForUpdates = value
        if !staged { message = value ? "Checks hourly" : "Off" }
    }

    func checkApp() {
        guard enabled, !staged, let updater, updater.canCheckForUpdates else { return }
        needsManualInstall = false
        updater.checkForUpdatesInBackground()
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
        needsManualInstall = false
        message = "Checking for updates…"
    }

    func updater(_ updater: SPUUpdater, shouldProceedWithUpdate item: SUAppcastItem, updateCheck: SPUUpdateCheck) throws {
        guard enabled, item.signingValidationStatus == .succeeded, item.fileURL?.scheme == "https"
        else { throw DesktopError("Couldn’t verify update.") }
        message = "Downloading \(item.displayVersionString)…"
    }

    func updater(_ updater: SPUUpdater, willInstallUpdateOnQuit item: SUAppcastItem,
                 immediateInstallationBlock handler: @escaping () -> Void) -> Bool {
        stage(version: item.displayVersionString, build: item.versionString, install: handler)
        return true
    }

    func stage(version: String, build: String? = nil, install: @escaping () -> Void) {
        stagedBuild = build
        explicitRequested = false
        self.install = install
        monitorVisibility()
        needsManualInstall = false
        restartNotice = nil
        message = "\(version) downloaded · Installs on quit"
    }

    func restart() {
        guard let install, !restarting else { return }
        restartNotice = nil
        restarting = true
        guard canFinishRestart() else { deferRestart(); return }
        // Once Sparkle has been asked for a normal relaunch, do not mix
        // install-on-quit and interactive relaunch in the same update cycle.
        explicitRequested = true
        timer?.cancel()
        install()
    }

    func setWhenHidden(_ value: Bool) {
        whenHidden = value
        app?.defaults.set(value, forKey: "updates.whenHidden")
        monitorVisibility()
    }

    @objc private func resetInterval(_ notification: Notification? = nil) { interval.reset() }

    private func monitorVisibility() {
        timer?.cancel()
        resetInterval()
        guard whenHidden, enabled, staged, stagedBuild != nil, !explicitRequested else { return }
        timer = Task { [weak self] in
            while !Task.isCancelled {
                self?.checkVisibility()
                do { try await Task.sleep(for: .seconds(5)) } catch { return }
            }
        }
    }

    private var dialogsClosed: Bool {
        NSApp?.modalWindow == nil && NSApp?.windows.contains {
            $0.attachedSheet != nil || $0.isSheet || $0.isDocumentEdited || $0.inLiveResize
        } != true
    }

    private func eligible() -> Bool {
        guard let app else { return false }
        let safe = enabled && whenHidden && staged && stagedBuild != nil && !explicitRequested && system.invisible(window) && dialogsClosed
        let last = app.defaults.object(forKey: "updates.lastHiddenRestart")
        guard last == nil || last is Date else { return false }
        return interval.ready(safe: safe, uptime: system.uptime(), now: system.now(), last: last as? Date)
    }

    func checkVisibility() {
        guard !restarting, eligible(), app?.checkpointForRestart(chat: chat, automatic: true) == true,
              eligible() else { return }
        automatic = true
        restarting = true
        // Sparkle has already staged a verified install-on-quit. Do not invoke
        // its foreground launch callback. The delegate checks again on quit.
        system.terminate()
    }

    func canFinishRestart() -> Bool {
        restarting && dialogsClosed && (!automatic || eligible())
            && app?.checkpointForRestart(chat: chat, automatic: automatic) == true
    }

    func confirmTermination() -> Bool {
        guard let app, canFinishRestart() else { return false }
        if let window, let stagedBuild {
            guard let state = RestartViewState(app: app, build: stagedBuild, window: window, scroll: history?.enclosingScrollView),
                  state.save(app.defaults) else { return false }
        } else if automatic { return false }
        guard automatic else { return true }
        guard let stagedBuild, eligible() else { return false }
        let key = "updates.lastHiddenRestart"
        let previous = app.defaults.object(forKey: key)
        app.defaults.set(system.now(), forKey: key)
        guard app.defaults.synchronize(), system.prepare(stagedBuild) else {
            app.defaults.set(previous, forKey: key)
            return false
        }
        return true
    }

    func attach(_ window: NSWindow?) {
        self.window = window
        restoreFrame()
    }

    private func restoreFrame() {
        guard let window, let restore, !window.styleMask.contains(.fullScreen),
              let screen = NSScreen.screens.first(where: { $0.visibleFrame.intersects(restore.frame) }) else { return }
        window.setFrame(window.constrainFrameRect(restore.frame, to: screen), display: false)
    }

    @objc private func revisit(_ notification: Notification) {
        guard restore != nil else { return }
        Task { [weak self] in
            // AppKit attaches the field editor after the hidden window becomes key.
            for _ in 0..<6 {
                try? await Task.sleep(for: .milliseconds(90))
                guard let self, self.restore != nil else { return }
                self.restorePosition()
            }
        }
    }

    func restorePosition() {
        guard let app, let window, let restore, let chat, !chat.loading, chat.thread.id == app.activeID,
              system.canRestore(window), app.sheet == nil else { return }
        guard restore.scope == app.draftKey.digest else { self.restore = nil; return }
        if restore.scrollY != nil && history?.enclosingScrollView?.documentView == nil { return }
        if restore.selection != nil && restore.draftDigest == app.draft().digest {
            guard let editor = window.firstResponder as? NSTextView, editor.string == app.draft().text,
                  !editor.hasMarkedText() else { return }
        }
        self.restore = nil
        restore.restorePosition(app: app, window: window, scroll: history?.enclosingScrollView)
    }

    func deferRestart() {
        app?.defaults.removeObject(forKey: RestartViewState.key)
        restartNotice = automatic ? nil :
            app?.restartBlocker(chat: chat) ?? "Close any open dialogs and check that drafts are saved."
        resetRestart()
    }

    private func resetRestart() {
        automatic = false
        resetInterval()
        restarting = false
    }

    func updaterShouldRelaunchApplication(_ updater: SPUUpdater) -> Bool {
        // Only the explicit button may ask Sparkle to launch in the foreground.
        restarting && explicitRequested && !automatic
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        timer?.cancel()
        resetRestart()
        stagedBuild = nil
        install = nil
        restartNotice = nil
        guard enabled else { message = "Off"; return }
        if needsManualInstall { return }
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
        needsManualInstall = state.stage != .installing
        message = needsManualInstall
            ? "Install \(item.displayVersionString) in a writable Applications folder."
            : "Will install when you quit."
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
                        Text("Download signed updates in the background. Install on quit or choose when to restart.")
                        Divider().padding(.vertical, 2)
                        HStack {
                            Text("Restart when hidden or minimized").fontWeight(.semibold)
                                .foregroundStyle(updates.enabled ? Color.primary : Color.secondary)
                            Spacer()
                            Toggle("Restart when hidden or minimized", isOn: Binding(
                                get: { updates.whenHidden }, set: { updates.setWhenHidden($0) }
                            )).labelsHidden().disabled(!updates.enabled)
                        }
                        Text("After 90 seconds with all windows hidden or minimized, reopen hidden if work is saved. At most once every 3 hours.")
                            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        HStack {
                            Text(updates.message).foregroundStyle(.secondary)
                            Spacer()
                            if updates.staged {
                                Button("Restart and install") { updates.restart() }
                                    .disabled(app.restartBlocker(chat: updates.chat) != nil)
                            } else if updates.enabled {
                                Button("Check now") { updates.checkApp() }
                                    .accessibilityLabel("Check for Mac app updates")
                            }
                        }
                        if updates.staged, let reason = app.restartBlocker(chat: updates.chat) ?? updates.restartNotice {
                            Text(reason).foregroundStyle(.secondary)
                        }
                        if updates.enabled && updates.needsManualInstall {
                            Link("Download from GitHub Releases", destination: URL(string: "https://github.com/sintezo/nestra/releases/latest")!)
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
                        Text("Check every 15 minutes. New tasks can use updates while earlier work continues. Each Mac has its own setting.")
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
                            for _ in 0..<10 where !app.online {
                                try await Task.sleep(for: .milliseconds(500))
                                await app.refresh()
                            }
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
