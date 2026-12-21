import XCTest
@testable import NestraCore

final class ConversationTests: XCTestCase {
    func testStudioReplyKeepsFencedCodeAndStreamingTail() {
        let source = "let label = \"Zażółć 👋\"\n\n    // <a> [link](url)\n# Heading"
        let reply = "# Review\n\n- Keep whitespace\n```swift\n" + source
        let expected: [ReplyBlock] = [.heading("Review"), .prose("•  Keep whitespace"), .code("swift", source)]
        XCTAssertEqual(ReplyBlock.parse(reply), expected)
        XCTAssertEqual(ReplyBlock.parse(reply + "\n```\nDone"), expected + [.prose("Done")])
        XCTAssertEqual(String(SourceInk.render(source, language: "swift").characters), source)
    }

    func testAutoSuggestions() {
        for (text, mode) in [
            ("Zbuduj aplikację do tworzenia mostów", ConversationMode.architect),
            ("Create a desktop app from scratch", .architect), ("Przyspiesz chat do 20 ms", .climb),
            ("Zrecenzuj poprawkę", .challenge), ("Wynegocjuj projekt", .negotiate),
            ("Nie twórz aplikacji", .auto), ("What is Architect?", .auto),
            ("Czy możesz opisać projekt?", .auto), ("Write the word ‘app’", .auto)
        ] {
            XCTAssertEqual(ConversationMode.suggested(for: text), mode, text)
        }
        XCTAssertNil(ConversationMode.architect.intent)
        XCTAssertEqual(ConversationMode.challenge.intent, "challenge")
    }
    func testUpdatedDraftAnchorsAtItsOwnMessage() throws {
        let job = WorkspaceJob(id: "A", stage: "draft", goal: "Build", summary: "", details: "{}",
                               sha256: "abc", runKey: "", error: "", macOnly: false)
        XCTAssertEqual(job.transcriptMarker, "workspace_A_draft")
        var data = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(job)) as? [String: Any])
        data["message_id"] = "workspace_A_draft_1234"
        let revised = try JSONDecoder().decode(WorkspaceJob.self, from: JSONSerialization.data(withJSONObject: data))
        XCTAssertEqual(revised.transcriptMarker, "workspace_A_draft_1234")
        XCTAssertTrue(job.matchesDecision(revised))
    }

    func testDecisionIdentityIgnoresOnlyAdvisoryChanges() {
        let job = WorkspaceJob(id: "A", stage: "draft", goal: "Build", summary: "", details: "{}",
                               sha256: "abc", runKey: "", error: "", macOnly: false)
        func changed(_ stage: String = "draft", sha: String = "abc", mac: Bool = false) -> WorkspaceJob {
            WorkspaceJob(id: "A", stage: stage, goal: "Build", summary: "", details: "new assessment",
                         sha256: sha, runKey: "", error: "", macOnly: mac)
        }
        XCTAssertTrue(job.matchesDecision(changed()))
        XCTAssertFalse(job.matchesDecision(changed("reviewed")))
        XCTAssertFalse(job.matchesDecision(changed(sha: "def")))
        XCTAssertFalse(job.matchesDecision(changed(mac: true)))
    }
}

extension ConversationTests {
    func testProgressCollapsesHeartbeatsAndResetsBetweenRounds() throws {
        var p = TurnTimeline()
        for event in ["NEGOTIATE R0: niezależne propozycje…", "Astra · Połączono", "Neon · Połączono",
                      "Astra · Odebrano wynik"] { p.receive(event, polish: true) }
        for _ in 0..<270 { p.receive("Neon · Odbieranie odpowiedzi", polish: true) }
        XCTAssertEqual(p.steps.count, 1)
        XCTAssertEqual(p.steps.last?.waiting, ["Neon"])
        XCTAssertEqual(p.steps.last?.responded, ["Astra"])
        p.receive("NEGOTIATE R1: cross-review…", polish: true)
        XCTAssertEqual(p.steps.last?.title, "Porównuję podejścia")
        XCTAssertEqual(p.steps.last?.responded, [])
        p.receive("Drafting a joint plan…", polish: false)
        XCTAssertEqual(p.steps.last?.title, "Drafting a joint plan")
        for i in 0..<60 { p.receive("Step \(i)", polish: false) }
        XCTAssertEqual(p.steps.count, 6)
        XCTAssertEqual(p.steps.last?.title, "Step 59")
    }
}

extension ConversationTests {
    func testPlanningProgressLocalizesAndMergesRepeatedChecks() {
        let phases = [
            ("Planning on saved revision", "Planuję na zapisanej wersji"),
            ("Checking impact of changes", "Sprawdzam wpływ zmian"),
            ("Updating affected steps", "Aktualizuję część planu"),
            ("Reviewing updated plan", "Ponownie sprawdzam plan")
        ]
        for polish in [true, false] {
            var timeline = TurnTimeline()
            for (english, polishTitle) in phases {
                timeline.receive(english + " · abc123", polish: polish)
                timeline.receive("Neon · Connected", polish: polish)
                timeline.receive(polishTitle + "…", polish: polish)
                XCTAssertEqual(timeline.steps.last?.waiting, ["Neon"])
            }
            XCTAssertEqual(timeline.steps.map(\.title), phases.map { polish ? $0.1 : $0.0 })
        }
    }

    func testOnlyRetainedRevisionConflictsGetSavedProgressStatus() {
        for reason in ["revision_conflict", "revision_moved"] {
            let pause = NegotiateSummary(consensus: "unavailable", neonVerdict: "approve", astraVerdict: "approve",
                                         vetoes: [reason], stage: "r2", resumable: true)
            XCTAssertTrue(NegotiatePresentation.isRevisionPause(pause))
            XCTAssertEqual(NegotiatePresentation.headerTitle(for: pause, polish: false), "Project changed · Progress saved")
            XCTAssertEqual(NegotiatePresentation.headerTitle(for: pause, polish: true), "Projekt się zmienił · Postęp zapisany")
            XCTAssertEqual(NegotiatePresentation.tone(for: pause), .attention)
            let expired = NegotiateSummary(consensus: "unavailable", neonVerdict: "", astraVerdict: "",
                                           vetoes: [reason], resumable: false)
            XCTAssertFalse(NegotiatePresentation.isRevisionPause(expired))
        }
        let legacy = NegotiateSummary(consensus: "single_model", neonVerdict: "timeout", astraVerdict: "ok",
                                      stage: "r1", resumable: true)
        XCTAssertFalse(NegotiatePresentation.isRevisionPause(legacy))
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: legacy, polish: false), "Comparison paused")
    }
}

extension ConversationTests {
    func testLegacyChatNoiseNeverCreatesAProgressStep() {
        let noise = ["Analizuję…", "Thinking...", "Astra · Thinking…", "Neon · Połączono",
                     "Nestra · Odbieranie odpowiedzi", "Nestra · Received result", "Working…",
                     "Praca w toku", "Astra · Tool activity"]
        var timeline = TurnTimeline()
        for event in noise { timeline.receive(event, polish: true) }
        XCTAssertTrue(timeline.steps.isEmpty)
        for _ in 0..<4 {
            timeline.receive("Astra · Reading report.md", polish: false)
            for event in noise { timeline.receive(event, polish: false) }
        }
        timeline.receive("Zapisano notes.txt", polish: true)
        XCTAssertEqual(timeline.steps.map(\.title), ["Astra · Reading report.md", "Zapisano notes.txt"])
        XCTAssertNil(ConversationMode.auto.intent)
        XCTAssertEqual(ConversationMode.solo.intent, "solo")
    }
}
