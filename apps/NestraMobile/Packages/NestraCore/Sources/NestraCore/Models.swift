import Foundation

public enum NestraError: Error, LocalizedError, Sendable, Equatable {
    case invalidOrigin(String)
    case invalidPairingURI(String)
    case expiredPairingCode
    case missingToken(String)
    case unauthorized(String)
    case forbidden(String)
    case httpError(Int, String)
    case redirectBlocked(String)
    case nodeMismatch(expected: String, actual: String)
    case invalidImagePayload
    case biometricsUnavailable(String)
    case biometricsFailed(String)
    case decodingFailed(String)
    case networkFailure(String)

    public var errorDescription: String? {
        switch self {
        case .invalidOrigin(let msg): return "Invalid origin: \(msg)"
        case .invalidPairingURI(let msg): return "Invalid pairing payload: \(msg)"
        case .expiredPairingCode: return "Pairing code has expired. Generate a fresh code on your Nestra host."
        case .missingToken(let node): return "No Keychain credential found for node \(node)."
        case .unauthorized(let msg): return "Session unauthorized or revoked (\(msg)). Pair this device again."
        case .forbidden(let msg): return "Permission denied: \(msg)"
        case .httpError(let code, let msg): return "Server returned HTTP \(code): \(msg)"
        case .redirectBlocked(let dest): return "Blocked unsafe redirect to \(dest)"
        case .nodeMismatch(let expected, let actual): return "Node ID mismatch (expected \(expected), got \(actual))"
        case .invalidImagePayload: return "Evidence image failed PNG validation."
        case .biometricsUnavailable(let msg): return "Biometric authentication unavailable: \(msg)"
        case .biometricsFailed(let msg): return "Biometric verification failed: \(msg)"
        case .decodingFailed(let msg): return "Invalid server response: \(msg)"
        case .networkFailure(let msg): return "Network error: \(msg)"
        }
    }
}

public struct PairedNodeConfig: Codable, Identifiable, Hashable, Sendable {
    public var id: String { nodeId }
    public let nodeId: String
    public let origin: String
    public let displayName: String
    public let deviceId: String
    public let scopes: [String]
    public let pairedAt: Date

    public init(
        nodeId: String,
        origin: String,
        displayName: String,
        deviceId: String,
        scopes: [String],
        pairedAt: Date = Date()
    ) {
        self.nodeId = nodeId
        self.origin = origin
        self.displayName = displayName
        self.deviceId = deviceId
        self.scopes = scopes.sorted()
        self.pairedAt = pairedAt
    }

    public func hasScope(_ scope: String) -> Bool {
        scopes.contains(scope)
    }
}

/// Ephemeral in-memory pairing payload. Intentionally NOT Codable so one-time codes are never serialized to disk.
public struct PairingPayload: Equatable, Sendable {
    public let version: Int
    public let origin: String
    public let nodeId: String
    public let code: String
    public let scopes: [String]
    public let expiresAt: Date?
    public let expiresAtRaw: String
    public let label: String

    public init(
        version: Int = 1,
        origin: String,
        nodeId: String,
        code: String,
        scopes: [String],
        expiresAt: Date?,
        expiresAtRaw: String,
        label: String
    ) {
        self.version = version
        self.origin = origin
        self.nodeId = nodeId
        self.code = code
        self.scopes = scopes
        self.expiresAt = expiresAt
        self.expiresAtRaw = expiresAtRaw
        self.label = label
    }

    public var isExpired: Bool {
        guard let expiresAt else { return false }
        return expiresAt <= Date()
    }
}

public struct PairCompleteResponse: Codable, Sendable {
    public let ok: Bool
    public let nodeId: String
    public let hostname: String?
    public let deviceId: String
    public let label: String
    public let scopes: [String]
    public let token: String

    enum CodingKeys: String, CodingKey {
        case ok, hostname, label, scopes, token
        case nodeId = "node_id"
        case deviceId = "device_id"
    }
}

public struct NodeHealth: Codable, Sendable, Equatable {
    public let ok: Bool
    public let version: String
    public let nodeId: String

    enum CodingKeys: String, CodingKey {
        case ok, version
        case nodeId = "node_id"
    }
}

public struct RegisteredProject: Codable, Identifiable, Hashable, Sendable {
    public var id: String { projectId }
    public let projectId: String
    public let projectUid: String?
    public let name: String
    public let label: String
    public let headSha: String?
    public let hasPlan: Bool
    public let ideaCaptureMuted: Bool
    public let registeredAt: String?

    enum CodingKeys: String, CodingKey {
        case projectId = "project_id"
        case projectUid = "project_uid"
        case name, label
        case headSha = "head_sha"
        case hasPlan = "has_plan"
        case ideaCaptureMuted = "idea_capture_muted"
        case registeredAt = "registered_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        projectId = try c.decode(String.self, forKey: .projectId)
        projectUid = try c.decodeIfPresent(String.self, forKey: .projectUid)
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? projectId
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? label
        headSha = try c.decodeIfPresent(String.self, forKey: .headSha)
        hasPlan = try c.decodeIfPresent(Bool.self, forKey: .hasPlan) ?? false
        ideaCaptureMuted = try c.decodeIfPresent(Bool.self, forKey: .ideaCaptureMuted) ?? false
        registeredAt = try c.decodeIfPresent(String.self, forKey: .registeredAt)
    }
}

