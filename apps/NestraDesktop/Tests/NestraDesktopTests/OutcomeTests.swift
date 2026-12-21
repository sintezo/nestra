import AppKit
import Foundation
import NestraCore
import SwiftUI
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

private func makeValidPNG(width: Int = 240, height: Int = 140) throws -> Data {
    let rep = try #require(NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: width,
        pixelsHigh: height,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ))
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSColor(srgbRed: 0.14, green: 0.24, blue: 0.38, alpha: 1).setFill()
    NSRect(x: 0, y: 0, width: width, height: height).fill()
    NSColor(srgbRed: 0.96, green: 0.94, blue: 0.90, alpha: 1).setFill()
    NSRect(x: 18, y: 18, width: width - 36, height: height - 36).fill()
    NSGraphicsContext.restoreGraphicsState()
    return try #require(rep.representation(using: .png, properties: [:]))
}

@Test func completedAppOutcomeShowsPreviewFilesLimitationsAndLocalNextStep() throws {
    let detail = try decodeJSON(RunDetail.self, """
        {
          "node_id": "node-1",
          "project_id": "app-1",
          "run_key": "run-app",
          "host_name": "Studio",
          "run_id": "run-app",
          "status": "COMPLETED",
          "is_running": false,
          "reason": "All 2 criteria verified at 1234567890abcdef",
          "goal": "Build invoice preview screen",
          "branch": "nestra/invoice-preview",
          "milestones": [
            {"id":"m1","title":"Render invoice screen","task":"Add SwiftUI preview","covers":["Sources/InvoiceView.swift"],"risk":[],"status":"DONE","commit_sha":"abcdef1234567890","attempt":1,"last_error":""}
          ],
          "milestones_done": 1,
          "milestones_total": 1,
          "sessions_used": 1,
          "sessions_limit": 5,
          "wall_used_s": 42,
          "wall_limit_s": 600,
          "primary_image": "home.png",
          "evidence": {"images": ["home.png", "detail.png"], "challenges": [], "worker_logs": [], "has_final_report": true, "has_digest": true},
          "journal": [],
          "live_activity": [],
          "pipeline": {
            "pipeline_id": "p1",
            "goal": "Build invoice preview screen",
            "phase": "deliver",
            "status": "VERIFIED",
            "verified": true,
            "next_action": "local_result",
            "elapsed_s": 42,
            "wall_s": 600,
            "calls": 2,
            "reported": 2,
            "tokens": 1200,
            "criteria": [{"name": "Preview renders", "passed": true}],
            "device_verified": false
          }
        }
        """)
    let changes = try decodeJSON(RunChanges.self, """
        {
          "available": true,
          "base_sha": "11111111",
          "head_sha": "abcdef12",
          "commits": [{"sha": "abcdef123456", "subject": "Add invoice preview view"}],
          "files": [
            {"path": "Sources/InvoiceView.swift", "insertions": 84, "deletions": 6},
            {"path": "Tests/InvoiceViewTests.swift", "insertions": 30, "deletions": 0}
          ],
          "total_insertions": 114,
          "total_deletions": 6,
          "dirty_files": [],
          "diff_preview": "+struct InvoiceView {}",
          "diff_truncated": false
        }
        """)

    let localOutcome = CompletedOutcome.build(
        detail: detail,
        changes: changes,
        canReadCode: true,
        isLocalHost: true
    )
    #expect(localOutcome.kind == .app)
    #expect(localOutcome.statusLabel == "Verified")
    #expect(localOutcome.previewImageFilename == "home.png")
    #expect(localOutcome.totalImageCount == 2)
    #expect(!localOutcome.filesAccessGated)
    #expect(localOutcome.files.map(\.path) == ["Sources/InvoiceView.swift", "Tests/InvoiceViewTests.swift"])
    #expect(localOutcome.limitations.contains(where: { $0.contains("physical device") }))
    #expect(localOutcome.deploymentNote?.contains("separate approval") == true)
    #expect(localOutcome.nextStep.action == .openTask(runKey: "run-app"))

    // Remote host never offers local Mac file tools; opens task sheet instead.
    let remoteOutcome = CompletedOutcome.build(
        detail: detail,
        changes: changes,
        canReadCode: true,
        isLocalHost: false
    )
    #expect(remoteOutcome.nextStep.action == .openTask(runKey: "run-app"))
    #expect(remoteOutcome.limitations.contains(where: { $0.contains("Mac that owns this project") }))
}

