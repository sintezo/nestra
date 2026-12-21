import Foundation

public struct ConversationWorkspace: Codable, Hashable, Sendable {
    public let nodeId: String
    public let threadId: String
    public let projectId: String
    public let projectUid: String
    public let runs: [WorkspaceRun]
    public let jobs: [WorkspaceJob]
    public var library: ToolLibraryInfo? = nil

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id", threadId = "thread_id", projectId = "project_id", projectUid = "project_uid"
        case runs, jobs, library
    }
}

public struct WorkspaceRun: Codable, Hashable, Sendable, Identifiable {
    public var id: String { runKey }
    public let runKey: String
    public let title: String
    public let status: String
    public let linked: Bool

    enum CodingKeys: String, CodingKey {
        case runKey = "run_key", title, status, linked
    }
}

struct ArchitectTerms: Decodable {
    let sha256: String?
    let reviewed: Bool?
    struct Budget: Decodable {
        let wall_s, sessions, session_s, retries: Int
        var draftLimits: DraftLimits {
            DraftLimits(wallS: Double(wall_s), sessions: sessions, retries: retries, sessionS: Double(session_s))
        }
    }
    struct Experiment: Decodable { let argv: [String]; let timeout_s: Int }
    struct Graph: Decodable { let experiments: [Experiment] }
    let scope: [String]
    let limits: Budget
    let graph: Graph?
    let experiments: [Experiment]?
}

public struct WorkspaceJob: Codable, Hashable, Sendable, Identifiable {
    public let id, stage, goal, summary, details, sha256, runKey, error: String
    public let macOnly: Bool
    public var readiness: String? = nil
    public var assessed: Bool? = nil
    private(set) var messageId: String? = nil
    public var transcriptMarker: String {
        let legacy = "workspace_\(id)_\(stage)"
        guard let messageId, messageId.hasPrefix(legacy + "_") else { return legacy }
        return messageId
    }
    /// A host can refresh advisory prerequisites without issuing a new approval revision.
    public func matchesDecision(_ other: WorkspaceJob) -> Bool {
        !sha256.isEmpty && id == other.id && stage == other.stage &&
            sha256 == other.sha256 && macOnly == other.macOnly
    }

    public var isBusy: Bool { ["planning", "reviewing", "approving", "assessing"].contains(stage) }

    enum CodingKeys: String, CodingKey {
        case readiness, assessed, messageId = "message_id"
        case id, stage, goal, summary, details, sha256, error, runKey = "run_key", macOnly = "mac_only"
    }
}

/// Suggestions only. A route cannot approve a plan or start execution.
public enum ConversationMode: String, CaseIterable, Sendable {
    case auto, solo, challenge, negotiate, architect, plan, climb

    public var intent: String? {
        switch self {
        case .auto, .architect: nil
        case .solo, .challenge: rawValue
        case .negotiate: "negotiate_and_plan"
        case .plan: "draft_plan"
        case .climb: "draft_climb"
        }
    }

    public static func suggested(for message: String) -> Self {
        let s = message.trimmingCharacters(in: .whitespacesAndNewlines)
            .folding(options: [.diacriticInsensitive, .caseInsensitive], locale: Locale(identifier: "pl_PL"))
        func matches(_ pattern: String) -> Bool { s.range(of: pattern, options: .regularExpression) != nil }
        guard !s.contains("?"), !matches(#"\b(nie|bez|avoid|never|not|don.t|dont)\b"#) else { return .auto }
        if matches(#"^/?architect\b"#) ||
            (matches(#"^(?:prosze |please )?(?:zaprojektuj|zbuduj|napisz|stworz|opracuj|zrob|build|develop|make|create|design)\b"#)
             && matches(#"\b(aplikacj\w*|app|application|platform\w*|gre|game|od zera|from scratch|waterfall|system|serwis|produkt|website|desktop\w*)\b"#)) {
            return .architect
        }
        if matches(#"^(?:przyspiesz|zoptymalizuj|optimi[sz]e|speed up|improve)\b"#), matches(#"\d+\s*(%|ms|fps)"#) { return .climb }
        if matches(#"^(?:zrecenzuj|sprawdz zmiany|review (?:my |the )?(?:code|diff|changes)|challenge)\b"#) { return .challenge }
        if matches(#"^(?:wynegocjuj|przedyskutujcie|negotiate)\b"#) { return .negotiate }
        return .auto
    }
}

public struct ToolLibraryInfo: Codable, Hashable, Sendable {
    public let decision, sync, summary, status: String
    public let configured: Bool
    public let conflicts: Int
}