public struct OpenQuestion: Codable, Equatable, Hashable, Sendable {
    public let questionId: String
    public let prompt: String
    public let milestone: String?
    public let seq: Int
    public let openedAt: String?
    public let options: [String]?

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id"
        case prompt, milestone, seq, options
        case openedAt = "opened_at"
    }
}

public struct PendingInboxAnswer: Codable, Equatable, Hashable, Sendable {
    public let questionId: String
    public let expectedStateSeq: Int
    public let idempotencyKey: String
    public let queuedAt: String
    public let state: String

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id"
        case expectedStateSeq = "expected_state_seq"
        case idempotencyKey = "idempotency_key"
        case queuedAt = "queued_at"
        case state
    }
}

public struct RunSummary: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(nodeId ?? "local")::\(runKey)" }
    public let nodeId: String?
    public let runKey: String
    public let hostName: String
    public let runId: String
    public let status: String
    public let persistedStatus: String?
    public let isRunning: Bool
    public let goal: String
    public let reason: String?
    public let milestonesDone: Int
    public let milestonesTotal: Int
    public let sessionsUsed: Int
    public let sessionsLimit: Int
    public let openQuestion: OpenQuestion?
    public let wallUsedS: Double?
    public let approvedAt: String?
    public let rawIsRunning: Bool?
    public let rawSessionsUsed: Int?

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case hostName = "host_name"
        case runId = "run_id"
        case status
        case persistedStatus = "persisted_status"
        case isRunning = "is_running"
        case goal, reason
        case milestonesDone = "milestones_done"
        case milestonesTotal = "milestones_total"
        case sessionsUsed = "sessions_used"
        case sessionsLimit = "sessions_limit"
        case wallUsedS = "wall_used_s"
        case approvedAt = "approved_at"
        case openQuestion = "open_question"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        runKey = try c.decode(String.self, forKey: .runKey)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        runId = try c.decode(String.self, forKey: .runId)
        status = try c.decode(String.self, forKey: .status)
        persistedStatus = try c.decodeIfPresent(String.self, forKey: .persistedStatus)
        let decodedRunning = try c.decodeIfPresent(Bool.self, forKey: .isRunning)
        rawIsRunning = decodedRunning
        isRunning = decodedRunning ?? false
        goal = try c.decodeIfPresent(String.self, forKey: .goal) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        milestonesDone = try c.decodeIfPresent(Int.self, forKey: .milestonesDone) ?? 0
        milestonesTotal = try c.decodeIfPresent(Int.self, forKey: .milestonesTotal) ?? 0
        let decodedSessions = try c.decodeIfPresent(Int.self, forKey: .sessionsUsed)
        rawSessionsUsed = decodedSessions
        sessionsUsed = decodedSessions ?? 0
        sessionsLimit = try c.decodeIfPresent(Int.self, forKey: .sessionsLimit) ?? 0
        wallUsedS = try c.decodeIfPresent(Double.self, forKey: .wallUsedS)
        approvedAt = try c.decodeIfPresent(String.self, forKey: .approvedAt)
        openQuestion = try c.decodeIfPresent(OpenQuestion.self, forKey: .openQuestion)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(nodeId, forKey: .nodeId)
        try c.encode(runKey, forKey: .runKey)
        try c.encode(hostName, forKey: .hostName)
        try c.encode(runId, forKey: .runId)
        try c.encode(status, forKey: .status)
        try c.encodeIfPresent(persistedStatus, forKey: .persistedStatus)
        try c.encodeIfPresent(rawIsRunning, forKey: .isRunning)
        try c.encode(goal, forKey: .goal)
        try c.encodeIfPresent(reason, forKey: .reason)
        try c.encode(milestonesDone, forKey: .milestonesDone)
        try c.encode(milestonesTotal, forKey: .milestonesTotal)
        try c.encodeIfPresent(rawSessionsUsed, forKey: .sessionsUsed)
        try c.encode(sessionsLimit, forKey: .sessionsLimit)
        try c.encodeIfPresent(wallUsedS, forKey: .wallUsedS)
        try c.encodeIfPresent(approvedAt, forKey: .approvedAt)
        try c.encodeIfPresent(openQuestion, forKey: .openQuestion)
    }

    public var isExplicitlyReadyForInitialStart: Bool {
        guard rawIsRunning == false,
              rawSessionsUsed == 0,
              status == "READY" else {
            return false
        }
        if let persisted = persistedStatus, persisted != "READY" {
            return false
        }
        return true
    }

    public var ownerPriority: Int {
        if openQuestion != nil || status == "WAITING_FOR_OWNER" { return 0 }
        if status == "BLOCKED" || status == "STALLED" { return 1 }
        if isRunning || status == "RUNNING" { return 2 }
        if status == "APPROVED" || status == "INTERRUPTED" || status == "BUDGET_EXCEEDED" { return 3 }
        if status == "COMPLETED" { return 4 }
        return 5
    }

    public var progressFraction: Double {
        guard milestonesTotal > 0 else { return 0 }
        return min(1.0, max(0.0, Double(milestonesDone) / Double(milestonesTotal)))
    }
}

public struct MilestoneView: Codable, Identifiable, Hashable, Sendable {
    public let id: String
    public let title: String
    public let task: String
    public let covers: [String]
    public let risk: [String]
    public let status: String
    public let commitSha: String?
    public let attempt: Int
    public let lastError: String

