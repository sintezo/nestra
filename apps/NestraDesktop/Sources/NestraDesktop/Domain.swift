import Foundation
import NestraCore
import CryptoKit

struct DesktopError: LocalizedError {
    var errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    var digest: String { SHA256.hash(data: Data(utf8)).map { String(format: "%02x", $0) }.joined() }
}

struct Attachment: Identifiable, Codable, Equatable, Sendable {
    let id: UUID
    let name: String
    let content: String

    init(id: UUID = UUID(), name: String, content: String) {
        self.id = id
        self.name = name
        self.content = content
    }

    init(url: URL) throws {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        guard try url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true,
              let data = try handle.read(upToCount: 16001), !data.contains(0),
              let text = String(data: data, encoding: .utf8), text.unicodeScalars.count <= 4000 else {
            throw DesktopError("Select a nonempty UTF-8 text file of at most 4,000 characters.")
        }
        id = UUID()
        name = url.lastPathComponent
        content = text
    }
}

struct Composition: Codable, Equatable, Sendable {
    var text = ""
    var mode: ConversationMode = .auto
    var attachments: [Attachment] = []
    var scope = ""
    var wall = 7200
    var sessions = 20
    var seconds = 600
    var retries = 2

    enum CodingKeys: String, CodingKey {
        case text, mode, attachments, scope, wall, sessions, seconds, retries
    }

    init(
        text: String = "",
        mode: ConversationMode = .auto,
        attachments: [Attachment] = [],
        scope: String = "",
        wall: Int = 7200,
        sessions: Int = 20,
        seconds: Int = 600,
        retries: Int = 2
    ) {
        self.text = text
        self.mode = mode
        self.attachments = attachments
        self.scope = scope
        self.wall = wall
        self.sessions = sessions
        self.seconds = seconds
        self.retries = retries
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = try c.decodeIfPresent(String.self, forKey: .text) ?? ""
        let rawMode = try c.decodeIfPresent(String.self, forKey: .mode) ?? ConversationMode.auto.rawValue
        mode = ConversationMode(rawValue: rawMode) ?? .auto
        attachments = try c.decodeIfPresent([Attachment].self, forKey: .attachments) ?? []
        scope = try c.decodeIfPresent(String.self, forKey: .scope) ?? ""
        wall = try c.decodeIfPresent(Int.self, forKey: .wall) ?? 7200
        sessions = try c.decodeIfPresent(Int.self, forKey: .sessions) ?? 20
        seconds = try c.decodeIfPresent(Int.self, forKey: .seconds) ?? 600
        retries = try c.decodeIfPresent(Int.self, forKey: .retries) ?? 2
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(text, forKey: .text)
        try c.encode(mode.rawValue, forKey: .mode)
        try c.encode(attachments, forKey: .attachments)
        try c.encode(scope, forKey: .scope)
        try c.encode(wall, forKey: .wall)
        try c.encode(sessions, forKey: .sessions)
        try c.encode(seconds, forKey: .seconds)
        try c.encode(retries, forKey: .retries)
    }

    var method: ConversationMode { mode == .auto ? .suggested(for: text) : mode }
    var message: String {
        ([text.trimmed] + attachments.map { "Attachment · \($0.name)\n\($0.content)" })
            .filter { !$0.isEmpty }.joined(separator: "\n\n")
    }
    var paths: [String] { scope.components(separatedBy: .newlines).map(\.trimmed).filter { !$0.isEmpty } }
    var isEmpty: Bool {
        text.trimmed.isEmpty && attachments.isEmpty && scope.trimmed.isEmpty && mode == .auto
    }
    var digest: String {
        ([text, mode.rawValue, scope, String(wall), String(sessions), String(seconds), String(retries)]
         + attachments.flatMap { [$0.name, $0.content] })
            .map(\.digest).joined().digest
    }
    func valid(for method: ConversationMode) -> Bool {
        guard !message.isEmpty, message.unicodeScalars.count <= 4000 else { return false }
        if method != .architect { return true }
        return !text.trimmed.isEmpty && !paths.isEmpty && paths.allSatisfy {
            $0 != "worktree" && !$0.hasPrefix("~") && !$0.contains(where: { "\\\0\r\n*?[]".contains($0) })
                && Set($0.lowercased().components(separatedBy: "/")).isDisjoint(with: ["", ".", "..", ".git"])
        } && (1...86400).contains(wall) && (1...100).contains(sessions)
            && (1...3600).contains(seconds) && (1...10).contains(retries)
    }
}

/// Keep only identifiers and request fingerprints on disk. A retry of an
/// unacknowledged submission must reuse the exact same id after reconnection.
struct ReceiptBook {
    let defaults: UserDefaults
    let prefix: String
    private let hostIndexKey: String

    init(
        _ api: NestraAPIClient,
        thread: String,
        defaults: UserDefaults,
        owner: String = "",
        projectUid: String = ""
    ) {
        self.init(
            origin: api.approvedOrigin,
            nodeId: api.nodeId,
            thread: thread,
            defaults: defaults,
            owner: owner,
            projectUid: projectUid
        )
    }

