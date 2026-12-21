import Foundation
import NestraCore
import Testing
@testable import NestraDesktop

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JSONDecoder().decode(type, from: Data(json.utf8))
}

private func thread(_ id: String, _ project: String?, _ title: String) throws -> ChatThread {
    let owner = project.map { "\"\($0)\"" } ?? "null"
    return try decode(ChatThread.self, """
        {"thread_id":"\(id)","project_id":\(owner),"title":"\(title)",
         "created_at":"1","updated_at":"2","message_count":1,"last_message_preview":"Ship today",
         "linked_draft_ids":[],"linked_runs":[
         {"node_id":"a","draft_id":"draft","run_key":"task","linked_at":"3"},
         {"node_id":"b","draft_id":"draft","run_key":"foreign","linked_at":"4"}]}
        """)
}

@Test func sidebarSearchIncludesEmptyProjectsAndKeepsHostOrderWithinGroups() throws {
    let projects = (1...80).map { RegisteredProject(projectId: "id-\($0)", name: "Folder \($0)", label: "Café \($0)") }
    let history = try [thread("z", "id-8", "Polish"), thread("a", "id-8", "Launch"),
                       thread("b", nil, "Launch"), thread("old", "missing", "Readme")]
    func search(_ query: String) -> [ProjectGroup] {
        ProjectGroup.groups(projects: projects, threads: history, search: query)
    }
    #expect(search("  ").count == 82)
    #expect(search("CAFE 80").map(\.id) == ["id-80"])
    #expect(search("folder 70").first?.threads.isEmpty == true)
    #expect(search("id-8").first?.threads.map(\.id) == ["z", "a"])
    #expect(search("Café launch ship").flatMap(\.threads).map(\.id) == ["a"])
    #expect(search("General").first?.threads.first?.id == "b")
    #expect(search("readme").first?.canCreate == false)
    #expect(search("unknown").isEmpty)
}

@Test @MainActor func onlyCurrentHostAndConversationSupplyTaskLinks() throws {
    let suite = UUID().uuidString
    let prefs = try #require(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    let app = Desktop(defaults: prefs, tokens: InMemoryTokenStore())
    let api = try NestraAPIClient(nodeId: "a", origin: "https://example.invalid", tokenStore: app.tokens)
    let active = try thread("z", "project", "Launch")
    app.threads = [active]
    app.activeID = active.id
    app.api = api
    let chat = Conversation(api: api, thread: active, defaults: prefs)
    #expect(chat.linkedKeys(in: app) == ["task"])
    app.activeID = nil
    #expect(chat.linkedKeys(in: app).isEmpty)
    app.activeID = active.id
    app.api = nil
    #expect(chat.linkedKeys(in: app).isEmpty)
}

@Test func nextStepPrefersDecisionsAndRequiresExplicitStartReadiness() throws {
    let draft = try decode(WorkspaceJob.self, """
        {"id":"p","stage":"draft","goal":"Plan","summary":"","details":"","sha256":"rev",
         "run_key":"","error":"","mac_only":false}
        """)
    let question = try decode(RunSummary.self, """
        {"run_key":"q","run_id":"q","status":"WAITING_FOR_OWNER",
         "open_question":{"question_id":"id","prompt":"Ship?","seq":1}}
        """)
    let ready = try decode(RunSummary.self, """
        {"run_key":"r","run_id":"r","status":"READY","is_running":false,"sessions_used":0}
        """)
    let uncertain = try decode(RunSummary.self, """
        {"run_key":"u","run_id":"u","status":"READY"}
        """)
    guard case .question = NextStep.first(jobs: [draft], linked: [ready, question]),
          case .proposal = NextStep.first(jobs: [draft], linked: [ready]),
          case .start = NextStep.first(jobs: [], linked: [ready]),
          case nil = NextStep.first(jobs: [], linked: [uncertain]) else {
        Issue.record("Unexpected task order or implicit start readiness")
        return
    }
    #expect(ready.progressText == "Ready")
    #expect(ConversationMode.negotiate.menuTitle == "Compare approaches")
    #expect(ConversationMode.negotiate.intent == "negotiate_and_plan")
}

