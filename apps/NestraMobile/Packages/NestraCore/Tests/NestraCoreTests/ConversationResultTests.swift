import XCTest
@testable import NestraCore

final class ConversationResultTests: XCTestCase {
    func testAppCodeMissingAndRestricted() throws {
        func changes(_ json: String) throws -> RunChanges {
            try JSONDecoder().decode(RunChanges.self, from: Data(json.utf8))
        }
        let uncommitted = try changes(#"{"available":true,"files":[],"diff_preview":"","dirty_files":["unsaved.swift"]}"#)
        let dirty = ConversationResult(images: [], changes: uncommitted, canReadCode: true)
        XCTAssertEqual(dirty.kind, .changes)
        XCTAssertTrue(dirty.dirty)
        XCTAssertTrue(ConversationResult(images: ["result.png"], changes: uncommitted, canReadCode: true).dirty)
        XCTAssertFalse(ConversationResult(images: [], changes: uncommitted, canReadCode: false).dirty)
        let diff = try changes(#"{"available":true,"diff_preview":"","files":[{"path":"ui.swift","insertions":2,"deletions":1}],"diff_truncated":true,"dirty_files":["a"]}"#)
        let app = ConversationResult(images: ["one.png", "one.png", "../bad.png", "two.png", "archive.zip"], changes: diff, canReadCode: true)
        XCTAssertEqual(app.images, ["one.png", "two.png"])
        XCTAssertEqual(app.kind, .preview)
        XCTAssertEqual(app.fileCount, 1)
        XCTAssertTrue(app.limited && app.dirty)
        XCTAssertEqual(ConversationResult(images: [], changes: diff, canReadCode: true).kind, .changes)
        let restricted = ConversationResult(images: [], changes: diff, canReadCode: false)
        XCTAssertEqual(restricted.kind, .unavailable)
        XCTAssertNil(restricted.fileCount)
        XCTAssertFalse(restricted.dirty || restricted.limited)
        XCTAssertEqual(ConversationResult(images: [], changes: try changes(#"{"available":true,"diff_preview":""}"#), canReadCode: true).kind, .report)
        XCTAssertEqual(ConversationResult(images: [], changes: nil, canReadCode: true).kind, .unavailable)
    }
}