    enum CodingKeys: String, CodingKey {
        case id, title, task, covers, risk, status, attempt
        case commitSha = "commit_sha"
        case lastError = "last_error"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? id
        task = try c.decodeIfPresent(String.self, forKey: .task) ?? ""
        covers = try c.decodeIfPresent([String].self, forKey: .covers) ?? []
        risk = try c.decodeIfPresent([String].self, forKey: .risk) ?? []
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "PENDING"
        commitSha = try c.decodeIfPresent(String.self, forKey: .commitSha)
        attempt = try c.decodeIfPresent(Int.self, forKey: .attempt) ?? 0
        lastError = try c.decodeIfPresent(String.self, forKey: .lastError) ?? ""
    }
}

public struct CriterionView: Codable, Identifiable, Hashable, Sendable {
    public let id: String
    public let text: String
    public let check: [String]?
    public let behavioral: Bool?
}

public struct EvidenceSummary: Codable, Hashable, Sendable {
    public let images: [String]
    public let challenges: [String]
    public let workerLogs: [String]
    public let hasFinalReport: Bool
    public let hasDigest: Bool

    enum CodingKeys: String, CodingKey {
        case images, challenges
        case workerLogs = "worker_logs"
        case hasFinalReport = "has_final_report"
        case hasDigest = "has_digest"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        images = try c.decodeIfPresent([String].self, forKey: .images) ?? []
        challenges = try c.decodeIfPresent([String].self, forKey: .challenges) ?? []
        workerLogs = try c.decodeIfPresent([String].self, forKey: .workerLogs) ?? []
        hasFinalReport = try c.decodeIfPresent(Bool.self, forKey: .hasFinalReport) ?? false
        hasDigest = try c.decodeIfPresent(Bool.self, forKey: .hasDigest) ?? false
    }
}

public struct JournalEntryView: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(seq ?? -1)-\(ts ?? "")-\(event ?? "")" }
    public let seq: Int?
    public let ts: String?
    public let event: String?
    public let milestone: String?
    public let attempt: Int?
    public let note: String?
}

public struct AnsweredQuestionRecord: Codable, Equatable, Hashable, Sendable {
    public let questionId: String?
    public let answer: String?
    public let idempotencyKey: String?
    public let expectedStateSeq: Int?
    public let answeredAt: String?

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id"
        case answer
        case idempotencyKey = "idempotency_key"
        case expectedStateSeq = "expected_state_seq"
        case answeredAt = "answered_at"
    }
}

public struct MorningDigest: Codable, Equatable, Hashable, Sendable {
    public let runId: String?
    public let status: String?
    public let branch: String?
    public let milestone: String?
    public let blockers: [String]
    public let nextDecision: String?
    public let observationsCaptured: Int

    enum CodingKeys: String, CodingKey {
        case status, branch, milestone, blockers
        case runId = "run_id"
        case nextDecision = "next_decision"
        case observationsCaptured = "observations_captured"
    }

    public init(
        runId: String? = nil,
        status: String? = nil,
        branch: String? = nil,
        milestone: String? = nil,
        blockers: [String] = [],
        nextDecision: String? = nil,
        observationsCaptured: Int = 0
    ) {
        self.runId = runId
        self.status = status
        self.branch = branch
        self.milestone = milestone
        self.blockers = blockers
        self.nextDecision = nextDecision
        self.observationsCaptured = max(0, observationsCaptured)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runId = try c.decodeIfPresent(String.self, forKey: .runId)
        status = try c.decodeIfPresent(String.self, forKey: .status)
        branch = try c.decodeIfPresent(String.self, forKey: .branch)
        milestone = try c.decodeIfPresent(String.self, forKey: .milestone)
        blockers = (try c.decodeIfPresent([String].self, forKey: .blockers) ?? []).filter { !$0.isEmpty }
        nextDecision = try c.decodeIfPresent(String.self, forKey: .nextDecision)
        observationsCaptured = max(0, (try? c.decodeIfPresent(Int.self, forKey: .observationsCaptured)) ?? 0)
    }
}

