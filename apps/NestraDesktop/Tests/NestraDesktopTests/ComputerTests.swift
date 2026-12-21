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
        let view = NSHostingView(rootView: Preview(app: app, chat: chat).frame(width: CGFloat(width))
            .environment(\.colorScheme, dark ? .dark : .light))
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
        try data.write(to: URL(fileURLWithPath: output).appendingPathComponent("composer-\(name).png"))
        window.contentView = nil
    }
}
