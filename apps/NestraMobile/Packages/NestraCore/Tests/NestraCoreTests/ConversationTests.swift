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
}
