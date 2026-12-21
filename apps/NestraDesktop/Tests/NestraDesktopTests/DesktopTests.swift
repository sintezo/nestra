import SwiftUI
import Foundation
import NestraCore
import Testing
@testable import NestraDesktop

private func disposable() throws -> URL {
    let dir = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    return dir
}

@Test func composerScopeAndAttachments() throws {
    let dir = try disposable()
    defer { try? FileManager.default.removeItem(at: dir) }
    let file = dir.appendingPathComponent("spec.md")
    try Data("Use warm paper.".utf8).write(to: file)
    var draft = Composition(text: "Build an app")
    #expect(draft.method == .architect)
    #expect(!draft.valid(for: draft.method))
    draft.scope = "Sources\nTests"
    draft.attachments = [try Attachment(url: file)]
    #expect(draft.valid(for: draft.method))
    #expect(draft.message.hasSuffix("spec.md\nUse warm paper."))
    draft.scope = "Sources/../secrets"
    #expect(!draft.valid(for: draft.method))
    draft.mode = .solo
    #expect(draft.method == .solo && draft.valid(for: draft.method))
    draft.text = String(repeating: "🙂", count: 4000)
    #expect(!draft.valid(for: draft.method))
    try Data([0,1,2]).write(to: file)
    #expect(throws: DesktopError.self) { try Attachment(url: file) }
}

@Test func localEditsRespectDiskAndRoot() throws {
    let dir = try disposable()
    defer { try? FileManager.default.removeItem(at: dir) }
    let repo = Repository(root: dir)
    let file = dir.appendingPathComponent("example.txt")
    try Data("Hello".utf8).write(to: file)
    let original = try repo.read(file)
    try repo.save("Updated", at: file, original: original)
    #expect(throws: DesktopError.self) { try repo.save("Stale", at: file, original: original) }
    #expect(try repo.read(file) == Data("Updated".utf8))
    #expect(throws: DesktopError.self) { try repo.check(dir.deletingLastPathComponent()) }
    let link = dir.appendingPathComponent("link")
    try FileManager.default.createSymbolicLink(at: link, withDestinationURL: file)
    #expect(throws: DesktopError.self) { try repo.read(link) }
}

@Test func pendingIDsSurviveRelaunchAndStayScoped() throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    func ledger(_ host: String, _ thread: String) throws -> ReceiptBook {
        let api = try NestraAPIClient(nodeId: host, origin: "https://example.invalid", tokenStore: InMemoryTokenStore())
        return ReceiptBook(api, thread: thread, defaults: prefs)
    }
    let first = try ledger("a", "t")
    let id = first.requestID(["chat", "private content"])
    first.active = "active"
    #expect(try ledger("a", "t").requestID(["chat", "private content"]) == id)
    #expect(try ledger("a", "u").active == nil)
    #expect(try ledger("b", "t").active == nil)
    #expect(!String(describing: prefs.persistentDomain(forName: suite)).contains("private content"))
    first.received(id)
    #expect(first.requestID(["chat", "private content"]) != id)
}

@Test @MainActor func terminalHasPTY() async throws {
    let dir = try disposable()
    let shell = Shell()
    defer { shell.stop(); try? FileManager.default.removeItem(at: dir) }
    try shell.launch(dir)
    try shell.write("if test -t 0; then echo ready-$((2+3)); fi; exit\n")
    for _ in 0..<50 where !shell.transcript.contains("ready-5") { try await Task.sleep(for: .milliseconds(100)) }
    #expect(shell.transcript.contains("ready-5"))
}

