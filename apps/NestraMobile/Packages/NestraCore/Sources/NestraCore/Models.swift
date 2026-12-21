import Foundation

private extension KeyedDecodingContainer {
    func requiredText(_ key: Key) throws -> String {
        let value = try decode(String.self, forKey: key)
        guard !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: key, in: self, debugDescription: "Expected nonempty text")
        }
        return value
    }
}

public enum NestraError: Error, LocalizedError, Sendable, Equatable {
    case invalidOrigin(String)
    case invalidPairingURI(String)
    case expiredPairingCode
    case missingToken(String)
    case unauthorized(String)
    case forbidden(String)
    case manualReviewRequired(String)
    case permissionsChanged
    case actionUnavailable
    case staleClimb
    case httpError(Int, String)
    case redirectBlocked(String)
    case nodeMismatch(expected: String, actual: String)
    case invalidImagePayload
    case biometricsUnavailable(String)
    case biometricsFailed(String)
    case decodingFailed(String)
    case networkFailure(String)
    case requestTimedOut

    public var errorDescription: String? {
        switch self {
        case .invalidOrigin(let msg): return "Invalid origin: \(msg)"
        case .invalidPairingURI(let msg): return "Invalid pairing payload: \(msg)"
        case .expiredPairingCode: return "Pairing code has expired. Generate a fresh code on your Nestra host."
        case .missingToken(let node): return "No Keychain credential found for node \(node)."
        case .unauthorized(let msg): return "Session unauthorized or revoked (\(msg)). Pair this device again."
        case .permissionsChanged: return "Your Mac updated this device’s permissions."
        case .actionUnavailable: return "This action is no longer available. Refresh to see the latest state."
        case .staleClimb: return "Optimization state changed on your Mac. Refreshed the latest snapshot."
        case .forbidden(let msg): return "Permission denied: \(msg)"
        case .manualReviewRequired(let reason):
            let notice = "Review and approve custom verification checks on your Mac first."
            return reason.isEmpty ? notice : "\(notice) \(reason)"
        case .httpError(let code, let msg): return "Server returned HTTP \(code): \(msg)"
        case .redirectBlocked(let dest): return "Blocked unsafe redirect to \(dest)"
        case .nodeMismatch(let expected, let actual): return "Node ID mismatch (expected \(expected), got \(actual))"
        case .invalidImagePayload: return "Evidence image failed PNG validation."
        case .biometricsUnavailable(let msg): return "Biometric authentication unavailable: \(msg)"
        case .biometricsFailed(let msg): return "Biometric verification failed: \(msg)"
        case .decodingFailed(let msg): return "Invalid server response: \(msg)"
        case .networkFailure(let msg): return "Network error: \(msg)"
        case .requestTimedOut: return "Request timed out. Check if your Mac is busy and try again."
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
    public let role: String?
    public let permissionsRevision: Int
    public let credentialGeneration: Int

    public init(
        nodeId: String,
        origin: String,
        displayName: String,
        deviceId: String,
        scopes: [String],
        pairedAt: Date = Date(),
        role: String? = nil,
        permissionsRevision: Int = 0,
        credentialGeneration: Int = 0
    ) {
        self.nodeId = nodeId
        self.origin = origin
        self.displayName = displayName
        self.deviceId = deviceId
        self.scopes = scopes.sorted()
        self.pairedAt = pairedAt
        self.role = role
        self.permissionsRevision = permissionsRevision
        self.credentialGeneration = credentialGeneration
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        try self.init(
            nodeId: c.decode(String.self, forKey: .nodeId),
            origin: c.decode(String.self, forKey: .origin),
            displayName: c.decode(String.self, forKey: .displayName),
            deviceId: c.decode(String.self, forKey: .deviceId),
            scopes: c.decode([String].self, forKey: .scopes),
            pairedAt: c.decode(Date.self, forKey: .pairedAt),
            role: c.decodeIfPresent(String.self, forKey: .role),
            permissionsRevision: c.decodeIfPresent(Int.self, forKey: .permissionsRevision) ?? 0,
            credentialGeneration: c.decodeIfPresent(Int.self, forKey: .credentialGeneration) ?? 0
        )
    }

    public func withUpdatedPermissions(scopes: [String], role: String?, permissionsRevision: Int,
                                       credentialGeneration: Int) -> PairedNodeConfig {
        PairedNodeConfig(nodeId: nodeId, origin: origin, displayName: displayName, deviceId: deviceId,
                         scopes: scopes, pairedAt: pairedAt, role: role,
                         permissionsRevision: permissionsRevision, credentialGeneration: credentialGeneration)
    }

    func samePairing(as other: PairedNodeConfig) -> Bool {
        id == other.id && origin == other.origin && deviceId == other.deviceId && pairedAt == other.pairedAt
    }

    public func hasScope(_ scope: String) -> Bool {
        ["read", "chat", "code_read", "decide", "admin"].contains(scope) && scopes.contains(scope)
    }

    public var canViewDrafts: Bool { hasScope("chat") || hasScope("decide") }

    public static let projectSetupRequiredScopes = ["chat", "code_read", "decide", "read"]
    public static let sharedFoldersRequiredScopes = projectSetupRequiredScopes
    public var canSetupProjects: Bool {
        Self.projectSetupRequiredScopes.allSatisfy(hasScope)
    }
    public var canManageSharedFolders: Bool {
        Self.sharedFoldersRequiredScopes.allSatisfy(hasScope)
    }

    public var roleTitle: String {
        switch role {
        case "owner": return "Owner"
        case "advisor": return "Advisor"
        case "viewer": return "Viewer"
        case nil:
            switch scopes {
            case ["chat", "code_read", "decide", "read"]: return "Owner"
            case ["chat", "read"]: return "Advisor"
            case ["read"]: return "Viewer"
            default: return "Custom"
            }
        default: return "Custom"
        }
    }
}

public struct NodeInfo: Decodable, Sendable {
    public struct HostUpdate: Decodable, Sendable {
        public let workerVersion: String?
        enum CodingKeys: String, CodingKey { case workerVersion = "worker_version" }
    }
    public let hostUpdate: HostUpdate?
    public let nodeId: String?
    public let version: String?
    public let capabilities: [String]?
    public let deviceId: String?
    public let role: String?
    public let scopes: [String]?
    public let permissionsRevision: Int?
    public let credentialGeneration: Int?

    enum CodingKeys: String, CodingKey {
        case version, capabilities, role, scopes
        case hostUpdate = "host_update"
        case nodeId = "node_id"
        case deviceId = "device_id"
        case permissionsRevision = "permissions_revision"
        case credentialGeneration = "credential_generation"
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

    public init(
        projectId: String,
        projectUid: String? = nil,
        name: String? = nil,
        label: String? = nil,
        headSha: String? = nil,
        hasPlan: Bool = false,
        ideaCaptureMuted: Bool = false,
        registeredAt: String? = nil
    ) {
        self.projectId = projectId
        self.projectUid = projectUid
        let resolvedLabel = label ?? name ?? projectId
        self.label = resolvedLabel
        self.name = name ?? resolvedLabel
        self.headSha = headSha
        self.hasPlan = hasPlan
        self.ideaCaptureMuted = ideaCaptureMuted
        self.registeredAt = registeredAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        projectId = try c.requiredText(.projectId)
        projectUid = try c.decodeIfPresent(String.self, forKey: .projectUid)
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? projectId
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? label
        headSha = try c.decodeIfPresent(String.self, forKey: .headSha)
        hasPlan = try c.decodeIfPresent(Bool.self, forKey: .hasPlan) ?? false
        ideaCaptureMuted = try c.decodeIfPresent(Bool.self, forKey: .ideaCaptureMuted) ?? false
        registeredAt = try c.decodeIfPresent(String.self, forKey: .registeredAt)
    }
}

public enum ConsensusStatus: String, Codable, Hashable, Sendable {
    case verifiedDual = "verified_dual"
    case singleModel = "single_model"
    case divergent = "divergent"
    case unverified = "unverified"
}

public struct SeamOptionEvidence: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(reviewer)::\(option)" }
    public let option: String
    public let reviewer: String
    public let verdict: String?
    public let summary: String
    public let consequence: String
    public let evidenceRef: String?

    enum CodingKeys: String, CodingKey {
        case option, reviewer, verdict, summary, consequence
        case evidenceRef = "evidence_ref"
    }

    public init(
        option: String,
        reviewer: String,
        verdict: String? = nil,
        summary: String,
        consequence: String,
        evidenceRef: String? = nil
    ) {
        self.option = option
        self.reviewer = reviewer
        self.verdict = verdict
        self.summary = summary
        self.consequence = consequence
        self.evidenceRef = evidenceRef
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        option = try c.requiredText(.option)
        reviewer = try c.requiredText(.reviewer).lowercased()
        verdict = try c.decodeIfPresent(String.self, forKey: .verdict)
        summary = try c.requiredText(.summary)
        consequence = try c.requiredText(.consequence)
        evidenceRef = try c.decodeIfPresent(String.self, forKey: .evidenceRef)
    }
}

public struct SeamComparison: Codable, Hashable, Sendable {
    public let questionId: String
    public let consensusStatus: ConsensusStatus
    public let options: [SeamOptionEvidence]

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id"
        case consensusStatus = "consensus_status"
        case options
    }

    public init(questionId: String, consensusStatus: ConsensusStatus = .divergent, options: [SeamOptionEvidence]) {
        self.questionId = questionId
        self.consensusStatus = consensusStatus
        self.options = options
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        questionId = try c.requiredText(.questionId)
        consensusStatus = (try? c.decodeIfPresent(ConsensusStatus.self, forKey: .consensusStatus)) ?? .divergent
        options = try c.decodeIfPresent([SeamOptionEvidence].self, forKey: .options) ?? []
    }

    public var hasDualOptions: Bool {
        for i in options.indices {
            for j in options.indices where j > i {
                if options[i].reviewer != options[j].reviewer && options[i].option != options[j].option {
                    return true
                }
            }
        }
        return false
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

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        questionId = try c.requiredText(.questionId)
        prompt = try c.requiredText(.prompt)
        milestone = try c.decodeIfPresent(String.self, forKey: .milestone)
        seq = try c.decode(Int.self, forKey: .seq)
        openedAt = try c.decodeIfPresent(String.self, forKey: .openedAt)
        options = try c.decodeIfPresent([String].self, forKey: .options)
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
    public let primaryImage: String?
    public let consensusStatus: ConsensusStatus
    public let seamComparison: SeamComparison?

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
        case primaryImage = "primary_image"
        case consensusStatus = "consensus_status"
        case seamComparison = "seam_comparison"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        runKey = try c.requiredText(.runKey)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        runId = try c.requiredText(.runId)
        status = try c.requiredText(.status)
        persistedStatus = try c.decodeIfPresent(String.self, forKey: .persistedStatus)
        let decodedRunning = try c.decodeIfPresent(Bool.self, forKey: .isRunning)
        rawIsRunning = decodedRunning
        isRunning = decodedRunning ?? false
        goal = try c.decodeIfPresent(String.self, forKey: .goal) ?? "Untitled mission"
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
        primaryImage = try c.decodeIfPresent(String.self, forKey: .primaryImage)
        consensusStatus = (try? c.decodeIfPresent(ConsensusStatus.self, forKey: .consensusStatus)) ?? .unverified
        seamComparison = try? c.decodeIfPresent(SeamComparison.self, forKey: .seamComparison)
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
        try c.encodeIfPresent(primaryImage, forKey: .primaryImage)
        try c.encode(consensusStatus, forKey: .consensusStatus)
        try c.encodeIfPresent(seamComparison, forKey: .seamComparison)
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

    public var hasLiveActivity: Bool { isRunning && status == "RUNNING" }

    public var ownerPriority: Int {
        if openQuestion != nil || status == "WAITING_FOR_OWNER" { return 0 }
        if status == "BLOCKED" || status == "STALLED" { return 1 }
        if hasLiveActivity { return 2 }
        if ["APPROVED", "INTERRUPTED", "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED"].contains(status) { return 3 }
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
    public let check: [String]?
    public let status: String
    public let commitSha: String?
    public let attempt: Int
    public let lastError: String

    enum CodingKeys: String, CodingKey {
        case id, title, task, covers, risk, check, status, attempt
        case commitSha = "commit_sha"
        case lastError = "last_error"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.requiredText(.id)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? id
        task = try c.decodeIfPresent(String.self, forKey: .task) ?? ""
        covers = try c.decodeIfPresent([String].self, forKey: .covers) ?? []
        risk = try c.decodeIfPresent([String].self, forKey: .risk) ?? []
        check = try c.decodeIfPresent([String].self, forKey: .check)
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

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.requiredText(.id)
        text = try c.requiredText(.text)
        check = try c.decodeIfPresent([String].self, forKey: .check)
        behavioral = try c.decodeIfPresent(Bool.self, forKey: .behavioral)
    }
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
    public let questionId: String
    public let answer: String
    public let idempotencyKey: String
    public let expectedStateSeq: Int
    public let answeredAt: String?

    enum CodingKeys: String, CodingKey {
        case questionId = "question_id"
        case answer
        case idempotencyKey = "idempotency_key"
        case expectedStateSeq = "expected_state_seq"
        case answeredAt = "answered_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        questionId = try c.requiredText(.questionId)
        answer = try c.requiredText(.answer)
        idempotencyKey = try c.requiredText(.idempotencyKey)
        expectedStateSeq = try c.decode(Int.self, forKey: .expectedStateSeq)
        answeredAt = try c.decodeIfPresent(String.self, forKey: .answeredAt)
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

public struct LiveActivityStep: Codable, Sendable, Identifiable, Equatable {
    public let id: String
    public let ts: String
    public let actor: String
    public let phase: String
    public let summary: String
}

public struct LiveActivityUpdate: Decodable, Sendable {
    public let nodeId: String
    public let runKey: String
    public let isRunning: Bool
    public let liveActivity: [LiveActivityStep]

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case isRunning = "is_running"
        case liveActivity = "live_activity"
    }
}

public struct InterventionPatternSummary: Codable, Sendable, Equatable {
    public struct Pattern: Codable, Sendable, Identifiable, Equatable {
        public var id: String { "\(category)-\(fingerprint)" }
        public let category: String
        public let fingerprint: String
        public let count: Int
        public let whyNeeded: String
        public let lastSeen: String
        public let automatable: Bool
        public let suggestedAutomation: String?

        enum CodingKeys: String, CodingKey {
            case category, fingerprint, count, automatable
            case whyNeeded = "why_needed"
            case lastSeen = "last_seen"
            case suggestedAutomation = "suggested_automation"
        }
    }

    public let nodeId: String
    public struct Incident: Codable, Sendable, Identifiable, Equatable {
        public let id: String
        public let ts: String
        public let updatedAt: String?
        public let status: String?
        public let taskSummary: String?
        public let whatUserDid: String
        public let whyNeeded: String
        public let runId: String?
        public let milestone: String?
        public let session: String?

        enum CodingKeys: String, CodingKey {
            case ts, status, milestone, session
            case id = "intervention_id", updatedAt = "updated_at", runId = "run_id"
            case whatUserDid = "what_user_did", whyNeeded = "why_needed", taskSummary = "task_summary"
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.requiredText(.id)
            ts = try c.requiredText(.ts)
            updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt)
            status = try c.decodeIfPresent(String.self, forKey: .status)
            taskSummary = try c.decodeIfPresent(String.self, forKey: .taskSummary)
            whatUserDid = try c.requiredText(.whatUserDid)
            whyNeeded = try c.requiredText(.whyNeeded)
            runId = try c.decodeIfPresent(String.self, forKey: .runId)
            milestone = try c.decodeIfPresent(String.self, forKey: .milestone)
            if let number = try? c.decode(Int.self, forKey: .session) {
                session = String(number)
            } else {
                session = try c.decodeIfPresent(String.self, forKey: .session)
            }
        }
    }

    public let projectUid: String?
    public let recent: [Incident]?
    public let delegatableFriction: [Pattern]
    public let ownerDecisions: [Pattern]

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case recent, projectUid = "project_uid"
        case delegatableFriction = "delegatable_friction"
        case ownerDecisions = "owner_decisions"
    }
}

public struct RunDetail: Codable, Sendable {
    public let nodeId: String?
    public let projectId: String?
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
    public let approvedAt: String?
    public let wallLimitS: Double
    public let evidence: EvidenceSummary
    public let journal: [JournalEntryView]
    public let liveActivity: [LiveActivityStep]
    public let digest: MorningDigest?
    public let openQuestion: OpenQuestion?
    public let pendingAnswers: [PendingInboxAnswer]
    public let answeredQuestions: [String: AnsweredQuestionRecord]
    public let committedAnswersByIdem: [String: AnsweredQuestionRecord]
    public let rawIsRunning: Bool?
    public let rawSessionsUsed: Int?
    public let primaryImage: String?
    public let consensusStatus: ConsensusStatus
    public let seamComparison: SeamComparison?
    public let climb: ClimbSnapshot?
    public let pipeline: PipelineSnapshot?
    public let presentation: RunPresentation?

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case projectId = "project_id"
        case runKey = "run_key"
        case hostName = "host_name"
        case runId = "run_id"
        case status
        case persistedStatus = "persisted_status"
        case isRunning = "is_running"
        case reason, goal, branch, milestones, evidence, journal, digest, climb, pipeline, presentation
        case liveActivity = "live_activity"
        case milestonesDone = "milestones_done"
        case milestonesTotal = "milestones_total"
        case sessionsUsed = "sessions_used"
        case sessionsLimit = "sessions_limit"
        case wallUsedS = "wall_used_s"
        case approvedAt = "approved_at"
        case wallLimitS = "wall_limit_s"
        case openQuestion = "open_question"
        case pendingAnswers = "pending_answers"
        case answeredQuestions = "answered_questions"
        case committedAnswersByIdem = "committed_answers_by_idem"
        case primaryImage = "primary_image"
        case consensusStatus = "consensus_status"
        case seamComparison = "seam_comparison"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        projectId = try c.decodeIfPresent(String.self, forKey: .projectId)
        runKey = try c.requiredText(.runKey)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        runId = try c.requiredText(.runId)
        status = try c.requiredText(.status)
        persistedStatus = try c.decodeIfPresent(String.self, forKey: .persistedStatus)
        let decodedRunning = try c.decodeIfPresent(Bool.self, forKey: .isRunning)
        rawIsRunning = decodedRunning
        isRunning = decodedRunning ?? false
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        goal = try c.requiredText(.goal)
        branch = try c.decodeIfPresent(String.self, forKey: .branch)
        milestones = try c.decodeIfPresent([MilestoneView].self, forKey: .milestones) ?? []
        milestonesDone = try c.decodeIfPresent(Int.self, forKey: .milestonesDone) ?? 0
        milestonesTotal = try c.decodeIfPresent(Int.self, forKey: .milestonesTotal) ?? 0
        let decodedSessions = try c.decodeIfPresent(Int.self, forKey: .sessionsUsed)
        rawSessionsUsed = decodedSessions
        sessionsUsed = decodedSessions ?? 0
        sessionsLimit = try c.decodeIfPresent(Int.self, forKey: .sessionsLimit) ?? 0
        wallUsedS = try c.decodeIfPresent(Double.self, forKey: .wallUsedS) ?? 0
        approvedAt = try c.decodeIfPresent(String.self, forKey: .approvedAt)
        wallLimitS = try c.decodeIfPresent(Double.self, forKey: .wallLimitS) ?? 0
        evidence = try c.decode(EvidenceSummary.self, forKey: .evidence)
        journal = try c.decodeIfPresent([JournalEntryView].self, forKey: .journal) ?? []
        liveActivity = try c.decodeIfPresent([LiveActivityStep].self, forKey: .liveActivity) ?? []
        do {
            digest = try c.decodeIfPresent(MorningDigest.self, forKey: .digest)
        } catch {
            digest = nil
        }
        openQuestion = try c.decodeIfPresent(OpenQuestion.self, forKey: .openQuestion)
        pendingAnswers = try c.decodeIfPresent([PendingInboxAnswer].self, forKey: .pendingAnswers) ?? []
        answeredQuestions = try c.decodeIfPresent([String: AnsweredQuestionRecord].self, forKey: .answeredQuestions) ?? [:]
        committedAnswersByIdem = try c.decodeIfPresent([String: AnsweredQuestionRecord].self, forKey: .committedAnswersByIdem) ?? [:]
        primaryImage = try c.decodeIfPresent(String.self, forKey: .primaryImage)
        consensusStatus = (try? c.decodeIfPresent(ConsensusStatus.self, forKey: .consensusStatus)) ?? .unverified
        seamComparison = try? c.decodeIfPresent(SeamComparison.self, forKey: .seamComparison)
        climb = try? c.decodeIfPresent(ClimbSnapshot.self, forKey: .climb)
        pipeline = try? c.decodeIfPresent(PipelineSnapshot.self, forKey: .pipeline)
        presentation = try? c.decode(RunPresentation.self, forKey: .presentation)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(nodeId, forKey: .nodeId)
        try c.encodeIfPresent(projectId, forKey: .projectId)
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
        try c.encodeIfPresent(approvedAt, forKey: .approvedAt)
        try c.encode(wallLimitS, forKey: .wallLimitS)
        try c.encode(evidence, forKey: .evidence)
        try c.encode(journal, forKey: .journal)
        try c.encode(liveActivity, forKey: .liveActivity)
        try c.encodeIfPresent(digest, forKey: .digest)
        try c.encodeIfPresent(openQuestion, forKey: .openQuestion)
        try c.encode(pendingAnswers, forKey: .pendingAnswers)
        try c.encode(answeredQuestions, forKey: .answeredQuestions)
        try c.encode(committedAnswersByIdem, forKey: .committedAnswersByIdem)
        try c.encodeIfPresent(primaryImage, forKey: .primaryImage)
        try c.encode(consensusStatus, forKey: .consensusStatus)
        try c.encodeIfPresent(seamComparison, forKey: .seamComparison)
        try c.encodeIfPresent(climb, forKey: .climb)
        try c.encodeIfPresent(pipeline, forKey: .pipeline)
        try c.encodeIfPresent(presentation, forKey: .presentation)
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

    /// A connected event stream can also be replaying a stopped mission.
    public var hasLiveActivity: Bool { isRunning && status == "RUNNING" }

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
        available = try c.decode(Bool.self, forKey: .available)
        baseSha = try c.decodeIfPresent(String.self, forKey: .baseSha)
        headSha = try c.decodeIfPresent(String.self, forKey: .headSha)
        commits = try c.decodeIfPresent([DiffCommit].self, forKey: .commits) ?? []
        files = try c.decodeIfPresent([ChangedFileStat].self, forKey: .files) ?? []
        totalInsertions = try c.decodeIfPresent(Int.self, forKey: .totalInsertions) ?? 0
        totalDeletions = try c.decodeIfPresent(Int.self, forKey: .totalDeletions) ?? 0
        dirtyFiles = try c.decodeIfPresent([String].self, forKey: .dirtyFiles) ?? []
        diffPreview = try c.decode(String.self, forKey: .diffPreview)
        diffTruncated = try c.decodeIfPresent(Bool.self, forKey: .diffTruncated) ?? false
    }
}

public struct InboxItem: Codable, Identifiable, Hashable, Sendable {
    public let managed: Bool
    public var id: String { "\(nodeId)::\(runKey)::\(openQuestion.questionId)::\(openQuestion.seq)" }
    public let nodeId: String
    public let runKey: String
    public let runId: String
    public let hostName: String
    public let status: String
    public let openQuestion: OpenQuestion
    public let decisionState: String
    public let pendingAnswers: [PendingInboxAnswer]
    public let seamComparison: SeamComparison?
    public let consensusStatus: ConsensusStatus

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case runId = "run_id"
        case hostName = "host_name"
        case status
        case openQuestion = "open_question"
        case managed
        case decisionState = "decision_state"
        case pendingAnswers = "pending_answers"
        case seamComparison = "seam_comparison"
        case consensusStatus = "consensus_status"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        runKey = try c.requiredText(.runKey)
        runId = try c.requiredText(.runId)
        hostName = try c.decodeIfPresent(String.self, forKey: .hostName) ?? "node"
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "WAITING_FOR_OWNER"
        openQuestion = try c.decode(OpenQuestion.self, forKey: .openQuestion)
        managed = try c.decodeIfPresent(Bool.self, forKey: .managed) ?? false
        decisionState = try c.decodeIfPresent(String.self, forKey: .decisionState) ?? "open"
        pendingAnswers = try c.decodeIfPresent([PendingInboxAnswer].self, forKey: .pendingAnswers) ?? []
        seamComparison = try? c.decodeIfPresent(SeamComparison.self, forKey: .seamComparison)
        consensusStatus = (try? c.decodeIfPresent(ConsensusStatus.self, forKey: .consensusStatus)) ?? .unverified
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
    public let questionId: String
    public let queued: Bool?
    public let alreadyCommitted: Bool?
    public let idempotencyKey: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case runKey = "run_key"
        case questionId = "question_id"
        case queued
        case alreadyCommitted = "already_committed"
        case idempotencyKey = "idempotency_key"
    }

