#if NESTRA_DIRECT && !NESTRA_SANDBOX
import Foundation
import NestraCore
import Security
import Sparkle
import SwiftUI
import Testing
@testable import NestraDesktop

@Test @MainActor func hostUpdateCommandsAreLocalAndIsolated() async throws {
    let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let resources = home.appendingPathComponent("Resources with spaces")
    let host = resources.appendingPathComponent("host")
    try FileManager.default.createDirectory(at: host, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: home) }
    try """
    import json, os, sys
    from pathlib import Path
    assert sys.dont_write_bytecode and sys.argv[1] == "update" and len(sys.argv) == 3
    assert not any(key.startswith("NESTRA_") for key in os.environ)
    assert Path.home() == Path(__file__).parents[2]
    flag = Path.home() / "enabled"
    action = sys.argv[2]
    if action == "enable": flag.touch()
    elif action == "disable": flag.unlink()
    elif action == "check":
        assert flag.exists()
        if (Path.home() / "offline").exists(): sys.exit(1)
    else: assert action == "status"
    if flag.exists() and (Path.home() / "offline").exists(): action = "offline"
    print(json.dumps(dict(enabled=flag.exists(), state=action, version="0.47.0")))
    """.write(to: host.appendingPathComponent("nestra_ui.py"), atomically: true, encoding: .utf8)
    for action: HostUpdateStatus.Action in [.status, .enable, .check, .disable, .status] {
        let result = try await HostUpdateStatus.run(action, resources: resources, home: home.path)
        #expect(result.enabled == (action == .enable || action == .check))
        #expect(result.state == action.rawValue)
        #expect(result.version == "0.47.0")
    }
    await #expect(throws: (any Error).self) {
        try await HostUpdateStatus.run(.check, resources: resources, home: home.path)
    }
    let updates = DirectUpdates(resources: resources, home: home.path)
    await updates.runHost(.enable)
    try Data().write(to: home.appendingPathComponent("offline"))
    await updates.runHost(.check)
    let saved = try #require(updates.host)
    #expect(!updates.hostError && saved.enabled)
    #expect(saved.summary(running: nil).contains("retry"))
    let legacy = try JSONDecoder().decode(NodeInfo.self, from: Data(#"{"version":"0.46.0"}"#.utf8))
    #expect(saved.summary(running: legacy).contains("0.46.0"))
    let live = try JSONDecoder().decode(NodeInfo.self, from: Data(
        #"{"version":"0.48.0","capabilities":["managed_host_updates"],"host_update":{"worker_version":"0.48.1"}}"#.utf8))
    #expect(saved.summary(running: live).contains("New tasks 0.48.1"))
    await updates.runHost(.disable)
    #expect(updates.host?.enabled == false)
}

@Test @MainActor func onlyExplicitSafeRestartCanInvokeSparkle() throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    defer {
        try? FileManager.default.removeItem(at: desktop.continuity.root)
        prefs.removePersistentDomain(forName: suite)
    }
    let updates = desktop.updates
    updates.start(desktop)
    guard case .updates = desktop.sheet else { Issue.record("Missing first-run choice"); return }
    #expect(!updates.enabled)
    for selector in ["updater:mayPerformUpdateCheck:error:", "updater:shouldProceedWithUpdate:updateCheck:error:",
                     "updater:willInstallUpdateOnQuit:immediateInstallationBlock:", "updaterShouldRelaunchApplication:"] {
        #expect(updates.responds(to: NSSelectorFromString(selector)))
    }
    var installs = 0
    updates.stage(version: "0.48.0") { installs += 1 }
    for panel: Panel? in [nil, .tools(.files), .tools(.terminal), .setup, .hosts, .run("test")] {
        desktop.sheet = panel
        updates.restart()
    }
    desktop.sheet = .updates
    desktop.busy = true
    updates.restart()
    desktop.busy = false
    let origin = "http://127.0.0.1:8787"
    let thread = try JSONDecoder().decode(ChatThread.self, from: Data("""
        {"thread_id":"second","title":"Draft","created_at":"now","updated_at":"now",
         "message_count":0,"last_message_preview":"","linked_draft_ids":[]}
        """.utf8))
    desktop.threads = [thread]
    desktop.offlineSnapshot = OfflineHostSnapshot(origin: origin, nodeId: "local", displayName: "This Mac",
        owner: "local-owner:" + desktop.localUserID, scopes: [], permissionsRevision: 0,
        credentialGeneration: 0, savedAt: Date(), projects: [], threads: [thread],
        runs: [], activeThreadId: nil, messagesByThread: [:])
    desktop.activeID = thread.id
    let scope = try #require(desktop.draftScope(for: thread))
    let chat = Conversation(api: nil, thread: thread, defaults: prefs, scope: scope)
    updates.chat = chat
    chat.activeTurn = "pending"
    updates.restart()
    chat.activeTurn = nil
    let receipt = ReceiptBook(origin: origin, nodeId: "local", thread: "other", defaults: prefs)
    receipt.active = "background"
    updates.restart()
    #expect(updates.restartNotice?.contains("other Macs") == true)
    #expect(updates.message.contains("0.48.0"))
    receipt.active = nil
    let draft = Composition(text: "Unsent", attachments: [.init(name: "plan", content: "private")])
    desktop.updateDraft(draft)
    desktop.continuity.deleteDraft(for: scope)
    updates.restart()
    #expect(installs == 0)
    desktop.updateDraft(draft)
    desktop.refreshing = true
    updates.restart()
    updates.restart()
    #expect(installs == 1)
    let reopened = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    reopened.offlineSnapshot = desktop.offlineSnapshot
    reopened.threads = desktop.threads
    reopened.activeID = prefs.string(forKey: reopened.selectionKey)
    #expect(reopened.activeID == thread.id)
    #expect(reopened.draft() == draft)
    desktop.sheet = .tools(.terminal)
    #expect(!updates.canFinishRestart())
    let delegate = DirectAppDelegate()
    delegate.app = desktop
    #expect(delegate.applicationShouldTerminate(NSApplication.shared) == .terminateCancel)
    #expect(!updates.restarting && updates.staged)
    desktop.sheet = .updates
    updates.restart()
    #expect(installs == 2)
    #expect(delegate.applicationShouldTerminate(NSApplication.shared) == .terminateNow)
}

@Test @MainActor func bundledHostPreferencesAndCapture() async throws {
    let settings = ProcessInfo.processInfo.environment
    let checkout = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../../../skill/scripts").standardizedFileURL
    let scripts = settings["NESTRA_DESKTOP_TEST_SCRIPTS"].map { URL(fileURLWithPath: $0) } ?? checkout
    guard FileManager.default.fileExists(atPath: scripts.appendingPathComponent("nestra_update.py").path) else { return }
    let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer {
        try? FileManager.default.removeItem(at: home)
        prefs.removePersistentDomain(forName: suite)
    }
    let resources = home.appendingPathComponent("Resources")
    let host = resources.appendingPathComponent("host")
    try FileManager.default.createDirectory(at: host, withIntermediateDirectories: true)
    for file in try FileManager.default.contentsOfDirectory(at: scripts, includingPropertiesForKeys: nil)
        where file.pathExtension == "py" {
        try FileManager.default.copyItem(at: file, to: host.appendingPathComponent(file.lastPathComponent))
    }
    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: home)
    let updates = DirectUpdates(resources: resources, home: home.path)
    desktop.updates = updates
    updates.start(desktop)
    await updates.runHost(.status)
    #expect(updates.host?.enabled == false)
    await updates.runHost(.enable)
    #expect(updates.host?.enabled == true)
    #expect(!updates.enabled)
    await updates.runHost(.disable)
    #expect(updates.host?.enabled == false)
    guard let folder = settings["NESTRA_UPDATES_CAPTURE_DIR"] else { return }
    try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
    _ = NSApplication.shared
    for dark in [false, true] {
        if dark {
            await updates.runHost(.enable)
            updates.configureDownloads(true)
            updates.setWhenHidden(true)
            updates.stage(version: "0.48.0") {}
        }
        let frame = NSRect(x: 0, y: 0, width: 940, height: 630)
        let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        let view = NSHostingView(rootView: DesktopView(app: desktop))
        window.contentView = view
        view.frame = frame
        try await Task.sleep(for: .milliseconds(350))
        for _ in 0..<50 where updates.hostBusy { try await Task.sleep(for: .milliseconds(100)) }
        #expect(updates.host?.enabled == dark)
        try await Task.sleep(for: .milliseconds(400))
        view.layoutSubtreeIfNeeded()
        let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: frame))
        view.cacheDisplay(in: frame, to: bitmap)
        let data = try #require(bitmap.representation(using: .png, properties: [:]))
        let file = URL(fileURLWithPath: folder).appendingPathComponent(dark ? "updates-dark.png" : "updates-light.png")
        try data.write(to: file)
        window.contentView = nil
    }
}

