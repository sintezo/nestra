import Foundation
import Observation

/// Only controls the local prompt. The host still checks permissions and the exact revision.
public enum AuthorizationProfile: String, CaseIterable, Sendable {
    case standard, relaxed, strict

    private var strength: Int {
        switch self {
        case .relaxed: 0
        case .standard: 1
        case .strict: 2
        }
    }

    public func isLower(than other: Self) -> Bool { strength < other.strength }

    public func requiresAuthentication(for action: AuthorizationAction) -> Bool {
        switch action {
        case .routine: self == .strict
        case .boundedApproval: self != .relaxed
        case .sensitive, .unknown: true
        }
    }
}

public enum AuthorizationAction: Sendable, Equatable {
    case routine, boundedApproval, sensitive, unknown

    public static func run(_ action: String, detail: RunDetail? = nil) -> Self {
        switch action {
        case "stop", "archive": return .routine
        case "start", "resume":
            guard let detail, detail.approvedAt?.isEmpty == false,
                  detail.sessionsLimit > 0, detail.wallLimitS > 0, detail.wallLimitS.isFinite,
                  detail.pipeline?.managed != true, detail.rawIsRunning == false else { return .sensitive }
            if action == "start" { return detail.isExplicitlyReadyForInitialStart ? .routine : .sensitive }
            return detail.openQuestion == nil || !detail.pendingAnswers.isEmpty ? .routine : .sensitive
        default: return .unknown
        }
    }

    static func idea(_ state: String) -> Self {
        switch state {
        case "candidate", "captured", "archived": .routine
        default: .unknown
        }
    }

    static func climb(_ action: ClimbOwnerAction) -> Self {
        switch action {
        case .pause, .resume: .routine
        case .cancel, .discard, .finish, .keep: .sensitive
        }
    }

    public static func workspace(_ action: String, job: WorkspaceJob? = nil) -> Self {
        switch action {
        case "plan", "assess", "link": return .routine
        case "review", "decline": return .sensitive
        case "approve":
            guard let job, job.stage == "reviewed", !job.macOnly, !job.sha256.isEmpty,
                  let terms = try? JSONDecoder().decode(ArchitectTerms.self, from: Data(job.details.utf8)),
                  terms.sha256 == job.sha256, terms.reviewed == true, terms.graph != nil,
                  terms.limits.draftLimits.isBounded(scope: terms.scope) else { return .sensitive }
            return .boundedApproval
        default: return .unknown
        }
    }

    public static func approval(_ draft: PlanDraft) -> Self {
        guard draft.immutable, draft.executionGate == "ready", draft.secrets.isEmpty,
              draft.planKind == nil || draft.planKind == "hill_climb",
              !draft.planSha256.isEmpty, draft.projectId?.isEmpty == false,
              let limits = draft.limits, let scope = draft.permissions?.allowedScope,
              limits.isBounded(scope: scope) else { return .sensitive }
        return .boundedApproval
    }
}

extension RunDetail {
    public func identifies(run key: String, on node: String) -> Bool {
        runKey == key && (nodeId == nil || nodeId == node)
    }

    /// Ignore changing progress and elapsed time, but recheck every input to the local decision.
    public func matchesAuthorization(_ prior: RunDetail, for action: String) -> Bool {
        runKey == prior.runKey && nodeId == prior.nodeId && runId == prior.runId &&
        projectId == prior.projectId && status == prior.status && persistedStatus == prior.persistedStatus &&
        isRunning == prior.isRunning && rawIsRunning == prior.rawIsRunning && approvedAt == prior.approvedAt &&
        sessionsLimit == prior.sessionsLimit && wallLimitS == prior.wallLimitS &&
        sessionsUsed == prior.sessionsUsed && rawSessionsUsed == prior.rawSessionsUsed &&
        openQuestion == prior.openQuestion && pendingAnswers == prior.pendingAnswers &&
        pipeline?.managed == prior.pipeline?.managed &&
        AuthorizationAction.run(action, detail: self) == AuthorizationAction.run(action, detail: prior)
    }
}

extension DraftLimits {
    func isBounded(scope: [String]) -> Bool {
        guard let wallS, wallS.isFinite, wallS > 0, let sessions, sessions > 0,
              let sessionS, sessionS.isFinite, sessionS > 0, let retries, retries >= 0 else { return false }
        return !scope.isEmpty && scope.allSatisfy { path in
            !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !path.contains(where: { "*?[]\\".contains($0) }) &&
                Set(path.lowercased().components(separatedBy: "/")).isDisjoint(with: ["", ".", "..", ".git"])
        }
    }
}

@Observable @MainActor
public final class DeviceAuthorization {
    private static let key = "dev.nestra.authorization.profile"
    private let defaults: UserDefaults?
    private let gate: any BiometricAuthorizer
    public private(set) var profile: AuthorizationProfile
    public private(set) var changing = false

    public init(gate: any BiometricAuthorizer, defaults: UserDefaults? = nil) {
        self.gate = gate
        self.defaults = defaults
        if let stored = defaults?.object(forKey: Self.key) {
            profile = (stored as? String).flatMap(AuthorizationProfile.init(rawValue:)) ?? .strict
        } else {
            profile = .standard
        }
    }

    public func change(to next: AuthorizationProfile, polish: Bool = false) async throws {
        guard !changing else { throw CancellationError() }
        guard profile != next else { return }
        changing = true
        defer { changing = false }
        if next.isLower(than: profile) {
            try await gate.authorize(reason: polish
                ? "Ogranicz liczbę weryfikacji na tym urządzeniu"
                : "Reduce authorization prompts on this device")
        }
        try Task.checkCancellation()
        defaults?.set(next.rawValue, forKey: Self.key)
        profile = next
    }

    public func authorize(_ action: AuthorizationAction, reason: String) async throws {
        if profile.requiresAuthentication(for: action) {
            try await gate.authorize(reason: reason)
        }
        try Task.checkCancellation()
    }
}
