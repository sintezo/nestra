import Foundation
import NestraCore
import Testing
@testable import NestraDesktop

private func tempDir() throws -> URL {
    let dir = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false)
    return dir
}

private func decodeJSON<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JSONDecoder().decode(type, from: Data(json.utf8))
}

private func makeThread(
    id: String,
    projectId: String? = "proj-1",
    projectUid: String? = "uid-1",
    title: String = "Roadmap",
    messageCount: Int = 2,
    updatedAt: String = "2026-12-21T07:00:00Z"
) throws -> ChatThread {
    let pId = projectId.map { "\"\($0)\"" } ?? "null"
    let pUid = projectUid.map { "\"\($0)\"" } ?? "null"
    return try decodeJSON(ChatThread.self, """
        {"thread_id":"\(id)","project_id":\(pId),"project_uid":\(pUid),"title":"\(title)",
         "created_at":"2026-12-21T06:00:00Z","updated_at":"\(updatedAt)",
         "message_count":\(messageCount),"last_message_preview":"Ready",
         "linked_draft_ids":[],"linked_runs":[]}
        """)
}

private func makeMessage(id: String, role: ChatMessage.Role, content: String, turnId: String? = nil) -> ChatMessage {
    ChatMessage(
        messageId: id,
        role: role,
        content: content,
        createdAt: "2026-12-21T07:00:00Z",
        modelStatus: role == .assistant ? "ok" : nil,
        turnId: turnId
    )
}

@Test func protectedDraftsEnforcePermissionsAndFullOwnerIsolation() throws {
    let dir = try tempDir()
    defer { try? FileManager.default.removeItem(at: dir) }
    let store = ContinuityStore(directory: dir)

    let base = try #require(DraftScope.make(
        origin: "https://mac-a.example",
        nodeId: "node-a",
        owner: "device:dev-1",
        scopes: ["read", "chat", "code_read"],
        permissionsRevision: 2,
        credentialGeneration: 1,
        projectId: "proj-1",
        projectUid: "uid-1",
        threadId: "thread-1"
    ))
    let secretText = "Confidential architectural draft"
    let draft = Composition(
        text: secretText,
        mode: .negotiate,
        attachments: [Attachment(name: "notes.md", content: "Private spec")],
        scope: "Sources"
    )
    store.saveDraft(draft, for: base)

    // Verify private directory (0o700) and file (0o600) permissions, with hashed filenames.
    let rootPerms = try FileManager.default.attributesOfItem(atPath: dir.path)[.posixPermissions] as? Int
    let draftsDir = dir.appendingPathComponent("drafts")
    let draftsDirPerms = try FileManager.default.attributesOfItem(atPath: draftsDir.path)[.posixPermissions] as? Int
    #expect(rootPerms == 0o700)
    #expect(draftsDirPerms == 0o700)
    let files = try FileManager.default.contentsOfDirectory(at: draftsDir, includingPropertiesForKeys: nil)
    #expect(files.count == 1)
    let filePerms = try FileManager.default.attributesOfItem(atPath: files[0].path)[.posixPermissions] as? Int
    #expect(filePerms == 0o600)
    #expect(!files[0].lastPathComponent.contains("proj-1"))
    #expect(!files[0].lastPathComponent.contains("thread-1"))
    #expect(!files[0].lastPathComponent.contains("Confidential"))

    // Exact same scope restores the draft (including scope order normalization).
    let normalized = try #require(DraftScope.make(
        origin: "https://mac-a.example",
        nodeId: "node-a",
        owner: "device:dev-1",
        scopes: ["code_read", "read", "chat"],
        permissionsRevision: 2,
        credentialGeneration: 1,
        projectId: "proj-1",
        projectUid: "uid-1",
        threadId: "thread-1"
    ))
    #expect(store.loadDraft(for: normalized) == draft)

    // Fail closed when project thread has no projectUid.
    #expect(DraftScope.make(
        origin: "https://mac-a.example",
        nodeId: "node-a",
        owner: "device:dev-1",
        scopes: ["read", "chat"],
        permissionsRevision: 2,
        credentialGeneration: 1,
        projectId: "proj-1",
        projectUid: nil,
        threadId: "thread-1"
    ) == nil)

    // Every single isolation axis blocks cross-leak.
    let isolatedScopes: [DraftScope] = [
        // Different host origin
        try #require(DraftScope.make(origin: "https://mac-b.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different nodeId
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-b", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different device/owner
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-2", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "local-owner:501", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different scopes
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different permissions revision
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 3, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different credential generation
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 2, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-1")),
        // Different projectUid for same projectId
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-recreated", threadId: "thread-1")),
        // Different thread
        try #require(DraftScope.make(origin: "https://mac-a.example", nodeId: "node-a", owner: "device:dev-1", scopes: ["read", "chat", "code_read"], permissionsRevision: 2, credentialGeneration: 1, projectId: "proj-1", projectUid: "uid-1", threadId: "thread-2")),
    ]
    for other in isolatedScopes {
        #expect(store.loadDraft(for: other) == nil)
    }

    // Saving an empty draft deletes the backing file.
    store.saveDraft(Composition(), for: base)
    #expect(store.loadDraft(for: base) == nil)
    #expect(try FileManager.default.contentsOfDirectory(at: draftsDir, includingPropertiesForKeys: nil).isEmpty)
}

