import Foundation
import NestraCore
import SwiftUI
import Testing
@testable import NestraDesktop

@Test func quietLegacyChatStillShowsFileActivity() throws {
    #expect(ConversationMode.solo.menuTitle == "Agent")
    var reply = LiveReply()
    #expect(reply.activity == nil)
    for (index, label) in ["Analizuję…", "Thinking...", "Nestra · Connected", "Astra · Reading notes.md",
                           "Working…", "Neon · Analizuję…"].enumerated() {
        let data = Data(#"{"event":"activity","seq":\#(index + 1),"text":"\#(label)"}"#.utf8)
        reply.receive(try JSONDecoder().decode(TurnEvent.self, from: data))
        #expect(reply.activity == (index < 3 ? nil : "Reading notes.md"))
    }
}

@Test @MainActor func oneTurnFolderRejectsScopeDriftAndRestoresOnlyTheDraft() async throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(suite)
    let directory = root.appendingPathComponent("Travel notes")
    let fm = FileManager.default
    try fm.createDirectory(at: directory, withIntermediateDirectories: true)
    defer {
        prefs.removePersistentDomain(forName: suite)
        try? fm.removeItem(at: root)
    }
    let link = root.appendingPathComponent("alias")
    try fm.createSymbolicLink(at: link, withDestinationURL: directory)
    var folder = try ComputerFolder(directory: link)
    #expect(folder.access == .read && folder.stillMatches)
    #expect(try folder == ComputerFolder(directory: directory))
    #expect(folder.path.hasSuffix("/Travel notes"))
    let file = directory.appendingPathComponent("notes.txt")
    try Data("Hello".utf8).write(to: file)
    #expect(throws: CocoaError.self) { try ComputerFolder(directory: file) }
    #expect(throws: CocoaError.self) { try ComputerFolder(directory: URL(fileURLWithPath: "/")) }

    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: root)
    let api = try NestraAPIClient(nodeId: "mac", origin: "http://127.0.0.1:8787", tokenStore: app.tokens)
    app.api = api
    let thread = try JSONDecoder().decode(ChatThread.self, from: Data("""
        {"thread_id":"general","title":"Trip","created_at":"now","updated_at":"now",
         "message_count":0,"last_message_preview":"","linked_draft_ids":[]}
        """.utf8))
    app.threads = [thread]
    app.activeID = thread.id
    let scope = try #require(app.draftScope(for: thread))
    func open() -> Conversation {
        Conversation(api: api, thread: thread, defaults: prefs, scope: scope)
    }
    let chat = open()
    chat.loading = false
    #expect(!chat.canUseComputer(app))
    app.info = try JSONDecoder().decode(NodeInfo.self, from: Data(#"{"node_id":"mac","capabilities":["computer_agent"]}"#.utf8))
    #expect(chat.canUseComputer(app))
    let draft = Composition(text: "Build a website")
    app.updateDraft(draft)
    #expect(chat.method(for: draft, app: app) == .auto)
    #expect(chat.method(for: Composition(text: "Review", mode: .challenge), app: app) == .challenge)
    chat.computer = folder
    #expect(chat.method(for: draft, app: app) == .solo)
    func check() throws { try chat.checkFolder(folder, draft: draft, pending: nil, app: app) }
    try check()
    app.selected = "remote"
    #expect(throws: DesktopError.self) { try check() }
    app.selected = ""
    app.offline = "Disconnected"
    #expect(throws: DesktopError.self) { try check() }
    app.offline = nil
    app.activeID = nil
    #expect(throws: DesktopError.self) { try check() }
    app.activeID = thread.id
    app.threads = [try JSONDecoder().decode(ChatThread.self, from: Data("""
        {"thread_id":"general","title":"Trip","created_at":"now","updated_at":"now",
         "project_id":"p","project_uid":"bound","message_count":0,"last_message_preview":"","linked_draft_ids":[]}
        """.utf8))]
    #expect(throws: DesktopError.self) { try check() }
    let restricted = try #require(app.threads.first)
    let session = Conversation(api: api, thread: restricted, defaults: prefs, scope: nil)
    #expect(draft.method == .architect)
    #expect(session.method(for: draft, app: app) == .auto)
    app.threads = [thread]
    app.api = try NestraAPIClient(nodeId: api.nodeId, origin: api.approvedOrigin, tokenStore: app.tokens)
    #expect(throws: DesktopError.self) { try check() }
    app.api = api
    app.updateDraft(Composition(text: "Changed"))
    #expect(throws: DesktopError.self) { try check() }
    app.updateDraft(draft)
    let read = folder
    folder.access = .edit
    #expect(throws: DesktopError.self) { try check() }
    chat.computer = folder
    try check()
    if let output = ProcessInfo.processInfo.environment["NESTRA_CAPTURE_DIR"] {
        try await captureComposer(app, chat, folder, output)
    }
    await #expect(throws: NestraError.actionUnavailable) {
        try await api.submitComputerTurn(threadId: thread.id, message: draft.message, clientTurnId: "x", folder: folder)
    }

    let fields = ["computer", folder.fingerprint, draft.message]
    let id = chat.receipts.requestID(fields)
    chat.receipts.unconfirmed = UnconfirmedSubmission(clientTurnId: id, kind: "computer",
        messageDigest: draft.message.digest, draftDigest: draft.digest, priorLastMessageId: nil,
        priorMessageCount: 0, createdAt: Date(), folderDigest: folder.fingerprint)
    let restored = open()
    #expect(restored.computer == nil)
    #expect(restored.receipts.requestID(fields) == id)
    #expect(!String(describing: prefs.persistentDomain(forName: suite)).contains("Travel notes"))
    let pending = try #require(restored.unconfirmed)
    #expect(pending.matches(draft, folder: folder))
    #expect(!pending.matches(draft, folder: read))
    #expect(!pending.matches(draft, folder: nil))
    await #expect(throws: DesktopError.self) { try await restored.send(draft, app: app) }
    restored.computer = read
    await #expect(throws: DesktopError.self) { try await restored.send(draft, app: app, folder: read) }
    try fm.moveItem(at: directory, to: root.appendingPathComponent("moved"))
    try fm.createDirectory(at: directory, withIntermediateDirectories: false)
    #expect(!folder.stillMatches)
    var replacement = try ComputerFolder(directory: directory)
    replacement.access = .edit
    #expect(!pending.matches(draft, folder: replacement))
    restored.computer = replacement
    await #expect(throws: DesktopError.self) { try await restored.send(draft, app: app, folder: replacement) }
    #expect(restored.receipts.unconfirmed == pending)
    #expect(app.continuity.loadDraft(for: scope) == draft)
}