public struct RunDetail: Codable, Sendable {
    public let nodeId: String?
    public let runKey: String
    public let hostName: String
    public let runId: String
    public let status: String
    public let persistedStatus: String?
    public let isRunning: Bool
    public let reason: String?
    public let goal: String
    public let branch: String?
    public let milestones: [MilestoneView]
    public let milestonesDone: Int
    public let milestonesTotal: Int
    public let sessionsUsed: Int
    public let sessionsLimit: Int
    public let wallUsedS: Double
    public let wallLimitS: Double
    public let evidence: EvidenceSummary
    public let journal: [JournalEntryView]
    public let digest: MorningDigest?
    public let openQuestion: OpenQuestion?
    public let pendingAnswers: [PendingInboxAnswer]
    public let answeredQuestions: [String: AnsweredQuestionRecord]
    public let committedAnswersByIdem: [String: AnsweredQuestionRecord]
    public let rawIsRunning: Bool?
    public let rawSessionsUsed: Int?

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case hostName = "host_name"
        case runId = "run_id"
        case status
        case persistedStatus = "persisted_status"
        case isRunning = "is_running"
        case reason, goal, branch, milestones, evidence, journal, digest
        case milestonesDone = "milestones_done"
        case milestonesTotal = "milestones_total"
        case sessionsUsed = "sessions_used"
        case sessionsLimit = "sessions_limit"
        case wallUsedS = "wall_used_s"
        case wallLimitS = "wall_limit_s"
        case openQuestion = "open_question"
        case pendingAnswers = "pending_answers"
        case answeredQuestions = "answered_questions"
        case committedAnswersByIdem = "committed_answers_by_idem"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        runKey = try c.decode(String.self, forKey: .runKey)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        runId = try c.decode(String.self, forKey: .runId)
        status = try c.decode(String.self, forKey: .status)
        persistedStatus = try c.decodeIfPresent(String.self, forKey: .persistedStatus)
        let decodedRunning = try c.decodeIfPresent(Bool.self, forKey: .isRunning)
        rawIsRunning = decodedRunning
        isRunning = decodedRunning ?? false
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        goal = try c.decodeIfPresent(String.self, forKey: .goal) ?? ""
        branch = try c.decodeIfPresent(String.self, forKey: .branch)
        milestones = try c.decodeIfPresent([MilestoneView].self, forKey: .milestones) ?? []
        milestonesDone = try c.decodeIfPresent(Int.self, forKey: .milestonesDone) ?? 0
        milestonesTotal = try c.decodeIfPresent(Int.self, forKey: .milestonesTotal) ?? 0
        let decodedSessions = try c.decodeIfPresent(Int.self, forKey: .sessionsUsed)
        rawSessionsUsed = decodedSessions
        sessionsUsed = decodedSessions ?? 0
        sessionsLimit = try c.decodeIfPresent(Int.self, forKey: .sessionsLimit) ?? 0
        wallUsedS = try c.decodeIfPresent(Double.self, forKey: .wallUsedS) ?? 0
        wallLimitS = try c.decodeIfPresent(Double.self, forKey: .wallLimitS) ?? 0
        evidence = try c.decode(EvidenceSummary.self, forKey: .evidence)
        journal = try c.decodeIfPresent([JournalEntryView].self, forKey: .journal) ?? []
        do {
            digest = try c.decodeIfPresent(MorningDigest.self, forKey: .digest)
        } catch {
            digest = nil
        }
        openQuestion = try c.decodeIfPresent(OpenQuestion.self, forKey: .openQuestion)
        pendingAnswers = try c.decodeIfPresent([PendingInboxAnswer].self, forKey: .pendingAnswers) ?? []
        answeredQuestions = try c.decodeIfPresent([String: AnsweredQuestionRecord].self, forKey: .answeredQuestions) ?? [:]
        committedAnswersByIdem = try c.decodeIfPresent([String: AnsweredQuestionRecord].self, forKey: .committedAnswersByIdem) ?? [:]
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(nodeId, forKey: .nodeId)
        try c.encode(runKey, forKey: .runKey)
        try c.encode(hostName, forKey: .hostName)
        try c.encode(runId, forKey: .runId)
        try c.encode(status, forKey: .status)
        try c.encodeIfPresent(persistedStatus, forKey: .persistedStatus)
        try c.encodeIfPresent(rawIsRunning, forKey: .isRunning)
        try c.encodeIfPresent(reason, forKey: .reason)
        try c.encode(goal, forKey: .goal)
        try c.encodeIfPresent(branch, forKey: .branch)
        try c.encode(milestones, forKey: .milestones)
        try c.encode(milestonesDone, forKey: .milestonesDone)
        try c.encode(milestonesTotal, forKey: .milestonesTotal)
        try c.encodeIfPresent(rawSessionsUsed, forKey: .sessionsUsed)
        try c.encode(sessionsLimit, forKey: .sessionsLimit)
        try c.encode(wallUsedS, forKey: .wallUsedS)
        try c.encode(wallLimitS, forKey: .wallLimitS)
        try c.encode(evidence, forKey: .evidence)
        try c.encode(journal, forKey: .journal)
        try c.encodeIfPresent(digest, forKey: .digest)
        try c.encodeIfPresent(openQuestion, forKey: .openQuestion)
        try c.encode(pendingAnswers, forKey: .pendingAnswers)
        try c.encode(answeredQuestions, forKey: .answeredQuestions)
        try c.encode(committedAnswersByIdem, forKey: .committedAnswersByIdem)
    }

    /// Strict fail-closed readiness predicate for initial Start / Retry Start:
    /// requires explicit `is_running == false`, explicit `sessions_used == 0`,
    /// live `status == "READY"`, and matching `persisted_status == "READY"` when present.
    public var isExplicitlyReadyForInitialStart: Bool {
        guard rawIsRunning == false,
              rawSessionsUsed == 0,
              status == "READY" else {
            return false
        }
        if let persisted = persistedStatus, persisted != "READY" {
            return false
        }
        return true
    }

    /// Mirrors Web UI `morningDigest()` stale-evidence guard:
    /// hidden while running, if `nextDecision` is missing, or if `status`/`runId` disagree with live detail.
    public var validMorningDigest: MorningDigest? {
        guard !isRunning,
              let g = digest,
              let next = g.nextDecision,
              !next.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }
        if let gStatus = g.status, !gStatus.isEmpty, gStatus != status {
            return nil
        }
        if let gRunId = g.runId, !gRunId.isEmpty, gRunId != runId {
            return nil
        }
        return g
    }
}

