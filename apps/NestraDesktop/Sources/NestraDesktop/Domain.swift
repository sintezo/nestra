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

struct Attachment: Identifiable {
    let id = UUID()
    let name: String
    let content: String

    init(url: URL) throws {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        guard try url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true,
              let data = try handle.read(upToCount: 16001), !data.contains(0),
              let text = String(data: data, encoding: .utf8), text.unicodeScalars.count <= 4000 else {
            throw DesktopError("Select a nonempty UTF-8 text file of at most 4,000 characters.")
        }
        name = url.lastPathComponent
        content = text
    }
}

struct Composition {
    var text = ""
    var mode: ConversationMode = .auto
    var attachments: [Attachment] = []
    var scope = ""
    var wall = 7200
    var sessions = 20
    var seconds = 600
    var retries = 2

    var method: ConversationMode { mode == .auto ? .suggested(for: text) : mode }
    var message: String {
        ([text.trimmed] + attachments.map { "Attachment · \($0.name)\n\($0.content)" })
            .filter { !$0.isEmpty }.joined(separator: "\n\n")
    }
    var paths: [String] { scope.components(separatedBy: .newlines).map(\.trimmed).filter { !$0.isEmpty } }
    var valid: Bool {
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
    init(_ api: NestraAPIClient, thread: String, defaults: UserDefaults) {
        self.defaults = defaults
        prefix = "turn." + [api.approvedOrigin, api.nodeId, thread].joined(separator: "\u{0}").digest
    }

    var active: String? {
        get { defaults.string(forKey: prefix) }
        nonmutating set { defaults.set(newValue, forKey: prefix) }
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
    func received(_ id: String) {
        let key = prefix + ".pending"
        defaults.set(defaults.dictionary(forKey: key)?.filter { $0.value as? String != id }, forKey: key)
    }
}

struct LiveReply {
    var seq = 0
    var activity = "Working…"
    var answer = ""
    mutating func receive(_ event: TurnEvent) {
        guard event.seq > seq else { return }
        seq = event.seq
        if event.event == "activity", let text = event.text.flatMap(ActivitySummary.meaningful) {
            activity = text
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