@Test @MainActor func adHocSparkleStartsWithChecksAndDownloadsOff() throws {
    let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../dist/direct-test/Nestra.app").standardizedFileURL
    guard let bundle = Bundle(url: path) else { return }
    let driver = DirectUpdates()
    let updater = SPUUpdater(hostBundle: bundle, applicationBundle: bundle, userDriver: driver, delegate: driver)
    try updater.start()
    #expect(updater.feedURL?.host == "updates.invalid")
    #expect(!updater.automaticallyChecksForUpdates)
    #expect(!updater.automaticallyDownloadsUpdates)
    #expect(updater.allowsAutomaticUpdates)
    let id = try #require(bundle.bundleIdentifier)
    let build = try #require(bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String)
    var code: SecStaticCode?
    #expect(SecStaticCodeCreateWithPath(path as CFURL, [], &code) == errSecSuccess)
    let original = try #require(code)
    let requirement = try #require(HiddenLaunch.requirement(for: original))
    #expect(HiddenLaunch.matches(path, identifier: id, build: build, requirement: requirement))
    #expect(!HiddenLaunch.matches(path, identifier: id, build: "other", requirement: requirement))
    #expect(!HiddenLaunch.matches(path, identifier: "other", build: build, requirement: requirement))
    #expect(!HiddenLaunch.matches(path, identifier: id, build: build, requirement: Data()))
    #expect(FileManager.default.isExecutableFile(atPath: path.appendingPathComponent("Contents/Helpers/HiddenLaunch").path))
}
#endif

#if NESTRA_DIRECT && !NESTRA_SANDBOX
@Test @MainActor func onlyUncertainDecisionAndWorkspaceReceiptsBlockRestart() async throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    app.sheet = .updates
    for target in ["question-42", "workspace"] {
        let receipts = ReceiptBook(origin: "https://example.invalid", nodeId: "mac", thread: target, defaults: prefs)
        let fields = [target, "answer", "17"]
        for error in [NestraError.forbidden("revoked"), .httpError(409, "stale"), .requestTimedOut] {
            let id = receipts.requestID(fields)
            do {
                try await receipts.submit(fields) { current -> Void in
                    #expect(current == id)
                    throw error
                }
                Issue.record("Expected request failure")
            } catch let actual as NestraError {
                #expect(actual == error)
            }
            #expect((app.restartBlocker(chat: nil) != nil) == (error == .requestTimedOut))
            let next = await receipts.submit(fields) { $0 }
            #expect((next == id) == (error == .requestTimedOut))
            #expect(app.restartBlocker(chat: nil) == nil)
        }
    }
}
#endif