public struct ChangedFileStat: Codable, Identifiable, Hashable, Sendable {
    public var id: String { path }
    public let path: String
    public let insertions: Int
    public let deletions: Int
}

public struct DiffCommit: Codable, Identifiable, Hashable, Sendable {
    public var id: String { sha }
    public let sha: String
    public let subject: String
}

public struct RunChanges: Codable, Sendable {
    public let available: Bool
    public let baseSha: String?
    public let headSha: String?
    public let commits: [DiffCommit]
    public let files: [ChangedFileStat]
    public let totalInsertions: Int
    public let totalDeletions: Int
    public let dirtyFiles: [String]
    public let diffPreview: String
    public let diffTruncated: Bool

    enum CodingKeys: String, CodingKey {
        case available, commits, files
        case baseSha = "base_sha"
        case headSha = "head_sha"
        case totalInsertions = "total_insertions"
        case totalDeletions = "total_deletions"
        case dirtyFiles = "dirty_files"
        case diffPreview = "diff_preview"
        case diffTruncated = "diff_truncated"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        available = try c.decodeIfPresent(Bool.self, forKey: .available) ?? false
        baseSha = try c.decodeIfPresent(String.self, forKey: .baseSha)
        headSha = try c.decodeIfPresent(String.self, forKey: .headSha)
        commits = try c.decodeIfPresent([DiffCommit].self, forKey: .commits) ?? []
        files = try c.decodeIfPresent([ChangedFileStat].self, forKey: .files) ?? []
        totalInsertions = try c.decodeIfPresent(Int.self, forKey: .totalInsertions) ?? 0
        totalDeletions = try c.decodeIfPresent(Int.self, forKey: .totalDeletions) ?? 0
        dirtyFiles = try c.decodeIfPresent([String].self, forKey: .dirtyFiles) ?? []
        diffPreview = try c.decodeIfPresent(String.self, forKey: .diffPreview) ?? ""
        diffTruncated = try c.decodeIfPresent(Bool.self, forKey: .diffTruncated) ?? false
    }
}

public struct InboxItem: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(nodeId)::\(runKey)::\(openQuestion.questionId)::\(openQuestion.seq)" }
    public let nodeId: String
    public let runKey: String
    public let runId: String
    public let hostName: String
    public let status: String
    public let openQuestion: OpenQuestion
    public let decisionState: String
    public let pendingAnswers: [PendingInboxAnswer]

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case runId = "run_id"
        case hostName = "host_name"
        case status
        case openQuestion = "open_question"
        case decisionState = "decision_state"
        case pendingAnswers = "pending_answers"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decode(String.self, forKey: .nodeId)
        runKey = try c.decode(String.self, forKey: .runKey)
        runId = try c.decode(String.self, forKey: .runId)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "WAITING_FOR_OWNER"
        openQuestion = try c.decode(OpenQuestion.self, forKey: .openQuestion)
        decisionState = try c.decodeIfPresent(String.self, forKey: .decisionState) ?? "open"
        pendingAnswers = try c.decodeIfPresent([PendingInboxAnswer].self, forKey: .pendingAnswers) ?? []
    }
}

public enum DecisionDeliveryState: String, Sendable, Equatable {
    case open
    case queued
    case committed
}

public struct DecisionAnswerResponse: Codable, Sendable {
    public let ok: Bool
    public let runKey: String
    public let queued: Bool?
    public let alreadyCommitted: Bool?
    public let idempotencyKey: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case runKey = "run_key"
        case queued
        case alreadyCommitted = "already_committed"
        case idempotencyKey = "idempotency_key"
    }

    public var deliveryState: DecisionDeliveryState {
        if alreadyCommitted == true { return .committed }
        return .queued
    }
}

public struct ConsultMessage: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(ts)-\(question.prefix(24))" }
    public let mode: String
    public let ts: String
    public let author: String
    public let question: String
    public let reply: String
    public let modelStatus: String
    public let authorizedExecution: Bool

    enum CodingKeys: String, CodingKey {
        case mode, ts, author, question, reply
        case modelStatus = "model_status"
        case authorizedExecution = "authorized_execution"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "consult"
        ts = try c.decodeIfPresent(String.self, forKey: .ts) ?? ""
        author = try c.decodeIfPresent(String.self, forKey: .author) ?? "owner"
        question = try c.decodeIfPresent(String.self, forKey: .question) ?? ""
        reply = try c.decodeIfPresent(String.self, forKey: .reply) ?? ""
        modelStatus = try c.decodeIfPresent(String.self, forKey: .modelStatus) ?? "model_unavailable"
        authorizedExecution = try c.decodeIfPresent(Bool.self, forKey: .authorizedExecution) ?? false
    }
}

public struct DraftLimits: Codable, Hashable, Sendable {
    public let wallS: Double?
    public let sessions: Int?
    public let retries: Int?
    public let sessionS: Double?

    enum CodingKeys: String, CodingKey {
        case wallS = "wall_s"
        case sessions, retries
        case sessionS = "session_s"
    }
}

public struct DraftPermissions: Codable, Hashable, Sendable {
    public let allowedScope: [String]?

    enum CodingKeys: String, CodingKey {
        case allowedScope = "allowed_scope"
    }
}