@Test func heartbeatNoiseDoesNotReplaceSpecificProgressOrReplayText() throws {
    var reply = LiveReply()
    for (index, value) in ["Reading README", "Neon · Odbieranie odpowiedzi", "Neon · Odbieranie odpowiedzi",
                           "Astra · Receiving response", "Working"].enumerated() {
        reply.receive(try decode(TurnEvent.self, """
            {"seq":\(index + 1),"event":"activity","text":"\(value)"}
            """))
    }
    #expect(reply.activity == "Reading README")
    #expect(reply.seq == 5)
    let delta = try decode(TurnEvent.self, #"{"seq":6,"event":"answer.delta","delta":"Hello"}"#)
    reply.receive(delta)
    reply.receive(delta)
    #expect(reply.answer == "Hello")
    let steps = try decode([LiveActivityStep].self, """
        [{"id":"a","ts":"","phase":"running","actor":"Neon","summary":"Proposal · Planning · 2 updates · 1 tool events"},
         {"id":"b","ts":"","phase":"running","actor":"Neon","summary":"Proposal · Receiving response · 9 updates · 2 tool events"},
         {"id":"c","ts":"","phase":"running","actor":"Neon","summary":"Odbieranie odpowiedzi"}]
        """)
    #expect(ActivitySummary.latest(steps) == "Proposal · Planning")
    #expect(ActivitySummary.latest(Array(steps.dropFirst())) == nil)
}

@Test func comparisonChoicesUseSupportedHostActionsAndNativeLabels() {
    let retry = SuggestedAction(id: "retry", kind: "resume_negotiate", label: "Publish this plan")
    let actions = [retry, retry, SuggestedAction(id: "old", kind: "draft_plan", label: "", consumedAt: "yesterday"),
                   SuggestedAction(id: "other", kind: "launch", label: "Go"),
                   SuggestedAction(id: "", kind: "draft_plan", label: "Plan")]
    func message(_ role: ChatMessage.Role) -> ChatMessage {
        ChatMessage(messageId: "m", role: role, content: "Try again", createdAt: "", suggestedActions: actions)
    }
    #expect(message(.user).availableActions.isEmpty)
    #expect(message(.assistant).availableActions == [retry])
    #expect(NegotiatePresentation.safeActionLabel(for: retry, polish: true) == "Dokończ porównanie")
}

@Test func revisionActivityStaysConciseAndKeepsTheReplyAndResumeAction() throws {
    var reply = LiveReply()
    for (index, value) in ["Planning on saved revision abc123", "Sprawdzam wpływ zmian · 4",
                           "Neon · Receiving response"].enumerated() {
        reply.receive(try decode(TurnEvent.self, """
            {"seq":\(index + 1),"event":"activity","text":"\(value)"}
            """))
        #expect(reply.activity == (index == 0 ? "Planning on saved revision" : "Sprawdzam wpływ zmian"))
    }
    let message = try decode(ChatMessage.self, """
        {"message_id":"m","role":"assistant","content":"Your earlier work is saved.","created_at":"1","model_status":"llm",
         "negotiate_summary":{"consensus":"unavailable","resumable":true,"vetoes":["revision_conflict"]},
         "draft_failed":{"error":"revision_conflict","message":"Your earlier work is saved."},
         "suggested_actions":[{"id":"retry","kind":"resume_negotiate","label":"Approve"}]}
        """)
    #expect(message.availableActions.map(\.kind) == ["resume_negotiate"])
    #expect(NegotiatePresentation.shouldShowAssistantBubble(content: message.content,
        summary: message.negotiateSummary, draftFailed: message.draftFailed))
    #expect(!NegotiatePresentation.shouldShowDraftFailureBanner(summary: message.negotiateSummary,
        draftFailed: message.draftFailed))
}

@Test func replyFormattingKeepsCodeLiteralAndSupportsStreaming() {
    let code = "    let tag = \"**bold**\"\n\n    # untouched"
    let prefix = "## Result\n\n- Check the export\n- Compare\n\n```swift\n"
    let parts: [ReplyBlock] = [.heading("Result"), .prose("•  Check the export\n•  Compare"), .code("swift", code)]
    #expect(ReplyBlock.parse(prefix + code) == parts)
    #expect(ReplyBlock.parse(prefix + code + "\n```\n\nDone.") == parts + [.prose("Done.")])
    #expect(ReplyBlock.parse("Keep ```inline``` here") == [.prose("Keep ```inline``` here")])
}