@Test func completedCodeOutcomeGatesFilesAndDiffWhenCodeReadMissing() throws {
    let detail = try decodeJSON(RunDetail.self, """
        {
          "node_id": "node-1",
          "project_id": "lib-1",
          "run_key": "run-code",
          "host_name": "Studio",
          "run_id": "run-code",
          "status": "COMPLETED",
          "is_running": false,
          "reason": "verified and committed at deadbeef12345678",
          "goal": "Fix CSV parser escaping",
          "branch": "nestra/fix-csv",
          "milestones": [
            {"id":"m1","title":"Handle quotes","task":"Escape quotes","covers":["Sources/CSVParser.swift"],"risk":[],"status":"DONE","commit_sha":"deadbeef1234","attempt":1,"last_error":""}
          ],
          "milestones_done": 1,
          "milestones_total": 1,
          "sessions_used": 1,
          "sessions_limit": 5,
          "wall_used_s": 25,
          "wall_limit_s": 600,
          "evidence": {"images": [], "challenges": [], "worker_logs": [], "has_final_report": false, "has_digest": false},
          "journal": [],
          "live_activity": []
        }
        """)
    let changes = try decodeJSON(RunChanges.self, """
        {
          "available": true,
          "commits": [{"sha": "deadbeef1234", "subject": "Handle RFC 4180 quotes"}],
          "files": [{"path": "Sources/CSVParser.swift", "insertions": 19, "deletions": 4}],
          "total_insertions": 19,
          "total_deletions": 4,
          "dirty_files": ["Sources/Scratch.swift"],
          "diff_preview": "@@ -1,4 +1,19 @@",
          "diff_truncated": true
        }
        """)

    // With code_read: full files, branch, commit summary, and Git review next step.
    let authorized = CompletedOutcome.build(
        detail: detail,
        changes: changes,
        canReadCode: true,
        isLocalHost: true
    )
    #expect(authorized.kind == .code)
    #expect(!authorized.filesAccessGated)
    #expect(authorized.branch == "nestra/fix-csv")
    #expect(authorized.commitCount == 1)
    #expect(authorized.files.map(\.path) == ["Sources/CSVParser.swift", "Sources/Scratch.swift"])
    #expect(authorized.limitations.contains(where: { $0.contains("uncommitted") }))
    #expect(authorized.limitations.contains(where: { $0.contains("full diff") }))
    #expect(authorized.nextStep.action == .openTask(runKey: "run-code"))
    #expect(authorized.deploymentNote?.contains("Not merged or deployed automatically") == true)

    // Without code_read: ZERO file paths, ZERO branch/commit details, explicit lock limitation.
    let gated = CompletedOutcome.build(
        detail: detail,
        changes: changes,
        canReadCode: false,
        isLocalHost: false
    )
    #expect(gated.kind == .code)
    #expect(gated.filesAccessGated)
    #expect(gated.files.isEmpty)
    #expect(gated.branch == nil)
    #expect(gated.commitCount == 0)
    #expect(!gated.previewNote.contains("CSVParser.swift"))
    #expect(!gated.previewNote.contains("nestra/fix-csv"))
    #expect(gated.limitations.contains(where: { $0.contains("code-read") }))
    #expect(gated.nextStep.action == .openTask(runKey: "run-code"))
}

@Test func completedNoArtifactOutcomeShowsHonestPreviewAndSensibleNextStep() throws {
    let emptyDetail = try decodeJSON(RunDetail.self, """
        {
          "node_id": "node-1",
          "project_id": "proj-1",
          "run_key": "run-empty",
          "host_name": "Studio",
          "run_id": "run-empty",
          "status": "COMPLETED",
          "is_running": false,
          "goal": "Audit API rate limits",
          "milestones": [],
          "milestones_done": 0,
          "milestones_total": 0,
          "sessions_used": 1,
          "sessions_limit": 5,
          "wall_used_s": 10,
          "wall_limit_s": 600,
          "evidence": {"images": [], "challenges": [], "worker_logs": [], "has_final_report": false, "has_digest": false},
          "journal": [],
          "live_activity": []
        }
        """)
    let noDiff = try decodeJSON(RunChanges.self, """
        {"available": false, "commits": [], "files": [], "total_insertions": 0, "total_deletions": 0, "dirty_files": [], "diff_preview": "", "diff_truncated": false}
        """)

    let outcome = CompletedOutcome.build(
        detail: emptyDetail,
        changes: noDiff,
        canReadCode: true,
        isLocalHost: true
    )
    #expect(outcome.kind == .noArtifact)
    #expect(outcome.previewImageFilename == nil)
    #expect(outcome.files.isEmpty)
    #expect(outcome.previewNote.contains("No preview image or changed files"))
    #expect(outcome.limitations.contains(where: { $0.contains("No visual preview or saved file diff") }))
    guard case .draftFollowUp(let prompt) = outcome.nextStep.action else {
        Issue.record("Expected follow-up draft action for completed task without artifacts or report")
        return
    }
    #expect(prompt.contains("Audit API rate limits"))
}