public struct PlanDraft: Codable, Identifiable, Hashable, Sendable {
    public var id: String { draftId }
    public let draftId: String
    public let version: Int
    public let immutable: Bool
    public let nodeId: String
    public let projectId: String?
    public let baseCommit: String
    public let planSha256: String
    public let suggestedRunId: String?
    public let plannerStatus: String
    public let goal: String
    public let milestones: [MilestoneView]
    public let criteria: [CriterionView]
    public let permissions: DraftPermissions?
    public let limits: DraftLimits?
    public let secrets: [String]
    public let createdAt: String?
    public let approved: Bool
    public let approvedRunKey: String?

    enum CodingKeys: String, CodingKey {
        case draftId = "draft_id"
        case version, immutable, goal, milestones, criteria, permissions, limits, secrets, approved
        case nodeId = "node_id"
        case projectId = "project_id"
        case baseCommit = "base_commit"
        case planSha256 = "plan_sha256"
        case suggestedRunId = "suggested_run_id"
        case plannerStatus = "planner_status"
        case createdAt = "created_at"
        case approvedRunKey = "approved_run_key"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        draftId = try c.decode(String.self, forKey: .draftId)
        version = try c.decodeIfPresent(Int.self, forKey: .version) ?? 1
        immutable = try c.decodeIfPresent(Bool.self, forKey: .immutable) ?? true
        nodeId = try c.decode(String.self, forKey: .nodeId)
        projectId = try c.decodeIfPresent(String.self, forKey: .projectId)
        baseCommit = try c.decode(String.self, forKey: .baseCommit)
        planSha256 = try c.decode(String.self, forKey: .planSha256)
        suggestedRunId = try c.decodeIfPresent(String.self, forKey: .suggestedRunId)
        plannerStatus = try c.decodeIfPresent(String.self, forKey: .plannerStatus) ?? "model_unavailable"
        goal = try c.decode(String.self, forKey: .goal)
        milestones = try c.decodeIfPresent([MilestoneView].self, forKey: .milestones) ?? []
        criteria = try c.decodeIfPresent([CriterionView].self, forKey: .criteria) ?? []
        permissions = try c.decodeIfPresent(DraftPermissions.self, forKey: .permissions)
        limits = try c.decodeIfPresent(DraftLimits.self, forKey: .limits)
        secrets = try c.decodeIfPresent([String].self, forKey: .secrets) ?? []
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
        approved = try c.decodeIfPresent(Bool.self, forKey: .approved) ?? false
        approvedRunKey = try c.decodeIfPresent(String.self, forKey: .approvedRunKey)
    }

    public init(
        draftId: String,
        version: Int,
        immutable: Bool,
        nodeId: String,
        projectId: String?,
        baseCommit: String,
        planSha256: String,
        suggestedRunId: String?,
        plannerStatus: String,
        goal: String,
        milestones: [MilestoneView],
        criteria: [CriterionView],
        permissions: DraftPermissions?,
        limits: DraftLimits?,
        secrets: [String],
        createdAt: String?,
        approved: Bool,
        approvedRunKey: String?
    ) {
        self.draftId = draftId
        self.version = version
        self.immutable = immutable
        self.nodeId = nodeId
        self.projectId = projectId
        self.baseCommit = baseCommit
        self.planSha256 = planSha256
        self.suggestedRunId = suggestedRunId
        self.plannerStatus = plannerStatus
        self.goal = goal
        self.milestones = milestones
        self.criteria = criteria
        self.permissions = permissions
        self.limits = limits
        self.secrets = secrets
        self.createdAt = createdAt
        self.approved = approved
        self.approvedRunKey = approvedRunKey
    }

    public func markingApproved(runKey: String) -> PlanDraft {
        PlanDraft(
            draftId: draftId,
            version: version,
            immutable: immutable,
            nodeId: nodeId,
            projectId: projectId,
            baseCommit: baseCommit,
            planSha256: planSha256,
            suggestedRunId: suggestedRunId,
            plannerStatus: plannerStatus,
            goal: goal,
            milestones: milestones,
            criteria: criteria,
            permissions: permissions,
            limits: limits,
            secrets: secrets,
            createdAt: createdAt,
            approved: true,
            approvedRunKey: runKey
        )
    }
}

public struct DraftApprovalResult: Codable, Equatable, Sendable {
    public let approved: Bool
    public let runKey: String
    public let runId: String
    public let branch: String?

    enum CodingKeys: String, CodingKey {
        case approved, branch
        case runKey = "run_key"
        case runId = "run_id"
    }
}

public enum DraftLifecyclePhase: Equatable, Sendable {
    case draft
    case approvedReady(runKey: String)
    case started(runKey: String, status: String)
    case approvedUnlinked(runKey: String)

    public var runKey: String? {
        switch self {
        case .draft: return nil
        case .approvedReady(let k), .started(let k, _), .approvedUnlinked(let k): return k
        }
    }
}

public struct DraftApproveAndStartResult: Equatable, Sendable {
    public let approval: DraftApprovalResult
    public let startAttempted: Bool
    public let started: Bool
    public let startError: String?

    public var needsManualRetryStart: Bool {
        startAttempted && !started
    }

    public init(
        approval: DraftApprovalResult,
        startAttempted: Bool,
        started: Bool,
        startError: String? = nil
    ) {
        self.approval = approval
        self.startAttempted = startAttempted
        self.started = started
        self.startError = startError
    }
}

