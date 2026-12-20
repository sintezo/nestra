import Foundation

private extension KeyedDecodingContainer {
    func requiredClimbText(_ key: Key) throws -> String {
        let value = try decode(String.self, forKey: key)
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: key, in: self, debugDescription: "Expected nonempty text")
        }
        return trimmed
    }

    func decodeFiniteDouble(_ key: Key) throws -> Double {
        let value = try decode(Double.self, forKey: key)
        guard value.isFinite else {
            throw DecodingError.dataCorruptedError(forKey: key, in: self, debugDescription: "Expected finite number")
        }
        return value
    }

    func decodeOptionalFiniteDouble(_ key: Key) throws -> Double? {
        guard let value = try decodeIfPresent(Double.self, forKey: key) else { return nil }
        guard value.isFinite else { return nil }
        return value
    }
}

public enum ClimbDirection: String, Codable, Hashable, Sendable {
    case max
    case min

    public func isBetter(_ candidate: Double, than reference: Double) -> Bool {
        switch self {
        case .max: candidate > reference
        case .min: candidate < reference
        }
    }

    public func meetsTarget(_ score: Double, target: Double) -> Bool {
        switch self {
        case .max: score >= target
        case .min: score <= target
        }
    }

    public func directionalDelta(from before: Double, to after: Double) -> Double {
        switch self {
        case .max: after - before
        case .min: before - after
        }
    }
}

public enum ClimbSampling: Codable, Hashable, Sendable {
    case fixedBaseline
    case pairedAB
    case other(String)

    public var rawValue: String {
        switch self {
        case .fixedBaseline: "fixed_baseline"
        case .pairedAB: "paired_ab"
        case .other(let value): value
        }
    }

    public init(rawValue: String) {
        switch rawValue.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "fixed_baseline": self = .fixedBaseline
        case "paired_ab": self = .pairedAB
        default: self = .other(rawValue.trimmingCharacters(in: .whitespacesAndNewlines))
        }
    }

    public init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

public struct ClimbObjective: Codable, Hashable, Sendable {
    public let profile: String
    public let metric: String
    public let unit: String
    public let direction: ClimbDirection
    public let target: Double
    public let minDelta: Double
    public let maxTrials: Int
    public let patience: Int
    public let wallS: Double
    public let authors: [String]
    public let guards: [String]
    public let sampling: ClimbSampling
    public let objectiveSha256: String
    public let contextPolicy: String?
    public let reviewPolicy: String?

    enum CodingKeys: String, CodingKey {
        case profile, metric, unit, direction, target
        case minDelta = "min_delta"
        case maxTrials = "max_trials"
        case patience
        case wallS = "wall_s"
        case authors, guards, sampling
        case objectiveSha256 = "objective_sha256"
        case contextPolicy = "context_policy"
        case reviewPolicy = "review_policy"
    }

    public init(
        profile: String,
        metric: String,
        unit: String,
        direction: ClimbDirection,
        target: Double,
        minDelta: Double,
        maxTrials: Int,
        patience: Int,
        wallS: Double,
        authors: [String] = [],
        guards: [String] = [],
        sampling: ClimbSampling = .fixedBaseline,
        objectiveSha256: String,
        contextPolicy: String? = nil,
        reviewPolicy: String? = nil
    ) {
        self.profile = profile
        self.metric = metric
        self.unit = unit
        self.direction = direction
        self.target = target
        self.minDelta = minDelta
        self.maxTrials = max(0, maxTrials)
        self.patience = max(0, patience)
        self.wallS = max(0, wallS)
        self.authors = authors
        self.guards = guards
        self.sampling = sampling
        self.objectiveSha256 = objectiveSha256
        let trimmedPolicy = contextPolicy?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.contextPolicy = trimmedPolicy?.isEmpty == false ? trimmedPolicy : nil
        let trimmedReviewPolicy = reviewPolicy?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.reviewPolicy = trimmedReviewPolicy?.isEmpty == false ? trimmedReviewPolicy : nil
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        profile = try c.requiredClimbText(.profile)
        metric = try c.requiredClimbText(.metric)
        unit = (try c.decodeIfPresent(String.self, forKey: .unit) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        direction = try c.decode(ClimbDirection.self, forKey: .direction)
        target = try c.decodeFiniteDouble(.target)
        minDelta = try c.decodeOptionalFiniteDouble(.minDelta) ?? 0
        maxTrials = max(0, try c.decodeIfPresent(Int.self, forKey: .maxTrials) ?? 0)
        patience = max(0, try c.decodeIfPresent(Int.self, forKey: .patience) ?? 0)
        wallS = max(0, try c.decodeOptionalFiniteDouble(.wallS) ?? 0)
        authors = (try c.decodeIfPresent([String].self, forKey: .authors) ?? [])
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guards = (try c.decodeIfPresent([String].self, forKey: .guards) ?? [])
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        sampling = (try? c.decodeIfPresent(ClimbSampling.self, forKey: .sampling)) ?? .fixedBaseline
        objectiveSha256 = try c.requiredClimbText(.objectiveSha256)
        if let rawPolicy = try c.decodeIfPresent(String.self, forKey: .contextPolicy) {
            let trimmed = rawPolicy.trimmingCharacters(in: .whitespacesAndNewlines)
            contextPolicy = trimmed.isEmpty ? nil : trimmed
        } else {
            contextPolicy = nil
        }
        if let rawReviewPolicy = try c.decodeIfPresent(String.self, forKey: .reviewPolicy) {
            let trimmed = rawReviewPolicy.trimmingCharacters(in: .whitespacesAndNewlines)
            reviewPolicy = trimmed.isEmpty ? nil : trimmed
        } else {
            reviewPolicy = nil
        }
    }

    public var usesEvidenceReview: Bool {
        ["evidence_v1", "evidence_v2", "evidence_v3"].contains(reviewPolicy?.lowercased() ?? "")
    }
}

public enum ClimbTrialOutcome: String, Codable, Hashable, Sendable, CaseIterable {
    case kept = "kept"
    case regression = "regression"
    case noise = "noise"
    case guardFailed = "guard"
    case challenge = "challenge"
    case infra = "infra"
    case interrupted = "interrupted"

