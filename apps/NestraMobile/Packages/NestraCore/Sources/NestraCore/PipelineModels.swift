import Foundation

private extension KeyedDecodingContainer {
    func requiredPipelineText(_ key: Key) throws -> String {
        let value = try decode(String.self, forKey: key)
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: key, in: self, debugDescription: "Expected nonempty text")
        }
        return trimmed
    }

    func optionalFiniteNonNegDouble(_ key: Key) throws -> Double? {
        guard let value = try decodeIfPresent(Double.self, forKey: key) else { return nil }
        guard value.isFinite, value >= 0 else { return nil }
        return value
    }
}

public struct PipelineCriterion: Codable, Identifiable, Hashable, Sendable {
    public var id: String { name }
    public let name: String
    public let passed: Bool

    public init(name: String, passed: Bool) {
        self.name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        self.passed = passed
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.requiredPipelineText(.name)
        passed = try c.decode(Bool.self, forKey: .passed)
    }
}

/// A short public report typed on the Mac. Never copied from conversation history.
public struct ObserverBrief: Codable, Hashable, Sendable {
    public let goal: String
    public let current: String
    public let result: String?
    public let next: String?
    public let done: Int?
    public let total: Int?
    public let recordedAt: String

    enum CodingKeys: String, CodingKey {
        case goal, current, result, next, done, total
        case recordedAt = "recorded_at"
    }

    public var progress: Double? {
        guard let done, let total, total > 0, (0...total).contains(done) else { return nil }
        return Double(done) / Double(total)
    }
}

public struct PipelineActivity: Codable, Hashable, Sendable {
    public let source: String
    public let actor: String
    public let phase: String
    public let updatedAt: String
    public let connected: Bool
    public private(set) var brief: ObserverBrief?
    public private(set) var backgroundCount: Int?
    public private(set) var openPRCount: Int?
    public private(set) var waitingOnWork: Bool = false

    enum CodingKeys: String, CodingKey {
        case source, actor, phase, connected, brief
        case backgroundCount = "background_count"
        case openPRCount = "open_pr_count"
        case waitingOnWork = "waiting_on_work"
        case updatedAt = "updated_at"
    }