    public var deliveryState: DecisionDeliveryState {
        if alreadyCommitted == true { return .committed }
        return .queued
    }
}

struct ConsultResponse: Decodable {
    let node_id: String
    let run_key: String
    let entry: ConsultMessage
}

public struct ConsultMessage: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(ts)-\(question)" }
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
        mode = try c.requiredText(.mode)
        ts = try c.requiredText(.ts)
        author = try c.requiredText(.author)
        question = try c.requiredText(.question)
        reply = try c.requiredText(.reply)
        modelStatus = try c.requiredText(.modelStatus)
        authorizedExecution = try c.decode(Bool.self, forKey: .authorizedExecution)
        guard mode == "consult", !authorizedExecution else {
            throw DecodingError.dataCorruptedError(forKey: .mode, in: c, debugDescription: "Expected a read-only exchange")
        }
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
    public let reviewedOnMac: Bool
    public let executionGate: String?
    public let executionGateReason: String?
    public let schemaVersion: String?
    public let planKind: String?
    public let climb: ClimbObjective?

    public var isHillClimb: Bool {
        planKind == "hill_climb" || climb != nil
    }

    enum CodingKeys: String, CodingKey {
        case draftId = "draft_id"
        case version, immutable, goal, milestones, criteria, permissions, limits, secrets, approved, climb
        case nodeId = "node_id"
        case projectId = "project_id"
        case baseCommit = "base_commit"
        case planSha256 = "plan_sha256"
        case suggestedRunId = "suggested_run_id"
        case plannerStatus = "planner_status"
        case createdAt = "created_at"
        case approvedRunKey = "approved_run_key"
        case reviewedOnMac = "reviewed_on_mac"
        case executionGate = "execution_gate"
        case executionGateReason = "execution_gate_reason"
        case schemaVersion = "schema_version"
        case planKind = "plan_kind"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        draftId = try c.requiredText(.draftId)
        version = try c.decodeIfPresent(Int.self, forKey: .version) ?? 1
        immutable = try c.decode(Bool.self, forKey: .immutable)
        nodeId = try c.requiredText(.nodeId)
        projectId = try c.decodeIfPresent(String.self, forKey: .projectId)
        baseCommit = try c.requiredText(.baseCommit)
        planSha256 = try c.requiredText(.planSha256)
        suggestedRunId = try c.decodeIfPresent(String.self, forKey: .suggestedRunId)
        plannerStatus = try c.decodeIfPresent(String.self, forKey: .plannerStatus) ?? "model_unavailable"
        goal = try c.requiredText(.goal)
        milestones = try c.decode([MilestoneView].self, forKey: .milestones)
        criteria = try c.decode([CriterionView].self, forKey: .criteria)
        permissions = try c.decodeIfPresent(DraftPermissions.self, forKey: .permissions)
        limits = try c.decodeIfPresent(DraftLimits.self, forKey: .limits)
        secrets = try c.decodeIfPresent([String].self, forKey: .secrets) ?? []
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
        approved = try c.decode(Bool.self, forKey: .approved)
        approvedRunKey = try c.decodeIfPresent(String.self, forKey: .approvedRunKey)
        reviewedOnMac = try c.decodeIfPresent(Bool.self, forKey: .reviewedOnMac) ?? false
        executionGate = try c.decodeIfPresent(String.self, forKey: .executionGate)
        executionGateReason = try c.decodeIfPresent(String.self, forKey: .executionGateReason)
        schemaVersion = try c.decodeIfPresent(String.self, forKey: .schemaVersion)
        planKind = try c.decodeIfPresent(String.self, forKey: .planKind)
        climb = try c.decodeIfPresent(ClimbObjective.self, forKey: .climb)
        if approved && (approvedRunKey ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            throw DecodingError.dataCorruptedError(forKey: .approvedRunKey, in: c, debugDescription: "Missing approved mission")
        }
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
        approvedRunKey: String?,
        reviewedOnMac: Bool = false,
        executionGate: String? = nil,
        executionGateReason: String? = nil,
        schemaVersion: String? = nil,
        planKind: String? = nil,
        climb: ClimbObjective? = nil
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
        self.reviewedOnMac = reviewedOnMac
        self.executionGate = executionGate
        self.executionGateReason = executionGateReason
        self.schemaVersion = schemaVersion
        self.planKind = planKind
        self.climb = climb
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
            approvedRunKey: runKey,
            reviewedOnMac: reviewedOnMac,
            executionGate: executionGate,
            executionGateReason: executionGateReason,
            schemaVersion: schemaVersion,
            planKind: planKind,
            climb: climb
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
    public let nodeId: String?
    public let runKey: String?
    enum CodingKeys: String, CodingKey {
        case ok, started, stopped, archived, noop, status, message, error
        case nodeId = "node_id"
        case runKey = "run_key"
    }

    public let ok: Bool
    public let started: Bool?
    public let stopped: Bool?
    public let archived: Bool?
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

    public func liveActivityUpdate(nodeId: String, runKey: String) -> LiveActivityUpdate? {
        guard event == "live_activity",
              let update = try? JSONDecoder().decode(LiveActivityUpdate.self, from: Data(data.utf8)),
              update.nodeId == nodeId, update.runKey == runKey else { return nil }
        return update
    }

    public func climbUpdate(nodeId: String, runKey: String) -> ClimbSnapshot? {
        guard event == "climb",
              let payload = try? JSONDecoder().decode(ClimbStreamPayload.self, from: Data(data.utf8)),
              payload.runKey == runKey else { return nil }
        if let payloadNodeId = payload.nodeId, !payloadNodeId.isEmpty, payloadNodeId != nodeId {
            return nil
        }
        return payload.climb
    }

    public func pipelineUpdate(nodeId: String, runKey: String) -> PipelineSnapshot? {
        guard event == "pipeline",
              let payload = try? JSONDecoder().decode(PipelineStreamPayload.self, from: Data(data.utf8)),
              payload.runKey == runKey else { return nil }
        if let payloadNodeId = payload.nodeId, !payloadNodeId.isEmpty, payloadNodeId != nodeId {
            return nil
        }
        return payload.pipeline
    }

    /// Worker frames advance the replay cursor. Only journal changes need a new detail request.
    public var shouldTriggerDetailRefresh: Bool {
        switch event {
        case "activity":
            struct Activity: Decodable { let source: String }
            let record = try? JSONDecoder().decode(Activity.self, from: Data(data.utf8))
            return record?.source != "worker" && record?.source != "challenge"
        case "snapshot", "journal", "snapshot_reset":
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
        id = try c.requiredText(.id)
        projectUid = try c.requiredText(.projectUid)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "idea"
        text = try c.requiredText(.text)
        why = try c.decodeIfPresent(String.self, forKey: .why) ?? ""
        source = try c.decodeIfPresent(IdeaSource.self, forKey: .source) ?? IdeaSource()
        sources = try c.decodeIfPresent([IdeaSource].self, forKey: .sources) ?? []
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "captured"
        candidateVersion = try c.decodeIfPresent(String.self, forKey: .candidateVersion)
        candidateNote = try c.decodeIfPresent(String.self, forKey: .candidateNote) ?? ""
        linkedDraftIds = try c.decodeIfPresent([String].self, forKey: .linkedDraftIds) ?? []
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
        nodeId = try c.requiredText(.nodeId)
        projectId = try c.requiredText(.projectId)
        projectUid = try c.requiredText(.projectUid)
        ideaCaptureMuted = try c.decodeIfPresent(Bool.self, forKey: .ideaCaptureMuted) ?? false
        ideas = try c.decode([ProjectIdea].self, forKey: .ideas)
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
        mode = try c.requiredText(.mode)
        ts = try c.requiredText(.ts)
        author = try c.requiredText(.author)
        ideaIds = try c.decode([String].self, forKey: .ideaIds)
        question = try c.decode(String.self, forKey: .question) // Optional prompt, included even when empty.
        reply = try c.requiredText(.reply)
        modelStatus = try c.requiredText(.modelStatus)
        authorizedExecution = try c.decode(Bool.self, forKey: .authorizedExecution)
        guard mode == "idea_explore", !authorizedExecution else {
            throw DecodingError.dataCorruptedError(forKey: .mode, in: c, debugDescription: "Expected a read-only exchange")
        }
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

public struct SuggestedAction: Codable, Identifiable, Hashable, Sendable {
    public let id: String
    public let kind: String
    public let label: String
    public let consumedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, kind, label
        case consumedAt = "consumed_at"
    }

    public init(id: String, kind: String, label: String, consumedAt: String? = nil) {
        self.id = id
        self.kind = kind
        self.label = label
        self.consumedAt = consumedAt
    }

    public var isConsumed: Bool {
        guard let consumedAt else { return false }
        return !consumedAt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

public struct NegotiateDiagnostic: Codable, Hashable, Sendable {
    public let partner: String
    public let stage: String
    public let reason: String
    public let attempt: Int
    public let elapsedS: Double
    public let limitS: Double

    enum CodingKeys: String, CodingKey {
        case partner, stage, reason, attempt
        case elapsedS = "elapsed_s"
        case limitS = "limit_s"
    }

    public init(
        partner: String,
        stage: String,
        reason: String,
        attempt: Int = 1,
        elapsedS: Double = 0,
        limitS: Double = 0
    ) {
        self.partner = partner
        self.stage = stage
        self.reason = reason
        self.attempt = max(1, attempt)
        self.elapsedS = max(0, elapsedS)
        self.limitS = max(0, limitS)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        partner = try c.decodeIfPresent(String.self, forKey: .partner) ?? ""
        stage = try c.decodeIfPresent(String.self, forKey: .stage) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        attempt = max(1, (try? c.decodeIfPresent(Int.self, forKey: .attempt)) ?? 1)
        elapsedS = max(0, (try? c.decodeIfPresent(Double.self, forKey: .elapsedS)) ?? 0)
        limitS = max(0, (try? c.decodeIfPresent(Double.self, forKey: .limitS)) ?? 0)
    }
}

public struct NegotiateSummary: Codable, Hashable, Sendable {
    public let consensus: String
    public let neonVerdict: String
    public let astraVerdict: String
    public let vetoes: [String]
    public let callsUsed: Int
    public let planSha256: String?
    public let stage: String?
    public let resumable: Bool?
    public let resumed: Bool?
    public let diagnostics: [NegotiateDiagnostic]?

    enum CodingKeys: String, CodingKey {
        case consensus, neonVerdict = "neon_verdict", astraVerdict = "astra_verdict"
        case vetoes, callsUsed = "calls_used", planSha256 = "plan_sha256"
        case stage, resumable, resumed, diagnostics
    }

    public init(
        consensus: String,
        neonVerdict: String,
        astraVerdict: String,
        vetoes: [String] = [],
        callsUsed: Int = 0,
        planSha256: String? = nil,
        stage: String? = nil,
        resumable: Bool? = nil,
        resumed: Bool? = nil,
        diagnostics: [NegotiateDiagnostic]? = nil
    ) {
        self.consensus = consensus
        self.neonVerdict = neonVerdict
        self.astraVerdict = astraVerdict
        self.vetoes = vetoes
        self.callsUsed = callsUsed
        self.planSha256 = planSha256
        self.stage = stage
        self.resumable = resumable
        self.resumed = resumed
        self.diagnostics = diagnostics
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        consensus = try c.decode(String.self, forKey: .consensus)
        neonVerdict = try c.decodeIfPresent(String.self, forKey: .neonVerdict) ?? ""
        astraVerdict = try c.decodeIfPresent(String.self, forKey: .astraVerdict) ?? ""
        vetoes = try c.decodeIfPresent([String].self, forKey: .vetoes) ?? []
        callsUsed = try c.decodeIfPresent(Int.self, forKey: .callsUsed) ?? 0
        planSha256 = try c.decodeIfPresent(String.self, forKey: .planSha256)
        stage = try c.decodeIfPresent(String.self, forKey: .stage)
        resumable = try c.decodeIfPresent(Bool.self, forKey: .resumable)
        resumed = try c.decodeIfPresent(Bool.self, forKey: .resumed)
        diagnostics = try? c.decodeIfPresent([NegotiateDiagnostic].self, forKey: .diagnostics)
    }

    public var isResumable: Bool { resumable == true }
    public var wasResumed: Bool { resumed == true }
    public var diagnosticEntries: [NegotiateDiagnostic] { diagnostics ?? [] }
}

public struct DraftFailureInfo: Codable, Hashable, Sendable {
    public let error: String
    public let message: String

    public init(error: String, message: String) {
        self.error = error
        self.message = message
    }
}

public struct LinkedThreadRun: Codable, Hashable, Sendable {
    public let draftId: String
    public let runKey: String
    public let nodeId: String
    public let linkedAt: String

    enum CodingKeys: String, CodingKey {
        case draftId = "draft_id", runKey = "run_key", nodeId = "node_id", linkedAt = "linked_at"
    }
}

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
    public let language: String?
    public let linkedRuns: [LinkedThreadRun]?

    enum CodingKeys: String, CodingKey {
        case threadId = "thread_id", title, projectId = "project_id", projectUid = "project_uid"
        case createdAt = "created_at", updatedAt = "updated_at", messageCount = "message_count"
        case lastMessagePreview = "last_message_preview", linkedDraftIds = "linked_draft_ids"
        case language
        case linkedRuns = "linked_runs"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        threadId = try c.requiredText(.threadId)
        title = try c.requiredText(.title)
        projectId = try c.decodeIfPresent(String.self, forKey: .projectId)
        projectUid = try c.decodeIfPresent(String.self, forKey: .projectUid)
        createdAt = try c.requiredText(.createdAt)
        updatedAt = try c.requiredText(.updatedAt)
        messageCount = try c.decode(Int.self, forKey: .messageCount)
        lastMessagePreview = try c.decode(String.self, forKey: .lastMessagePreview)
        linkedDraftIds = try c.decode([String].self, forKey: .linkedDraftIds)
        language = try c.decodeIfPresent(String.self, forKey: .language)
        linkedRuns = try c.decodeIfPresent([LinkedThreadRun].self, forKey: .linkedRuns)
    }
}

public struct TurnContext: Codable, Hashable, Sendable {
    public let runKey: String?
    public let runId: String?
    public let title: String?
    public let ideaIds: [String]?

    enum CodingKeys: String, CodingKey {
        case runKey = "run_key", runId = "run_id", title, ideaIds = "idea_ids"
    }

    public init(runKey: String? = nil, runId: String? = nil, title: String? = nil, ideaIds: [String]? = nil) {
        self.runKey = runKey
        self.runId = runId
        self.title = title
        self.ideaIds = ideaIds
    }
}

public struct ChatPlanCard: Codable, Hashable, Sendable {
    public let draftId: String
    public let projectId: String
    public let goal: String
    public let milestoneCount: Int
    public let planSha256: String
    public let executionGate: String?
    public let executionGateReason: String?
    public let approved: Bool
    public let nodeId: String?
    public let approvedRunKey: String?
    public let planKind: String?
    public let climb: ClimbObjective?

    public var isHillClimb: Bool {
        planKind == "hill_climb" || climb != nil
    }

    enum CodingKeys: String, CodingKey {
        case draftId = "draft_id", projectId = "project_id", goal, climb
        case milestoneCount = "milestone_count", planSha256 = "plan_sha256"
        case executionGate = "execution_gate", executionGateReason = "execution_gate_reason"
        case approved
        case nodeId = "node_id"
        case approvedRunKey = "approved_run_key"
        case planKind = "plan_kind"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        draftId = try c.requiredText(.draftId)
        projectId = try c.requiredText(.projectId)
        goal = try c.requiredText(.goal)
        milestoneCount = try c.decodeIfPresent(Int.self, forKey: .milestoneCount) ?? 0
        planSha256 = try c.requiredText(.planSha256)
        executionGate = try c.decodeIfPresent(String.self, forKey: .executionGate)
        executionGateReason = try c.decodeIfPresent(String.self, forKey: .executionGateReason)
        approved = try c.decodeIfPresent(Bool.self, forKey: .approved) ?? false
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        approvedRunKey = try c.decodeIfPresent(String.self, forKey: .approvedRunKey)
        planKind = try c.decodeIfPresent(String.self, forKey: .planKind)
        climb = try? c.decodeIfPresent(ClimbObjective.self, forKey: .climb)
    }
}

// MARK: - Project Setup (`v0.24.0`)

private func isValidLogicalFolderPath(_ folder: String, allowEmpty: Bool) -> Bool {
    if folder.isEmpty { return allowEmpty }
    guard !folder.hasPrefix("/"), !folder.hasPrefix("~"), !folder.contains("\\") else { return false }
    let parts = folder.split(separator: "/", omittingEmptySubsequences: false)
    return parts.allSatisfy { !$0.isEmpty && $0 != "." && $0 != ".." }
}

public enum ProjectSetupMode: String, Codable, Hashable, Sendable {
    case create
    case existing
}

public enum ProjectSetupGitState: String, Codable, Hashable, Sendable {
    case new
    case empty
    case untracked
    case ready
    case unborn

    public var createsEmptyInitialCommit: Bool {
        self != .ready
    }

    public var leavesExistingFilesOutsideGit: Bool {
        self == .untracked || self == .unborn
    }
}

public struct ProjectSetupFolder: Codable, Identifiable, Hashable, Sendable {
    public var id: String { folder }
    public let name: String
    public let folder: String

    public init(name: String, folder: String) {
        self.name = name
        self.folder = folder
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.requiredText(.name)
        let decodedFolder = try c.requiredText(.folder)
        guard isValidLogicalFolderPath(decodedFolder, allowEmpty: false) else {
            throw DecodingError.dataCorruptedError(
                forKey: .folder,
                in: c,
                debugDescription: "Expected logical folder path"
            )
        }
        folder = decodedFolder
    }
}

public struct ProjectSetupBrowseResponse: Codable, Equatable, Sendable {
    public let nodeId: String
    public let folder: String
    public let folders: [ProjectSetupFolder]
    public let canSelect: Bool
    public let canCreate: Bool
    public let truncated: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case folder
        case folders
        case canSelect = "can_select"
        case canCreate = "can_create"
        case truncated
    }

    public init(
        nodeId: String,
        folder: String,
        folders: [ProjectSetupFolder],
        canSelect: Bool,
        canCreate: Bool,
        truncated: Bool = false
    ) {
        self.nodeId = nodeId
        self.folder = folder
        self.folders = folders
        self.canSelect = canSelect
        self.canCreate = canCreate
        self.truncated = truncated
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        let decodedFolder = try c.decode(String.self, forKey: .folder)
        guard isValidLogicalFolderPath(decodedFolder, allowEmpty: true) else {
            throw DecodingError.dataCorruptedError(
                forKey: .folder,
                in: c,
                debugDescription: "Expected logical folder path"
            )
        }
        folder = decodedFolder
        folders = try c.decode([ProjectSetupFolder].self, forKey: .folders)
        canSelect = try c.decode(Bool.self, forKey: .canSelect)
        canCreate = try c.decode(Bool.self, forKey: .canCreate)
        truncated = try c.decodeIfPresent(Bool.self, forKey: .truncated) ?? false
    }
}

public struct ProjectSetupPreview: Codable, Equatable, Sendable {
    public let nodeId: String
    public let ticket: String
    public let folder: String
    public let label: String
    public let projectId: String
    public let gitState: ProjectSetupGitState
    public let alreadyRegistered: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case ticket
        case folder
        case label
        case projectId = "project_id"
        case gitState = "git_state"
        case alreadyRegistered = "already_registered"
    }

    public init(
        nodeId: String,
        ticket: String,
        folder: String,
        label: String,
        projectId: String,
        gitState: ProjectSetupGitState,
        alreadyRegistered: Bool
    ) {
        self.nodeId = nodeId
        self.ticket = ticket
        self.folder = folder
        self.label = label
        self.projectId = projectId
        self.gitState = gitState
        self.alreadyRegistered = alreadyRegistered
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        ticket = try c.requiredText(.ticket)
        let decodedFolder = try c.requiredText(.folder)
        guard isValidLogicalFolderPath(decodedFolder, allowEmpty: false) else {
            throw DecodingError.dataCorruptedError(
                forKey: .folder,
                in: c,
                debugDescription: "Expected logical folder path"
            )
        }
        folder = decodedFolder
        label = try c.requiredText(.label)
        projectId = try c.requiredText(.projectId)
        gitState = try c.decode(ProjectSetupGitState.self, forKey: .gitState)
        alreadyRegistered = try c.decode(Bool.self, forKey: .alreadyRegistered)
    }
}

public struct ProjectSetupApplyResponse: Codable, Equatable, Sendable {
    public let nodeId: String
    public let project: RegisteredProject
    public let created: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case project
        case created
    }

    public init(nodeId: String, project: RegisteredProject, created: Bool) {
        self.nodeId = nodeId
        self.project = project
        self.created = created
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        project = try c.decode(RegisteredProject.self, forKey: .project)
        created = try c.decode(Bool.self, forKey: .created)
    }
}