    public var isKept: Bool { self == .kept }

    /// Candidate-caused failures (`regression`, `noise`, `guard`, `challenge`) count in the
    /// resolved denominator. Lab/environment failures (`infra`) and cancellations (`interrupted`)
    /// remain separate so they never skew author attribution.
    public var countsInResolvedDenominator: Bool {
        switch self {
        case .kept, .regression, .noise, .guardFailed, .challenge: true
        case .infra, .interrupted: false
        }
    }

    public var isFailureCross: Bool {
        switch self {
        case .guardFailed, .challenge, .infra, .interrupted: true
        case .kept, .regression, .noise: false
        }
    }
}

public struct ClimbAppPerformance: Codable, Hashable, Sendable {
    public let scenario: String
    public let p50Ms: Double
    public let p95Ms: Double
    public let samples: Int
    public let phasesMs: [String: Double]
    public let memoryMb: Double?
    public let hitchesMsPerMin: Double?
    public let energy: Double?
    public let source: String
    public let verified: Bool

    enum CodingKeys: String, CodingKey {
        case scenario
        case p50Ms = "p50_ms"
        case p95Ms = "p95_ms"
        case samples
        case phasesMs = "phases_ms"
        case memoryMb = "memory_mb"
        case hitchesMsPerMin = "hitches_ms_per_min"
        case energy
        case source
        case verified
    }

    public init(
        scenario: String,
        p50Ms: Double,
        p95Ms: Double,
        samples: Int,
        phasesMs: [String: Double] = [:],
        memoryMb: Double? = nil,
        hitchesMsPerMin: Double? = nil,
        energy: Double? = nil,
        source: String = "",
        verified: Bool = false
    ) {
        self.scenario = scenario.trimmingCharacters(in: .whitespacesAndNewlines)
        self.p50Ms = max(0, p50Ms.isFinite ? p50Ms : 0)
        self.p95Ms = max(0, p95Ms.isFinite ? p95Ms : 0)
        self.samples = max(0, samples)
        var cleaned: [String: Double] = [:]
        cleaned.reserveCapacity(phasesMs.count)
        for (rawKey, value) in phasesMs where value.isFinite && value >= 0 {
            let key = rawKey.trimmingCharacters(in: .whitespacesAndNewlines)
            if !key.isEmpty { cleaned[key] = value }
        }
        self.phasesMs = cleaned
        self.memoryMb = memoryMb.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.hitchesMsPerMin = hitchesMsPerMin.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.energy = energy.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.source = source.trimmingCharacters(in: .whitespacesAndNewlines)
        self.verified = verified
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        scenario = try c.requiredClimbText(.scenario)
        let rawP50 = try c.decodeFiniteDouble(.p50Ms)
        let rawP95 = try c.decodeFiniteDouble(.p95Ms)
        p50Ms = max(0, rawP50)
        p95Ms = max(0, rawP95)
        samples = max(0, try c.decodeIfPresent(Int.self, forKey: .samples) ?? 0)
        let rawPhases = try c.decodeIfPresent([String: Double].self, forKey: .phasesMs) ?? [:]
        var cleaned: [String: Double] = [:]
        cleaned.reserveCapacity(rawPhases.count)
        for (rawKey, value) in rawPhases where value.isFinite && value >= 0 {
            let key = rawKey.trimmingCharacters(in: .whitespacesAndNewlines)
            if !key.isEmpty { cleaned[key] = value }
        }
        phasesMs = cleaned
        memoryMb = (try c.decodeOptionalFiniteDouble(.memoryMb)).flatMap { $0 >= 0 ? $0 : nil }
        hitchesMsPerMin = (try c.decodeOptionalFiniteDouble(.hitchesMsPerMin)).flatMap { $0 >= 0 ? $0 : nil }
        energy = (try c.decodeOptionalFiniteDouble(.energy)).flatMap { $0 >= 0 ? $0 : nil }
        source = (try c.decodeIfPresent(String.self, forKey: .source) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        verified = try c.decodeIfPresent(Bool.self, forKey: .verified) ?? false
    }

    public var totalPhaseMs: Double {
        phasesMs.values.reduce(0, +)
    }
}

public struct ClimbTrial: Codable, Identifiable, Hashable, Sendable {
    public var id: Int { trial }
    public let trial: Int
    public let author: String
    public let score: Double?
    public let before: Double?
    public let after: Double?
    public let gain: Double
    public let elapsedS: Double
    public let outcome: ClimbTrialOutcome
    public let spread: Double?
    public let hypothesis: String
    public let changedFiles: Int
    public let reviewer: String?
    public let appPerformance: ClimbAppPerformance?

    enum CodingKeys: String, CodingKey {
        case trial, author, score, before, after, gain
        case elapsedS = "elapsed_s"
        case outcome, hypothesis, spread
        case changedFiles = "changed_files"
        case reviewer
        case appPerformance = "app_performance"
    }