@Test @MainActor func realDisposableHost() async throws {
    let home = try disposable()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let host = Process()
    defer {
        if host.isRunning { host.terminate(); host.waitUntilExit() }
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: home)
    }
    let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../../../skill/scripts").standardizedFileURL
    let settings = ProcessInfo.processInfo.environment
    host.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    host.arguments = ["python3", "-B", "-c", """
    import nestra_ui
    from pathlib import Path
    host, _ = nestra_ui.start_ui_server(runs_root=Path.home()/'.nestra'/'runs')
    (Path.home()/'port').write_text(str(host.server_port))
    host.serve_forever()
    """]
    host.currentDirectoryURL = settings["NESTRA_DESKTOP_TEST_SCRIPTS"].map { URL(fileURLWithPath: $0) } ?? root
    host.environment = ["HOME": home.path, "NESTRA_CHAT_LLM_DISABLED": "1", "PATH": settings["PATH"] ?? "/usr/bin:/bin"]
    try host.run()
    let portFile = home.appendingPathComponent("port")
    for _ in 0..<120 where host.isRunning && !FileManager.default.fileExists(atPath: portFile.path) {
        try await Task.sleep(for: .milliseconds(100))
    }
    let port = try #require(Int(try String(contentsOf: portFile, encoding: .utf8)))
    prefs.set(port, forKey: "port")
    let owner = MockBiometricGate(shouldApprove: false)
    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: home, ownerGate: owner)
    await desktop.refresh()
    #expect(desktop.offline == nil)
    let client = try #require(desktop.api)
    if settings["NESTRA_DESKTOP_TEST_SCRIPTS"] == nil {
        try #require(desktop.supportsComputer)
    }
    if desktop.supportsComputer {
        // Use the real local API with models disabled. Cancelling leaves the
        // text intact and sends nothing. Confirming consumes the selection once.
        try await desktop.newThread(nil, title: "Trip")
        let general = try #require(desktop.active)
        let notes = home.appendingPathComponent("Travel notes")
        try FileManager.default.createDirectory(at: notes, withIntermediateDirectories: false)
        let folder = try ComputerFolder(directory: notes)
        let chat = Conversation(api: client, thread: general, defaults: prefs, scope: desktop.draftScope(for: general))
        let draft = Composition(text: "List the files")
        desktop.updateDraft(draft)
        chat.computer = folder
        let receipt = chat.receipts.requestID(["computer", folder.fingerprint, draft.message])
        await #expect(throws: NestraError.self) {
            try await chat.send(draft, app: desktop, folder: folder)
        }
        #expect(owner.callCount == 1 && chat.unconfirmed == nil && chat.activeTurn == nil)
        #expect(desktop.draft().text == draft.text)
        owner.setApproved(true)
        try await chat.send(draft, app: desktop, folder: folder)
        #expect(owner.callCount == 2 && chat.computer == nil)
        let replay = try await client.submitComputerTurn(threadId: general.id, message: draft.message,
                                                         clientTurnId: receipt, folder: folder)
        #expect(replay.reused && replay.turn.codeReadEnabled && replay.turn.id == chat.activeTurn)
    }
    let roots = try await client.browseProjectFolders()
    let folder = try #require(roots.folders.first { $0.name == "Projects" })
    let preview = try await client.previewProjectSetup(mode: .create, folder: folder.folder, name: "Desktop Probe")
    let applied = try await client.applyProjectSetup(ticket: preview.ticket)
    #expect(applied.created)
    let repo = try Repository.local(applied.project, auth: home.appendingPathComponent(".nestra/auth"))
    #expect(repo.root.path.hasPrefix(home.path + "/"))
    #expect(try await repo.git(["status", "--short"]).isEmpty)
    await desktop.refresh()
    try await desktop.newThread(applied.project.id, title: "Continuity")
    let thread = try #require(desktop.active)
    let session = Conversation(api: client, thread: thread, defaults: prefs)
    let draft = Composition(text: "List my projects")
    let id = session.receipts.requestID(["chat", "auto", draft.message])
    try await session.send(draft, app: desktop)
    let turn = try #require(session.activeTurn)
    let reopened = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    await reopened.refresh()
    #expect(reopened.activeID == thread.id)
    let resumed = Conversation(api: try #require(reopened.api), thread: thread, defaults: prefs)
    #expect(resumed.activeTurn == turn)
    for _ in 0..<40 where resumed.activeTurn != nil {
        await resumed.reload(reopened)
        try await Task.sleep(for: .milliseconds(100))
    }
    #expect(resumed.historyError == nil)
    #expect(resumed.activeTurn == nil)
    #expect(resumed.messages.map(\.role) == [.user, .assistant])
    if let folder = ProcessInfo.processInfo.environment["NESTRA_CAPTURE_DIR"] {
        _ = NSApplication.shared
        for dark in [false, true] {
            let frame = NSRect(x: 0, y: 0, width: 1190, height: 790)
            let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let view = NSHostingView(rootView: DesktopView(app: reopened))
            window.contentView = view
            view.frame = frame
            try await Task.sleep(for: .milliseconds(750))
            view.layoutSubtreeIfNeeded()
            let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: frame))
            view.cacheDisplay(in: frame, to: bitmap)
            let data = try #require(bitmap.representation(using: .png, properties: [:]))
            let file = URL(fileURLWithPath: folder).appendingPathComponent(dark ? "desktop-dark.png" : "desktop-light.png")
            try data.write(to: file)
            window.contentView = nil
        }
    }
    let replay = try await client.submitTurn(threadId: thread.id, message: draft.message, clientTurnId: id, projectId: applied.project.id)
    #expect(replay.reused && replay.turn.id == turn)
    if reopened.supportsWork {
        #expect(resumed.workspace?.matches(thread, project: applied.project) == true)
        let stale = RegisteredProject(projectId: applied.project.id, projectUid: "different")
        #expect(resumed.workspace?.matches(thread, project: stale) == false)
    }
    host.terminate()
    host.waitUntilExit()
    await reopened.refresh()
    #expect(!reopened.online)
    // A restart rotates the CSRF token. Reattach without sending the turn again.
    let replacement = Process()
    replacement.executableURL = host.executableURL
    replacement.arguments = ["python3", "-B", "nestra_ui.py", "ui", "--port", String(port)]
    replacement.currentDirectoryURL = host.currentDirectoryURL
    replacement.environment = host.environment
    replacement.standardOutput = FileHandle.nullDevice
    try replacement.run()
    defer { if replacement.isRunning { replacement.terminate(); replacement.waitUntilExit() } }
    for _ in 0..<40 where !reopened.online {
        try await Task.sleep(for: .milliseconds(100))
        await reopened.refresh()
    }
    #expect(reopened.activeID == thread.id)
    #expect(reopened.online)
    let fresh = try #require(reopened.api)
    #expect(fresh !== client)
    #expect(try await fresh.listChatMessages(threadId: thread.id).map(\.role) == [.user, .assistant])

    // Simulate a saved host suggestion after relaunch. The isolated host has no
    // checkpoint, so it must consume the choice once without starting a model.
    let path = home.appendingPathComponent(".nestra/auth/chat_threads/\(thread.id).json")
    var stored = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: path)) as? [String: Any])
    var messages = try #require(stored["messages"] as? [[String: Any]])
    messages[messages.count - 1]["suggested_actions"] = [
        ["id": "act_abc123456789", "kind": "resume_negotiate", "label": "untrusted"]
    ]
    stored["messages"] = messages
    try JSONSerialization.data(withJSONObject: stored).write(to: path)
    let restored = Conversation(api: fresh, thread: thread, defaults: prefs)
    await restored.reload(reopened)
    let last = try #require(restored.messages.last)
    let action = try #require(last.availableActions.first)
    reopened.compositions[reopened.draftKey] = Composition(text: "Keep my unsent note")
    await #expect(throws: DesktopError.self) {
        try await restored.choose(action, from: "older", app: reopened)
    }
    try await restored.choose(action, from: last.id, app: reopened)
    #expect(restored.activeTurn != nil)
    #expect(reopened.compositions[reopened.draftKey]?.text == "Keep my unsent note")
    for _ in 0..<40 where restored.activeTurn != nil {
        await restored.reload(reopened)
        try await Task.sleep(for: .milliseconds(100))
    }
    #expect(restored.activeTurn == nil)
    try #require(restored.messages.count == 4)
    #expect(restored.messages[2].content == "Resume negotiation")
    #expect(restored.messages[1].availableActions.isEmpty)

}

