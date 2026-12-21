import Foundation
import CryptoKit

/// Device-local continuity. A new registration, grant or pairing creates a separate namespace.
public struct ConversationMemory {
    private let directory: URL
    private let grant: String

    public init(node: PairedNodeConfig, root: URL = URL.applicationSupportDirectory) {
        directory = root.appending(path: "ConversationMemory", directoryHint: .isDirectory)
            .appending(path: Self.key([node.nodeId]), directoryHint: .isDirectory)
        grant = Self.key([node.origin, node.deviceId, String(node.credentialGeneration),
                          String(node.permissionsRevision), node.role ?? "", String(Int(node.pairedAt.timeIntervalSince1970))]
                         + node.scopes.sorted())
    }

    private static func key(_ parts: [String?]) -> String {
        SHA256.hash(data: try! JSONEncoder().encode(parts)).map { String(format: "%02x", $0) }.joined()
    }

    public struct Place: Codable, Equatable, Sendable {
        public let project: String?
        public let uid: String?
        public let thread: String?

        public init?(project: String?, uid: String?, thread: String?) {
            guard (project == nil && uid == nil) || (project?.isEmpty == false && uid?.isEmpty == false),
                  thread?.isEmpty != true else { return nil }
            self.project = project
            self.uid = uid
            self.thread = thread
        }
    }

    private func file(_ place: Place?) -> URL {
        directory.appending(path: Self.key([grant, place == nil ? "last" : "draft", place?.project, place?.uid, place?.thread]))
    }

    private func write<T: Encodable>(_ value: T, to file: URL) throws {
        let fm = FileManager.default
        try fm.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        var folder = directory
        var attributes = URLResourceValues()
        attributes.isExcludedFromBackup = true
        try folder.setResourceValues(attributes)
        #if os(iOS)
        try JSONEncoder().encode(value).write(to: file, options: [.atomic, .completeFileProtection])
        #else
        try JSONEncoder().encode(value).write(to: file, options: .atomic)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        #endif
    }

    public func save<T: Encodable>(_ value: T, at place: Place) throws {
        try write(value, to: file(place))
        try write(place, to: file(nil))
    }

    public func restore<T: Decodable>(_ type: T.Type, at place: Place) -> T? {
        guard let data = try? Data(contentsOf: file(place)) else { return nil }
        return try? JSONDecoder().decode(type, from: data)
    }

    public var last: Place? {
        guard let data = try? Data(contentsOf: file(nil)),
              let place = try? JSONDecoder().decode(Place.self, from: data),
              FileManager.default.fileExists(atPath: file(place).path) else { return nil }
        return place
    }

    public func remove(_ place: Place) { try? FileManager.default.removeItem(at: file(place)) }
    public func forgetNode() { try? FileManager.default.removeItem(at: directory) }

    public static func newReplies(since id: String?, in messages: [ChatMessage]) -> Int {
        guard let id, let index = messages.lastIndex(where: { $0.id == id }) else { return 0 }
        return messages.dropFirst(index + 1).filter { $0.role == .assistant }.count
    }
}

extension ConversationMemory {
    /// Keep the original bookmark wire format. A host upgrade or rollback can change
    /// Auto routing between an interrupted submission and an explicit manual retry.
    public struct Receipt: Codable, Sendable {
        public struct Submission: Equatable, Codable, Sendable {
            public let threadID: String
            public let projectID: String?
            public let content: String
            public let context: TurnContext?
            public let intent: String?
            public let actionID: String?

            public init(threadID: String, projectID: String?, content: String, context: TurnContext?,
                        intent: String?, actionID: String?) {
                self.threadID = threadID
                self.projectID = projectID
                self.content = content
                self.context = context
                self.intent = intent
                self.actionID = actionID
            }
        }

        public let mode: String
        public let intent: String?
        public let request: Submission
        public let id: String

        public init(mode: String, intent: String?, request: Submission, id: String) {
            self.mode = mode
            self.intent = intent
            self.request = request
            self.id = id
        }

        public func matches(threadID: String?, projectID: String?, content: String, context: TurnContext?,
                            mode: ConversationMode, intent: String?) -> Bool {
            request.actionID == nil && request.threadID == threadID && request.projectID == projectID &&
                request.content == content && request.context == context &&
                self.mode == mode.rawValue && self.intent == intent
        }
    }
}
