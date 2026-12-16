import Foundation
import Observation

public struct NodeRuntimeStatus: Identifiable, Sendable {
    public var id: String { node.nodeId }
    public let node: PairedNodeConfig
    public var online: Bool
    public var version: String?
    public var lastUpdated: Date?
    public var usingOfflineCache: Bool
    public var errorMessage: String?

    public init(
        node: PairedNodeConfig,
        online: Bool = false,
        version: String? = nil,
        lastUpdated: Date? = nil,
        usingOfflineCache: Bool = false,
        errorMessage: String? = nil
    ) {
        self.node = node
        self.online = online
        self.version = version
        self.lastUpdated = lastUpdated
        self.usingOfflineCache = usingOfflineCache
        self.errorMessage = errorMessage
    }
}

public struct FederatedRunItem: Identifiable, Hashable, Sendable {
    public var id: String { "\(node.nodeId)::\(run.runKey)" }
    public let node: PairedNodeConfig
    public let run: RunSummary

    public init(node: PairedNodeConfig, run: RunSummary) {
        self.node = node
        self.run = run
    }
}

public struct FederatedInboxItem: Identifiable, Hashable, Sendable {
    public var id: String { "\(node.nodeId)::\(item.id)" }
    public let node: PairedNodeConfig
    public let item: InboxItem
    public let deliveryState: DecisionDeliveryState

    public init(node: PairedNodeConfig, item: InboxItem, deliveryState: DecisionDeliveryState) {
        self.node = node
        self.item = item
        self.deliveryState = deliveryState
    }
}

/// Persists ONLY non-secret paired node metadata (`PairedNodeConfig`).
/// Bearer tokens live exclusively in `SecretTokenStore` (Keychain).
public protocol PairedNodeMetadataStore: Sendable {
    func loadNodes() -> [PairedNodeConfig]
    func saveNodes(_ nodes: [PairedNodeConfig])
}

public final class UserDefaultsNodeMetadataStore: PairedNodeMetadataStore, @unchecked Sendable {
    private let key: String
    private let defaults: UserDefaults

    public init(key: String = "dev.nestra.mobile.paired_nodes.v1", suiteName: String? = nil) {
        self.key = key
        self.defaults = suiteName.flatMap { UserDefaults(suiteName: $0) } ?? .standard
    }

    public func loadNodes() -> [PairedNodeConfig] {
        guard let data = defaults.data(forKey: key),
              let nodes = try? JSONDecoder().decode([PairedNodeConfig].self, from: data) else {
            return []
        }
        return nodes
    }

    public func saveNodes(_ nodes: [PairedNodeConfig]) {
        if let data = try? JSONEncoder().encode(nodes) {
            defaults.set(data, forKey: key)
        }
    }
}

@Observable
@MainActor
public final class NestraCoordinator {
    public private(set) var nodes: [PairedNodeConfig] = []
    public private(set) var nodeStatuses: [String: NodeRuntimeStatus] = [:]
    public private(set) var runs: [FederatedRunItem] = []
    public private(set) var inboxItems: [FederatedInboxItem] = []
    public private(set) var recentlyCommittedDecisions: [CommittedDecisionRecord] = []
    public private(set) var projectsByNode: [String: [RegisteredProject]] = [:]
    public private(set) var isRefreshing: Bool = false
    public var lastError: String?

    private struct SubmittedDecisionInfo: Sendable {
        let nodeId: String
        let nodeName: String
        let runKey: String
        let runId: String
        let questionId: String
        let seq: Int
        let idempotencyKey: String
        let answer: String
    }

    /// Per-node slices updated incrementally as each host responds (slow host never blocks healthy hosts!).
    private var runsByNode: [String: [RunSummary]] = [:]
    private var inboxByNode: [String: [InboxItem]] = [:]
    /// Tracks submitted `queued (202)` decisions keyed by `(node, run, qid, seq)` + `idempotencyKey`.
    private var submittedDecisions: [String: SubmittedDecisionInfo] = [:]
    private let tokenStore: any SecretTokenStore
    private let metadataStore: any PairedNodeMetadataStore
    private let biometricGate: any BiometricAuthorizer
    private let cache: OfflineSummaryCache
    private let deduplicator: NotificationDeduplicator
    private let allowHTTPLoopback: Bool
    private var clients: [String: NestraAPIClient] = [:]