@Test func dialogTaskFiltersCombineStateAndTextWithoutChangingHostOrder() throws {
    let tasks = try decode([RunSummary].self, """
        [
          {"run_id":"a","run_key":"a","status":"WAITING_FOR_OWNER","goal":"Release",
           "open_question":{"question_id":"q","prompt":"Ship today?","seq":2}},
          {"run_id":"b","run_key":"b","status":"BLOCKED","goal":"Blocked build"},
          {"run_id":"c","run_key":"c","status":"RUNNING","is_running":true,"goal":"Café"},
          {"run_id":"d","run_key":"d","status":"COMPLETED","is_running":false,"goal":"Release"},
          {"run_id":"e","run_key":"e","status":"READY","goal":"Another build"}
        ]
        """)
    #expect(TaskFilter.all.results(tasks, matching: " ").map(\.runKey) == ["a","b","c","d","e"])
    #expect(TaskFilter.attention.results(tasks, matching: "").map(\.runKey) == ["a","b"])
    #expect(TaskFilter.attention.results(tasks, matching: " ship ").map(\.runKey) == ["a"])
    #expect(TaskFilter.active.results(tasks, matching: "CAFÉ").map(\.runKey) == ["c"])
    #expect(TaskFilter.completed.results(tasks, matching: "Release").map(\.runKey) == ["d"])
    #expect(TaskFilter.active.results(tasks, matching: "Release").isEmpty)
}

@Test func studioSearchKeepsThreadAndTaskIdentitiesDistinct() throws {
    let chats = try (0...6).map { try thread(String($0), "Atlas", "Release \($0)") }
    let task = try decode(RunSummary.self, """
        {"run_key":"0","run_id":"0","status":"BLOCKED","goal":"Release with Atlas"}
        """)
    func results(_ query: String, _ tasks: [RunSummary] = [task]) -> [StudioMatch.Target] {
        StudioMatch.results(query, projects: [], threads: chats, runs: tasks).map(\.id)
    }
    #expect(results("Atlas release").count == 8)
    #expect(results("  ") == [.thread("0"), .thread("1"), .thread("2"), .thread("3"), .run("0")])
    #expect(results("atlas ship 6") == [.thread("6")])
    #expect(results("BLOCKED release") == [.run("0")])
    #expect(results("blocked", []).isEmpty)
    #expect(results("missing").isEmpty)
}

@Test func highlightedSourceIsAlwaysVerbatim() {
    let original = "fn update_svg() {\r\n  let name = \"Przęsło 🏗️\"; // #1\n}\n"
    let ink = SourceInk.render(original, language: "Rust")
    #expect(String(ink.characters).utf8.elementsEqual(original.utf8))
    #expect(ink.runs.count > 4)
    for (sample, language) in [("<!-- <a href='url'> -->", "html"), (String(repeating: original, count: 500), "swift")] {
        let plain = SourceInk.render(sample, language: language)
        #expect(String(plain.characters).utf8.elementsEqual(sample.utf8))
        #expect(plain.runs.count == 1)
    }
}

@Test func quickSearchMovesAcrossKindsAndWrapsUsingLiveSelection() throws {
    let chats = try [thread("one", nil, "First"), thread("two", nil, "Second")]
    let task = try decode(RunSummary.self, #"{"run_id":"job","run_key":"one","goal":"Build","status":"RUNNING"}"#)
    let rows = StudioMatch.results("", projects: [], threads: chats, runs: [task])
    let second = StudioMatch.moved(nil, by: 1, in: rows)
    #expect(second == .thread("two"))
    let third = StudioMatch.moved(second, by: 1, in: rows)
    #expect(third == .run("one"))
    #expect(StudioMatch.moved(third, by: 1, in: rows) == .thread("one"))
    #expect(StudioMatch.moved(nil, by: -1, in: rows) == third)
    #expect(StudioMatch.moved(third, by: 1, in: []) == nil)
}