public struct ProjectSetupInstruction: Codable, Hashable, Sendable {
    public let mode: ProjectSetupMode
    public let folder: String
    public let name: String

    public init(mode: ProjectSetupMode, folder: String = "", name: String = "") {
        self.mode = mode
        self.folder = folder.trimmingCharacters(in: .whitespacesAndNewlines)
        self.name = name.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decode(ProjectSetupMode.self, forKey: .mode)
        let decodedFolder = (try c.decodeIfPresent(String.self, forKey: .folder) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard isValidLogicalFolderPath(decodedFolder, allowEmpty: true) else {
            throw DecodingError.dataCorruptedError(
                forKey: .folder,
                in: c,
                debugDescription: "Expected logical folder path"
            )
        }
        folder = decodedFolder
        name = (try c.decodeIfPresent(String.self, forKey: .name) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public var canAutoPreview: Bool {
        switch mode {
        case .create:
            return !folder.isEmpty && !name.isEmpty
        case .existing:
            return !folder.isEmpty
        }
    }
}

// MARK: - Shared Folders (`v0.24.1` + `v0.25.0` remote browse)

public func isValidSharedFolderBrowseLocation(_ location: String, allowEmpty: Bool) -> Bool {
    if location.isEmpty { return allowEmpty }
    guard !location.contains("\\"),
          !location.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else {
        return false
    }
    if location == "~" || location == "/Volumes" {
        return true
    }
    let relative: Substring
    if location.hasPrefix("~/") {
        relative = location.dropFirst(2)
    } else if location.hasPrefix("/Volumes/") {
        relative = location.dropFirst("/Volumes/".count)
    } else {
        return false
    }
    guard !relative.isEmpty else { return false }
    let parts = relative.split(separator: "/", omittingEmptySubsequences: false)
    return parts.allSatisfy { !$0.isEmpty && $0 != "." && $0 != ".." }
}

public enum SharedFolderAction: String, Codable, Hashable, Sendable {
    case add
    case remove
}

public enum SharedFoldersInstructionAction: String, Codable, Hashable, Sendable {
    case list
    case browse
    case add
    case remove
}

public struct SharedFolderBrowseEntry: Codable, Identifiable, Hashable, Sendable {
    public var id: String { location }
    public let name: String
    public let location: String

    public init(name: String, location: String) {
        self.name = name
        self.location = location
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.requiredText(.name)
        let decodedLocation = try c.requiredText(.location)
        guard isValidSharedFolderBrowseLocation(decodedLocation, allowEmpty: false) else {
            throw DecodingError.dataCorruptedError(
                forKey: .location,
                in: c,
                debugDescription: "Expected logical browse location"
            )
        }
        location = decodedLocation
    }
}

public struct SharedFolderBrowseResponse: Codable, Equatable, Sendable {
    public let nodeId: String
    public let location: String
    public let parent: String?
    public let folders: [SharedFolderBrowseEntry]
    public let canShare: Bool
    public let reason: String?
    public let nextOffset: Int?

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case location
        case parent
        case folders
        case canShare = "can_share"
        case reason
        case nextOffset = "next_offset"
    }

    public init(
        nodeId: String,
        location: String,
        parent: String?,
        folders: [SharedFolderBrowseEntry],
        canShare: Bool,
        reason: String? = nil,
        nextOffset: Int? = nil
    ) {
        self.nodeId = nodeId
        self.location = location
        self.parent = parent
        self.folders = folders
        self.canShare = canShare
        self.reason = reason
        self.nextOffset = nextOffset
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        let decodedLocation = try c.decode(String.self, forKey: .location)
        guard isValidSharedFolderBrowseLocation(decodedLocation, allowEmpty: true) else {
            throw DecodingError.dataCorruptedError(
                forKey: .location,
                in: c,
                debugDescription: "Expected logical browse location"
            )
        }
        location = decodedLocation

        if let decodedParent = try c.decodeIfPresent(String.self, forKey: .parent) {
            guard isValidSharedFolderBrowseLocation(decodedParent, allowEmpty: true) else {
                throw DecodingError.dataCorruptedError(
                    forKey: .parent,
                    in: c,
                    debugDescription: "Expected logical parent location"
                )
            }
            parent = decodedParent
        } else {
            parent = nil
        }

        folders = try c.decode([SharedFolderBrowseEntry].self, forKey: .folders)
        canShare = try c.decode(Bool.self, forKey: .canShare)
        if let rawReason = try c.decodeIfPresent(String.self, forKey: .reason) {
            let trimmed = rawReason.trimmingCharacters(in: .whitespacesAndNewlines)
            reason = trimmed.isEmpty ? nil : trimmed
        } else {
            reason = nil
        }
        if let decodedNextOffset = try c.decodeIfPresent(Int.self, forKey: .nextOffset) {
            guard decodedNextOffset > 0 else {
                throw DecodingError.dataCorruptedError(
                    forKey: .nextOffset,
                    in: c,
                    debugDescription: "Expected positive next_offset"
                )
            }
            nextOffset = decodedNextOffset
        } else {
            nextOffset = nil
        }
    }
}

public struct SharedFolderEntry: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(name)::\(location)" }
    public let name: String
    public let location: String
    public let available: Bool

    public init(name: String, location: String, available: Bool = true) {
        self.name = name
        self.location = location
        self.available = available
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.requiredText(.name)
        location = try c.requiredText(.location)
        available = try c.decode(Bool.self, forKey: .available)
    }
}

public struct SharedFoldersListResponse: Codable, Equatable, Sendable {
    public let nodeId: String
    public let folders: [SharedFolderEntry]
    public let suggestions: [SharedFolderEntry]
    public let customAllowed: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case folders
        case suggestions
        case customAllowed = "custom_allowed"
    }