@MainActor private func captureComposer(_ app: Desktop, _ chat: Conversation, _ folder: ComputerFolder,
                                        _ output: String) async throws {
    struct Preview: View {
        let app: Desktop
        let chat: Conversation
        @FocusState private var focused: Bool
        var body: some View {
            Composer(app: app, chat: chat, draft: .constant(app.draft()), focus: $focused)
                .padding(26).background(Color.paper)
        }
    }
    _ = NSApplication.shared
    defer { chat.computer = folder }
    for (name, width, dark) in [("general", 435, false), ("read", 760, false), ("edit", 435, true)] {
        chat.computer = name == "general" ? nil : folder
        if name == "read" { chat.computer?.access = .read }
        try await captureNative(Preview(app: app, chat: chat), width: CGFloat(width), dark: dark,
                                name: "composer-\(name)", output: output)
    }
}

@MainActor private func captureNative(_ content: some View, width: CGFloat, dark: Bool,
                                      name: String, output: String) async throws {
    let view = NSHostingView(rootView: content.frame(width: width).environment(\.colorScheme, dark ? .dark : .light))
    let frame = NSRect(origin: .zero, size: view.fittingSize)
    let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
    window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    window.contentView = view
    view.frame = frame
    try await Task.sleep(for: .milliseconds(200))
    view.layoutSubtreeIfNeeded()
    let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: frame))
    view.cacheDisplay(in: frame, to: bitmap)
    let data = try #require(bitmap.representation(using: .png, properties: [:]))
    try data.write(to: URL(fileURLWithPath: output).appendingPathComponent("\(name).png"))
    window.contentView = nil
}