public struct RunActionResult: Codable, Sendable {
    public let ok: Bool
    public let started: Bool?
    public let stopped: Bool?
    public let noop: Bool?
    public let status: String?
    public let message: String?
    public let error: String?
}

public struct CommittedDecisionRecord: Identifiable, Hashable, Sendable {
    public var id: String { "\(nodeId)::\(runKey)::\(questionId)::\(seq)::\(idempotencyKey)" }
    public let nodeId: String
    public let nodeName: String
    public let runKey: String
    public let runId: String
    public let questionId: String
    public let seq: Int
    public let idempotencyKey: String
    /// Authoritative answer committed in the runner's journal (NEVER a guessed client value!).
    public let answer: String
    /// True if a competing submission won the runner's journal instead of this device's submission.
    public let wasSuperseded: Bool
    public let committedAt: Date

    public init(
        nodeId: String,
        nodeName: String,
        runKey: String,
        runId: String,
        questionId: String,
        seq: Int,
        idempotencyKey: String,
        answer: String,
        wasSuperseded: Bool = false,
        committedAt: Date = Date()
    ) {
        self.nodeId = nodeId
        self.nodeName = nodeName
        self.runKey = runKey
        self.runId = runId
        self.questionId = questionId
        self.seq = seq
        self.idempotencyKey = idempotencyKey
        self.answer = answer
        self.wasSuperseded = wasSuperseded
        self.committedAt = committedAt
    }
}

public struct SSEEvent: Equatable, Sendable {
    public let id: String?
    public let event: String
    public let data: String
    public let receivedAt: Date

    public init(id: String?, event: String, data: String, receivedAt: Date = Date()) {
        self.id = id
        self.event = event
        self.data = data
        self.receivedAt = receivedAt
    }

    /// True for server-emitted SSE events that indicate state or timeline updates (`snapshot`, `activity`, `journal`, `snapshot_reset`).
    public var shouldTriggerDetailRefresh: Bool {
        switch event {
        case "snapshot", "activity", "journal", "snapshot_reset":
            return true
        default:
            return false
        }
    }
}

/// Strictly non-secret read-only snapshot stored in protected offline cache.
public struct CachedNodeSnapshot: Codable, Sendable {
    public let nodeId: String
    public let updatedAt: Date
    public let runs: [RunSummary]
    public let inbox: [InboxItem]
    public let projects: [RegisteredProject]

    public init(
        nodeId: String,
        updatedAt: Date = Date(),
        runs: [RunSummary],
        inbox: [InboxItem],
        projects: [RegisteredProject]
    ) {
        self.nodeId = nodeId
        self.updatedAt = updatedAt
        self.runs = runs
        self.inbox = inbox
        self.projects = projects
    }
}

// MARK: - Idea Hive (`v0.11.0`)

public struct IdeaSource: Codable, Hashable, Sendable {
    public let role: String
    public let runId: String?
    public let milestone: String?
    public let commit: String?
    public let capturedAt: String?

    enum CodingKeys: String, CodingKey {
        case role, milestone, commit
        case runId = "run_id"
        case capturedAt = "captured_at"
    }

    public init(
        role: String = "owner",
        runId: String? = nil,
        milestone: String? = nil,
        commit: String? = nil,
        capturedAt: String? = nil
    ) {
        self.role = role
        self.runId = runId
        self.milestone = milestone
        self.commit = commit
        self.capturedAt = capturedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        role = try c.decodeIfPresent(String.self, forKey: .role) ?? "owner"
        runId = try c.decodeIfPresent(String.self, forKey: .runId)
        milestone = try c.decodeIfPresent(String.self, forKey: .milestone)
        commit = try c.decodeIfPresent(String.self, forKey: .commit)
        capturedAt = try c.decodeIfPresent(String.self, forKey: .capturedAt)
    }
}

public struct ProjectIdea: Codable, Identifiable, Hashable, Sendable {
    public let id: String
    public let projectUid: String
    public let kind: String
    public let text: String
    public let why: String
    public let source: IdeaSource
    public let sources: [IdeaSource]
    public let state: String
    public let candidateVersion: String?
    public let candidateNote: String
    public let linkedDraftIds: [String]
    public let occurrences: Int
    public let createdAt: String?
    public let updatedAt: String?
    public let revision: Int

    enum CodingKeys: String, CodingKey {
        case id, kind, text, why, source, sources, state, occurrences, revision
        case projectUid = "project_uid"
        case candidateVersion = "candidate_version"
        case candidateNote = "candidate_note"
        case linkedDraftIds = "linked_draft_ids"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        projectUid = try c.decodeIfPresent(String.self, forKey: .projectUid) ?? ""
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "idea"
        text = try c.decodeIfPresent(String.self, forKey: .text) ?? ""
        why = try c.decodeIfPresent(String.self, forKey: .why) ?? ""
        source = (try? c.decodeIfPresent(IdeaSource.self, forKey: .source)) ?? IdeaSource()
        sources = (try? c.decodeIfPresent([IdeaSource].self, forKey: .sources)) ?? []
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "captured"
        candidateVersion = try c.decodeIfPresent(String.self, forKey: .candidateVersion)
        candidateNote = try c.decodeIfPresent(String.self, forKey: .candidateNote) ?? ""
        linkedDraftIds = (try? c.decodeIfPresent([String].self, forKey: .linkedDraftIds)) ?? []
        occurrences = max(1, try c.decodeIfPresent(Int.self, forKey: .occurrences) ?? 1)
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
        updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt)
        revision = max(1, try c.decodeIfPresent(Int.self, forKey: .revision) ?? 1)
    }

    public var isFromAgent: Bool {
        source.role != "owner"
    }
}