    public init(
        tokenStore: any SecretTokenStore = KeychainTokenStore(),
        metadataStore: any PairedNodeMetadataStore = UserDefaultsNodeMetadataStore(),
        biometricGate: any BiometricAuthorizer = LocalAuthBiometricGate(),
        cache: OfflineSummaryCache = OfflineSummaryCache(),
        deduplicator: NotificationDeduplicator = NotificationDeduplicator(),
        allowHTTPLoopback: Bool = true
    ) {
        self.tokenStore = tokenStore
        self.metadataStore = metadataStore
        self.biometricGate = biometricGate
        self.cache = cache
        self.deduplicator = deduplicator
        self.allowHTTPLoopback = allowHTTPLoopback
        self.nodes = metadataStore.loadNodes()
        for node in self.nodes {
            nodeStatuses[node.nodeId] = NodeRuntimeStatus(node: node)
        }
    }

    public func client(for node: PairedNodeConfig) throws -> NestraAPIClient {
        if let existing = clients[node.nodeId], existing.approvedOrigin == node.origin {
            return existing
        }
        let created = try NestraAPIClient(
            nodeId: node.nodeId,
            origin: node.origin,
            tokenStore: tokenStore,
            allowHTTPLoopback: allowHTTPLoopback
        )
        clients[node.nodeId] = created
        return created
    }

    /// Complete pairing ONLY after explicit user confirmation of `payload`.
    public func confirmAndCompletePairing(payload: PairingPayload, deviceLabel: String) async throws -> PairedNodeConfig {
        let paired = try await NestraAPIClient.completePairing(
            payload: payload,
            deviceLabel: deviceLabel,
            tokenStore: tokenStore,
            allowHTTPLoopback: allowHTTPLoopback
        )
        nodes.removeAll { $0.nodeId == paired.nodeId }
        nodes.append(paired)
        metadataStore.saveNodes(nodes)
        clients.removeValue(forKey: paired.nodeId)
        nodeStatuses[paired.nodeId] = NodeRuntimeStatus(node: paired, online: true, lastUpdated: Date())
        await refreshAll()
        return paired
    }

    public func removeNode(_ node: PairedNodeConfig) async {
        try? tokenStore.deleteToken(for: node.nodeId)
        await cache.clear(nodeId: node.nodeId)
        clients.removeValue(forKey: node.nodeId)
        nodes.removeAll { $0.nodeId == node.nodeId }
        nodeStatuses.removeValue(forKey: node.nodeId)
        runsByNode.removeValue(forKey: node.nodeId)
        inboxByNode.removeValue(forKey: node.nodeId)
        projectsByNode.removeValue(forKey: node.nodeId)
        submittedDecisions = submittedDecisions.filter { $0.value.nodeId != node.nodeId }
        recentlyCommittedDecisions.removeAll { $0.nodeId == node.nodeId }
        metadataStore.saveNodes(nodes)
        rebuildFederatedLists()
    }