@Test func macTargetsExcludeProtectedApps() {
    for name in ["Nestra", "Terminal", "System Settings", "1Password", "Keychain Access", "iTerm2", "Bitwarden",
                 "Script Editor", "Shortcuts", "Automator", "Console", "Warp", "PowerShell"] {
        #expect(!RunningTarget.eligible(ComputerApp(pid: 977, bundle: "dev.fixture", name: name)))
    }
    #expect(!RunningTarget.eligible(ComputerApp(pid: 977, bundle: "com.apple.systempreferences", name: "Settings")))
    #expect(!RunningTarget.eligible(ComputerApp(pid: ProcessInfo.processInfo.processIdentifier,
                                              bundle: "dev.fixture", name: "Editor")))
}

@Test @MainActor func macSessionUsesExactVolatileGrantAndDecisions() async throws {
    let host = Process()
    host.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    host.arguments = ["-c", macHostDouble]
    let output = Pipe()
    host.standardOutput = output
    try host.run()
    defer { if host.isRunning { host.terminate() } }
    let port = try #require(Int(String(decoding: output.fileHandleForReading.availableData, as: UTF8.self).trimmed))
    let api = try await NestraAPIClient.localOwner(port: port)
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let root = URL(fileURLWithPath: "/private/tmp/Studio-\(suite.prefix(8))")
    let directory = root.appendingPathComponent("Release Notes")
    try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    defer {
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: root)
    }
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
    var folder = try ComputerFolder(directory: directory)
    folder.access = .edit
    let owner = MockBiometricGate()
    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: root, ownerGate: owner)
    app.api = api
    app.info = try await api.fetchNodeInfo()
    let thread = try JSONDecoder().decode(ChatThread.self, from: Data("""
        {"thread_id":"general","title":"Release","created_at":"now","updated_at":"now",
         "message_count":0,"last_message_preview":"","linked_draft_ids":[]}
        """.utf8))
    app.threads = [thread]
    app.activeID = thread.id
    let scope = try #require(app.draftScope(for: thread))
    let editor = ComputerApp(pid: 512, bundle: "com.apple.TextEdit", name: "TextEdit")
    let target = RunningTarget(identity: editor, launched: Date(timeIntervalSince1970: 123))
    var running: RunningTarget? = target
    var clock = ContinuousClock.now
    let mac = MacSession(lookup: { _ in running }, now: { clock })
    let chat = Conversation(api: api, thread: thread, defaults: prefs, scope: scope, mac: mac)
    chat.loading = false
    #expect(chat.canControl(app))
    app.selected = "remote"
    #expect(!chat.canControl(app))
    app.selected = ""
    let draft = Composition(text: "Update the release notes and run the tests.")
    app.updateDraft(draft)
    let selection = MacSelection(folder: folder, target: target)
    try await captureMacSession("entry", app, chat)
    mac.selection = MacSelection()
    await #expect(throws: DesktopError.self) { try await mac.start(chat, app) }
    mac.selection = selection
    let readyHost = app.info
    app.info = try JSONDecoder().decode(NodeInfo.self, from: Data(#"{"node_id":"mac","capabilities":["computer_agent","computer_control"]}"#.utf8))
    try await captureMacSession("permission", app, chat)
    await #expect(throws: DesktopError.self) { try await mac.start(chat, app) }
    #expect(owner.callCount == 0)
    app.info = readyHost
    try await captureMacSession("selection", app, chat)
    try await mac.start(chat, app)
    let grant = try #require(mac.grant)
    #expect(owner.callCount == 1 && owner.lastReason?.contains("TextEdit") == true)
    #expect(owner.lastReason?.contains(folder.path) == true)
    try await chat.send(draft, app: app, grantID: grant.id)
    await chat.reload(app)
    let action = try #require(mac.approval)
    #expect(action.request.detail.contains("python3 -m unittest"))
    try await captureMacSession("approval", app, chat)
    running = RunningTarget(identity: editor, launched: Date())
    await #expect(throws: DesktopError.self) { try await mac.decide(action, allow: true, chat: chat, app: app) }
    running = target
    try await mac.decide(action, allow: true, chat: chat, app: app)
    await #expect(throws: DesktopError.self) { try await mac.decide(action, allow: true, chat: chat, app: app) }
    #expect(mac.feedback == "Allowed once")
    try await captureMacSession("decision", app, chat)
    await chat.reload(app)
    #expect(chat.historyError == nil)
    #expect(chat.activeTurn == nil)
    #expect(chat.latestReplyTurn == "1")
    #expect(chat.canControl(app))
    let undo = try #require(mac.undoTurn)
    #expect(chat.latestReplyTurn == undo)
    try await captureMacSession("receipt", app, chat)
    try await mac.undo(undo, chat: chat, app: app)
    await #expect(throws: DesktopError.self) { try await mac.undo(undo, chat: chat, app: app) }
    #expect(mac.feedback == "File changes undone")

    app.updateDraft(draft)
    try await chat.send(draft, app: app, grantID: grant.id)
    await chat.reload(app)
    let deny = try #require(mac.approval)
    #expect(deny.request.detail.hasSuffix("**literal**"))
    try await captureMacSession("long", app, chat)
    try await mac.decide(deny, allow: false, chat: chat, app: app)
    #expect(mac.feedback == "Denied")
    await chat.reload(app)
    #expect(owner.callCount == 1)
    app.updateDraft(draft)
    try await chat.send(draft, app: app, grantID: grant.id)
    await chat.reload(app)
    let cancel = try #require(mac.approval)
    clock += .seconds(90)
    await #expect(throws: DesktopError.self) { try await mac.decide(cancel, allow: true, chat: chat, app: app) }
    #expect(!mac.endIfNeeded(chat, app))
    clock += .seconds(510)
    #expect(mac.endIfNeeded(chat, app))
    #expect(mac.approval == nil && mac.turn == nil && mac.grant == nil)
    #expect(mac.endNotice?.contains("expired") == true)
    for _ in 0..<20 where chat.activeTurn != nil {
        try await Task.sleep(for: .milliseconds(50))
        await chat.reload(app)
    }
    #expect(chat.activeTurn == nil)
    try await captureMacSession("expired", app, chat)
    app.updateDraft(draft)
    await #expect(throws: DesktopError.self) { try await chat.send(draft, app: app, grantID: grant.id) }
    #expect(mac.grant == nil)
    mac.selection = MacSelection(target: target)
    try await mac.start(chat, app)
    let appOnly = try #require(mac.grant)
    #expect(owner.callCount == 2)
    do {
        try await chat.send(draft, app: app, grantID: appOnly.id)
        Issue.record("Expected a lost response")
    } catch NestraError.networkFailure {}
    let pending = try #require(chat.unconfirmed)
    #expect(mac.grant == nil && mac.selection == nil && app.draft() == draft)
    #expect(!pending.matches(draft, folder: nil, selection: selection))
    #expect(!String(describing: prefs.persistentDomain(forName: suite)).contains("TextEdit"))
    let reopened = Conversation(api: api, thread: thread, defaults: prefs, scope: scope,
                                mac: MacSession(lookup: { _ in target }))
    reopened.loading = false
    #expect(reopened.mac.grant == nil && reopened.unconfirmed == pending)
    reopened.mac.selection = MacSelection(target: target)
    try await reopened.mac.start(reopened, app)
    try await reopened.send(draft, app: app, grantID: reopened.mac.grant?.id)
    #expect(reopened.unconfirmed == nil && reopened.activeTurn == "4")
    #expect(owner.callCount == 3)
    await reopened.reload(app)
    let stale = try #require(reopened.mac.approval)
    await #expect(throws: NestraError.httpError(409, "stale")) {
        try await reopened.mac.decide(stale, allow: true, chat: reopened, app: app)
    }
    await reopened.reload(app)
    #expect(reopened.mac.approval == nil && reopened.mac.feedback == "Action expired")
    app.offline = "Offline"
    #expect(!reopened.mac.valid(reopened, app))
    #expect(reopened.mac.grant == nil && reopened.mac.selection == nil && reopened.mac.approval == nil)
}