    init(
        origin: String,
        nodeId: String,
        thread: String,
        defaults: UserDefaults,
        owner: String = "",
        projectUid: String = ""
    ) {
        self.defaults = defaults
        var parts = [origin, nodeId, thread]
        if !owner.isEmpty || !projectUid.isEmpty {
            parts.append(contentsOf: [owner, projectUid])
        }
        prefix = "turn." + parts.joined(separator: "\u{0}").digest
        hostIndexKey = Self.hostIndexKey(origin: origin, nodeId: nodeId)
        var tracked = defaults.stringArray(forKey: hostIndexKey) ?? []
        if !tracked.contains(prefix) {
            tracked.append(prefix)
            defaults.set(tracked, forKey: hostIndexKey)
        }
    }

    var active: String? {
        get { defaults.string(forKey: prefix) }
        nonmutating set { defaults.set(newValue, forKey: prefix) }
    }

    var unconfirmed: UnconfirmedSubmission? {
        get {
            guard let data = defaults.data(forKey: prefix + ".unconfirmed") else { return nil }
            return try? JSONDecoder().decode(UnconfirmedSubmission.self, from: data)
        }
        nonmutating set {
            let key = prefix + ".unconfirmed"
            if let newValue, let data = try? JSONEncoder().encode(newValue) {
                defaults.set(data, forKey: key)
            } else {
                defaults.removeObject(forKey: key)
            }
        }
    }

    func requestID(_ fields: [String]) -> String {
        let fingerprint = fields.map(\.digest).joined().digest
        if let receipt = defaults.dictionary(forKey: prefix + ".pending")?[fingerprint] as? String {
            return receipt
        }
        let id = UUID().uuidString.lowercased()
        var pending = defaults.dictionary(forKey: prefix + ".pending") ?? [:]
        pending[fingerprint] = id
        defaults.set(pending, forKey: prefix + ".pending")
        return id
    }

    /// Only a definite outcome releases the id. A dropped response keeps it for reconciliation.
    @MainActor
    func submit<Result>(_ fields: [String], operation: @MainActor (String) async throws -> Result) async rethrows -> Result {
        let id = requestID(fields)
        do {
            let result = try await operation(id)
            received(id)
            return result
        } catch {
            if Self.isDefinitiveRejection(error) { received(id) }
            throw error
        }
    }

    func received(_ id: String) {
        let key = prefix + ".pending"
        defaults.set(defaults.dictionary(forKey: key)?.filter { $0.value as? String != id }, forKey: key)
    }

    static func purgeHost(origin: String, nodeId: String, defaults: UserDefaults) {
        let key = hostIndexKey(origin: origin, nodeId: nodeId)
        for prefix in defaults.stringArray(forKey: key) ?? [] {
            defaults.removeObject(forKey: prefix)
            defaults.removeObject(forKey: prefix + ".pending")
            defaults.removeObject(forKey: prefix + ".unconfirmed")
        }
        defaults.removeObject(forKey: key)
    }

    /// True when the host definitively rejected the request (so no turn was created).
    /// Network drops, timeouts, and 5xx errors return false because the host may have accepted the turn.
    static func isDefinitiveRejection(_ error: Error) -> Bool {
        if let nestra = error as? NestraError {
            switch nestra {
            case .unauthorized, .forbidden, .missingToken, .permissionsChanged,
                 .actionUnavailable, .nodeMismatch, .invalidOrigin, .manualReviewRequired:
                return true
            case .httpError(let code, _):
                return (400..<500).contains(code)
            case .networkFailure, .requestTimedOut, .decodingFailed, .redirectBlocked,
                 .invalidImagePayload, .biometricsUnavailable, .biometricsFailed,
                 .invalidPairingURI, .expiredPairingCode, .staleClimb:
                return false
            }
        }
        return false
    }

    private static func hostIndexKey(origin: String, nodeId: String) -> String {
        "receipts.host." + DraftScope.hostKey(origin: origin, nodeId: nodeId)
    }
}

struct LiveReply {
    var seq = 0
    var activity: String?
    var answer = ""
    mutating func receive(_ event: TurnEvent) {
        guard event.seq > seq else { return }
        seq = event.seq
        if event.event == "activity", let text = event.text {
            activity = TurnTimeline.planningActivity(text.trimmed) ?? ActivitySummary.meaningful(text) ?? activity
        }
        if event.event == "answer.delta" { answer += event.delta ?? "" }
    }
}

extension ConversationWorkspace {
    func matches(_ thread: ChatThread, project: RegisteredProject?) -> Bool {
        guard let project, let uid = project.projectUid, !uid.isEmpty else { return false }
        return threadId == thread.id && projectId == thread.projectId && project.id == projectId
            && projectUid == uid && thread.projectUid == uid
    }
}

extension ComputerFolder {
    var fingerprint: String {
        [path, access.rawValue, String(device), String(inode)].map(\.digest).joined().digest
    }

    var authorizationReason: String {
        let operation = access == .read ? "Read files" : "Read, edit and create UTF-8 text files"
        return "\(operation) in \(path) for this request only"
    }
}