public struct IdeaListResponse: Codable, Sendable {
    public let nodeId: String
    public let projectId: String
    public let projectUid: String
    public let ideaCaptureMuted: Bool
    public let ideas: [ProjectIdea]

    enum CodingKeys: String, CodingKey {
        case ideas
        case nodeId = "node_id"
        case projectId = "project_id"
        case projectUid = "project_uid"
        case ideaCaptureMuted = "idea_capture_muted"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decode(String.self, forKey: .nodeId)
        projectId = try c.decode(String.self, forKey: .projectId)
        projectUid = try c.decodeIfPresent(String.self, forKey: .projectUid) ?? ""
        ideaCaptureMuted = try c.decodeIfPresent(Bool.self, forKey: .ideaCaptureMuted) ?? false
        ideas = try c.decodeIfPresent([ProjectIdea].self, forKey: .ideas) ?? []
    }
}

public struct IdeaCreateResponse: Codable, Sendable {
    public let nodeId: String
    public let created: Bool
    public let idea: ProjectIdea

    enum CodingKeys: String, CodingKey {
        case created, idea
        case nodeId = "node_id"
    }
}

public struct ProjectConsultExchange: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(ts)::\(ideaIds.joined(separator: ","))" }
    public let mode: String
    public let ts: String
    public let author: String
    public let ideaIds: [String]
    public let question: String
    public let reply: String
    public let modelStatus: String
    public let authorizedExecution: Bool

    enum CodingKeys: String, CodingKey {
        case mode, ts, author, question, reply
        case ideaIds = "idea_ids"
        case modelStatus = "model_status"
        case authorizedExecution = "authorized_execution"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "idea_explore"
        ts = try c.decodeIfPresent(String.self, forKey: .ts) ?? ""
        author = try c.decodeIfPresent(String.self, forKey: .author) ?? "owner"
        ideaIds = try c.decodeIfPresent([String].self, forKey: .ideaIds) ?? []
        question = try c.decodeIfPresent(String.self, forKey: .question) ?? ""
        reply = try c.decodeIfPresent(String.self, forKey: .reply) ?? ""
        modelStatus = try c.decodeIfPresent(String.self, forKey: .modelStatus) ?? "model_unavailable"
        authorizedExecution = try c.decodeIfPresent(Bool.self, forKey: .authorizedExecution) ?? false
    }
}

public struct IdeaExploreResponse: Codable, Sendable {
    public let nodeId: String
    public let projectId: String
    public let projectUid: String
    public let exchange: ProjectConsultExchange

    enum CodingKeys: String, CodingKey {
        case exchange
        case nodeId = "node_id"
        case projectId = "project_id"
        case projectUid = "project_uid"
    }
}

public struct IdeaSettingsResponse: Codable, Sendable {
    public let nodeId: String
    public let projectId: String
    public let projectUid: String
    public let ideaCaptureMuted: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case projectId = "project_id"
        case projectUid = "project_uid"
        case ideaCaptureMuted = "idea_capture_muted"
    }
}

public struct IdeaVisionHandoff: Equatable, Sendable {
    public let nodeId: String
    public let projectId: String
    public let ideaIds: [String]
    public let suggestedVision: String

    public init(nodeId: String, projectId: String, ideaIds: [String], suggestedVision: String) {
        self.nodeId = nodeId
        self.projectId = projectId
        self.ideaIds = ideaIds
        self.suggestedVision = suggestedVision
    }
}

// MARK: - Host chat and per-device push

public struct ChatThread: Codable, Identifiable, Hashable, Sendable {
    public var id: String { threadId }
    public let threadId: String
    public let title: String
    public let projectId: String?
    public let projectUid: String?
    public let createdAt: String
    public let updatedAt: String
    public let messageCount: Int
    public let lastMessagePreview: String
    public let linkedDraftIds: [String]

    enum CodingKeys: String, CodingKey {
        case threadId = "thread_id", title, projectId = "project_id", projectUid = "project_uid"
        case createdAt = "created_at", updatedAt = "updated_at", messageCount = "message_count"
        case lastMessagePreview = "last_message_preview", linkedDraftIds = "linked_draft_ids"
    }
}

public struct ChatMessage: Codable, Identifiable, Hashable, Sendable {
    public enum Role: String, Codable, Sendable { case user, assistant }
    public var id: String { messageId }
    public let messageId: String
    public let role: Role
    public let content: String
    public let createdAt: String
    public let modelStatus: String?

    enum CodingKeys: String, CodingKey {
        case messageId = "message_id", role, content, createdAt = "created_at", modelStatus = "model_status"
    }
}

public struct PushStatus: Codable, Equatable, Sendable {
    public let registered: Bool
    public let apnsConfigured: Bool
    public let environment: String?
    public var active: Bool { registered && apnsConfigured }

    enum CodingKeys: String, CodingKey {
        case registered, apnsConfigured = "apns_configured", environment
    }
}
