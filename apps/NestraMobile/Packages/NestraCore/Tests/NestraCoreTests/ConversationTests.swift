import XCTest
@testable import NestraCore

final class ConversationTests: XCTestCase {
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