    public init(
        nodeId: String,
        folders: [SharedFolderEntry],
        suggestions: [SharedFolderEntry],
        customAllowed: Bool
    ) {
        self.nodeId = nodeId
        self.folders = folders
        self.suggestions = suggestions
        self.customAllowed = customAllowed
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        folders = try c.decode([SharedFolderEntry].self, forKey: .folders)
        suggestions = try c.decode([SharedFolderEntry].self, forKey: .suggestions)
        customAllowed = try c.decode(Bool.self, forKey: .customAllowed)
    }
}

public struct SharedFolderPreview: Codable, Equatable, Sendable {
    public let nodeId: String
    public let ticket: String
    public let action: SharedFolderAction
    public let name: String
    public let location: String
    public let available: Bool
    public let remaining: Int

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case ticket
        case action
        case name
        case location
        case available
        case remaining
    }

    public init(
        nodeId: String,
        ticket: String,
        action: SharedFolderAction,
        name: String,
        location: String,
        available: Bool = true,
        remaining: Int
    ) {
        self.nodeId = nodeId
        self.ticket = ticket
        self.action = action
        self.name = name
        self.location = location
        self.available = available
        self.remaining = remaining
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        ticket = try c.requiredText(.ticket)
        action = try c.decode(SharedFolderAction.self, forKey: .action)
        name = try c.requiredText(.name)
        location = try c.requiredText(.location)
        available = try c.decode(Bool.self, forKey: .available)
        let decodedRemaining = try c.decode(Int.self, forKey: .remaining)
        guard decodedRemaining >= 0 else {
            throw DecodingError.dataCorruptedError(
                forKey: .remaining,
                in: c,
                debugDescription: "Expected non-negative remaining folder count"
            )
        }
        remaining = decodedRemaining
    }

    public var removesLastFolder: Bool {
        action == .remove && remaining == 0
    }
}

