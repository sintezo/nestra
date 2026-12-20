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
