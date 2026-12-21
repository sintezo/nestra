#if NESTRA_DIRECT && !NESTRA_SANDBOX
import AppKit
import NestraCore
import SwiftUI
import Testing
@testable import NestraDesktop

@Test @MainActor func onlyHiddenOrMinimizedWindowsQualify() {
    let visible = InvisibleInterval.invisible
    #expect(!visible(false, false, false, false)) // unfocused, possibly obscured
    #expect(!visible(true, false, nil, false)) // unknown main window
    #expect(!visible(false, false, true, true)) // other visible window
    #expect(!visible(true, true, false, false))
    #expect(visible(true, false, false, false))
    #expect(visible(false, false, true, false))
    #expect(!RestartSystem.invisible(nil))
    let config = HiddenLaunch.configuration()
    #expect(config.hides && !config.activates && !config.hidesOthers)
    #expect(!config.promptsUserIfNeeded && !config.allowsRunningApplicationSubstitution)
    #expect(config.arguments == [HiddenLaunch.argument])
}

@Test @MainActor func silentRestartChecksAgainAtQuit() throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    defer { prefs.removePersistentDomain(forName: suite) }
    let updates = app.updates
    let delegate = DirectAppDelegate()
    delegate.app = app
    let application = NSApplication.shared
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 940, height: 630),
                          styleMask: .borderless, backing: .buffered, defer: false)
    var uptime = 0.0, now = Date(), hidden = true, attempts = 0, installs = 0
    var helperReady = true
    updates.system.uptime = { uptime }
    updates.system.now = { now }
    updates.system.invisible = { _ in hidden }
    updates.system.prepare = { build in
        #expect(build == "test")
        guard helperReady else { return false }
        installs += 1
        return true
    }
    updates.system.terminate = {
        attempts += 1
        if attempts == 1 { hidden = false }
        let reply = delegate.applicationShouldTerminate(application)
        #expect(reply == (hidden && helperReady ? .terminateNow : .terminateCancel))
    }
    defer { updates.system = RestartSystem(); updates.setEnabled(false) }
    updates.start(app)
    updates.attach(window)
    app.sheet = nil
    updates.configureDownloads(true)
    let other = NSTextView(frame: window.contentView!.bounds)
    other.string = "Allowed paths"
    window.contentView?.addSubview(other)
    #expect(window.makeFirstResponder(other))
    let state = try #require(RestartViewState(app: app, build: "test", window: window, scroll: nil))
    #expect(state.selection == nil)
    other.setMarkedText("input", selectedRange: NSRange(location: 1, length: 0),
                        replacementRange: NSRange(location: NSNotFound, length: 0))
    #expect(app.restartBlocker(chat: nil, automatic: true)?.contains("composing") == true)
    other.unmarkText()
    window.makeFirstResponder(nil)
    other.removeFromSuperview()
    updates.stage(version: "fixture", build: "test") { Issue.record("Foreground relaunch requested") }
    func tick(_ time: Double) { uptime = time; updates.checkVisibility() }
    tick(0); tick(300)
    #expect(!updates.whenHidden && attempts == 0)
    updates.setWhenHidden(true)
    tick(301); tick(390)
    #expect(attempts == 0)
    NotificationCenter.default.post(name: NSWindow.didDeminiaturizeNotification, object: window)
    tick(391); tick(480)
    #expect(attempts == 0)
    tick(481)
    #expect(attempts == 1 && installs == 0 && !updates.restarting)
    hidden = true
    tick(482)
    for panel: Panel in [.updates, .tools(.files), .tools(.terminal), .run("decision"), .setup, .search] {
        app.sheet = panel
        tick(572)
    }
    app.sheet = nil
    app.busy = true
    tick(572)
    app.busy = false
    updates.filtering = true
    tick(572)
    updates.filtering = false
    updates.sessions.insert(UUID())
    tick(572)
    updates.sessions.removeAll()
    let receipt = ReceiptBook(origin: "https://example.invalid", nodeId: "other", thread: "question-1", defaults: prefs)
    let id = receipt.requestID(["pending decision"])
    tick(572)
    receipt.received(id)
    prefs.set("malformed", forKey: "turn.orphan.unconfirmed")
    tick(572)
    prefs.removeObject(forKey: "turn.orphan.unconfirmed")
    app.compositions["unscoped"] = Composition(text: "unsaved")
    tick(572)
    #expect(attempts == 1)
    app.compositions = [:]
    helperReady = false
    tick(572)
    #expect(attempts == 2 && installs == 0 && prefs.object(forKey: "updates.lastHiddenRestart") == nil)
    helperReady = true
    tick(573); tick(663)
    #expect(attempts == 3 && installs == 1)
    #expect(RestartViewState.take(prefs, build: "test") != nil)
    updates.deferRestart() // Simulate the relaunched process for the cooldown check.
    tick(664)
    now.addTimeInterval(10799)
    tick(12000)
    #expect(installs == 1)
    now.addTimeInterval(1)
    tick(12001)
    #expect(installs == 2)
    updates.deferRestart()
    updates.setEnabled(false)
    now.addTimeInterval(10800)
    tick(13000); tick(14000)
    #expect(!updates.whenHidden && installs == 2)
}