@Test(arguments: [true, false]) @MainActor func forgetHostPurgesDraftsSnapshotsVisitsAndReceiptsWithoutCrossHostLeak(forbidden: Bool) async throws {
    let dir = try tempDir()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer {
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: dir)
    }

    let tokens = InMemoryTokenStore()
    let hostA = PairedNodeConfig(
        nodeId: "node-a", origin: "https://a.example", displayName: "Studio A",
        deviceId: "dev-a", scopes: ["read", "chat"], permissionsRevision: 1, credentialGeneration: 1
    )
    let hostB = PairedNodeConfig(
        nodeId: "node-b", origin: "https://b.example", displayName: "Studio B",
        deviceId: "dev-b", scopes: ["read", "chat"], permissionsRevision: 1, credentialGeneration: 1
    )
    try tokens.saveToken("tok-a", for: hostA.id)
    try tokens.saveToken("tok-b", for: hostB.id)
    prefs.set(try JSONEncoder().encode([hostA, hostB]), forKey: "hosts")

    let gate = MockBiometricGate()
    let desktop = Desktop(defaults: prefs, tokens: tokens, storageDirectory: dir, ownerGate: gate)
    let scopeA = try #require(DraftScope.make(
        origin: hostA.origin, nodeId: hostA.nodeId, owner: "device:\(hostA.deviceId)",
        scopes: hostA.scopes, permissionsRevision: 1, credentialGeneration: 1,
        projectId: "p1", projectUid: "u1", threadId: "t1"
    ))
    let scopeB = try #require(DraftScope.make(
        origin: hostB.origin, nodeId: hostB.nodeId, owner: "device:\(hostB.deviceId)",
        scopes: hostB.scopes, permissionsRevision: 1, credentialGeneration: 1,
        projectId: "p1", projectUid: "u1", threadId: "t1"
    ))

    desktop.continuity.saveDraft(Composition(text: "Secret A"), for: scopeA)
    desktop.continuity.saveDraft(Composition(text: "Secret B"), for: scopeB)
    let threadA = try makeThread(id: "t1", projectId: "p1", projectUid: "u1")
    desktop.continuity.saveSnapshot(OfflineHostSnapshot(
        origin: hostA.origin, nodeId: hostA.nodeId, displayName: hostA.displayName,
        owner: "device:\(hostA.deviceId)", scopes: hostA.scopes, permissionsRevision: 1, credentialGeneration: 1,
        savedAt: Date(), projects: [], threads: [threadA], runs: [], activeThreadId: "t1",
        messagesByThread: ["t1": [makeMessage(id: "m1", role: .assistant, content: "Answer A")]]
    ))
    desktop.continuity.saveVisit(VisitMarker(
        scope: scopeA, lastMessageId: "m1", lastMessageCount: 1,
        threadUpdatedAt: threadA.updatedAt, runStatuses: [:], jobStages: [:], visitedAt: Date()
    ))
    let bookA = ReceiptBook(origin: hostA.origin, nodeId: hostA.nodeId, thread: "t1", defaults: prefs, owner: scopeA.ownerKey, projectUid: "u1")
    let pendingId = bookA.requestID(["chat", "auto", "Secret A"])
    bookA.active = "turn-a"
    bookA.unconfirmed = UnconfirmedSubmission(
        clientTurnId: pendingId, kind: "chat", messageDigest: "Secret A".digest,
        draftDigest: Composition(text: "Secret A").digest, priorLastMessageId: nil, priorMessageCount: 0, createdAt: Date()
    )

    let session = Conversation(api: nil, thread: threadA, defaults: prefs, scope: scopeA, continuity: desktop.continuity)
    #expect(session.unconfirmed?.clientTurnId == pendingId)
    let nextGrant = try #require(DraftScope.make(
        origin: hostA.origin, nodeId: hostA.nodeId, owner: scopeA.owner,
        scopes: hostA.scopes, permissionsRevision: 2, credentialGeneration: 1,
        projectId: "p1", projectUid: "u1", threadId: "t1"
    ))
    let fresh = Conversation(api: nil, thread: threadA, defaults: prefs, scope: nextGrant, continuity: desktop.continuity)
    #expect(fresh.unconfirmed == nil)
    #expect(fresh.activeTurn == nil)
    if forbidden {
        desktop.selected = hostA.id
        #expect(!desktop.clearIfAccessLost(.requestTimedOut))
        #expect(desktop.continuity.loadDraft(for: scopeA) != nil)
        #expect(desktop.clearIfAccessLost(.forbidden("revoked")))
    } else {
        try await desktop.forget(hostA)
        #expect(gate.callCount == 1)
        #expect(try tokens.loadToken(for: hostA.id) == nil)
    }
    #expect(desktop.continuity.loadDraft(for: scopeA) == nil)
    #expect(desktop.continuity.loadSnapshot(
        origin: hostA.origin, nodeId: hostA.nodeId, owner: "device:\(hostA.deviceId)",
        scopes: hostA.scopes, permissionsRevision: 1, credentialGeneration: 1
    ) == nil)
    #expect(desktop.continuity.loadVisit(for: scopeA) == nil)
    let bookAfter = ReceiptBook(origin: hostA.origin, nodeId: hostA.nodeId, thread: "t1", defaults: prefs, owner: scopeA.ownerKey, projectUid: "u1")
    #expect(bookAfter.active == nil)
    #expect(bookAfter.unconfirmed == nil)
    #expect(bookAfter.requestID(["chat", "auto", "Secret A"]) != pendingId)

    // Host B remains intact.
    #expect(try tokens.loadToken(for: hostB.id) == "tok-b")
    #expect(desktop.continuity.loadDraft(for: scopeB)?.text == "Secret B")

    // Zero raw draft content leaked into UserDefaults.
    #expect(!String(describing: prefs.persistentDomain(forName: suite)).contains("Secret A"))
    #expect(!String(describing: prefs.persistentDomain(forName: suite)).contains("Secret B"))
}