    public init(
        source: String,
        actor: String,
        phase: String,
        updatedAt: String,
        connected: Bool
    ) {
        self.source = source.trimmingCharacters(in: .whitespacesAndNewlines)
        self.actor = actor.trimmingCharacters(in: .whitespacesAndNewlines)
        self.phase = phase.trimmingCharacters(in: .whitespacesAndNewlines)
        self.updatedAt = updatedAt.trimmingCharacters(in: .whitespacesAndNewlines)
        self.connected = connected
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        source = try c.requiredPipelineText(.source)
        actor = (try c.decodeIfPresent(String.self, forKey: .actor) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        phase = (try c.decodeIfPresent(String.self, forKey: .phase) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        updatedAt = (try c.decodeIfPresent(String.self, forKey: .updatedAt) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        connected = try c.decodeIfPresent(Bool.self, forKey: .connected) ?? false
        brief = try? c.decodeIfPresent(ObserverBrief.self, forKey: .brief)
        backgroundCount = try? c.decodeIfPresent(Int.self, forKey: .backgroundCount)
        openPRCount = try? c.decodeIfPresent(Int.self, forKey: .openPRCount)
        waitingOnWork = (try? c.decodeIfPresent(Bool.self, forKey: .waitingOnWork)) ?? false
    }

    /// External threads (such as T3) are strictly read-only from Nestra.
    public var isReadOnly: Bool { true }

    public var isT3Source: Bool {
        source.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() == "T3"
    }

    public var updatedAtDate: Date? {
        guard !updatedAt.isEmpty else { return nil }
        if let fractional = try? Date(updatedAt, strategy: .iso8601.time(includingFractionalSeconds: true)) {
            return fractional
        }
        return try? Date(updatedAt, strategy: .iso8601)
    }
}

public struct PipelineDeliveryItem: Codable, Identifiable, Hashable, Sendable {
    public var id: String { "\(action)::\(status)::\(url ?? "")" }
    public let action: String
    public let status: String
    public let url: String?

    public init(action: String, status: String, url: String? = nil) {
        self.action = action.trimmingCharacters(in: .whitespacesAndNewlines)
        self.status = status.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedURL = url?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.url = trimmedURL?.isEmpty == false ? trimmedURL : nil
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        action = try c.requiredPipelineText(.action)
        status = try c.requiredPipelineText(.status)
        if let rawURL = try c.decodeIfPresent(String.self, forKey: .url) {
            let trimmed = rawURL.trimmingCharacters(in: .whitespacesAndNewlines)
            url = trimmed.isEmpty ? nil : trimmed
        } else {
            url = nil
        }
    }

    public var normalizedAction: String {
        action.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    public var normalizedStatus: String {
        status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// Strict safe-link validator: allows ONLY `https://` URLs with a valid public-style host,
    /// no embedded credentials, no control characters, and no backslashes.
    public static func safeExternalURL(from raw: String?) -> URL? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              !trimmed.contains("\\"),
              trimmed.rangeOfCharacter(from: .controlCharacters) == nil,
              trimmed.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              let components = URLComponents(string: trimmed),
              components.scheme?.lowercased() == "https",
              components.user == nil,
              components.password == nil,
              let host = components.host?.trimmingCharacters(in: .whitespacesAndNewlines),
              !host.isEmpty,
              host.contains("."),
              !host.hasPrefix("."),
              !host.hasSuffix("."),
              !host.contains(".."),
              let resolved = components.url,
              resolved.scheme?.lowercased() == "https" else {
            return nil
        }
        return resolved
    }

    public var safeExternalURL: URL? {
        Self.safeExternalURL(from: url)
    }

    public var hasUnsafeURL: Bool {
        url != nil && safeExternalURL == nil
    }

    public var isConfirmed: Bool {
        ["confirmed", "delivered", "passed", "published", "verified", "done", "completed", "approved"].contains(normalizedStatus)
    }

    public var isIntermediate: Bool {
        ["pending", "in_progress", "running", "uploaded", "processing", "waiting", "waiting_apple", "waiting_ci", "queued", "partial"].contains(normalizedStatus)
    }

    public var isBlocking: Bool {
        ["blocked", "failed", "denied", "rejected", "needs_decision", "waiting_owner", "error"].contains(normalizedStatus)
    }
}

public struct PipelineQueueSummary: Codable, Hashable, Sendable {
    public let waiting: Int
    public let blocked: Int
    public let completed: Int

    public init(waiting: Int, blocked: Int, completed: Int) {
        self.waiting = max(0, waiting)
        self.blocked = max(0, blocked)
        self.completed = max(0, completed)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        waiting = max(0, try c.decodeIfPresent(Int.self, forKey: .waiting) ?? 0)
        blocked = max(0, try c.decodeIfPresent(Int.self, forKey: .blocked) ?? 0)
        completed = max(0, try c.decodeIfPresent(Int.self, forKey: .completed) ?? 0)
    }

    public var total: Int { waiting + blocked + completed }

    public var hasIndependentProgressAlongsideBlocked: Bool {
        blocked > 0 && (waiting > 0 || completed > 0)
    }
}

public struct PipelineLearningSummary: Codable, Hashable, Sendable {
    public static let minimumMatchedTasks = 300

    public let tasks: Int
    public let eligible: Bool

    public init(tasks: Int, eligible: Bool) {
        self.tasks = max(0, tasks)
        self.eligible = eligible
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        tasks = max(0, try c.decodeIfPresent(Int.self, forKey: .tasks) ?? 0)
        eligible = try c.decodeIfPresent(Bool.self, forKey: .eligible) ?? false
    }

    public var meetsMinimumMatchedTasks: Bool {
        tasks >= Self.minimumMatchedTasks
    }

    /// Proposal eligibility requires both host eligibility flag and >= 300 matched tasks.
    public var isProposalEligible: Bool {
        eligible && meetsMinimumMatchedTasks
    }

    public var progressFraction: Double {
        min(1.0, max(0.0, Double(tasks) / Double(Self.minimumMatchedTasks)))
    }
}

public struct PipelineSnapshot: Codable, Hashable, Sendable {
    public let pipelineId: String
    public let goal: String
    public let phase: String
    public let status: String
    public let verified: Bool
    public let nextAction: String
    public let elapsedS: Double
    public let wallS: Double
    public let calls: Int
    public let reported: Int
    public let tokens: Int?
    public let criteria: [PipelineCriterion]
    public let activity: PipelineActivity?
    public let managed: Bool
    public let delivery: [PipelineDeliveryItem]?
    public let queue: PipelineQueueSummary?
    public let learning: PipelineLearningSummary?
    public let deviceVerified: Bool?

    enum CodingKeys: String, CodingKey {
        case managed
        case pipelineId = "pipeline_id"
        case goal, phase, status, verified
        case nextAction = "next_action"
        case elapsedS = "elapsed_s"
        case wallS = "wall_s"
        case calls, reported, tokens, criteria, activity, delivery, queue, learning
        case deviceVerified = "device_verified"
    }

    public init(
        pipelineId: String,
        goal: String,
        phase: String,
        status: String,
        verified: Bool,
        nextAction: String,
        elapsedS: Double,
        wallS: Double,
        calls: Int,
        reported: Int,
        tokens: Int?,
        criteria: [PipelineCriterion] = [],
        activity: PipelineActivity? = nil,
        delivery: [PipelineDeliveryItem]? = nil,
        queue: PipelineQueueSummary? = nil,
        learning: PipelineLearningSummary? = nil,
        deviceVerified: Bool? = nil
    ) {
        self.pipelineId = pipelineId.trimmingCharacters(in: .whitespacesAndNewlines)
        self.goal = goal.trimmingCharacters(in: .whitespacesAndNewlines)
        self.phase = phase.trimmingCharacters(in: .whitespacesAndNewlines)
        self.status = status.trimmingCharacters(in: .whitespacesAndNewlines)
        self.verified = verified
        self.nextAction = nextAction.trimmingCharacters(in: .whitespacesAndNewlines)
        self.elapsedS = max(0, elapsedS.isFinite ? elapsedS : 0)
        self.wallS = max(0, wallS.isFinite ? wallS : 0)
        self.calls = max(0, calls)
        self.reported = max(0, reported)
        self.tokens = tokens.flatMap { $0 >= 0 ? $0 : nil }
        self.criteria = criteria
        self.activity = activity
        self.managed = false
        self.delivery = delivery
        self.queue = queue
        self.learning = learning
        self.deviceVerified = deviceVerified
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pipelineId = try c.requiredPipelineText(.pipelineId)
        goal = try c.requiredPipelineText(.goal)
        phase = try c.requiredPipelineText(.phase)
        status = try c.requiredPipelineText(.status)
        verified = try c.decodeIfPresent(Bool.self, forKey: .verified) ?? false
        nextAction = (try c.decodeIfPresent(String.self, forKey: .nextAction) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        elapsedS = try c.optionalFiniteNonNegDouble(.elapsedS) ?? 0
        wallS = try c.optionalFiniteNonNegDouble(.wallS) ?? 0
        calls = max(0, try c.decodeIfPresent(Int.self, forKey: .calls) ?? 0)
        reported = max(0, try c.decodeIfPresent(Int.self, forKey: .reported) ?? 0)
        tokens = (try c.decodeIfPresent(Int.self, forKey: .tokens)).flatMap { $0 >= 0 ? $0 : nil }
        criteria = try c.decodeIfPresent([PipelineCriterion].self, forKey: .criteria) ?? []
        activity = try? c.decodeIfPresent(PipelineActivity.self, forKey: .activity)
        managed = try c.decodeIfPresent(Bool.self, forKey: .managed) ?? false
        delivery = try? c.decodeIfPresent([PipelineDeliveryItem].self, forKey: .delivery)
        queue = try? c.decodeIfPresent(PipelineQueueSummary.self, forKey: .queue)
        learning = try? c.decodeIfPresent(PipelineLearningSummary.self, forKey: .learning)
        deviceVerified = try? c.decodeIfPresent(Bool.self, forKey: .deviceVerified)
    }

    public var normalizedPhase: String {
        phase.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    public var normalizedStatus: String {
        status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    }

    public var passedCriteriaCount: Int {
        criteria.filter(\.passed).count
    }

    public var totalCriteriaCount: Int {
        criteria.count
    }

    public var allCriteriaPassed: Bool {
        !criteria.isEmpty && passedCriteriaCount == criteria.count
    }

    /// Outcome is verified only when the host marks `verified == true` and no listed criterion failed.
    public var isVerifiedOutcome: Bool {
        verified && (criteria.isEmpty || allCriteriaPassed)
    }

    public var budgetFraction: Double {
        guard wallS > 0 else { return 0 }
        return min(1.0, max(0.0, elapsedS / wallS))
    }

    public var remainingWallS: Double {
        max(0, wallS - elapsedS)
    }

    public var missingTelemetryCalls: Int {
        max(0, calls - reported)
    }

    public var hasCompleteTokenCoverage: Bool {
        calls > 0 && reported >= calls && tokens != nil
    }

    public var tokenCoverageFraction: Double? {
        guard calls > 0 else { return nil }
        return min(1.0, max(0.0, Double(reported) / Double(calls)))
    }

    public var deliveryItems: [PipelineDeliveryItem] {
        delivery ?? []
    }

    public var confirmedDeliveryCount: Int {
        deliveryItems.filter(\.isConfirmed).count
    }

    public var hasPartialDelivery: Bool {
        guard !deliveryItems.isEmpty else { return false }
        if deliveryItems.contains(where: { $0.normalizedStatus == "partial" }) {
            return true
        }
        return confirmedDeliveryCount > 0 && confirmedDeliveryCount < deliveryItems.count
    }

    public var blockingDeliveryItems: [PipelineDeliveryItem] {
        deliveryItems.filter(\.isBlocking)
    }

    public var hasBlockingDecision: Bool {
        ["BLOCKED", "WAITING_FOR_OWNER", "NEEDS_DECISION", "STALLED"].contains(normalizedStatus)
            || !blockingDeliveryItems.isEmpty
    }
}

public struct PipelineStreamPayload: Decodable, Hashable, Sendable {
    public let nodeId: String?
    public let runKey: String
    public let pipeline: PipelineSnapshot

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case pipeline
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        runKey = try c.requiredPipelineText(.runKey)
        pipeline = try c.decode(PipelineSnapshot.self, forKey: .pipeline)
    }
}