private func workspaceScripts() -> URL {
    let source = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../../../skill/scripts").standardizedFileURL
    let env = ProcessInfo.processInfo.environment
    return env["NESTRA_DESKTOP_TEST_SCRIPTS"].map { URL(fileURLWithPath: $0) } ?? source
}

@Test(.enabled(if: FileManager.default.fileExists(atPath: workspaceScripts().appendingPathComponent("nestra_workspace.py").path),
               "The 0.37 host predates conversation workspaces."))
func architectLifecycleWhenHostSupportsIt() async throws {
    let scripts = workspaceScripts()
    let home = try disposable()
    let host = Process()
    defer {
        if host.isRunning { host.terminate(); host.waitUntilExit() }
        try? FileManager.default.removeItem(at: home)
    }
    host.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    host.currentDirectoryURL = scripts
    let fixture = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../../../examples/architect.json").standardizedFileURL
    host.environment = ["HOME": home.path, "PATH": "/usr/bin:/bin", "TEST_BLUEPRINT": fixture.path]
    host.arguments = ["python3", "-B", "-c", """
    import json, os, nestra_ui, nestra_architect as arch
    from pathlib import Path
    blueprint = json.loads(Path(os.environ['TEST_BLUEPRINT']).read_text())
    def profile(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in ('argv', 'check', 'system_check'):
                    obj[key] = ['python3', '-m', 'unittest', 'discover']
                else: profile(value)
        if isinstance(obj, list):
            for item in obj: profile(item)
    profile(blueprint)
    def reply(actor, mode, prompt):
        if mode == 'CHALLENGE': return 'CHALLENGE_VERDICT: APPROVE', 10
        if 'SIGN_OFF:' in prompt: return 'SIGN_OFF: APPROVE', 10
        if 'Synthesize' in prompt: return json.dumps(blueprint), 10
        return actor + ' position', 10
    arch._invoke = reply
    server, _ = nestra_ui.start_ui_server(runs_root=Path.home()/'.nestra'/'runs')
    (Path.home()/'port').write_text(str(server.server_port))
    server.serve_forever()
    """]
    try host.run()
    let portFile = home.appendingPathComponent("port")
    for _ in 0..<90 where host.isRunning && !FileManager.default.fileExists(atPath: portFile.path) {
        try await Task.sleep(for: .milliseconds(100))
    }
    let port = try #require(Int(try String(contentsOf: portFile, encoding: .utf8)))
    let api = try await NestraAPIClient.localOwner(port: port)
    let preview = try await api.previewProjectSetup(mode: .create, folder: "Projects", name: "Trial")
    let project = try await api.applyProjectSetup(ticket: preview.ticket).project
    // Keep the experiment in the same committed base that the Mac will review.
    let repo = try Repository.local(project, auth: home.appendingPathComponent(".nestra/auth"))
    let probe = fixture.deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("tests/fixtures/architect_order.py")
    try FileManager.default.copyItem(at: probe, to: repo.root.appendingPathComponent("test_order.py"))
    _ = try await repo.git(["add", "test_order.py"])
    _ = try await repo.git(["-c", "user.name=Test", "-c", "user.email=test@example.com",
                            "commit", "-m", "Check the runtime assumption before planning"])
    #expect(try await repo.git(["status", "--short"]).isEmpty)
    let thread = try await api.createChatThread(projectId: project.id)
    func stage(_ expected: String) async throws -> WorkspaceJob {
        for _ in 0..<120 {
            if let job = try await api.fetchWorkspace(threadId: thread.id).jobs.first, !job.isBusy {
                try #require(job.stage == expected, "Unexpected stage \(job.stage), \(job.error)")
                return job
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw DesktopError("Timed out waiting for \(expected)")
    }
    func act(_ action: String, _ job: WorkspaceJob? = nil) async throws {
        _ = try await api.workspaceAction(threadId: thread.id, action: action, requestId: UUID().uuidString,
            job: job, goal: job == nil ? "Build a name filter" : nil, scope: ["names.py", "cli.py"])
    }
    try await act("plan")
    let first = try await stage("draft")
    try await act("decline", first)
    _ = try await stage("declined")
    #expect(try await api.fetchWorkspace(threadId: thread.id).runs.isEmpty)
    try await act("plan")
    let second = try await stage("draft")
    #expect(second.details.contains("unittest"))
    try await act("review", second)
    let reviewed = try await stage("reviewed")
    #expect(reviewed.sha256 != second.sha256)
    #expect(AuthorizationAction.workspace("approve", job: second) == .sensitive)
    #expect(AuthorizationAction.workspace("approve", job: reviewed) == .boundedApproval)
    do { try await act("approve", second); Issue.record("Accepted a stale approval") }
    catch NestraError.httpError(409, _) {}
    try await act("approve", reviewed)
    let approved = try await stage("approved")
    let run = try await api.fetchRunDetail(runKey: approved.runKey)
    #expect(run.isExplicitlyReadyForInitialStart)
    #expect(AuthorizationAction.run("start", detail: run) == .routine)
    #expect(!run.isRunning && run.sessionsUsed == 0)
    let other = try await api.createChatThread(projectId: project.id)
    let before = try await api.fetchWorkspace(threadId: other.id)
    #expect(before.runs.first?.linked == false)
    let linked = try await api.workspaceAction(threadId: other.id, action: "link", requestId: UUID().uuidString, runKey: approved.runKey)
    #expect(linked.runs.first?.linked == true)
}

@Test @MainActor func profileRetainsLocalAndPairedIdentityChecks() async throws {
    let directory = try disposable()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer {
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: directory)
    }
    let tokens = InMemoryTokenStore()
    let owner = MockBiometricGate()
    let paired = MockBiometricGate(shouldApprove: false)
    let app = Desktop(defaults: prefs, tokens: tokens, storageDirectory: directory,
                      ownerGate: owner, pairedGate: paired)
    let api = try NestraAPIClient(nodeId: "test", origin: "http://127.0.0.1:9", tokenStore: tokens)
    app.api = api
    try await app.authorize(.workspace("plan"), "Plan", on: api)
    try await app.authorize(.run("stop"), "Stop", on: api)
    #expect(owner.callCount == 0)
    try await app.authorize(.boundedApproval, "Approve", on: api)
    try await app.authorization.change(to: .relaxed)
    try await app.authorize(.boundedApproval, "Approve", on: api)
    #expect(owner.callCount == 2)
    #expect(Desktop(defaults: prefs, tokens: tokens, storageDirectory: directory).authorization.profile == .relaxed)
    let remote = PairedNodeConfig(nodeId: "test", origin: "https://example.test", displayName: "Remote",
                                  deviceId: "owner", scopes: ["read", "decide"])
    let remoteAPI = try NestraAPIClient(nodeId: remote.id, origin: remote.origin, tokenStore: tokens)
    try tokens.saveToken("test", for: remote.id)
    app.hosts = [remote]
    app.selected = remote.id
    app.api = remoteAPI
    do {
        try await app.authorize(.routine, "Link", on: api)
        Issue.record("A skipped prompt must still reject a replaced client")
    } catch is DesktopError {}
    do {
        try await app.authorize(.sensitive, "Share", on: remoteAPI)
        Issue.record("A paired operation cannot fall back to the local owner")
    } catch NestraError.biometricsFailed {}
    #expect(paired.callCount == 1)
    do {
        try await app.authorize(.boundedApproval, "Approve on another Mac", on: remoteAPI)
        Issue.record("Relaxing local prompts cannot waive paired Mac approval")
    } catch NestraError.biometricsFailed {}
    #expect(paired.callCount == 2)
    try await app.authorization.change(to: .strict)
    do {
        try await app.authorize(.routine, "Link", on: remoteAPI)
        Issue.record("Strict must authenticate linking")
    } catch NestraError.biometricsFailed {}
    #expect(paired.callCount == 3 && owner.callCount == 2)
}