    public init(
        trial: Int,
        author: String,
        score: Double?,
        before: Double?,
        after: Double?,
        gain: Double,
        elapsedS: Double,
        outcome: ClimbTrialOutcome,
        hypothesis: String,
        changedFiles: Int = 0,
        reviewer: String? = nil,
        appPerformance: ClimbAppPerformance? = nil
    ) {
        self.trial = trial
        self.author = author
        self.score = score?.isFinite == true ? score : nil
        self.before = before?.isFinite == true ? before : nil
        self.after = after?.isFinite == true ? after : nil
        self.gain = gain.isFinite ? gain : 0
        self.elapsedS = max(0, elapsedS.isFinite ? elapsedS : 0)
        self.outcome = outcome
        self.spread = nil
        self.hypothesis = hypothesis
        self.changedFiles = max(0, changedFiles)
        let trimmedReviewer = reviewer?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.reviewer = trimmedReviewer?.isEmpty == false ? trimmedReviewer : nil
        self.appPerformance = appPerformance
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedTrial = try c.decode(Int.self, forKey: .trial)
        guard decodedTrial >= 1 else {
            throw DecodingError.dataCorruptedError(forKey: .trial, in: c, debugDescription: "Trial index must be >= 1")
        }
        trial = decodedTrial
        author = try c.requiredClimbText(.author)
        score = try c.decodeOptionalFiniteDouble(.score)
        before = try c.decodeOptionalFiniteDouble(.before)
        after = try c.decodeOptionalFiniteDouble(.after)
        gain = try c.decodeOptionalFiniteDouble(.gain) ?? 0
        elapsedS = max(0, try c.decodeOptionalFiniteDouble(.elapsedS) ?? 0)
        outcome = try c.decode(ClimbTrialOutcome.self, forKey: .outcome)
        spread = try c.decodeOptionalFiniteDouble(.spread)
        hypothesis = try c.decodeIfPresent(String.self, forKey: .hypothesis) ?? ""
        changedFiles = max(0, try c.decodeIfPresent(Int.self, forKey: .changedFiles) ?? 0)
        if let rawReviewer = try c.decodeIfPresent(String.self, forKey: .reviewer) {
            let trimmed = rawReviewer.trimmingCharacters(in: .whitespacesAndNewlines)
            reviewer = trimmed.isEmpty ? nil : trimmed
        } else {
            reviewer = nil
        }
        appPerformance = try? c.decodeIfPresent(ClimbAppPerformance.self, forKey: .appPerformance)
    }
}

public struct ClimbAgentStats: Codable, Identifiable, Hashable, Sendable {
    public var id: String { author.lowercased() }
    public let author: String
    public let attempts: Int
    public let valid: Int
    public let kept: Int
    public let infra: Int
    public let reviews: Int
    public let vetoes: Int
    public let interrupted: Int
    public let gain: Double
    public let medianGain: Double?
    public let elapsedS: Double

    enum CodingKeys: String, CodingKey {
        case author, attempts, valid, kept, infra, gain, reviews, vetoes, interrupted
        case medianGain = "median_gain"
        case elapsedS = "elapsed_s"
    }

    public init(
        author: String,
        attempts: Int,
        valid: Int,
        kept: Int,
        infra: Int,
        gain: Double,
        medianGain: Double?,
        elapsedS: Double
    ) {
        self.author = author
        self.attempts = max(0, attempts)
        self.valid = max(0, valid)
        self.kept = max(0, kept)
        self.infra = max(0, infra)
        self.reviews = 0
        self.vetoes = 0
        self.interrupted = max(0, self.attempts - self.valid - self.infra)
        self.gain = gain.isFinite ? gain : 0
        self.medianGain = medianGain?.isFinite == true ? medianGain : nil
        self.elapsedS = max(0, elapsedS.isFinite ? elapsedS : 0)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        author = try c.requiredClimbText(.author)
        attempts = max(0, try c.decodeIfPresent(Int.self, forKey: .attempts) ?? 0)
        valid = max(0, try c.decodeIfPresent(Int.self, forKey: .valid) ?? 0)
        kept = max(0, try c.decodeIfPresent(Int.self, forKey: .kept) ?? 0)
        infra = max(0, try c.decodeIfPresent(Int.self, forKey: .infra) ?? 0)
        gain = try c.decodeOptionalFiniteDouble(.gain) ?? 0
        medianGain = try c.decodeOptionalFiniteDouble(.medianGain)
        elapsedS = max(0, try c.decodeOptionalFiniteDouble(.elapsedS) ?? 0)
        // The host includes the current attempt in attempts before it has an outcome.
        interrupted = max(0, try c.decodeIfPresent(Int.self, forKey: .interrupted) ?? (attempts - valid - infra))
        reviews = max(0, try c.decodeIfPresent(Int.self, forKey: .reviews) ?? 0)
        vetoes = max(0, try c.decodeIfPresent(Int.self, forKey: .vetoes) ?? 0)
    }

    /// Returns `nil` when the resolved denominator (`valid`) is zero so callers display "No data" / "brak danych".
    public var acceptanceRate: Double? {
        guard valid > 0 else { return nil }
        return Double(kept) / Double(valid)
    }
}

public struct ClimbCallRecord: Codable, Hashable, Identifiable, Sendable {
    public var id: String { "\(attempt)-\(stage)-\(author)-\(elapsedS)-\(failure ?? "ok")" }
    public let stage: String
    public let author: String
    public let attempt: Int
    public let elapsedS: Double
    public let tokens: Int?
    public let failure: String?
    public let transport: String?
    public let promptBytes: Int?
    public let progress: Int?