@Test @MainActor func nativeDraftSelectionAndReadingPositionSurviveUpdate() async throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer {
        try? FileManager.default.removeItem(at: home)
        prefs.removePersistentDomain(forName: suite)
    }
    prefs.set(true, forKey: "updates.offered")
    let thread = try JSONDecoder().decode(ChatThread.self, from: Data("""
        {"thread_id":"reading","title":"Release notes","created_at":"now","updated_at":"now",
         "message_count":24,"last_message_preview":"","linked_draft_ids":[]}
        """.utf8))
    let messages = (1...24).map { ChatMessage(messageId: "m\($0)", role: .assistant,
        content: "Review step \($0)\n\nCheck the project notes and the saved changes before moving on.",
        createdAt: "2026-01-02T03:04:05Z", modelStatus: "ok") }
    let draft = Composition(text: "Review the 🌿 draft before sending.", attachments: [.init(name: "plan.txt", content: "private")])
    let selection = (draft.text as NSString).range(of: "🌿 draft")
    _ = NSApplication.shared
    var previousY: CGFloat?
    for pass in ["before", "after"] {
        let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: home)
        let updates = app.updates
        updates.system.build = pass
        updates.system.canRestore = { _ in false }
        let snapshot = OfflineHostSnapshot(origin: "http://127.0.0.1:8787", nodeId: "local", displayName: "This Mac",
            owner: "local-owner:" + app.localUserID, scopes: [], permissionsRevision: 0,
            credentialGeneration: 0, savedAt: Date(), projects: [], threads: [thread],
            runs: [], activeThreadId: thread.id, messagesByThread: [thread.id: messages])
        if pass == "before" {
            app.offlineSnapshot = snapshot
        } else {
            app.offlineSnapshot = app.continuity.loadLatestLocalSnapshot(
                origin: snapshot.origin, owner: snapshot.owner)
        }
        let cached = try #require(app.offlineSnapshot)
        app.restoredOffline = true
        app.threads = cached.threads
        app.cachedMessages = cached.messagesByThread
        if pass == "before" {
            app.showSidebar = false
            app.showWork = true
            app.choose(thread.id)
            app.updateDraft(draft)
        } else {
            app.activeID = prefs.string(forKey: app.selectionKey)
        }
        updates.start(app)
        #expect(!app.showSidebar && app.showWork)
        #expect(app.activeID == thread.id && app.draft() == draft)
        let initial = NSRect(x: 10, y: 40, width: pass == "before" ? 1020 : 940, height: 660)
        let window = NSWindow(contentRect: initial, styleMask: .borderless, backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .aqua)
        let view = NSHostingView(rootView: DesktopView(app: app))
        window.contentView = view
        // An offscreen SwiftUI window need not attach its field editor in
        // the first layout pass, particularly during other AppKit tests.
        for _ in 0..<30 {
            try await Task.sleep(for: .milliseconds(100))
            view.layoutSubtreeIfNeeded()
            if let editor = window.firstResponder as? NSTextView, editor.string == draft.text,
               updates.history?.enclosingScrollView?.documentView != nil, updates.chat?.loading == false { break }
        }
        try await Task.sleep(for: .milliseconds(200))
        let editor = try #require(window.firstResponder as? NSTextView)
        #expect(editor.string == draft.text)
        if pass == "before" { editor.setSelectedRange(selection) }
        #expect(updates.window === window)
        let scroll = try #require(updates.history?.enclosingScrollView)
        if pass == "before" {
            scroll.contentView.scroll(to: NSPoint(x: 0, y: 610))
            scroll.reflectScrolledClipView(scroll.contentView)
            try await Task.sleep(for: .milliseconds(250))
            previousY = scroll.documentVisibleRect.minY
            #expect(try #require(previousY) > 400)
            let chat = try #require(updates.chat)
            chat.sending = true
            #expect(!app.checkpointForRestart(chat: chat, automatic: true))
            chat.sending = false
            #expect(!app.checkpointForRestart(chat: chat, automatic: true))
            app.continuity.saveSnapshot(cached)
            #expect(app.checkpointForRestart(chat: chat, automatic: true))
            let snapshot = try #require(RestartViewState(app: app, build: "after", window: window, scroll: scroll))
            #expect(snapshot.selection == selection && snapshot.scrollY == previousY)
            #expect(snapshot.save(prefs))
        } else {
            #expect(prefs.object(forKey: RestartViewState.key) == nil)
            #expect(window.frame.width == 1020)
            // The first restoration request happened before the window became key.
            editor.setSelectedRange(NSRange(location: 0, length: 0))
            updates.restorePosition()
            #expect(editor.selectedRange().length == 0)
            updates.system.canRestore = { _ in true }
            updates.restorePosition()
            #expect(editor.selectedRange() == selection)
            #expect(scroll.documentVisibleRect.minY == previousY)
        }
        if let folder = ProcessInfo.processInfo.environment["NESTRA_UPDATES_CAPTURE_DIR"] {
            try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
            let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: view.bounds))
            view.cacheDisplay(in: view.bounds, to: bitmap)
            let data = try #require(bitmap.representation(using: .png, properties: [:]))
            try data.write(to: URL(fileURLWithPath: folder).appendingPathComponent("continuity-\(pass).png"))
            print("continuity \(pass) width=\(window.frame.width) scroll=\(scroll.documentVisibleRect.minY) selection=\(editor.selectedRange())")
        }
        window.contentView = nil
    }
}
#endif