@Test func humanReadableRunDetailsContainZeroRawJSONAndRespectCodeReadGate() throws {
    let milestone = try decodeJSON(MilestoneView.self, """
        {"id":"m1","title":"Add caching","task":"Cache read responses","covers":["C1"],
         "risk":["Memory growth"],"status":"DONE","commit_sha":"1234567890abcdef","attempt":2,"last_error":"worker_timed_out"}
        """)
    let allowedLines = CompletedOutcome.milestoneLines(for: milestone, canReadCode: true)
    #expect(allowedLines.contains(where: { $0.contains("12345678") }))
    #expect(allowedLines.contains(where: { $0.contains("Covers criteria: C1") }))
    #expect(allowedLines.allSatisfy { !$0.contains("{") && !$0.contains("\"commit_sha\"") })

    let gatedLines = CompletedOutcome.milestoneLines(for: milestone, canReadCode: false)
    #expect(gatedLines.allSatisfy { !$0.contains("12345678") })
    #expect(gatedLines.allSatisfy { !$0.contains("{") })

    let entry = try decodeJSON(JournalEntryView.self, """
        {"seq": 4, "ts": "2026-12-21T07:00:00Z", "event": "DONE", "milestone": "m1", "attempt": 1, "note": "verified and committed at aabbccddeeff0011"}
        """)
    let line = CompletedOutcome.journalLine(for: entry)
    #expect(!line.contains("{") && !line.contains("\"seq\""))
    #expect(line.contains("m1"))
    #expect(line.contains("verification"))

    let comparison = try decodeJSON(SeamComparison.self, """
        {"question_id":"q1","consensus_status":"divergent","options":[
          {"option":"SQLite","reviewer":"astra","summary":"Durable local store","consequence":"Adds schema migration"},
          {"option":"JSON files","reviewer":"neon","summary":"Simple private files","consequence":"No query index"}
        ]}
        """)
    let rows = CompletedOutcome.comparisonRows(for: comparison)
    #expect(rows.count == 2)
    #expect(rows[0].reviewer == "Astra")
    #expect(rows[1].reviewer == "Neon")
}