@Test func visitChangeComputesRepliesCompletedWorkAndRestoredDraft() throws {
    let scope = try #require(DraftScope.make(
        origin: "http://127.0.0.1:8787", nodeId: "n1", owner: "local-owner:501",
        scopes: ["read", "chat"], permissionsRevision: 0, credentialGeneration: 0,
        projectId: "p1", projectUid: "u1", threadId: "t1"
    ))
    let m1 = makeMessage(id: "m1", role: .user, content: "Ship it")
    let m2 = makeMessage(id: "m2", role: .assistant, content: "Done")
    let m3 = makeMessage(id: "m3", role: .assistant, content: "Extra check passed")
    let completedRun = try decodeJSON(RunSummary.self, """
        {"run_key":"r1","run_id":"r1","status":"COMPLETED","goal":"Build export tool"}
        """)
    let waitingRun = try decodeJSON(RunSummary.self, """
        {"run_key":"r2","run_id":"r2","status":"WAITING_FOR_OWNER","goal":"Deploy check",
         "open_question":{"question_id":"q1","prompt":"Approve?","seq":1}}
        """)
    let job = try decodeJSON(WorkspaceJob.self, """
        {"id":"j1","stage":"draft","goal":"Next milestone","summary":"","details":"","sha256":"abc","run_key":"","error":"","mac_only":false}
        """)

    // First visit without prior marker and without draft produces no banner.
    #expect(VisitChange.compute(previous: nil, messages: [m1], linkedRuns: [], jobs: [], restoredDraft: false) == nil)

    // Returning after new assistant messages, completed run, waiting run, updated job, and restored draft.
    let previous = VisitMarker(
        scope: scope,
        lastMessageId: "m1",
        lastMessageCount: 1,
        threadUpdatedAt: "2026-12-21T06:00:00Z",
        runStatuses: ["r1": "RUNNING", "r2": "RUNNING"],
        jobStages: ["j1": "planning"],
        visitedAt: Date(timeIntervalSinceNow: -300)
    )
    let delta = try #require(VisitChange.compute(
        previous: previous,
        messages: [m1, m2, m3],
        linkedRuns: [completedRun, waitingRun],
        jobs: [job],
        restoredDraft: true
    ))
    #expect(delta.newMessageCount == 2)
    #expect(delta.newAssistantCount == 2)
    #expect(delta.firstNewMessageId == "m2")
    #expect(delta.completedRuns.map(\.runKey) == ["r1"])
    #expect(delta.attentionRuns.map(\.runKey) == ["r2"])
    #expect(delta.updatedJobs.map(\.id) == ["j1"])
    #expect(delta.restoredDraft)
    #expect(delta.summaryItems.contains("2 new replies"))
    #expect(delta.summaryItems.contains("Completed: Build export tool"))
    #expect(delta.summaryItems.contains("Question waiting: Deploy check"))
    #expect(delta.summaryItems.contains("Unsent draft restored"))

    // Once caught up, no delta is emitted.
    let caughtUp = VisitMarker(
        scope: scope,
        lastMessageId: "m3",
        lastMessageCount: 3,
        threadUpdatedAt: "2026-12-21T07:00:00Z",
        runStatuses: ["r1": "COMPLETED", "r2": "WAITING_FOR_OWNER"],
        jobStages: ["j1": "draft"],
        visitedAt: Date()
    )
    #expect(VisitChange.compute(
        previous: caughtUp,
        messages: [m1, m2, m3],
        linkedRuns: [completedRun, waitingRun],
        jobs: [job],
        restoredDraft: false
    ) == nil)
}

