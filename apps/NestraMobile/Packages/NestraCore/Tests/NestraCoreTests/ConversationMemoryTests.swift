import XCTest
@testable import NestraCore

final class ConversationMemoryTests: XCTestCase {
    func testPersistentDraftScopedToGrantProjectAndThread() throws {
        let root = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        func memory(host: String = "mac", device: String = "phone", generation: Int = 1, revision: Int = 1,
                    scopes: [String] = ["chat", "read"]) -> ConversationMemory {
            ConversationMemory(node: PairedNodeConfig(nodeId: host, origin: "https://example.test", displayName: "Desk",
                deviceId: device, scopes: scopes, pairedAt: Date(timeIntervalSince1970: 100),
                permissionsRevision: revision, credentialGeneration: generation), root: root)
        }
        let place = try XCTUnwrap(ConversationMemory.Place(project: "orchard", uid: "abc", thread: "first"))
        XCTAssertNil(ConversationMemory.Place(project: "orchard", uid: nil, thread: "first"))
        let draft = ["message": "unsent", "request": UUID().uuidString]
        try memory().save(draft, at: place)
        XCTAssertEqual(memory().last, place)
        XCTAssertEqual(memory().restore([String:String].self, at: place), draft)
        for different in [memory(host: "laptop"), memory(device: "other"), memory(revision: 2),
                          memory(generation: 2), memory(scopes: ["read"])] {
            XCTAssertNil(different.last)
            XCTAssertNil(different.restore([String:String].self, at: place))
        }
        for other in [ConversationMemory.Place(project: "orchard", uid: "new", thread: "first"),
                      ConversationMemory.Place(project: "orchard", uid: "abc", thread: "second"),
                      ConversationMemory.Place(project: nil, uid: nil, thread: nil)] {
            XCTAssertNil(memory().restore([String:String].self, at: try XCTUnwrap(other)))
        }
        memory().forgetNode()
        XCTAssertNil(memory().last)
        XCTAssertNil(memory().restore([String:String].self, at: place))
    }

    func testOnlyRepliesAfterKnownVisitAreNew() {
        let messages = ["a","b","c","d"].map { ChatMessage(messageId: $0, role: $0 == "b" ? .user : .assistant, content: "x", createdAt: "") }
        XCTAssertEqual(ConversationMemory.newReplies(since: "a", in: messages), 2)
        for id in [nil, "d", "deleted"] { XCTAssertEqual(ConversationMemory.newReplies(since: id, in: messages), 0) }
    }
}