    /// Independent per-node foreground polling loop so a slow host NEVER delays healthy hosts' refresh cadence!
    public func runIndependentForegroundPolling(
        intervalSeconds: Double = 3.0,
        onNewNotifications: (@Sendable ([ZeroContentNotificationPayload]) async -> Void)? = nil
    ) async {
        let sleepNs = UInt64(max(0.1, intervalSeconds) * 1_000_000_000)
        var activeNodeTasks: [String: Task<Void, Never>] = [:]
        defer {
            for t in activeNodeTasks.values { t.cancel() }
        }
        while !Task.isCancelled {
            let currentIds = Set(nodes.map(\.nodeId))
            for (nid, task) in activeNodeTasks where !currentIds.contains(nid) {
                task.cancel()
                activeNodeTasks.removeValue(forKey: nid)
            }
            for node in nodes where activeNodeTasks[node.nodeId] == nil {
                let targetNode = node
                activeNodeTasks[node.nodeId] = Task { @MainActor [weak self] in
                    while !Task.isCancelled {
                        guard let self else { return }
                        let alerts = await self.refreshNode(targetNode)
                        if !alerts.isEmpty, let cb = onNewNotifications {
                            await cb(alerts)
                        }
                        try? await Task.sleep(nanoseconds: sleepNs)
                    }
                }
            }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
    }

    /// Refresh a single node and immediately publish its updated state + authoritative decision commitments.
    @discardableResult
    public func refreshNode(_ node: PairedNodeConfig) async -> [ZeroContentNotificationPayload] {
        let apiOpt = try? client(for: node)
        let cacheRef = self.cache
        let res = await Self.fetchSingleNodeOffMain(node: node, api: apiOpt, cache: cacheRef)
        return await applyNodeFetchResult(
            node: res.node,
            api: apiOpt,
            status: res.status,
            runs: res.runs,
            inbox: res.inbox,
            projects: res.projects
        )
    }

    /// Parallel federated refresh across all paired nodes; publishes each host incrementally so slow/offline hosts NEVER block healthy hosts.
    @discardableResult
    public func refreshAll() async -> [ZeroContentNotificationPayload] {
        guard !nodes.isEmpty else {
            runsByNode.removeAll()
            inboxByNode.removeAll()
            runs = []
            inboxItems = []
            return []
        }
        isRefreshing = true
        defer { isRefreshing = false }

        let currentNodes = nodes
        var prepared: [(PairedNodeConfig, NestraAPIClient?)] = []
        for node in currentNodes {
            prepared.append((node, try? client(for: node)))
        }
        let cacheRef = self.cache

        struct NodeFetchOutcome: Sendable {
            let node: PairedNodeConfig
            let api: NestraAPIClient?
            let status: NodeRuntimeStatus
            let runs: [RunSummary]
            let inbox: [InboxItem]
            let projects: [RegisteredProject]
        }

        var newNotifications: [ZeroContentNotificationPayload] = []
        await withTaskGroup(of: NodeFetchOutcome.self) { group in
            for (node, apiOpt) in prepared {
                group.addTask {
                    let res = await Self.fetchSingleNodeOffMain(node: node, api: apiOpt, cache: cacheRef)
                    return NodeFetchOutcome(
                        node: res.node,
                        api: apiOpt,
                        status: res.status,
                        runs: res.runs,
                        inbox: res.inbox,
                        projects: res.projects
                    )
                }
            }
            for await out in group {
                let alerts = await applyNodeFetchResult(
                    node: out.node,
                    api: out.api,
                    status: out.status,
                    runs: out.runs,
                    inbox: out.inbox,
                    projects: out.projects
                )
                newNotifications.append(contentsOf: alerts)
            }
        }

        return newNotifications
    }

    private func applyNodeFetchResult(
        node: PairedNodeConfig,
        api: NestraAPIClient?,
        status: NodeRuntimeStatus,
        runs nodeRuns: [RunSummary],
        inbox nodeInbox: [InboxItem],
        projects nodeProjects: [RegisteredProject]
    ) async -> [ZeroContentNotificationPayload] {
        nodeStatuses[node.nodeId] = status
        runsByNode[node.nodeId] = nodeRuns
        inboxByNode[node.nodeId] = nodeInbox
        projectsByNode[node.nodeId] = nodeProjects

        if status.online, let api {
            let openKeysOnNode = Set(nodeInbox.map {
                decisionKey(nodeId: node.nodeId, runKey: $0.runKey, questionId: $0.openQuestion.questionId, seq: $0.openQuestion.seq)
            })
            let candidates = submittedDecisions.filter { $0.value.nodeId == node.nodeId && !openKeysOnNode.contains($0.key) }
            for (dKey, info) in candidates {
                // Require AUTHORITATIVE runner journal evidence keyed by `idempotency_key` before confirming!
                guard let detail = try? await api.fetchRunDetail(runKey: info.runKey) else {
                    continue
                }
                if let exact = detail.committedAnswersByIdem[info.idempotencyKey] {
                    submittedDecisions.removeValue(forKey: dKey)
                    recordCommittedDecision(
                        info,
                        authoritativeAnswer: exact.answer ?? info.answer,
                        authoritativeIdem: exact.idempotencyKey ?? info.idempotencyKey,
                        wasSuperseded: false
                    )
                } else if let winner = detail.committedAnswersByIdem.values.first(where: {
                    $0.questionId == info.questionId && $0.expectedStateSeq == info.seq
                }) ?? (detail.answeredQuestions[info.questionId]?.expectedStateSeq == info.seq
                    ? detail.answeredQuestions[info.questionId]
                    : nil),
                          let winIdem = winner.idempotencyKey,
                          !winIdem.isEmpty {
                    // A competing submission won THIS exact (question_id, expected_state_seq) in the runner journal!
                    submittedDecisions.removeValue(forKey: dKey)
                    recordCommittedDecision(
                        info,
                        authoritativeAnswer: winner.answer ?? "",
                        authoritativeIdem: winIdem,
                        wasSuperseded: winIdem != info.idempotencyKey
                    )
                }
            }
        }

        var alerts: [ZeroContentNotificationPayload] = []
        for item in nodeInbox {
            let dKey = decisionKey(nodeId: node.nodeId, runKey: item.runKey, questionId: item.openQuestion.questionId, seq: item.openQuestion.seq)
            let isQueued = (item.decisionState == "queued" || submittedDecisions[dKey] != nil)
            if !isQueued {
                let opaqueId = "\(item.openQuestion.questionId)-\(item.openQuestion.seq)"
                if let payload = await deduplicator.nextPayloadIfNew(nodeId: node.nodeId, notificationId: opaqueId) {
                    alerts.append(payload)
                }
            }
        }

        rebuildFederatedLists()
        return alerts
    }

    private func rebuildFederatedLists() {
        var allRuns: [FederatedRunItem] = []
        var allInbox: [FederatedInboxItem] = []

        for node in nodes {
            for r in runsByNode[node.nodeId] ?? [] {
                allRuns.append(FederatedRunItem(node: node, run: r))
            }
            for item in inboxByNode[node.nodeId] ?? [] {
                let dKey = decisionKey(nodeId: node.nodeId, runKey: item.runKey, questionId: item.openQuestion.questionId, seq: item.openQuestion.seq)
                let state: DecisionDeliveryState = (item.decisionState == "queued" || submittedDecisions[dKey] != nil) ? .queued : .open
                allInbox.append(FederatedInboxItem(node: node, item: item, deliveryState: state))
            }
        }

        runs = allRuns.sorted { lhs, rhs in
            if lhs.run.ownerPriority != rhs.run.ownerPriority {
                return lhs.run.ownerPriority < rhs.run.ownerPriority
            }
            return lhs.run.runId.localizedCaseInsensitiveCompare(rhs.run.runId) == .orderedAscending
        }
        inboxItems = allInbox
    }

    private func recordCommittedDecision(
        _ info: SubmittedDecisionInfo,
        authoritativeAnswer: String,
        authoritativeIdem: String,
        wasSuperseded: Bool
    ) {
        let rec = CommittedDecisionRecord(
            nodeId: info.nodeId,
            nodeName: info.nodeName,
            runKey: info.runKey,
            runId: info.runId,
            questionId: info.questionId,
            seq: info.seq,
            idempotencyKey: authoritativeIdem,
            answer: authoritativeAnswer,
            wasSuperseded: wasSuperseded
        )
        recentlyCommittedDecisions.removeAll { $0.nodeId == rec.nodeId && $0.runKey == rec.runKey && $0.questionId == rec.questionId && $0.seq == rec.seq }
        recentlyCommittedDecisions.insert(rec, at: 0)
        if recentlyCommittedDecisions.count > 20 {
            recentlyCommittedDecisions = Array(recentlyCommittedDecisions.prefix(20))
        }
    }

    private nonisolated static func fetchSingleNodeOffMain(
        node: PairedNodeConfig,
        api: NestraAPIClient?,
        cache: OfflineSummaryCache
    ) async -> (
        node: PairedNodeConfig,
        status: NodeRuntimeStatus,
        runs: [RunSummary],
        inbox: [InboxItem],
        projects: [RegisteredProject]
    ) {
        do {
            guard let api else {
                throw NestraError.invalidOrigin(node.origin)
            }
            async let healthTask = api.fetchHealth()
            async let runsTask = api.fetchRuns()
            async let inboxTask = api.fetchInbox()
            async let projTask = api.fetchProjects()
            let (health, nodeRuns, nodeInbox, nodeProjects) = try await (healthTask, runsTask, inboxTask, projTask)
            let now = Date()
            try? await cache.save(
                CachedNodeSnapshot(nodeId: node.nodeId, updatedAt: now, runs: nodeRuns, inbox: nodeInbox, projects: nodeProjects)
            )
            let st = NodeRuntimeStatus(
                node: node,
                online: true,
                version: health.version,
                lastUpdated: now,
                usingOfflineCache: false,
                errorMessage: nil
            )
            return (node, st, nodeRuns, nodeInbox, nodeProjects)
        } catch {
            if let cached = await cache.load(nodeId: node.nodeId) {
                let st = NodeRuntimeStatus(
                    node: node,
                    online: false,
                    version: nil,
                    lastUpdated: cached.updatedAt,
                    usingOfflineCache: true,
                    errorMessage: error.localizedDescription
                )
                return (node, st, cached.runs, cached.inbox, cached.projects)
            }
            let st = NodeRuntimeStatus(
                node: node,
                online: false,
                version: nil,
                lastUpdated: nil,
                usingOfflineCache: false,
                errorMessage: error.localizedDescription
            )
            return (node, st, [], [], [])
        }
    }

    // MARK: - Biometric-Gated Mutations (`decide` scope)

    public func submitDecision(
        item: FederatedInboxItem,
        answer: String,
        resume: Bool = true
    ) async throws -> DecisionAnswerResponse {
        try await biometricGate.authorize(reason: "Authorize Nestra decision for \(item.item.runId)")
        let api = try client(for: item.node)
        let idemKey = UUID().uuidString.lowercased()
        let res = try await api.submitDecisionAnswer(
            runKey: item.item.runKey,
            questionId: item.item.openQuestion.questionId,
            answer: answer,
            expectedStateSeq: item.item.openQuestion.seq,
            idempotencyKey: idemKey,
            resume: resume
        )
        let resolvedIdem = res.idempotencyKey ?? idemKey
        let info = SubmittedDecisionInfo(
            nodeId: item.node.nodeId,
            nodeName: item.node.displayName,
            runKey: item.item.runKey,
            runId: item.item.runId,
            questionId: item.item.openQuestion.questionId,
            seq: item.item.openQuestion.seq,
            idempotencyKey: resolvedIdem,
            answer: answer
        )
        let dKey = decisionKey(
            nodeId: item.node.nodeId,
            runKey: item.item.runKey,
            questionId: item.item.openQuestion.questionId,
            seq: item.item.openQuestion.seq
        )
        if res.deliveryState == .queued {
            submittedDecisions[dKey] = info
        } else {
            submittedDecisions.removeValue(forKey: dKey)
            recordCommittedDecision(
                info,
                authoritativeAnswer: answer,
                authoritativeIdem: resolvedIdem,
                wasSuperseded: false
            )
        }
        await refreshNode(item.node)
        return res
    }

    public func approveDraft(
        node: PairedNodeConfig,
        draft: PlanDraft,
        runId: String,
        startImmediately: Bool = false
    ) async throws -> DraftApprovalResult {
        try await biometricGate.authorize(reason: "Approve immutable Nestra plan \(draft.draftId)")
        let api = try client(for: node)
        let res = try await api.approveDraft(draft, runId: runId)
        if startImmediately {
            _ = try await api.startRun(runKey: res.runKey)
        }
        await refreshAll()
        return res
    }

    public func triggerRunAction(node: PairedNodeConfig, runKey: String, action: String) async throws -> RunActionResult {
        try await biometricGate.authorize(reason: "Authorize Nestra \(action) action")
        let api = try client(for: node)
        let res: RunActionResult
        switch action {
        case "start": res = try await api.startRun(runKey: runKey)
        case "resume": res = try await api.resumeRun(runKey: runKey)
        case "stop": res = try await api.stopRun(runKey: runKey)
        default: throw NestraError.httpError(400, "Unknown run action \(action)")
        }
        await refreshAll()
        return res
    }

    private func decisionKey(nodeId: String, runKey: String, questionId: String, seq: Int) -> String {
        "\(nodeId)::\(runKey)::\(questionId)::\(seq)"
    }
}