public struct SharedFoldersInstruction: Codable, Hashable, Sendable {
    public let action: SharedFoldersInstructionAction
    public let target: String

    public init(action: SharedFoldersInstructionAction, target: String = "") {
        self.action = action
        self.target = target.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        action = try c.decode(SharedFoldersInstructionAction.self, forKey: .action)
        target = (try c.decodeIfPresent(String.self, forKey: .target) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public var previewAction: SharedFolderAction? {
        switch action {
        case .add: return .add
        case .remove: return .remove
        case .list, .browse: return nil
        }
    }

    public var opensBrowser: Bool {
        action == .browse
    }

    public var canAutoPreview: Bool {
        previewAction != nil && !target.isEmpty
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
    public let turnId: String?
    public let context: TurnContext?
    public let planCard: ChatPlanCard?
    public let suggestedActions: [SuggestedAction]?
    public let negotiateSummary: NegotiateSummary?
    public let draftFailed: DraftFailureInfo?
    public let projectSetup: ProjectSetupInstruction?
    public let sharedFolders: SharedFoldersInstruction?
    public let climbControl: ClimbControlInstruction?

    enum CodingKeys: String, CodingKey {
        case messageId = "message_id", role, content, createdAt = "created_at", modelStatus = "model_status"
        case turnId = "turn_id", context, planCard = "plan_card"
        case suggestedActions = "suggested_actions"
        case negotiateSummary = "negotiate_summary"
        case draftFailed = "draft_failed"
        case projectSetup = "project_setup"
        case sharedFolders = "shared_folders"
        case climbControl = "climb_control"
    }

    public init(
        messageId: String,
        role: Role,
        content: String,
        createdAt: String,
        modelStatus: String? = nil,
        turnId: String? = nil,
        context: TurnContext? = nil,
        planCard: ChatPlanCard? = nil,
        suggestedActions: [SuggestedAction]? = nil,
        negotiateSummary: NegotiateSummary? = nil,
        draftFailed: DraftFailureInfo? = nil,
        projectSetup: ProjectSetupInstruction? = nil,
        sharedFolders: SharedFoldersInstruction? = nil,
        climbControl: ClimbControlInstruction? = nil
    ) {
        self.messageId = messageId
        self.role = role
        self.content = content
        self.createdAt = createdAt
        self.modelStatus = modelStatus
        self.turnId = turnId
        self.context = context
        self.planCard = planCard
        self.suggestedActions = suggestedActions
        self.negotiateSummary = negotiateSummary
        self.draftFailed = draftFailed
        self.projectSetup = projectSetup
        self.sharedFolders = sharedFolders
        self.climbControl = climbControl
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messageId = try c.requiredText(.messageId)
        role = try c.decode(Role.self, forKey: .role)
        content = try c.requiredText(.content)
        createdAt = try c.requiredText(.createdAt)
        modelStatus = role == .assistant ? try c.requiredText(.modelStatus) : nil
        turnId = try c.decodeIfPresent(String.self, forKey: .turnId)
        context = try? c.decodeIfPresent(TurnContext.self, forKey: .context)
        planCard = try? c.decodeIfPresent(ChatPlanCard.self, forKey: .planCard)
        suggestedActions = try c.decodeIfPresent([SuggestedAction].self, forKey: .suggestedActions)
        negotiateSummary = try c.decodeIfPresent(NegotiateSummary.self, forKey: .negotiateSummary)
        draftFailed = try c.decodeIfPresent(DraftFailureInfo.self, forKey: .draftFailed)
        projectSetup = role == .assistant ? (try? c.decodeIfPresent(ProjectSetupInstruction.self, forKey: .projectSetup)) : nil
        sharedFolders = role == .assistant ? (try? c.decodeIfPresent(SharedFoldersInstruction.self, forKey: .sharedFolders)) : nil
        climbControl = role == .assistant ? (try? c.decodeIfPresent(ClimbControlInstruction.self, forKey: .climbControl)) : nil
    }
}

public struct DurableTurn: Codable, Identifiable, Hashable, Sendable {
    public var id: String { turnId }
    public let turnId: String
    public let threadId: String
    public let clientTurnId: String?
    public let status: String
    public let userMessageId: String?
    public let assistantMessageId: String?
    public let context: TurnContext?
    public let codeReadEnabled: Bool
    public let planCard: ChatPlanCard?
    public let error: String?
    public let createdAt: String
    public let updatedAt: String
    public let routedAction: String?
    public let message: String?
    public let negotiateSummary: NegotiateSummary?
    public let draftFailed: DraftFailureInfo?

    enum CodingKeys: String, CodingKey {
        case turnId = "turn_id", threadId = "thread_id", clientTurnId = "client_turn_id"
        case status, userMessageId = "user_message_id", assistantMessageId = "assistant_message_id"
        case context, codeReadEnabled = "code_read_enabled", planCard = "plan_card"
        case error, createdAt = "created_at", updatedAt = "updated_at"
        case routedAction = "routed_action"
        case message
        case negotiateSummary = "negotiate_summary"
        case draftFailed = "draft_failed"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        turnId = try c.requiredText(.turnId)
        threadId = try c.requiredText(.threadId)
        clientTurnId = try c.decodeIfPresent(String.self, forKey: .clientTurnId)
        status = try c.requiredText(.status)
        userMessageId = try c.decodeIfPresent(String.self, forKey: .userMessageId)
        assistantMessageId = try c.decodeIfPresent(String.self, forKey: .assistantMessageId)
        context = try? c.decodeIfPresent(TurnContext.self, forKey: .context)
        codeReadEnabled = try c.decodeIfPresent(Bool.self, forKey: .codeReadEnabled) ?? false
        planCard = try? c.decodeIfPresent(ChatPlanCard.self, forKey: .planCard)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        createdAt = try c.requiredText(.createdAt)
        updatedAt = try c.requiredText(.updatedAt)
        routedAction = try c.decodeIfPresent(String.self, forKey: .routedAction)
        message = try c.decodeIfPresent(String.self, forKey: .message)
        negotiateSummary = try c.decodeIfPresent(NegotiateSummary.self, forKey: .negotiateSummary)
        draftFailed = try c.decodeIfPresent(DraftFailureInfo.self, forKey: .draftFailed)
    }

    public var isTerminal: Bool {
        status == "completed" || status == "failed" || status == "cancelled"
    }
}

public struct TurnEvent: Codable, Identifiable, Hashable, Sendable {
    public var id: Int { seq }
    public let seq: Int
    public let ts: String?
    public let event: String
    public let text: String?
    public let delta: String?
    public let error: String?
    public let status: String?
    public let planCard: ChatPlanCard?
    public let assistantMessage: ChatMessage?
    public let routedAction: String?
    public let message: String?
    public let negotiateSummary: NegotiateSummary?
    public let draftFailed: DraftFailureInfo?

    enum CodingKeys: String, CodingKey {
        case seq, ts, event, text, delta, error, status
        case planCard = "plan_card"
        case assistantMessage = "assistant_message"
        case routedAction = "routed_action"
        case message
        case negotiateSummary = "negotiate_summary"
        case draftFailed = "draft_failed"
    }

    // Standalone events carry the payload at the top level. Completed events nest it.
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        seq = try c.decode(Int.self, forKey: .seq)
        event = try c.decode(String.self, forKey: .event)
        ts = try c.decodeIfPresent(String.self, forKey: .ts)
        text = try c.decodeIfPresent(String.self, forKey: .text)
        delta = try c.decodeIfPresent(String.self, forKey: .delta)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        status = try c.decodeIfPresent(String.self, forKey: .status)
        planCard = try c.decodeIfPresent(ChatPlanCard.self, forKey: .planCard)
        assistantMessage = try c.decodeIfPresent(ChatMessage.self, forKey: .assistantMessage)
        routedAction = try c.decodeIfPresent(String.self, forKey: .routedAction)
        message = try c.decodeIfPresent(String.self, forKey: .message)
        negotiateSummary = try c.decodeIfPresent(NegotiateSummary.self, forKey: .negotiateSummary)
            ?? (event == "negotiate.summary" ? NegotiateSummary(from: decoder) : nil)
        draftFailed = try c.decodeIfPresent(DraftFailureInfo.self, forKey: .draftFailed)
            ?? (event == "draft.failed" ? DraftFailureInfo(from: decoder) : nil)
    }
}

public struct TurnSubmitResponse: Codable, Sendable {
    public let nodeId: String
    public let turn: DurableTurn
    public let userMessage: ChatMessage?
    public let thread: ChatThread?
    public let reused: Bool

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id", turn, userMessage = "user_message", thread, reused
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredText(.nodeId)
        turn = try c.decode(DurableTurn.self, forKey: .turn)
        userMessage = try? c.decodeIfPresent(ChatMessage.self, forKey: .userMessage)
        thread = try? c.decodeIfPresent(ChatThread.self, forKey: .thread)
        reused = try c.decodeIfPresent(Bool.self, forKey: .reused) ?? false
    }
}

public struct TurnStatusResponse: Codable, Sendable {
    public let nodeId: String
    public let turn: DurableTurn
    public let events: [TurnEvent]

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id", turn, events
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

// Only apply to host-generated notices. Owner questions, answers and code stay verbatim.
public func humanizeRunReason(_ reason: String) -> String {
    let note = reason.trimmingCharacters(in: .whitespacesAndNewlines)
    let key = note.lowercased().replacingOccurrences(of: "_", with: " ")
    switch key {
    case let s where s.hasPrefix("approved plan ") && s.contains(" on branch "):
        return "Your Mac saved the approved plan."
    case let s where s.hasPrefix("waiting for owner decision"):
        return "Waiting for your answer."
    case let s where s.hasPrefix("answer the open question in the decision inbox"):
        return "Choose an answer in Command to resume work."
    case let s where s.hasPrefix("inspect the preserved worktree"):
        return "Review the saved work and resume when ready."
    case let s where s.hasPrefix("inspect the failed checks or reviews"):
        return "Review the failed checks and decide whether to revise the plan."
    case let s where s.hasPrefix("review the verified commits"):
        return "Review the changes and decide whether to merge them."
    case "base red check":
        return "Check on the original code"
    case let s where s == "final check timeout" || s.hasPrefix("the final check timed out"):
        return "The final check timed out. Review it on your Mac."
    case let s where s.contains("base red check timeout") || s.contains("base red check timed out")
        || s.hasPrefix("the pre-check on the original code timed out"):
        return "The check on the original code timed out. Review that check on your Mac."
    case let s where s.contains("wall s exhausted") || s.contains("wall budget exhausted") || s.contains("wall s limit reached"):
        return s.contains("base red")
            ? "The mission reached its time limit while checking the original code."
            : "The mission reached its time limit. Review the remaining work before starting another run."
    case let s where s.hasPrefix("deadline utc"):
        return "The mission reached its scheduled deadline."
    case let s where s.hasPrefix("sessions exhausted") || s.hasPrefix("sessions limit reached"):
        return "The mission used all approved sessions."
    case let s where s.hasPrefix("budget exhausted") || s.hasPrefix("budget exceeded"):
        return "The mission reached a limit. Review the remaining work and adjust the limits if needed."
    case let s where s.contains("quota retries exhausted") || s.contains("quota exhausted"):
        return "The agent reached its usage limit. Try again when capacity is available."
    case let s where s.hasPrefix("worker quota retry"):
        return "The agent waited for capacity before trying again."
    case let s where s.hasPrefix("retries exhausted") || s.hasPrefix("retries limit reached"):
        return "All attempts were used. Review the failed checks on your Mac."
    case let s where s == "stagnation" || s.hasPrefix("stagnation on "):
        return "Repeated attempts made no progress. Review the plan before trying again."
    case let s where s.hasPrefix("failed checks"):
        return "Some checks failed. Open the results on your Mac to see what needs fixing."
    case let s where s.hasPrefix("empty milestone commit forbidden"):
        return "This step produced no changes. Review its goal and checks on your Mac."
    case let s where s.hasPrefix("commit missing gitignored artifact"):
        return "The saved changes failed checks without local files. Review which files are needed."
    case let s where s.hasPrefix("unreviewed head commits"):
        return "The project changed after the last review. Check the new changes on your Mac."
    case let s where s.hasPrefix("secret unavailable"):
        return "A required credential is unavailable. Check your Mac before resuming."
    case let s where s.hasPrefix("scope violation"):
        return "Changes were found outside the approved files. Review them on your Mac."
    case let s where s.hasPrefix("plan tamper"):
        return "The plan changed after approval. Review the plan on your Mac."
    case let s where s.hasPrefix("branch mismatch"):
        return "The project switched branches. Check the current branch on your Mac."
    case let s where s.hasPrefix("custom launcher unstructured output"):
        return "Nestra couldn’t track the agent’s progress. Check the agent settings on your Mac."
    case let s where s.contains("tautological behavioral check"):
        return "A check already passed before work began. Revise it so it can confirm the change."
    case let s where s.contains("base red check unexecutable"):
        return "A check couldn’t run on the original code. Review it on your Mac."
    case let s where s.hasPrefix("base red check"):
        return "Review the check on the original code before resuming."
    case let s where s.hasPrefix("verified base red"):
        return "The check caught the original problem as expected."
    case let s where s.contains("challenge fix required"):
        return s.contains("rc 124") ? "The review timed out. Try again on your Mac."
                                   : "The reviewer requested changes before work can continue."
    case let s where s.contains("challenge unavailable"):
        return "The reviewer is unavailable. Check your Mac before resuming."
    case "independent challenge approved", "reconcile challenge approved", "recovery challenge approved":
        return "The reviewer approved the changes."
    case let s where s.contains("verified and committed at") || s.contains("clean committed snapshot verified"):
        return "The changes passed verification and were saved."
    case let s where s.hasPrefix("all ") && s.contains("criteria verified at"):
        return "All milestones and acceptance checks passed."
    case let s where s.hasPrefix("final committed tree"):
        return "The saved changes passed all acceptance checks."
    case let s where s.hasPrefix("reconciled commit") || s.hasPrefix("recovered dirty work passed"):
        return "Nestra recovered the saved work and verified it."
    case let s where s.hasPrefix("trailer commit failed"):
        return "The recovered changes failed verification."
    case let s where s.hasPrefix("trailer commit ") && s.hasSuffix("verified cleanly"):
        return "The recovered changes passed verification."
    case let s where s.hasPrefix("terminated orphaned worker"):
        return "Nestra stopped a previous attempt that was still running."
    case let s where s.hasPrefix("stripped truncated trailing journal"):
        return "Nestra repaired the activity history after an interruption."
    case let s where s.contains("sigint"):
        return "Work was interrupted. Review the saved progress before resuming."
    case let s where s.hasPrefix("committed owner decision"):
        return "Your Mac saved the answer."
    case let s where s.hasPrefix("worker completed after consuming"):
        return "The agent used your answer."
    case let s where s.hasPrefix("previous attempt timed out") || s.hasPrefix("worker timed out"):
        return "The agent ran out of time on this attempt."
    case "codex binary unavailable":
        return "Your Mac couldn’t find Codex. Check the installation and try again."
    case let s where s.hasPrefix("worker finished rc=0"):
        return "The agent finished this attempt."
    case let s where s.hasPrefix("worker exited rc="):
        return "The agent stopped before finishing. Check the details on your Mac."
    case let s where s.hasPrefix("starting worker attempt"):
        return "The agent started a new attempt."
    case let s where s.hasPrefix("applied bounded replan"):
        return "Nestra updated the remaining steps."
    case let s where s.hasPrefix("replan forbidden"):
        return "The proposed update went beyond the approved plan. Review the plan on your Mac."
    case let s where s.hasPrefix("invalid replan"):
        return "Nestra couldn’t read the proposed plan update. The original plan is unchanged."
    case let s where s.hasPrefix("zero-content push"):
        return "Nestra tried to notify your device."
    default:
        let cleaned = note
            .replacingOccurrences(of: #"(?i)\b(?:commit )?[0-9a-f]{12,64}\b"#,
                                  with: "the saved version", options: .regularExpression)
            .replacingOccurrences(of: "base RED check", with: "check on the original code", options: .caseInsensitive)
            .replacingOccurrences(of: "wall_s", with: "time limit", options: .caseInsensitive)
            .replacingOccurrences(of: "CHALLENGE", with: "Review")
        return cleaned.replacing(/\S+_\S*/) { match in
            let word = String(match.output)
            if word.contains("/") || word.contains(".") { return word }
            return word.replacingOccurrences(of: "_", with: " ")
        }
    }
}