@Test @MainActor func completedLinkedWorkLoadsFromRealHostAndCapturesBothModes() async throws {
    let home = try tempDir()
    let storage = try tempDir()
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    let host = Process()
    defer {
        if host.isRunning { host.terminate(); host.waitUntilExit() }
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

    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: storage, localUserID: "501")
    await desktop.refresh()
    let api = try #require(desktop.api)
    let roots = try await api.browseProjectFolders()
    let folder = try #require(roots.folders.first { $0.name == "Projects" })
    let preview = try await api.previewProjectSetup(mode: .create, folder: folder.folder, name: "Outcome Studio")
    let applied = try await api.applyProjectSetup(ticket: preview.ticket)
    let repo = try Repository.local(applied.project, auth: home.appendingPathComponent(".nestra/auth"))

    // Seed a real file so the project has a clean initial commit.
    try Data("# Outcome Studio\n".utf8).write(to: repo.root.appendingPathComponent("README.md"))
    _ = try await repo.git(["add", "README.md"])
    _ = try await repo.git(["-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Initial README"])

    await desktop.refresh()
    try await desktop.newThread(applied.project.id, title: "Dashboard preview")
    let thread = try #require(desktop.active)

    // Send a turn so the thread has real transcript messages.
    let seedSession = Conversation(
        api: api,
        thread: thread,
        defaults: prefs,
        scope: desktop.draftScope(for: thread),
        continuity: desktop.continuity
    )
    try await seedSession.send(Composition(text: "List my projects"), app: desktop)
    for _ in 0..<40 where seedSession.activeTurn != nil {
        await seedSession.reload(desktop)
        try await Task.sleep(for: .milliseconds(100))
    }
    #expect(seedSession.messages.count == 2)

    // Create a genuine completed run in the disposable host via Python helpers (real approval, worktree commit, PNG evidence).
    let pngData = try makeValidPNG()
    let seedPNG = home.appendingPathComponent("seed-preview.png")
    try pngData.write(to: seedPNG)

    let seeder = Process()
    seeder.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    seeder.currentDirectoryURL = host.currentDirectoryURL
    seeder.environment = host.environment
    seeder.arguments = ["python3", "-B", "-c", """
    import json, shutil, subprocess, sys
    from pathlib import Path
    import nestra_run as nr, nestra_ui

    home = Path.home()
    repo = Path(sys.argv[1])
    png_src = Path(sys.argv[2])
    thread_id = sys.argv[3]
    node_id = sys.argv[4]
    project_id = sys.argv[5]

    runs_root = home / '.nestra' / 'runs'
    plan = {
        'schema_version': nr.SCHEMA_VERSION,
        'goal': 'Build dashboard preview card',
        'milestones': [
            {
                'id': 'M1',
                'title': 'Add dashboard layout',
                'task': 'Create dashboard module and verify output',
                'covers': ['C1'],
                'risk': [],
                'check': ['python3', '-c', 'import dashboard'],
            }
        ],
        'criteria': [{'id': 'C1', 'text': 'Dashboard module imports cleanly', 'check': ['python3', '-c', 'import dashboard']}],
        'permissions': {'allowed_scope': ['dashboard.py']},
        'limits': {'wall_s': 600, 'sessions': 5, 'session_s': 120, 'retries': 2},
        'secrets': [],
    }
    plan_file = home / 'plan.json'
    plan_file.write_text(json.dumps(plan))
    state_dir = runs_root / 'dashboard-044'
    nr.approve_plan(repo, plan_file, run_id='dashboard-044', state_dir=state_dir)
    _, approval = nr._load_and_verify_approval(state_dir)
    wt = Path(approval['worktree_path'])
    (wt / 'dashboard.py').write_text('TITLE = "Outcome Studio"\\nMETRICS = [1, 2, 3]\\n')
    subprocess.run(['git', 'add', 'dashboard.py'], cwd=wt, check=True)
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-m', 'Add dashboard preview module'], cwd=wt, check=True)
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=wt, text=True).strip()

    ev_dir = state_dir / 'evidence'
    ev_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(png_src, ev_dir / 'preview.png')

    jpath = state_dir / 'journal.jsonl'
    nr._append_journal_entry(jpath, {'seq': 1, 'ts': '2026-12-21T07:00:00Z', 'event': 'START', 'milestone': 'M1', 'attempt': 1, 'elapsed_s': 12.0, 'note': 'Started M1'})
    nr._append_journal_entry(jpath, {'seq': 2, 'ts': '2026-12-21T07:00:18Z', 'event': 'DONE', 'milestone': 'M1', 'attempt': 1, 'head': sha, 'elapsed_s': 18.0, 'note': 'verified and committed at ' + sha})
    nr._append_journal_entry(jpath, {'seq': 3, 'ts': '2026-12-21T07:00:20Z', 'event': 'COMPLETED', 'milestone': 'M1', 'head': sha, 'elapsed_s': 2.0, 'note': 'All 1 criteria verified at ' + sha})

    """, repo.root.path, seedPNG.path, thread.id, api.nodeId, applied.project.id]
    try seeder.run()
    seeder.waitUntilExit()
    #expect(seeder.terminationStatus == 0)
    let seededRuns = try await api.fetchRuns()
    let runKey = try #require(seededRuns.first(where: { $0.runId == "dashboard-044" })?.runKey)

    // Link the completed run to the conversation via the real workspace API.
    _ = try await api.workspaceAction(threadId: thread.id, action: "link", requestId: UUID().uuidString, runKey: runKey)

    // Refresh desktop to pick up the linked completed run and verify Conversation loads real RunDetail, RunChanges, and PNG!
    await desktop.refresh()
    let updatedThread = try #require(desktop.active)
    let scope = try #require(desktop.draftScope(for: updatedThread))
    // Save an earlier visit marker so the resumed session also shows 0.43 "Since your last visit" + restored draft!
    desktop.continuity.saveVisit(VisitMarker(
        scope: scope,
        lastMessageId: seedSession.messages.first?.id,
        lastMessageCount: 1,
        threadUpdatedAt: "2026-12-21T06:00:00Z",
        runStatuses: [runKey: "RUNNING"],
        jobStages: [:],
        visitedAt: Date(timeIntervalSinceNow: -120)
    ))
    desktop.updateDraft(Composition(text: "Follow up on polish pass"), for: updatedThread)

    let chat = Conversation(
        api: api,
        thread: updatedThread,
        defaults: prefs,
        scope: scope,
        continuity: desktop.continuity,
        restoredDraft: true
    )
    await chat.reload(desktop)

    #expect(chat.completedLinkedKeys(in: desktop) == [runKey])
    let loaded = try #require(chat.completedOutcomes[runKey])
    #expect(loaded.detail.status == "COMPLETED")
    #expect(loaded.previewImage != nil)
    #expect(loaded.changes?.available == true)
    #expect(loaded.changes?.files.contains(where: { $0.path == "dashboard.py" }) == true)

    let outcome = CompletedOutcome.build(
        detail: loaded.detail,
        changes: loaded.changes,
        canReadCode: desktop.canReadCode,
        isLocalHost: desktop.local
    )
    #expect(outcome.kind == .app)
    #expect(outcome.files.contains(where: { $0.path == "dashboard.py" }))
    #expect(outcome.nextStep.action == .openTask(runKey: runKey))
    #expect(chat.visitChange?.completedRuns.map(\.runKey) == [runKey])
    #expect(chat.visitChange?.restoredDraft == true)

    // Verify code-access gating strips changes when a remote device lacks `code_read`.
    let gatedDesktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: storage, localUserID: "501")
    let fakeHost = PairedNodeConfig(
        nodeId: api.nodeId, origin: api.approvedOrigin, displayName: "Remote Mac",
        deviceId: "dev-viewer", scopes: ["read", "chat"], permissionsRevision: 1, credentialGeneration: 1
    )
    gatedDesktop.hosts = [fakeHost]
    gatedDesktop.selected = fakeHost.id
    gatedDesktop.api = api
    gatedDesktop.info = try decodeJSON(NodeInfo.self, """
        {"node_id":"\(api.nodeId)","device_id":"dev-viewer","role":"advisor","scopes":["read","chat"],"permissions_revision":1,"credential_generation":1}
        """)
    gatedDesktop.projects = desktop.projects
    gatedDesktop.threads = desktop.threads
    gatedDesktop.runs = desktop.runs
    gatedDesktop.activeID = updatedThread.id
    #expect(!gatedDesktop.canReadCode)
    let gatedChat = Conversation(api: api, thread: updatedThread, defaults: prefs)
    await gatedChat.loadCompletedOutcomes(in: gatedDesktop)
    let gatedLoaded = try #require(gatedChat.completedOutcomes[runKey])
    #expect(gatedLoaded.changes == nil)
    #expect(gatedLoaded.previewImage != nil)
    let gatedOutcome = CompletedOutcome.build(
        detail: gatedLoaded.detail,
        changes: gatedLoaded.changes,
        canReadCode: gatedDesktop.canReadCode,
        isLocalHost: gatedDesktop.local
    )
    #expect(gatedOutcome.filesAccessGated)
    #expect(gatedOutcome.files.isEmpty)

    // Optional NSHostingView visual capture for both Light & Dark appearances.
    if let folder = ProcessInfo.processInfo.environment["NESTRA_CAPTURE_DIR"] {
        try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
        _ = NSApplication.shared
        for dark in [false, true] {
            let frame = NSRect(x: 0, y: 0, width: 1190, height: 790)
            let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            let view = NSHostingView(rootView: DesktopView(app: desktop))
            window.contentView = view
            view.frame = frame
            try await Task.sleep(for: .milliseconds(900))
            view.layoutSubtreeIfNeeded()
            let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: frame))
            view.cacheDisplay(in: frame, to: bitmap)
            let data = try #require(bitmap.representation(using: .png, properties: [:]))
            let file = URL(fileURLWithPath: folder).appendingPathComponent(dark ? "outcome-dark.png" : "outcome-light.png")
            try data.write(to: file)
            window.contentView = nil
        }
    }

    chat.acknowledgeVisit(desktop)
    desktop.choose(nil)
    chat.saveCurrentVisitMarker(app: desktop)
    #expect(desktop.continuity.loadVisit(for: scope)?.runStatuses[runKey] == "COMPLETED")
    desktop.choose(updatedThread.id)
    let revisit = Conversation(api: api, thread: updatedThread, defaults: prefs, scope: scope, continuity: desktop.continuity)
    await revisit.reload(desktop)
    #expect(revisit.visitChange?.completedRuns.isEmpty != false)
    desktop.switchHost(fakeHost.id)
    desktop.continuity.purgeHost(origin: scope.origin, nodeId: scope.nodeId)
    chat.saveCurrentVisitMarker(app: desktop)
    #expect(desktop.continuity.loadVisit(for: scope) == nil)
}