@Test func definitiveRejectionClassificationDistinguishesLostResponses() {
    #expect(ReceiptBook.isDefinitiveRejection(NestraError.httpError(400, "bad_request")))
    #expect(ReceiptBook.isDefinitiveRejection(NestraError.httpError(409, "conflict")))
    #expect(ReceiptBook.isDefinitiveRejection(NestraError.unauthorized("revoked")))
    #expect(ReceiptBook.isDefinitiveRejection(NestraError.forbidden("denied")))
    #expect(ReceiptBook.isDefinitiveRejection(NestraError.permissionsChanged))
    #expect(!ReceiptBook.isDefinitiveRejection(NestraError.networkFailure("connection lost")))
    #expect(!ReceiptBook.isDefinitiveRejection(NestraError.requestTimedOut))
    #expect(!ReceiptBook.isDefinitiveRejection(NestraError.httpError(502, "bad_gateway")))
}

@Test @MainActor func offlineRelaunchLostResponseAndOwnerIsolationOnDisposableHost() async throws {
    let home = try tempDir()
    let storage = try tempDir()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let host = Process()
    var replacement: Process?
    defer {
        if host.isRunning { host.terminate(); host.waitUntilExit() }
        if let rep = replacement, rep.isRunning { rep.terminate(); rep.waitUntilExit() }
        prefs.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: home)
        try? FileManager.default.removeItem(at: storage)
    }

    let scripts = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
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
    host.currentDirectoryURL = settings["NESTRA_DESKTOP_TEST_SCRIPTS"].map { URL(fileURLWithPath: $0) } ?? scripts
    host.environment = ["HOME": home.path, "NESTRA_CHAT_LLM_DISABLED": "1", "PATH": settings["PATH"] ?? "/usr/bin:/bin"]
    try host.run()
    let portFile = home.appendingPathComponent("port")
    for _ in 0..<120 where host.isRunning && !FileManager.default.fileExists(atPath: portFile.path) {
        try await Task.sleep(for: .milliseconds(100))
    }
    let port = try #require(Int(try String(contentsOf: portFile, encoding: .utf8)))
    prefs.set(port, forKey: "port")

    // 1. Online session: create project, thread, send one turn, receive reply, save local draft.
    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: storage, localUserID: "501")
    await desktop.refresh()
    let api = try #require(desktop.api)
    let roots = try await api.browseProjectFolders()
    let folder = try #require(roots.folders.first { $0.name == "Projects" })
    let preview = try await api.previewProjectSetup(mode: .create, folder: folder.folder, name: "Resume Probe")
    let applied = try await api.applyProjectSetup(ticket: preview.ticket)
    await desktop.refresh()
    try await desktop.newThread(applied.project.id, title: "Interrupted work")
    let thread = try #require(desktop.active)
    let scope = try #require(desktop.draftScope(for: thread))

    let firstSession = Conversation(api: api, thread: thread, defaults: prefs, scope: scope, continuity: desktop.continuity)
    try await firstSession.send(Composition(text: "List my projects"), app: desktop)
    for _ in 0..<40 where firstSession.activeTurn != nil {
        await firstSession.reload(desktop)
        try await Task.sleep(for: .milliseconds(100))
    }
    #expect(firstSession.messages.count == 2)
    firstSession.acknowledgeVisit(desktop)

    let draftWithAttachment = Composition(
        text: "Draft saved before going offline",
        mode: .solo,
        attachments: [Attachment(name: "checklist.txt", content: "Verify continuity")]
    )
    desktop.updateDraft(draftWithAttachment, for: thread)
    #expect(desktop.hasDraft(for: thread))

    // 2. Shut down host and cold-relaunch offline.
    host.terminate()
    host.waitUntilExit()

    let offlineDesktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: storage, localUserID: "501")
    await offlineDesktop.refresh()
    #expect(!offlineDesktop.online)
    #expect(offlineDesktop.restoredOffline)
    #expect(offlineDesktop.activeID == thread.id)
    #expect(offlineDesktop.cachedMessages[thread.id]?.map(\.role) == [.user, .assistant])
    let restoredDraft = offlineDesktop.draft(for: thread)
    #expect(restoredDraft.text == "Draft saved before going offline")
    #expect(restoredDraft.mode == .solo)
    #expect(restoredDraft.attachments.first?.name == "checklist.txt")

    // Edit draft while offline and ensure it persists.
    var editedOffline = restoredDraft
    editedOffline.text = "Draft refined offline"
    offlineDesktop.updateDraft(editedOffline, for: thread)

    // 3. Another local user (502) relaunching offline sees ZERO threads, results, or drafts.
    let otherSuite = UUID().uuidString
    let otherPrefs = try #require(UserDefaults(suiteName: otherSuite))
    defer { otherPrefs.removePersistentDomain(forName: otherSuite) }
    otherPrefs.set(port, forKey: "port")
    let otherUserDesktop = Desktop(defaults: otherPrefs, tokens: InMemoryTokenStore(), storageDirectory: storage, localUserID: "502")
    await otherUserDesktop.refresh()
    #expect(!otherUserDesktop.online)
    #expect(!otherUserDesktop.restoredOffline)
    #expect(otherUserDesktop.threads.isEmpty)
    #expect(otherUserDesktop.activeID == nil)

    // 4. Restart host on the same port and reconnect.
    let rep = Process()
    rep.executableURL = host.executableURL
    rep.arguments = ["python3", "-B", "nestra_ui.py", "ui", "--port", String(port)]
    rep.currentDirectoryURL = host.currentDirectoryURL
    rep.environment = host.environment
    rep.standardOutput = FileHandle.nullDevice
    try rep.run()
    replacement = rep
    for _ in 0..<50 where !offlineDesktop.online {
        try await Task.sleep(for: .milliseconds(100))
        await offlineDesktop.refresh()
    }
    #expect(offlineDesktop.online)
    #expect(offlineDesktop.activeID == thread.id)
    #expect(offlineDesktop.draft(for: thread).text == "Draft refined offline")

    // 5. Simulate a lost response where the host actually accepted the turn, and verify ZERO duplicate send.
    let reconnectedAPI = try #require(offlineDesktop.api)
    let reconnectedScope = try #require(offlineDesktop.draftScope(for: thread))
    // Use a deterministic local command so the LLM-disabled disposable host produces a real assistant reply.
    let lostDraft = Composition(text: "List my projects")
    offlineDesktop.updateDraft(lostDraft, for: thread)
    let lostSession = Conversation(
        api: reconnectedAPI,
        thread: thread,
        defaults: prefs,
        scope: reconnectedScope,
        continuity: offlineDesktop.continuity,
        cachedMessages: offlineDesktop.cachedMessages[thread.id] ?? [],
        restoredDraft: true
    )
    let lostTurnClientId = lostSession.receipts.requestID(["chat", lostDraft.method.rawValue, lostDraft.message])
    // Record unconfirmed client state as if POST succeeded on host but response dropped.
    let pendingSubmission = UnconfirmedSubmission(
        clientTurnId: lostTurnClientId,
        kind: "chat",
        messageDigest: lostDraft.message.trimmed.digest,
        draftDigest: lostDraft.digest,
        priorLastMessageId: firstSession.messages.last?.id,
        priorMessageCount: firstSession.messages.count,
        createdAt: Date()
    )
    lostSession.receipts.unconfirmed = pendingSubmission
    lostSession.unconfirmed = pendingSubmission

    // Host actually accepted the turn with that client_turn_id.
    let accepted = try await reconnectedAPI.submitTurn(
        threadId: thread.id,
        message: lostDraft.message,
        clientTurnId: lostTurnClientId,
        intent: lostDraft.method.intent,
        projectId: thread.projectId
    )
    // Sending a different message while unconfirmed must fail safely.
    await #expect(throws: DesktopError.self) {
        try await lostSession.send(Composition(text: "A conflicting second send"), app: offlineDesktop)
    }

    // A second device can send identical text. Its receipt must not erase our draft.
    let other = UnconfirmedSubmission(
        clientTurnId: UUID().uuidString, kind: pendingSubmission.kind,
        messageDigest: pendingSubmission.messageDigest, draftDigest: pendingSubmission.draftDigest,
        priorLastMessageId: pendingSubmission.priorLastMessageId,
        priorMessageCount: pendingSubmission.priorMessageCount, createdAt: Date()
    )
    lostSession.unconfirmed = other
    lostSession.receipts.unconfirmed = other
    await lostSession.reload(offlineDesktop)
    #expect(lostSession.unconfirmed == other)
    #expect(offlineDesktop.draft(for: thread).digest == lostDraft.digest)
    lostSession.unconfirmed = pendingSubmission
    lostSession.receipts.unconfirmed = pendingSubmission

    // Reconcile on reload: clears unconfirmed, clears matching draft, attaches/finishes without duplicate turn,
    // and reports the new reply since the user's last visit!
    for _ in 0..<40 {
        await lostSession.reload(offlineDesktop)
        if lostSession.unconfirmed == nil && lostSession.activeTurn == nil && lostSession.messages.count >= 4 {
            break
        }
        try await Task.sleep(for: .milliseconds(100))
    }
    #expect(lostSession.unconfirmed == nil)
    #expect(lostSession.activeTurn == nil)
    #expect(offlineDesktop.draft(for: thread).isEmpty)
    #expect(lostSession.messages.count == 4)
    #expect(lostSession.visitChange != nil)
    #expect(lostSession.visitChange?.newAssistantCount == 1)

    // Replaying the same clientTurnId on the host reuses the original turn (no duplicate).
    let replay = try await reconnectedAPI.submitTurn(
        threadId: thread.id,
        message: lostDraft.message,
        clientTurnId: lostTurnClientId,
        intent: lostDraft.method.intent,
        projectId: thread.projectId
    )
    #expect(replay.reused && replay.turn.id == accepted.turn.id)

    // Acknowledge visit clears the catch-up banner on subsequent reload.
    lostSession.acknowledgeVisit(offlineDesktop)
    #expect(lostSession.visitChange == nil)
    let revisited = Conversation(
        api: reconnectedAPI,
        thread: thread,
        defaults: prefs,
        scope: reconnectedScope,
        continuity: offlineDesktop.continuity
    )
    await revisited.reload(offlineDesktop)
    #expect(revisited.visitChange == nil)
}