    enum CodingKeys: String, CodingKey {
        case stage, author, attempt, tokens, failure, transport, progress
        case elapsedS = "elapsed_s"
        case promptBytes = "prompt_bytes"
    }

    public init(
        stage: String,
        author: String,
        attempt: Int,
        elapsedS: Double,
        tokens: Int? = nil,
        failure: String? = nil,
        transport: String? = nil,
        promptBytes: Int? = nil,
        progress: Int? = nil
    ) {
        self.stage = stage.trimmingCharacters(in: .whitespacesAndNewlines)
        self.author = author.trimmingCharacters(in: .whitespacesAndNewlines)
        self.attempt = max(0, attempt)
        self.elapsedS = max(0, elapsedS.isFinite ? elapsedS : 0)
        self.tokens = tokens.flatMap { $0 >= 0 ? $0 : nil }
        let trimmedFailure = failure?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.failure = trimmedFailure?.isEmpty == false ? trimmedFailure : nil
        let trimmedTransport = transport?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.transport = trimmedTransport?.isEmpty == false ? trimmedTransport : nil
        self.promptBytes = promptBytes.flatMap { $0 >= 0 ? $0 : nil }
        self.progress = progress.flatMap { $0 >= 0 ? $0 : nil }
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        stage = (try c.decodeIfPresent(String.self, forKey: .stage) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        author = (try c.decodeIfPresent(String.self, forKey: .author) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        attempt = max(0, try c.decodeIfPresent(Int.self, forKey: .attempt) ?? 0)
        elapsedS = max(0, try c.decodeOptionalFiniteDouble(.elapsedS) ?? 0)
        tokens = (try c.decodeIfPresent(Int.self, forKey: .tokens)).flatMap { $0 >= 0 ? $0 : nil }
        if let rawFailure = try c.decodeIfPresent(String.self, forKey: .failure) {
            let trimmed = rawFailure.trimmingCharacters(in: .whitespacesAndNewlines)
            failure = trimmed.isEmpty ? nil : trimmed
        } else {
            failure = nil
        }
        if let rawTransport = try c.decodeIfPresent(String.self, forKey: .transport) {
            let trimmed = rawTransport.trimmingCharacters(in: .whitespacesAndNewlines)
            transport = trimmed.isEmpty ? nil : trimmed
        } else {
            transport = nil
        }
        promptBytes = (try c.decodeIfPresent(Int.self, forKey: .promptBytes)).flatMap { $0 >= 0 ? $0 : nil }
        progress = (try c.decodeIfPresent(Int.self, forKey: .progress)).flatMap { $0 >= 0 ? $0 : nil }
    }
}

public struct ClimbEfficiencyRole: Codable, Hashable, Identifiable, Sendable {
    public var id: String { "\(role.lowercased())::\(author.lowercased())" }
    public let role: String
    public let author: String
    public let calls: Int
    public let reported: Int
    public let tokens: Int?

    public init(role: String, author: String, calls: Int, reported: Int, tokens: Int?) {
        self.role = role.trimmingCharacters(in: .whitespacesAndNewlines)
        self.author = author.trimmingCharacters(in: .whitespacesAndNewlines)
        self.calls = max(0, calls)
        self.reported = max(0, reported)
        self.tokens = tokens.flatMap { $0 >= 0 ? $0 : nil }
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        role = try c.requiredClimbText(.role)
        author = try c.requiredClimbText(.author)
        calls = max(0, try c.decodeIfPresent(Int.self, forKey: .calls) ?? 0)
        reported = max(0, try c.decodeIfPresent(Int.self, forKey: .reported) ?? 0)
        tokens = (try c.decodeIfPresent(Int.self, forKey: .tokens)).flatMap { $0 >= 0 ? $0 : nil }
    }

    public var hasCompleteCoverage: Bool {
        calls > 0 && reported >= calls && tokens != nil
    }
}

public struct ClimbEfficiencyPoint: Codable, Hashable, Identifiable, Sendable {
    public var id: Int { trial }
    public let trial: Int
    public let tokens: Int?
    public let score: Double?
    public let outcome: String
    public let author: String

    public init(trial: Int, tokens: Int?, score: Double?, outcome: String, author: String) {
        self.trial = max(1, trial)
        self.tokens = tokens.flatMap { $0 >= 0 ? $0 : nil }
        self.score = score?.isFinite == true ? score : nil
        self.outcome = outcome.trimmingCharacters(in: .whitespacesAndNewlines)
        self.author = author.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedTrial = try c.decode(Int.self, forKey: .trial)
        guard decodedTrial >= 1 else {
            throw DecodingError.dataCorruptedError(forKey: .trial, in: c, debugDescription: "Trial must be >= 1")
        }
        trial = decodedTrial
        tokens = (try c.decodeIfPresent(Int.self, forKey: .tokens)).flatMap { $0 >= 0 ? $0 : nil }
        score = try c.decodeOptionalFiniteDouble(.score)
        outcome = (try c.decodeIfPresent(String.self, forKey: .outcome) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        author = try c.requiredClimbText(.author)
    }

    public var parsedOutcome: ClimbTrialOutcome {
        ClimbTrialOutcome(rawValue: outcome.lowercased()) ?? .noise
    }
}

public struct ClimbEfficiency: Codable, Hashable, Sendable {
    public let policy: String
    public let calls: Int
    public let reported: Int
    public let tokens: Int?
    public let knownTokens: Int
    public let costUsd: Double?
    public let tokensPerSuccess: Double?
    public let verifiedSuccesses: Int
    public let byRole: [ClimbEfficiencyRole]
    public let points: [ClimbEfficiencyPoint]

    enum CodingKeys: String, CodingKey {
        case policy, calls, reported, tokens
        case knownTokens = "known_tokens"
        case costUsd = "cost_usd"
        case tokensPerSuccess = "tokens_per_success"
        case verifiedSuccesses = "verified_successes"
        case byRole = "by_role"
        case points
    }

    public init(
        policy: String,
        calls: Int,
        reported: Int,
        tokens: Int?,
        knownTokens: Int,
        costUsd: Double? = nil,
        tokensPerSuccess: Double? = nil,
        verifiedSuccesses: Int = 0,
        byRole: [ClimbEfficiencyRole] = [],
        points: [ClimbEfficiencyPoint] = []
    ) {
        self.policy = policy.trimmingCharacters(in: .whitespacesAndNewlines)
        self.calls = max(0, calls)
        self.reported = max(0, reported)
        self.tokens = tokens.flatMap { $0 >= 0 ? $0 : nil }
        self.knownTokens = max(0, knownTokens)
        self.costUsd = costUsd.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.tokensPerSuccess = tokensPerSuccess.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.verifiedSuccesses = max(0, verifiedSuccesses)
        self.byRole = byRole
        self.points = points.sorted { $0.trial < $1.trial }
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        policy = (try c.decodeIfPresent(String.self, forKey: .policy) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        calls = max(0, try c.decodeIfPresent(Int.self, forKey: .calls) ?? 0)
        reported = max(0, try c.decodeIfPresent(Int.self, forKey: .reported) ?? 0)
        tokens = (try c.decodeIfPresent(Int.self, forKey: .tokens)).flatMap { $0 >= 0 ? $0 : nil }
        knownTokens = max(0, try c.decodeIfPresent(Int.self, forKey: .knownTokens) ?? 0)
        costUsd = (try c.decodeOptionalFiniteDouble(.costUsd)).flatMap { $0 >= 0 ? $0 : nil }
        tokensPerSuccess = (try c.decodeOptionalFiniteDouble(.tokensPerSuccess)).flatMap { $0 >= 0 ? $0 : nil }
        verifiedSuccesses = max(0, try c.decodeIfPresent(Int.self, forKey: .verifiedSuccesses) ?? 0)
        byRole = try c.decodeIfPresent([ClimbEfficiencyRole].self, forKey: .byRole) ?? []
        points = (try c.decodeIfPresent([ClimbEfficiencyPoint].self, forKey: .points) ?? []).sorted { $0.trial < $1.trial }
    }

    public var missingTelemetryCalls: Int {
        max(0, calls - reported)
    }

    public var telemetryCoverageFraction: Double? {
        guard calls > 0 else { return nil }
        return min(1.0, max(0.0, Double(reported) / Double(calls)))
    }

    public var hasCompleteTelemetry: Bool {
        calls > 0 && reported >= calls && tokens != nil
    }

    public var hasMissingCoverage: Bool {
        !hasCompleteTelemetry || points.contains { $0.tokens == nil }
    }

    /// Tokens per verified success may only be reported when telemetry is complete and at least one success is verified.
    public var canReportTokensPerSuccess: Bool {
        hasCompleteTelemetry && verifiedSuccesses > 0 && tokensPerSuccess != nil
    }

    /// Monetary cost may only be reported when telemetry is complete and billing data is present.
    public var canReportCostUsd: Bool {
        hasCompleteTelemetry && costUsd != nil
    }
}

public struct ClimbReviewCase: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let message: String
    public let expected: String
    public let actual: String

    public init(id: String, message: String, expected: String = "chat", actual: String) {
        self.id = id.trimmingCharacters(in: .whitespacesAndNewlines)
        self.message = message.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedExpected = expected.trimmingCharacters(in: .whitespacesAndNewlines)
        self.expected = trimmedExpected.isEmpty ? "chat" : trimmedExpected
        self.actual = actual.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.requiredClimbText(.id)
        message = try c.requiredClimbText(.message)
        let rawExpected = (try c.decodeIfPresent(String.self, forKey: .expected) ?? "chat")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        expected = rawExpected.isEmpty ? "chat" : rawExpected
        actual = (try c.decodeIfPresent(String.self, forKey: .actual) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

public struct ClimbReviewCheck: Codable, Hashable, Identifiable, Sendable {
    public var id: String {
        "\(trial)-\(repairOf.map(String.init) ?? "0")-\(author.lowercased())-\(reviewer.lowercased())-\(verdict.lowercased())"
    }
    public let trial: Int
    public let author: String
    public let reviewer: String
    public let verdict: String
    public let vetoCode: String?
    public let evidence: String
    public let cases: [ClimbReviewCase]
    public let repairOf: Int?
    public let outcome: String

    enum CodingKeys: String, CodingKey {
        case trial, author, reviewer, verdict, evidence, cases, outcome
        case vetoCode = "veto_code"
        case repairOf = "repair_of"
    }

    public init(
        trial: Int,
        author: String,
        reviewer: String,
        verdict: String,
        vetoCode: String? = nil,
        evidence: String,
        cases: [ClimbReviewCase] = [],
        repairOf: Int? = nil,
        outcome: String
    ) {
        self.trial = max(1, trial)
        self.author = author.trimmingCharacters(in: .whitespacesAndNewlines)
        self.reviewer = reviewer.trimmingCharacters(in: .whitespacesAndNewlines)
        self.verdict = verdict.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedCode = vetoCode?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.vetoCode = trimmedCode?.isEmpty == false ? trimmedCode : nil
        self.evidence = evidence.trimmingCharacters(in: .whitespacesAndNewlines)
        self.cases = cases
        self.repairOf = repairOf.flatMap { $0 >= 1 ? $0 : nil }
        self.outcome = outcome.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedTrial = try c.decode(Int.self, forKey: .trial)
        guard decodedTrial >= 1 else {
            throw DecodingError.dataCorruptedError(forKey: .trial, in: c, debugDescription: "Trial index must be >= 1")
        }
        trial = decodedTrial
        author = try c.requiredClimbText(.author)
        reviewer = (try c.decodeIfPresent(String.self, forKey: .reviewer) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let rawVerdict = (try c.decodeIfPresent(String.self, forKey: .verdict) ?? "unavailable")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        verdict = rawVerdict.isEmpty ? "unavailable" : rawVerdict
        if let rawCode = try c.decodeIfPresent(String.self, forKey: .vetoCode) {
            let trimmed = rawCode.trimmingCharacters(in: .whitespacesAndNewlines)
            vetoCode = trimmed.isEmpty ? nil : trimmed
        } else {
            vetoCode = nil
        }
        let rawEvidence = (try c.decodeIfPresent(String.self, forKey: .evidence) ?? "unavailable")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        evidence = rawEvidence.isEmpty ? "unavailable" : rawEvidence
        cases = (try? c.decodeIfPresent([ClimbReviewCase].self, forKey: .cases)) ?? []
        if let rawRepair = try c.decodeIfPresent(Int.self, forKey: .repairOf), rawRepair >= 1 {
            repairOf = rawRepair
        } else {
            repairOf = nil
        }
        let rawOutcome = (try c.decodeIfPresent(String.self, forKey: .outcome) ?? "pending")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        outcome = rawOutcome.isEmpty ? "pending" : rawOutcome
    }

    public var normalizedVerdict: String { verdict.lowercased() }
    public var normalizedEvidence: String { evidence.lowercased() }
    public var normalizedOutcome: String { outcome.lowercased() }
    public var isRepairAttempt: Bool { repairOf != nil }
    public var isReproduced: Bool { normalizedEvidence == "reproduced" }
    public var isUnconfirmedVeto: Bool { normalizedVerdict == "veto" && normalizedEvidence == "unconfirmed" }
    public var isApprovedThenGuardRejected: Bool { normalizedVerdict == "approved" && normalizedOutcome == "guard" }
    public var isKept: Bool { normalizedOutcome == "kept" }
    public var isPending: Bool { normalizedOutcome == "pending" }
    public var isOppositeReviewer: Bool {
        let a = author.lowercased()
        let r = reviewer.lowercased()
        return (a == "astra" && r == "neon") || (a == "neon" && r == "astra")
    }
    public var parsedTrialOutcome: ClimbTrialOutcome? {
        ClimbTrialOutcome(rawValue: normalizedOutcome)
    }
}

public struct ClimbCrossReview: Codable, Hashable, Sendable {
    public let authors: [String]
    public let reviewer: String
    public let decision: String
    public let vetoCode: String?
    private let separated: Bool

    enum CodingKeys: String, CodingKey {
        case authors, reviewer, decision, separated
        case vetoCode = "veto_code"
    }

    public var independent: Bool {
        separated && (decision == "approved" || decision == "veto") &&
            ((authors == ["astra"] && reviewer == "neon") || (authors == ["neon"] && reviewer == "astra"))
    }
}

public struct ClimbSnapshot: Codable, Hashable, Sendable {
    public let objective: ClimbObjective
    public let seq: Int
    public let status: String
    public let reason: String
    public let baseline: Double?
    public let best: Double?
    public let elapsedS: Double
    public let activeAuthor: String?
    public let verifying: Bool
    public let verified: Bool
    public let decision: String?
    public let pending: String?
    public let holdout: Double?
    public let trials: [ClimbTrial]
    public let agents: [ClimbAgentStats]
    public let calls: [ClimbCallRecord]
    public let reviewChecks: [ClimbReviewCheck]
    public let crossReview: ClimbCrossReview?
    public let appPerformance: ClimbAppPerformance?
    public let efficiency: ClimbEfficiency?

    enum CodingKeys: String, CodingKey {
        case objective, seq, status, reason, baseline, best
        case elapsedS = "elapsed_s"
        case activeAuthor = "active_author"
        case verifying, verified, holdout, trials, agents, decision, pending, calls
        case reviewChecks = "review_checks"
        case crossReview = "cross_review"
        case appPerformance = "app_performance"
        case efficiency
    }

    public init(
        objective: ClimbObjective,
        seq: Int,
        status: String,
        reason: String = "",
        baseline: Double? = nil,
        best: Double? = nil,
        elapsedS: Double = 0,
        activeAuthor: String? = nil,
        verified: Bool = false,
        holdout: Double? = nil,
        trials: [ClimbTrial] = [],
        agents: [ClimbAgentStats] = [],
        calls: [ClimbCallRecord] = [],
        reviewChecks: [ClimbReviewCheck] = [],
        crossReview: ClimbCrossReview? = nil,
        appPerformance: ClimbAppPerformance? = nil,
        efficiency: ClimbEfficiency? = nil
    ) {
        self.objective = objective
        self.seq = max(0, seq)
        self.status = status
        self.reason = reason
        self.baseline = baseline?.isFinite == true ? baseline : nil
        self.best = best?.isFinite == true ? best : nil
        self.elapsedS = max(0, elapsedS.isFinite ? elapsedS : 0)
        let trimmedAuthor = activeAuthor?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.activeAuthor = trimmedAuthor?.isEmpty == false ? trimmedAuthor : nil
        self.decision = nil
        self.pending = nil
        self.verifying = false
        self.verified = verified
        self.holdout = holdout?.isFinite == true ? holdout : nil
        self.trials = trials.sorted { $0.trial < $1.trial }
        self.agents = agents
        self.calls = calls
        self.reviewChecks = reviewChecks.sorted { $0.trial < $1.trial }
        self.crossReview = crossReview
        self.appPerformance = appPerformance
        self.efficiency = efficiency
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        objective = try c.decode(ClimbObjective.self, forKey: .objective)
        let decodedSeq = try c.decode(Int.self, forKey: .seq)
        guard decodedSeq >= 0 else {
            throw DecodingError.dataCorruptedError(forKey: .seq, in: c, debugDescription: "seq must be non-negative")
        }
        seq = decodedSeq
        status = try c.requiredClimbText(.status)
        reason = (try c.decodeIfPresent(String.self, forKey: .reason) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        baseline = try c.decodeOptionalFiniteDouble(.baseline)
        best = try c.decodeOptionalFiniteDouble(.best)
        elapsedS = max(0, try c.decodeOptionalFiniteDouble(.elapsedS) ?? 0)
        if let rawActive = try c.decodeIfPresent(String.self, forKey: .activeAuthor) {
            let trimmed = rawActive.trimmingCharacters(in: .whitespacesAndNewlines)
            activeAuthor = trimmed.isEmpty ? nil : trimmed
        } else {
            activeAuthor = nil
        }
        decision = try c.decodeIfPresent(String.self, forKey: .decision)
        pending = try c.decodeIfPresent(String.self, forKey: .pending)
        verifying = try c.decodeIfPresent(Bool.self, forKey: .verifying) ?? false
        verified = try c.decodeIfPresent(Bool.self, forKey: .verified) ?? false
        holdout = try c.decodeOptionalFiniteDouble(.holdout)
        trials = (try c.decodeIfPresent([ClimbTrial].self, forKey: .trials) ?? []).sorted { $0.trial < $1.trial }
        agents = try c.decodeIfPresent([ClimbAgentStats].self, forKey: .agents) ?? []
        calls = (try? c.decodeIfPresent([ClimbCallRecord].self, forKey: .calls)) ?? []
        reviewChecks = ((try? c.decodeIfPresent([ClimbReviewCheck].self, forKey: .reviewChecks)) ?? [])
            .sorted { $0.trial < $1.trial }
        crossReview = try? c.decodeIfPresent(ClimbCrossReview.self, forKey: .crossReview)
        appPerformance = try? c.decodeIfPresent(ClimbAppPerformance.self, forKey: .appPerformance)
        efficiency = try? c.decodeIfPresent(ClimbEfficiency.self, forKey: .efficiency)
    }

    public func reviewCheck(forTrial trial: Int) -> ClimbReviewCheck? {
        reviewChecks.last { $0.trial == trial }
    }

    public func repairs(ofTrial trial: Int) -> [ClimbReviewCheck] {
        reviewChecks.filter { $0.repairOf == trial }
    }

    public var reproducedReviewCaseIds: [String] {
        var seen = Set<String>()
        var ids: [String] = []
        for check in reviewChecks where check.isReproduced {
            for reviewCase in check.cases where seen.insert(reviewCase.id).inserted {
                ids.append(reviewCase.id)
            }
        }
        return ids
    }

    public var normalizedStatus: String {
        let value = status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        if value == "INTERRUPTED" && reason == "cancelled" { return "CANCELLED" }
        if value == "COMPLETED" && decision == "keep" { return "KEPT" }
        if value == "COMPLETED" && decision == "discard" { return "DISCARDED" }
        if value == "IN_PROGRESS" && verifying { return "VERIFYING" }
        return value == "IN_PROGRESS" ? "RUNNING" : value
    }

    public var isRunningLike: Bool {
        ["RUNNING", "VERIFYING", "STARTED"].contains(normalizedStatus)
    }

    public var isPausedLike: Bool {
        normalizedStatus == "PAUSED" || (normalizedStatus == "INTERRUPTED" && reason == "paused")
    }

    public var isDecisionRecorded: Bool {
        normalizedStatus == "KEPT" || normalizedStatus == "DISCARDED"
    }

    public var isFinishedForDecision: Bool {
        ["COMPLETED", "FINISHED", "DONE", "BUDGET_EXHAUSTED", "STOPPED", "READY_FOR_REVIEW"].contains(normalizedStatus)
    }

    public var keptTrialCount: Int {
        trials.filter(\.outcome.isKept).count
    }

    public var resolvedTrialCount: Int {
        trials.filter(\.outcome.countsInResolvedDenominator).count
    }

    public var hasAcceptedImprovement: Bool {
        if keptTrialCount > 0 { return true }
        guard let baseline, let best else { return false }
        return objective.direction.directionalDelta(from: baseline, to: best) > 0
    }

    public var totalGain: Double? {
        guard let baseline, let best else { return nil }
        return objective.direction.directionalDelta(from: baseline, to: best)
    }

    /// Target attainment may only be reported when verified on the holdout set.
    public var holdoutTargetConfirmed: Bool {
        guard verified, let holdout else { return false }
        return objective.direction.meetsTarget(holdout, target: objective.target)
    }

    public var workingTargetReached: Bool {
        guard let best else { return false }
        return objective.direction.meetsTarget(best, target: objective.target)
    }

    public var agentGainSum: Double {
        agents.reduce(0) { $0 + $1.gain }
    }

    public var overheadElapsedS: Double {
        let agentTotal = agents.reduce(0) { $0 + max(0, $1.elapsedS) }
        return max(0, elapsedS - agentTotal)
    }

    public var timeProgressFraction: Double {
        guard objective.wallS > 0 else { return 0 }
        return min(1.0, max(0.0, elapsedS / objective.wallS))
    }

    public var trialProgressFraction: Double {
        guard objective.maxTrials > 0 else { return 0 }
        return min(1.0, max(0.0, Double(trials.count) / Double(objective.maxTrials)))
    }

    public var trialsSinceLastKept: Int {
        guard let lastKeptIndex = trials.lastIndex(where: \.outcome.isKept) else {
            return trials.count
        }
        return max(0, trials.count - 1 - lastKeptIndex)
    }

    public func isNewer(than previous: ClimbSnapshot?) -> Bool {
        guard let previous else { return true }
        return seq > previous.seq
    }

    public func hasSequenceGap(after previous: ClimbSnapshot?) -> Bool {
        guard let previous else { return false }
        return seq > previous.seq + 1
    }
}

public struct ClimbSnapshotResponse: Codable, Hashable, Sendable {
    public let nodeId: String
    public let runKey: String
    public let climb: ClimbSnapshot

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case climb
    }

    public init(nodeId: String, runKey: String, climb: ClimbSnapshot) {
        self.nodeId = nodeId
        self.runKey = runKey
        self.climb = climb
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.requiredClimbText(.nodeId)
        runKey = try c.requiredClimbText(.runKey)
        climb = try c.decode(ClimbSnapshot.self, forKey: .climb)
    }
}

public struct ClimbStreamPayload: Decodable, Hashable, Sendable {
    public let nodeId: String?
    public let runKey: String
    public let climb: ClimbSnapshot

    enum CodingKeys: String, CodingKey {
        case nodeId = "node_id"
        case runKey = "run_key"
        case climb
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodeId = try c.decodeIfPresent(String.self, forKey: .nodeId)
        runKey = try c.requiredClimbText(.runKey)
        climb = try c.decode(ClimbSnapshot.self, forKey: .climb)
    }
}

public enum ClimbOwnerAction: String, Codable, Hashable, Sendable, CaseIterable {
    case pause
    case resume
    case finish
    case cancel
    case keep
    case discard
}

public enum ClimbControlAction: String, Codable, Hashable, Sendable, CaseIterable {
    case status
    case pause
    case resume
    case finish
    case cancel
    case keep
    case discard

    public var isMutation: Bool { self != .status }

    public var ownerAction: ClimbOwnerAction? {
        ClimbOwnerAction(rawValue: rawValue)
    }
}

public struct ClimbControlInstruction: Codable, Hashable, Sendable {
    public let runKey: String
    public let action: ClimbControlAction
    public let trial: Int?
    public let author: String?

    enum CodingKeys: String, CodingKey {
        case runKey = "run_key"
        case action, trial, author
    }

    public init(runKey: String, action: ClimbControlAction, trial: Int? = nil, author: String? = nil) {
        self.runKey = runKey.trimmingCharacters(in: .whitespacesAndNewlines)
        self.action = action
        self.trial = trial.flatMap { $0 >= 1 ? $0 : nil }
        let trimmed = author?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.author = trimmed?.isEmpty == false ? trimmed : nil
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runKey = try c.requiredClimbText(.runKey)
        action = try c.decode(ClimbControlAction.self, forKey: .action)
        if let decodedTrial = try c.decodeIfPresent(Int.self, forKey: .trial) {
            guard decodedTrial >= 1 else {
                throw DecodingError.dataCorruptedError(forKey: .trial, in: c, debugDescription: "Trial must be >= 1")
            }
            trial = decodedTrial
        } else {
            trial = nil
        }
        if let rawAuthor = try c.decodeIfPresent(String.self, forKey: .author) {
            let trimmed = rawAuthor.trimmingCharacters(in: .whitespacesAndNewlines)
            author = trimmed.isEmpty ? nil : trimmed
        } else {
            author = nil
        }
    }
}

public struct ClimbActionResponse: Codable, Equatable, Sendable {
    public let ok: Bool
    public let nodeId: String?
    public let runKey: String?
    public let seq: Int?
    public let status: String?
    public let climb: ClimbSnapshot?

    enum CodingKeys: String, CodingKey {
        case ok, seq, status, climb
        case nodeId = "node_id"
        case runKey = "run_key"
    }

    public init(
        ok: Bool,
        nodeId: String? = nil,
        runKey: String? = nil,
        seq: Int? = nil,
        status: String? = nil,
        climb: ClimbSnapshot? = nil
    ) {
        self.ok = ok
        self.nodeId = nodeId
        self.runKey = runKey
        self.seq = seq
        self.status = status
        self.climb = climb
    }
}

public enum ClimbStreamMergeResult: Equatable, Sendable {
    case ignoredDuplicate
    case applied
    case appliedWithGap
}

public extension ClimbAppPerformance {
    var deviceVerified: Bool {
        verified && ["physical_device", "device", "iphone"].contains(source.lowercased())
    }
}