@MainActor private func captureMacSession(_ state: String, _ app: Desktop, _ chat: Conversation) async throws {
    guard let output = ProcessInfo.processInfo.environment["NESTRA_MAC_CAPTURE_DIR"] else { return }
    struct Preview: View {
        let app: Desktop
        let chat: Conversation
        @FocusState private var focused: Bool
        var body: some View {
            VStack(alignment: .leading, spacing: 15) {
                ForEach(chat.messages) { message in
                    MessageRow(app: app, chat: chat, message: message)
                }
                Composer(app: app, chat: chat, draft: .constant(app.draft()), focus: $focused)
            }.padding(26).background(Color.paper).tint(Color.signal)
        }
    }
    _ = NSApplication.shared
    for dark in [false, true] {
        let name = "\(state)-\(dark ? "dark" : "light")"
        try await captureNative(Preview(app: app, chat: chat), width: dark ? 435 : 680, dark: dark,
                                name: name, output: output)
    }
}

private let macHostDouble = #"""
import http.server, json, os
turn = {}
messages = []
last = None
count = 0
undo = False
base = "/api/v1/chat/threads/general"

class Host(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def reply(self, **body):
        self.send_response(200 if self.path != base + "/turns" else 202)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        if self.path == "/api/csrf": return self.reply(csrf_token="local")
        if self.path == "/api/v1/node":
            return self.reply(node_id="mac", is_loopback_owner=True, capabilities=["computer_agent","computer_control","computer_accessibility"])
        if self.path == base + "/messages": return self.reply(node_id="mac", thread_id="general", messages=messages)
        assert self.path == base + "/turns/" + turn["turn_id"]
        self.reply(node_id="mac", turn=turn, events=[])

    def do_POST(self):
        global count, last, undo, messages
        assert self.headers["X-Nestra-CSRF"] == "local"
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == base + "/turns":
            count += 1
            assert set(data) == {"intent","client_turn_id","computer","message"} and data["intent"] == "solo"
            scope = data["computer"]
            expected = dict(access="control",app=dict(pid=512,bundle="com.apple.TextEdit",name="TextEdit"))
            if count <= 3:
                path = scope["folder"]["path"]
                stat = os.stat(path)
                expected["folder"] = dict(path=path, device=stat.st_dev, inode=stat.st_ino, access="edit")
            assert scope == expected
            if count == 4:
                last = data
                return
            if count == 5: assert data == last
            turn.update(turn_id=str(min(count,4)), client_turn_id=data["client_turn_id"], thread_id="general",
                        created_at="now",updated_at="now",status="running")
            messages = [dict(message_id="u", role="user", turn_id=turn["turn_id"], content=data["message"], created_at="now")]
            return self.reply(node_id="mac",turn=turn,user_message=messages[0],reused=count==5)
        prefix = base + "/turns/" + turn["turn_id"]
        if self.path == prefix + "/cancel":
            assert data == {} and count == 3
            turn["status"] = "cancelled"
            return self.reply(node_id="mac",turn=turn)
        assert self.path == prefix + "/control"
        pending = None
        if data == {"undo":True}:
            assert undo
            undo = False
        elif data and count == 5:
            self.send_response(409)
            self.end_headers()
            return self.wfile.write(b'{"error":"stale"}')
        elif data:
            assert count in (1,2) and data == {"id":str(count),"allow":count==1}
            turn["status"] = "completed"
            undo = count == 1
            messages.append(dict(message_id="a",role="assistant",model_status="ok",turn_id=turn["turn_id"],created_at="now",
                content="Updated notes.md and ran 12 tests in an isolated copy. All 12 passed." if undo else "Request denied."))
        elif turn["status"] == "running":
            pending = dict(id=str(count),title="Run tests in an isolated copy?",expires_in=72,
                           detail="python3 -m unittest discover\nRelease Notes · Filtered copy · No network")
            if count == 2:
                pending.update(detail=pending["detail"] + "\n" + "Filtered file\n" * 50 + "**literal**")
        self.reply(pending=pending,undo=undo)

with http.server.HTTPServer(("127.0.0.1",0),Host) as server:
    print(server.server_port,flush=True)
    server.serve_forever()
"""#

/// Exercise the production loopback contract and a real disposable file save.
/// No live model, biometric prompt, Finder window or pre-existing host.
@Test @MainActor func macSessionOnDisposableHost() async throws {
    let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    let folderURL = home.appendingPathComponent("Notes")
    try FileManager.default.createDirectory(at: folderURL, withIntermediateDirectories: true)
    let notes = folderURL.appendingPathComponent("summary.txt")
    let host = Process()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer {
        if host.isRunning { host.terminate(); host.waitUntilExit() }
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: home)
    }
    host.currentDirectoryURL = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../../../skill/scripts").standardizedFileURL
    host.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    host.environment = ["HOME": home.path, "PATH": "/usr/bin:/bin", "NESTRA_CHAT_LLM_DISABLED": "1"]
    host.arguments = ["-B", "-c", """
    import json, nestra_ui, nestra_chat, nestra_commands
    from pathlib import Path
    def answer(mode, prompt, timeout):
        assert mode == "computer:astra"
        return next(replies)
    replies = iter(map(json.dumps, [
        {"reply":"Created a short summary.", "edits":[{"path":"summary.txt","text":"Three open questions"}]},
        {"action":{"op":"reveal","path":"summary.txt"}}
    ]))
    def no_launch(*args, **kwargs):
        raise AssertionError("Denied action must never launch Finder")
    nestra_commands._run = no_launch
    server, _ = nestra_ui.start_ui_server(runs_root=Path.home()/'.nestra'/'runs', port=0)
    server.chat_store.llm_adapter=nestra_chat.HostLLMAdapter(runner=answer)
    print(server.server_port, flush=True)
    server.serve_forever()
    """]
    let output = Pipe()
    host.standardOutput = output
    try host.run()
    let port = try #require(Int(String(decoding: output.fileHandleForReading.availableData, as: UTF8.self).trimmed))
    let owner = MockBiometricGate()
    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: home, ownerGate: owner)
    let api = try await NestraAPIClient.localOwner(port: port)
    app.api = api
    app.info = try await api.fetchNodeInfo()
    let thread = try await api.createChatThread(title: "Notes")
    app.threads = [thread]
    app.activeID = thread.id
    let chat = Conversation(api: api, thread: thread, defaults: prefs, scope: app.draftScope(for: thread))
    await chat.reload(app)
    var folder = try ComputerFolder(directory: folderURL)
    folder.access = .edit
    chat.mac.selection = MacSelection(folder: folder)
    try await chat.mac.start(chat, app)
    let grant = try #require(chat.mac.grant)
    func send(_ text: String) async throws {
        let draft = Composition(text: text)
        app.updateDraft(draft)
        try await chat.send(draft, app: app, grantID: grant.id)
        for _ in 0..<80 {
            await chat.reload(app)
            if chat.activeTurn == nil || chat.mac.approval != nil { return }
            try await Task.sleep(for: .milliseconds(50))
        }
        Issue.record("Control turn did not reach a decision or completion")
    }
    try await send("Create a short summary in summary.txt")
    #expect(try String(contentsOf: notes, encoding: .utf8) == "Three open questions")
    let undo = try #require(chat.mac.undoTurn)
    try await captureMacSession("saved", app, chat)
    try await chat.mac.undo(undo, chat: chat, app: app)
    #expect(!FileManager.default.fileExists(atPath: notes.path))
    try Data("New note".utf8).write(to: notes)
    try await send("Show summary.txt in Finder.")
    let decision = try #require(chat.mac.approval)
    #expect(decision.request.detail == folder.path + "/summary.txt")
    try await captureMacSession("finder", app, chat)
    try await chat.mac.decide(decision, allow: false, chat: chat, app: app)
    for _ in 0..<40 where chat.activeTurn != nil {
        try await Task.sleep(for: .milliseconds(50))
        await chat.reload(app)
    }
    #expect(chat.activeTurn == nil)
    #expect(chat.messages.last?.content.contains("denied") == true)
    #expect(owner.callCount == 1)
    try await captureMacSession("denied", app, chat)
}