@Test @MainActor func nativeRunCardsPreserveResultAndPermissions() async throws {
    func task(_ hint: String) throws -> RunDetail {
        try decodeJSON(RunDetail.self, """
            {"run_key":"garden","run_id":"spring","goal":"Build a garden journal","status":"COMPLETED",
             "reason":"The spring collection is ready.","milestones_done":2,"milestones_total":2,
             "milestones":[{"id":"M1","title":"List spring flowers","status":"DONE"},
                           {"id":"M2","title":"Save the first bloom date","status":"DONE","commit_sha":"private"}],
             "sessions_used":3,"sessions_limit":5,"wall_used_s":82,"wall_limit_s":600,
             "evidence":{"has_final_report":true}\(hint)}
            """)
    }

    func outcome(_ run: RunDetail) -> CompletedOutcome {
        CompletedOutcome.build(detail: run, changes: nil, canReadCode: false, isLocalHost: true)
    }

    let legacy = try task("")
    let invalid = try task(#","presentation":{"schema":1,"sections":["progress","approve"]}"#)
    let current = try task(#","presentation":{"schema":1,"sections":["duration","sessions","progress","milestones"]}"#)
    let result = outcome(current)
    #expect(outcome(legacy) == outcome(invalid))
    #expect(outcome(legacy).cardValues.sections.isEmpty)
    #expect(result.cardValues.sections == [.duration, .sessions, .progress, .milestones])
    #expect(result.filesAccessGated && result.files.isEmpty)
    #expect(result.statusLabel == outcome(legacy).statusLabel)
    #expect(result.nextStep == outcome(legacy).nextStep)
    #expect(result.limitations == outcome(legacy).limitations)

    guard let folder = ProcessInfo.processInfo.environment["NESTRA_CAPTURE_DIR"] else { return }
    try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
    _ = NSApplication.shared
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    let storage = try tempDir()
    defer { try? FileManager.default.removeItem(at: storage) }
    let desktop = Desktop(defaults: prefs, tokens: InMemoryTokenStore(), storageDirectory: storage)
    let thread = try decodeJSON(ChatThread.self, """
        {"thread_id":"garden","title":"Garden journal","created_at":"now","updated_at":"now",
         "message_count":0,"last_message_preview":"","linked_draft_ids":[]}
        """)
    let chat = Conversation(api: nil, thread: thread, defaults: prefs)
    for dark in [false, true] {
        let content = VStack(alignment: .leading, spacing: 18) {
            RunFacts(run: current, sections: result.cardValues.sections, canReadCode: false)
                .padding(16).insetSurface()
            CompletedWorkCard(app: desktop, chat: chat, outcome: result, previewImage: nil,
                              previewError: nil, focusComposer: {})
        }
        .padding(24).frame(width: 620)
        .background(Color(nsColor: .windowBackgroundColor))
        .environment(\.colorScheme, dark ? .dark : .light)
        let view = NSHostingView(rootView: content)
        let frame = NSRect(origin: .zero, size: view.fittingSize)
        let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        window.contentView = view
        view.frame = frame
        try await Task.sleep(for: .milliseconds(300))
        view.layoutSubtreeIfNeeded()
        let bitmap = try #require(view.bitmapImageRepForCachingDisplay(in: frame))
        view.cacheDisplay(in: frame, to: bitmap)
        let data = try #require(bitmap.representation(using: .png, properties: [:]))
        let file = URL(fileURLWithPath: folder).appendingPathComponent(dark ? "cards-dark.png" : "cards-light.png")
        try data.write(to: file)
        window.contentView = nil
    }
}
