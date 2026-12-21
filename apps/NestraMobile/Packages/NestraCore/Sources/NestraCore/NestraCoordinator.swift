import Foundation
import Observation

extension NestraError {
    public var isTransientTurnReadFailure: Bool {
        switch self {
        case .networkFailure, .requestTimedOut, .httpError(408, _), .httpError(502, _),
             .httpError(503, _), .httpError(504, _): true
        default: false
        }
    }
}

public struct NodeRuntimeStatus: Identifiable, Sendable {
    public var id: String { node.nodeId }
    public let node: PairedNodeConfig
    public var unauthorized = false
    public var online: Bool
    public var version: String?
    public var capabilities: Set<String>?
    public internal(set) var recoveryGeneration = 0
    public var lastUpdated: Date?
    public var usingOfflineCache: Bool
    public var errorMessage: String?

    public init(
        node: PairedNodeConfig,
        online: Bool = false,
        version: String? = nil,
        capabilities: Set<String>? = nil,
        lastUpdated: Date? = nil,
        usingOfflineCache: Bool = false,
        errorMessage: String? = nil
    ) {
        self.node = node
        self.online = online
        self.version = version
        self.capabilities = capabilities
        self.lastUpdated = lastUpdated
        self.usingOfflineCache = usingOfflineCache
        self.errorMessage = errorMessage
    }

    public func supportsCapability(_ capability: String) -> Bool? {
        capabilities.map { $0.contains(capability) }
    }

    public var supportsHillClimb: Bool? {
        supportsCapability("hill_climb")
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
    /// An answer can leave the inbox before the Mac confirms which answer was saved.
    public var pendingDecisionCount: Int { submittedDecisions.count }
    public private(set) var recentlyCommittedDecisions: [CommittedDecisionRecord] = []
    public private(set) var projectsByNode: [String: [RegisteredProject]] = [:]
    public private(set) var sharedFoldersByNode: [String: SharedFoldersListResponse] = [:]
    public private(set) var unavailableDraftNodes: Set<String> = []
    public private(set) var draftsByNode: [String: [PlanDraft]] = [:]
    public private(set) var ideasByProject: [String: [ProjectIdea]] = [:]
    public private(set) var ideaCaptureMutedByProject: [String: Bool] = [:]
    public private(set) var climbSnapshotsByRun: [String: ClimbSnapshot] = [:]
    public private(set) var climbUpdatedAtByRun: [String: Date] = [:]
    public private(set) var pipelineSnapshotsByRun: [String: PipelineSnapshot] = [:]
    public private(set) var pipelineUpdatedAtByRun: [String: Date] = [:]
    public private(set) var isRefreshing: Bool = false
    public var lastError: String?

    @ObservationIgnored private var reconcilingAccess: Set<String> = []
    private var nodeRefreshGeneration: [String: Int] = [:]
    private var draftFetchGeneration: [String: Int] = [:]
    private var ideaFetchGeneration: [String: Int] = [:]
    /// Tracks last-known immutable `project_uid` per `(nodeId, projectId)` slug so rebinding
    /// a slug to a different repository immediately evicts stale cached ideas.
    private var knownProjectUidBySlug: [String: String] = [:]
    /// Authoritative in-session ledger of confirmed `201` draft approvals so a failed
    /// or stale `/drafts` refresh can NEVER regress an approved draft back to `.draft`.
    private var approvedDraftRunKeys: [String: String] = [:]

    private struct SubmittedDecisionInfo: Sendable {
        let nodeId: String
        let nodeName: String
        let runKey: String
        let runId: String
        let questionId: String
        let seq: Int
        let idempotencyKey: String
    }

    /// Per-node slices updated incrementally as each host responds (slow host never blocks healthy hosts!).
    private var runsByNode: [String: [RunSummary]] = [:]
    private var inboxByNode: [String: [InboxItem]] = [:]
    /// Tracks submitted `queued (202)` decisions keyed by `(node, run, qid, seq)` + `idempotencyKey`.
    private var submittedDecisions: [String: SubmittedDecisionInfo] = [:]
    private let tokenStore: any SecretTokenStore
    private let metadataStore: any PairedNodeMetadataStore
    public let authorization: DeviceAuthorization
    #if DEBUG && targetEnvironment(simulator)
    private let authorizationUsesMock: Bool
    #endif
    private let cache: OfflineSummaryCache
    private let deduplicator: NotificationDeduplicator
    private let allowHTTPLoopback: Bool
    private var clients: [String: NestraAPIClient] = [:]

    public init(
        tokenStore: any SecretTokenStore = KeychainTokenStore(),
        metadataStore: any PairedNodeMetadataStore = UserDefaultsNodeMetadataStore(),
        biometricGate: any BiometricAuthorizer = LocalAuthBiometricGate(),
        authorizationDefaults: UserDefaults? = nil,
        cache: OfflineSummaryCache = OfflineSummaryCache(),
        deduplicator: NotificationDeduplicator = NotificationDeduplicator(),
        allowHTTPLoopback: Bool = true
    ) {
        self.tokenStore = tokenStore
        self.metadataStore = metadataStore
        #if DEBUG && targetEnvironment(simulator)
        self.authorizationUsesMock = biometricGate is MockBiometricGate
        #endif
        self.authorization = DeviceAuthorization(gate: biometricGate, defaults: authorizationDefaults)
        self.cache = cache
        self.deduplicator = deduplicator
        self.allowHTTPLoopback = allowHTTPLoopback
        self.nodes = metadataStore.loadNodes()
        for node in self.nodes {
            nodeStatuses[node.nodeId] = NodeRuntimeStatus(node: node)
        }
    }

    #if targetEnvironment(simulator)
    private struct PreviewStore: PairedNodeMetadataStore {
        let nodes: [PairedNodeConfig]
        func loadNodes() -> [PairedNodeConfig] { nodes }
        func saveNodes(_ nodes: [PairedNodeConfig]) {}
    }

    /// Build a separate, read-only snapshot. Never seed an existing coordinator.
    public static func simulatorPreview(
        node: PairedNodeConfig?, runs: [RunSummary], inbox: [InboxItem],
        projects: [RegisteredProject], ideas: [ProjectIdea],
        secondMac: PairedNodeConfig? = nil
    ) -> NestraCoordinator {
        let preview = NestraCoordinator(
            tokenStore: InMemoryTokenStore(),
            metadataStore: PreviewStore(nodes: [node, secondMac].compactMap { $0 }),
            biometricGate: MockBiometricGate(shouldApprove: false),
            cache: OfflineSummaryCache(directory: FileManager.default.temporaryDirectory.appendingPathComponent("Preview"))
        )
        guard let node else { return preview }
        preview.nodeStatuses[node.id] = NodeRuntimeStatus(node: node, online: true)
        preview.runsByNode[node.id] = runs
        preview.inboxByNode[node.id] = inbox
        preview.projectsByNode[node.id] = projects
        if let secondMac {
            preview.nodeStatuses[secondMac.id] = NodeRuntimeStatus(node: secondMac, online: false)
            preview.projectsByNode[secondMac.id] = Array(projects.prefix(1))
        }
        for project in projects {
            let key = preview.ideaProjectKey(nodeId: node.id, projectId: project.id)
            preview.ideasByProject[key] = ideas.filter { $0.projectUid == project.projectUid }
        }
        preview.rebuildFederatedLists()
        return preview
    }
    #endif

    /// Permission snapshots can change without replacing a pairing. Never follow a
    /// saved selection across a change of origin, device or pairing timestamp.
    public func currentNode(for node: PairedNodeConfig) -> PairedNodeConfig? {
        nodes.first { $0.samePairing(as: node) }
    }

    private func isCurrent(_ node: PairedNodeConfig) -> Bool {
        nodes.contains(node) && nodeStatuses[node.id]?.unauthorized != true
    }

    private func handleAccessChange(_ error: NestraError, for pairing: PairedNodeConfig) async {
        guard let node = currentNode(for: pairing), isCurrent(node) else { return }
        switch error {
        case .unauthorized, .missingToken:
            nodeRefreshGeneration[node.id, default: 0] += 1
            var locked = NodeRuntimeStatus(node: node, errorMessage: error.localizedDescription)
            locked.unauthorized = true
            nodeStatuses[node.id] = locked
            clients[node.id] = nil
            pushStatuses[node.id] = nil
            purgeContent(for: node)
            await cache.clear(nodeId: node.id, generation: nodeRefreshGeneration[node.id])
        case .forbidden, .permissionsChanged:
            // A denied refresh endpoint may itself report 403. Reconcile at most once.
            guard reconcilingAccess.insert(node.id).inserted else { return }
            defer { reconcilingAccess.remove(node.id) }
            // The observing screen may disappear as soon as permissions are published.
            // Finish fetching allowed summaries even if its stream has been cancelled.
            _ = await Task { await self.refreshNode(node) }.value
            if case .forbidden = error, let live = currentNode(for: node), isCurrent(live) {
                nodeStatuses[node.id]?.online = true
                nodeStatuses[node.id]?.usingOfflineCache = false
                nodeStatuses[node.id]?.errorMessage = "Your Mac hasn’t granted permission for that action."
            }
        default: break
        }
    }

    public func client(for node: PairedNodeConfig) throws -> NestraAPIClient {
        #if targetEnvironment(simulator)
        guard !(metadataStore is PreviewStore) else { throw NestraError.forbidden("Read-only preview") }
        #endif
        guard currentNode(for: node) != nil else { throw NestraError.forbidden("Unknown or replaced pairing") }
        guard nodeStatuses[node.id]?.unauthorized != true else { throw NestraError.unauthorized("session_locked") }
        if let existing = clients[node.nodeId], existing.approvedOrigin == node.origin {
            return existing
        }
        let created = try NestraAPIClient(
            nodeId: node.nodeId,
            origin: node.origin,
            tokenStore: tokenStore,
            allowHTTPLoopback: allowHTTPLoopback
        ) { [weak self] error in
            await self?.handleAccessChange(error, for: node)
        }
        clients[node.nodeId] = created
        return created
    }

    /// Complete pairing ONLY after explicit user confirmation of `payload`.
    public func confirmAndCompletePairing(payload: PairingPayload, deviceLabel: String) async throws -> PairedNodeConfig {
        #if targetEnvironment(simulator)
        guard !(metadataStore is PreviewStore) else { throw NestraError.forbidden("Read-only preview") }
        #endif
        #if DEBUG && targetEnvironment(simulator)
        if authorizationUsesMock, URLComponents(string: payload.origin)?.host != "127.0.0.1" {
            throw NestraError.forbidden("Simulator QA requires a loopback host")
        }
        #endif
        try await authorization.authorize(.sensitive, reason: "Pair this device with \(payload.origin)")
        let paired = try await NestraAPIClient.completePairing(
            payload: payload,
            deviceLabel: deviceLabel,
            tokenStore: tokenStore,
            allowHTTPLoopback: allowHTTPLoopback
        )
        nodeRefreshGeneration[paired.id, default: 0] += 1
        purgeContent(for: paired)
        nodes.removeAll { $0.nodeId == paired.nodeId }
        nodes.append(paired)
        metadataStore.saveNodes(nodes)
        clients.removeValue(forKey: paired.nodeId)
        nodeStatuses[paired.nodeId] = NodeRuntimeStatus(node: paired, online: true, lastUpdated: Date())
        pushStatuses[paired.id] = nil
        await cache.clear(nodeId: paired.id, generation: nodeRefreshGeneration[paired.id])
        async let registration: Void = registerCachedPushToken(on: paired)
        await refreshAll()
        await registration
        return currentNode(for: paired) ?? paired
    }

    public func removeNode(_ node: PairedNodeConfig) async {
        guard currentNode(for: node) != nil, removingNodes.insert(node.id).inserted else { return }
        defer { removingNodes.remove(node.id) }
        do {
            try await authorization.authorize(.sensitive, reason: "Remove the pairing with \(node.displayName)")
        } catch {
            lastError = error.localizedDescription
            return
        }
        guard currentNode(for: node) != nil else { return }
        // Keep the pairing credential until the host has had a chance to unregister this device.
        _ = try? await unregisterPushToken(on: node)
        guard currentNode(for: node) != nil else { return }
        do {
            try tokenStore.deleteToken(for: node.nodeId)
        } catch {
            lastError = "Couldn’t remove the pairing from Keychain. Unlock this device and try again."
            return
        }
        pushStatuses[node.id] = nil
        clients.removeValue(forKey: node.nodeId)
        nodes.removeAll { $0.nodeId == node.nodeId }
        nodeStatuses.removeValue(forKey: node.nodeId)
        nodeRefreshGeneration[node.id, default: 0] += 1
        purgeContent(for: node)
        metadataStore.saveNodes(nodes)
        await cache.clear(nodeId: node.id, generation: nodeRefreshGeneration[node.id])
    }

    private func purgeContent(for node: PairedNodeConfig, retainAllowed: Bool = false) {
        ConversationMemory(node: node).forgetNode()
        let prefix = "\(node.id)::"
        if !retainAllowed || !node.hasScope("read") {
            runsByNode[node.id] = nil
            projectsByNode[node.id] = nil
            ideasByProject = ideasByProject.filter { !$0.key.hasPrefix(prefix) }
            ideaCaptureMutedByProject = ideaCaptureMutedByProject.filter { !$0.key.hasPrefix(prefix) }
            ideaFetchGeneration = ideaFetchGeneration.filter { !$0.key.hasPrefix(prefix) }
            knownProjectUidBySlug = knownProjectUidBySlug.filter { !$0.key.hasPrefix(prefix) }
            climbSnapshotsByRun = climbSnapshotsByRun.filter { !$0.key.hasPrefix(prefix) }
            climbUpdatedAtByRun = climbUpdatedAtByRun.filter { !$0.key.hasPrefix(prefix) }
            pipelineSnapshotsByRun = pipelineSnapshotsByRun.filter { !$0.key.hasPrefix(prefix) }
            pipelineUpdatedAtByRun = pipelineUpdatedAtByRun.filter { !$0.key.hasPrefix(prefix) }
        }
        if !retainAllowed || !node.canManageSharedFolders {
            sharedFoldersByNode[node.id] = nil
        }
        if !retainAllowed || !node.hasScope("decide") {
            inboxByNode[node.id] = nil
            submittedDecisions = submittedDecisions.filter { $0.value.nodeId != node.id }
            recentlyCommittedDecisions.removeAll { $0.nodeId == node.id }
        }
        // Reload plan content after any downgrade, preserving approval evidence
        // only if this device still has access to plans.
        draftsByNode[node.id] = nil
        unavailableDraftNodes.remove(node.id)
        draftFetchGeneration[node.id, default: 0] += 1
        if !retainAllowed || !node.canViewDrafts {
            approvedDraftRunKeys = approvedDraftRunKeys.filter { !$0.key.hasPrefix(prefix) }
        }
        rebuildFederatedLists()
    }

    /// Independent per-node foreground polling loop so a slow host NEVER delays healthy hosts' refresh cadence!
    public func runIndependentForegroundPolling(
        intervalSeconds: Double = 3.0,
        onNewNotifications: (@Sendable ([ZeroContentNotificationPayload]) async -> Void)? = nil
    ) async {
        let sleepNs = UInt64(max(0.1, intervalSeconds) * 1_000_000_000)
        var activeNodeTasks: [PairedNodeConfig: Task<Void, Never>] = [:]
        defer {
            for t in activeNodeTasks.values { t.cancel() }
        }
        while !Task.isCancelled {
            for (pairing, task) in activeNodeTasks where currentNode(for: pairing) == nil {
                task.cancel()
                activeNodeTasks.removeValue(forKey: pairing)
            }
            for node in nodes where !activeNodeTasks.keys.contains(where: node.samePairing) {
                let targetNode = node
                activeNodeTasks[node] = Task { @MainActor [weak self] in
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

    /// Refresh drafts for a specific node with a monotonic generation guard so stale async responses are discarded.
    public func refreshDrafts(for node: PairedNodeConfig) async {
        guard let node = currentNode(for: node), isCurrent(node), node.canViewDrafts else { return }
        let nextGen = (draftFetchGeneration[node.nodeId] ?? 0) + 1
        draftFetchGeneration[node.nodeId] = nextGen
        do {
            let fetched = try await client(for: node).listDrafts()
            guard isCurrent(node), draftFetchGeneration[node.id] == nextGen else { return }
            unavailableDraftNodes.remove(node.id)
            draftsByNode[node.id] = normalizeDrafts(fetched, for: node.id)
        } catch {
            if isCurrent(node), draftFetchGeneration[node.id] == nextGen, !Task.isCancelled {
                unavailableDraftNodes.insert(node.id)
            }
        }
    }

    /// Filter cached host drafts strictly by node AND an explicitly selected project_id.
    /// Returns empty when no project is selected so unrelated projects can never bleed together.
    public func drafts(for nodeId: String, projectId: String?) -> [PlanDraft] {
        guard let pid = projectId, !pid.isEmpty else {
            return []
        }
        let all = draftsByNode[nodeId] ?? []
        return all.filter { $0.nodeId == nodeId && $0.projectId == pid }
    }

    /// Authoritative lifecycle phase derived from draft approval status and live host run state.
    public func lifecyclePhase(for draft: PlanDraft) -> DraftLifecyclePhase {
        let ledgerKey = draftApprovalKey(nodeId: draft.nodeId, draftId: draft.draftId)
        let effectiveRunKey = (draft.approvedRunKey?.isEmpty == false ? draft.approvedRunKey : nil) ?? approvedDraftRunKeys[ledgerKey]
        let effectiveApproved = draft.approved || (approvedDraftRunKeys[ledgerKey] != nil)
        guard effectiveApproved, let rk = effectiveRunKey, !rk.isEmpty else {
            return .draft
        }
        guard let live = (runsByNode[draft.nodeId] ?? []).first(where: { $0.runKey == rk }) else {
            return .approvedUnlinked(runKey: rk)
        }
        if live.isExplicitlyReadyForInitialStart {
            return .approvedReady(runKey: rk)
        }
        return .started(runKey: rk, status: live.status == "RUNNING" && !live.isRunning ? "PAUSED" : live.status)
    }

    /// Resolve a live `FederatedRunItem` by `(nodeId, runKey)` for direct `Open Run` navigation.
    public func federatedRun(nodeId: String, runKey: String) -> FederatedRunItem? {
        runs.first { $0.node.nodeId == nodeId && $0.run.runKey == runKey }
    }

    /// Refresh a single node and immediately publish its updated state + authoritative decision commitments.
    @discardableResult
    public func refreshNode(_ node: PairedNodeConfig) async -> [ZeroContentNotificationPayload] {
        await refreshNode(node, retryInterruptedSnapshot: true)
    }

    private func refreshNode(_ node: PairedNodeConfig, retryInterruptedSnapshot: Bool) async -> [ZeroContentNotificationPayload] {
        guard !Task.isCancelled, var node = currentNode(for: node), isCurrent(node) else { return [] }
        let id = node.id
        nodeRefreshGeneration[id, default: 0] += 1
        let generation = nodeRefreshGeneration[id, default: 0]
        draftFetchGeneration[id, default: 0] += 1
        var draftGen = draftFetchGeneration[id, default: 0]
        do {
            let api = try client(for: node)
            let version: String?
            let capabilities: Set<String>?
            do {
                let info = try await api.fetchNodeInfo()
                guard nodeRefreshGeneration[id] == generation, isCurrent(node) else { return [] }
                if let device = info.deviceId, device != node.deviceId {
                    throw NestraError.decodingFailed("Mac returned a different paired device")
                }
                version = info.version
                capabilities = info.capabilities.map(Set.init)
                let revision = info.permissionsRevision ?? node.permissionsRevision
                let credential = info.credentialGeneration ?? node.credentialGeneration
                guard credential >= node.credentialGeneration,
                      credential > node.credentialGeneration || revision >= node.permissionsRevision else { return [] }
                let updated = node.withUpdatedPermissions(
                    scopes: info.scopes ?? node.scopes, role: info.role ?? (info.scopes == nil ? node.role : nil),
                    permissionsRevision: revision, credentialGeneration: credential
                )
                if updated != node, let index = nodes.firstIndex(of: node) {
                    let sameCredential = credential == node.credentialGeneration
                    let lostAccess = !sameCredential || !Set(node.scopes).isSubset(of: updated.scopes)
                    node = updated
                    nodes[index] = updated
                    metadataStore.saveNodes(nodes)
                    nodeStatuses[id] = NodeRuntimeStatus(
                        node: updated, online: true, version: version, capabilities: capabilities
                    )
                    if lostAccess {
                        purgeContent(for: updated, retainAllowed: sameCredential)
                        draftGen = draftFetchGeneration[id, default: 0]
                        await cache.clear(nodeId: id, generation: generation)
                    } else {
                        rebuildFederatedLists()
                    }
                }
            } catch NestraError.httpError(404, _) {
                version = try await api.fetchHealth().version
                capabilities = []
            }
            guard nodeRefreshGeneration[id] == generation, isCurrent(node) else { return [] }
            let recovery = api.recoveryGeneration
            let fetchInbox = node.hasScope("decide")
            let fetchDrafts = node.canViewDrafts
            async let runs = api.fetchRuns()
            async let inbox = fetchInbox ? api.fetchInbox() : []
            async let projects = api.fetchProjects()
            async let drafts = fetchDrafts ? try? api.listDrafts() : nil
            let snapshot = try await (runs, inbox, projects, drafts)
            guard !Task.isCancelled, nodeRefreshGeneration[id] == generation, isCurrent(node) else { return [] }
            // Activation can land between /node and the summary reads. Recheck
            // identity, grants and capabilities before publishing a mixed snapshot.
            if retryInterruptedSnapshot, recovery != api.recoveryGeneration {
                return await refreshNode(node, retryInterruptedSnapshot: false)
            }
            var status = NodeRuntimeStatus(
                node: node, online: true, version: version, capabilities: capabilities, lastUpdated: Date()
            )
            status.recoveryGeneration = recovery
            return await applyNodeFetchResult(
                node: node, api: api, status: status,
                runs: snapshot.0, inbox: snapshot.1, projects: snapshot.2, drafts: snapshot.3,
                refreshGen: generation, draftGen: draftGen
            )
        } catch is CancellationError {
            return []
        } catch {
            guard nodeRefreshGeneration[id] == generation, isCurrent(node) else { return [] }
            switch error as? NestraError {
            case .unauthorized, .missingToken:
                return [] // The client's access callback has already locked this pairing.
            case .forbidden, .nodeMismatch, .decodingFailed, .redirectBlocked:
                nodeStatuses[id] = NodeRuntimeStatus(node: node, online: true, errorMessage: error.localizedDescription)
                purgeContent(for: node)
                await cache.clear(nodeId: id, generation: generation)
                return []
            default:
                let cached = await cache.load(nodeId: id)
                let status = NodeRuntimeStatus(node: node, lastUpdated: cached?.updatedAt,
                                               usingOfflineCache: cached != nil, errorMessage: error.localizedDescription)
                return await applyNodeFetchResult(
                    node: node, api: nil, status: status, runs: cached?.runs ?? [],
                    inbox: node.hasScope("decide") ? cached?.inbox ?? [] : [],
                    projects: cached?.projects ?? [], drafts: nil, refreshGen: generation, draftGen: draftGen
                )
            }
        }
    }

    /// Publish each host independently through the same guarded path used by foreground polling.
    @discardableResult
    public func refreshAll() async -> [ZeroContentNotificationPayload] {
        #if targetEnvironment(simulator)
        guard !(metadataStore is PreviewStore) else { return [] }
        #endif
        isRefreshing = true
        defer { isRefreshing = false }
        return await withTaskGroup(of: [ZeroContentNotificationPayload].self) { group in
            for node in nodes {
                group.addTask { await self.refreshNode(node) }
            }
            var alerts: [ZeroContentNotificationPayload] = []
            for await batch in group { alerts.append(contentsOf: batch) }
            return alerts
        }
    }

    private func applyNodeFetchResult(
        node: PairedNodeConfig,
        api: NestraAPIClient?,
        status: NodeRuntimeStatus,
        runs nodeRuns: [RunSummary],
        inbox nodeInbox: [InboxItem],
        projects nodeProjects: [RegisteredProject],
        drafts nodeDrafts: [PlanDraft]?,
        refreshGen: Int,
        draftGen: Int
    ) async -> [ZeroContentNotificationPayload] {
        // Guard the entire node snapshot against out-of-order delayed responses so older state
        // can NEVER overwrite newer `RUNNING`/`COMPLETED` runs, offline cache, or draft lifecycle!
        guard isCurrent(node), nodeRefreshGeneration[node.nodeId] == refreshGen else {
            return []
        }
        if status.online, nodeStatuses[node.id]?.online != true, cachedPushToken != nil,
           pushStatuses[node.id] == nil, pushOperations[node.id] == nil {
            Task { await registerCachedPushToken(on: node) }
        }
        nodeStatuses[node.nodeId] = status
        runsByNode[node.nodeId] = nodeRuns
        inboxByNode[node.nodeId] = nodeInbox
        reconcileProjectIdeaIdentities(nodeId: node.nodeId, incomingProjects: nodeProjects)
        if projectsByNode[node.nodeId] != nodeProjects {
            projectsByNode[node.nodeId] = nodeProjects
        }
        if status.online, node.canViewDrafts, draftFetchGeneration[node.id] == draftGen {
            if let nodeDrafts {
                unavailableDraftNodes.remove(node.id)
                let normalized = normalizeDrafts(nodeDrafts, for: node.id)
                if draftsByNode[node.id] != normalized {
                    draftsByNode[node.id] = normalized
                }
            } else {
                unavailableDraftNodes.insert(node.id)
            }
        }
        if status.online {
            let snapshot = CachedNodeSnapshot(
                nodeId: node.nodeId,
                updatedAt: status.lastUpdated ?? Date(),
                runs: nodeRuns,
                inbox: nodeInbox,
                projects: nodeProjects
            )
            try? await cache.save(snapshot, generation: refreshGen)
        }

        guard isCurrent(node), nodeRefreshGeneration[node.id] == refreshGen else { return [] }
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
                guard detail.runId == info.runId, isCurrent(node),
                      submittedDecisions[dKey]?.idempotencyKey == info.idempotencyKey else { continue }
                let winner = detail.committedAnswersByIdem[info.idempotencyKey]
                    ?? detail.committedAnswersByIdem.values.first {
                        $0.questionId == info.questionId && $0.expectedStateSeq == info.seq
                    }
                    ?? detail.answeredQuestions[info.questionId]
                guard let winner, winner.questionId == info.questionId,
                      winner.expectedStateSeq == info.seq else { continue }
                submittedDecisions.removeValue(forKey: dKey)
                recordCommittedDecision(
                    info,
                    authoritativeAnswer: winner.answer,
                    authoritativeIdem: winner.idempotencyKey,
                    wasSuperseded: winner.idempotencyKey != info.idempotencyKey
                )
            }
        }

        guard isCurrent(node), nodeRefreshGeneration[node.id] == refreshGen else { return [] }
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

        guard isCurrent(node), nodeRefreshGeneration[node.id] == refreshGen else { return [] }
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

        let sortedRuns = allRuns.sorted { lhs, rhs in
            if lhs.run.ownerPriority != rhs.run.ownerPriority {
                return lhs.run.ownerPriority < rhs.run.ownerPriority
            }
            return lhs.run.runId.localizedCaseInsensitiveCompare(rhs.run.runId) == .orderedAscending
        }
        if runs != sortedRuns {
            runs = sortedRuns
        }
        if inboxItems != allInbox {
            inboxItems = allInbox
        }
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

    // MARK: - Owner Mutations (`decide` scope)

    private func authorizeDecision(_ action: AuthorizationAction, on node: PairedNodeConfig,
                                   reason: String, allowAdmin: Bool = false) async throws {
        guard isCurrent(node), node.hasScope("decide") || (allowAdmin && node.hasScope("admin")) else {
            throw NestraError.forbidden("Current decision access is required")
        }
        try await authorization.authorize(action, reason: reason)
        guard isCurrent(node) else { throw NestraError.permissionsChanged }
    }

    public func submitDecision(
        item: FederatedInboxItem,
        answer: String,
        resume: Bool = true
    ) async throws -> DecisionAnswerResponse {
        try await authorizeDecision(.sensitive, on: item.node, reason: "Confirm your answer on \(item.node.displayName)")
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
        guard isCurrent(item.node) else { throw CancellationError() }
        let resolvedIdem = res.idempotencyKey ?? idemKey
        let info = SubmittedDecisionInfo(
            nodeId: item.node.nodeId,
            nodeName: item.node.displayName,
            runKey: item.item.runKey,
            runId: item.item.runId,
            questionId: item.item.openQuestion.questionId,
            seq: item.item.openQuestion.seq,
            idempotencyKey: resolvedIdem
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

    /// Separates approval and start outcomes so a partial success (approved=true, start failed)
    /// NEVER loses `runKey` or tricks the user into re-approving (`409 draft_already_approved`).
    public func approveAndStartDraft(
        node: PairedNodeConfig,
        draft: PlanDraft,
        runId: String,
        startImmediately: Bool = true
    ) async throws -> DraftApproveAndStartResult {
        guard draft.nodeId == node.nodeId else {
            throw NestraError.httpError(409, "draft_node_mismatch")
        }
        try await authorizeDecision(.approval(draft), on: node, reason: "Approve this plan on \(node.displayName)")
        let api = try client(for: node)
        let approval = try await api.approveDraft(draft, runId: runId)
        guard isCurrent(node) else { throw CancellationError() }
        // Immediately record approval in authoritative local ledger & draft cache BEFORE start/refresh,
        // so even `201 approve -> 500 start -> 503 drafts` NEVER leaves the cached draft as `.draft`!
        recordApprovedDraft(draft, on: node.nodeId, runKey: approval.runKey)

        if !startImmediately {
            await refreshNode(node)
            return DraftApproveAndStartResult(approval: approval, startAttempted: false, started: false, startError: nil)
        }
        do {
            let startRes = try await api.startRun(runKey: approval.runKey)
            await refreshNode(node)
            let didStart = startRes.ok && startRes.noop != true && (startRes.started == true || startRes.status == "RUNNING")
            return DraftApproveAndStartResult(
                approval: approval,
                startAttempted: true,
                started: didStart,
                startError: didStart ? nil : (startRes.error ?? startRes.message ?? "Run did not report started (\(startRes.status ?? "noop"))")
            )
        } catch {
            // Confirm host state without auto-retrying the mutation!
            await refreshNode(node)
            if nodeStatuses[node.id]?.online == true,
               let live = (runsByNode[node.id] ?? []).first(where: { $0.runKey == approval.runKey }),
               live.hasLiveActivity || live.sessionsUsed > 0 || live.status == "COMPLETED" {
                return DraftApproveAndStartResult(
                    approval: approval,
                    startAttempted: true,
                    started: true,
                    startError: nil
                )
            }
            return DraftApproveAndStartResult(
                approval: approval,
                startAttempted: true,
                started: false,
                startError: error.localizedDescription
            )
        }
    }

    public func approveDraft(
        node: PairedNodeConfig,
        draft: PlanDraft,
        runId: String,
        startImmediately: Bool = false
    ) async throws -> DraftApprovalResult {
        let outcome = try await approveAndStartDraft(
            node: node,
            draft: draft,
            runId: runId,
            startImmediately: startImmediately
        )
        return outcome.approval
    }

    /// Retry starting an ALREADY-APPROVED draft ONLY after confirming explicit host truth
    /// (`is_running == false`, `sessions_used == 0`, live `status == READY`, matching identity),
    /// applying the device policy, AND revalidating host truth before the POST.
    /// Never re-approves or auto-retries.
    public func retryStartApprovedDraft(
        node: PairedNodeConfig,
        draft: PlanDraft
    ) async throws -> RunActionResult {
        guard draft.nodeId == node.nodeId else {
            throw NestraError.httpError(409, "draft_node_mismatch")
        }
        let ledgerKey = draftApprovalKey(nodeId: node.nodeId, draftId: draft.draftId)
        let resolvedRunKey = (draft.approvedRunKey?.isEmpty == false ? draft.approvedRunKey : nil) ?? approvedDraftRunKeys[ledgerKey]
        let isApproved = draft.approved || (approvedDraftRunKeys[ledgerKey] != nil)
        guard isApproved, let runKey = resolvedRunKey, !runKey.isEmpty else {
            throw NestraError.httpError(409, "draft_not_approved")
        }

        await refreshNode(node)
        try assertSummaryReadyForRetryStart(nodeId: node.nodeId, runKey: runKey)
        let api = try client(for: node)
        let preAuthDetail = try await api.fetchRunDetail(runKey: runKey)
        try assertSummaryReadyForRetryStart(nodeId: node.nodeId, runKey: runKey)
        try assertReadyForRetryStart(preAuthDetail, expectedRunKey: runKey, expectedNodeId: node.nodeId)

        try await authorizeDecision(.run("start", detail: preAuthDetail), on: node, reason: "Start the approved mission on \(node.displayName)")

        // Revalidate BOTH fresh run summary AND live detail after the local policy check to close mid-prompt transitions.
        await refreshNode(node)
        try assertSummaryReadyForRetryStart(nodeId: node.nodeId, runKey: runKey)
        let postAuthDetail = try await api.fetchRunDetail(runKey: runKey)
        // Revalidate live summary synchronously AFTER awaiting detail (zero suspension points before startRun!)
        // so a concurrent refresh publishing RUNNING while detail was in flight blocks POST /actions/start.
        try assertSummaryReadyForRetryStart(nodeId: node.nodeId, runKey: runKey)
        try assertReadyForRetryStart(postAuthDetail, expectedRunKey: runKey, expectedNodeId: node.nodeId)
        guard postAuthDetail.matchesAuthorization(preAuthDetail, for: "start") else {
            throw NestraError.httpError(409, "run_changed")
        }

        guard isCurrent(node) else { throw NestraError.permissionsChanged }
        let res = try await api.startRun(runKey: runKey)
        await refreshNode(node)
        guard res.ok && res.noop != true && (res.started == true || res.status == "RUNNING") else {
            throw NestraError.httpError(409, res.error ?? res.message ?? "run_not_started_\(res.status ?? "noop")")
        }
        return res
    }

    private func assertSummaryReadyForRetryStart(nodeId: String, runKey: String) throws {
        guard nodeStatuses[nodeId]?.online == true else {
            throw NestraError.httpError(503, "node_offline_for_retry_start")
        }
        guard let summary = (runsByNode[nodeId] ?? []).first(where: { $0.runKey == runKey }) else {
            throw NestraError.httpError(409, "run_not_ready_for_retry_start")
        }
        if let summaryNodeId = summary.nodeId, summaryNodeId != nodeId {
            throw NestraError.httpError(409, "run_identity_mismatch")
        }
        guard summary.isExplicitlyReadyForInitialStart else {
            throw NestraError.httpError(409, "run_not_ready_for_retry_start")
        }
    }

    private func assertReadyForRetryStart(
        _ detail: RunDetail,
        expectedRunKey: String,
        expectedNodeId: String
    ) throws {
        guard detail.runKey == expectedRunKey else {
            throw NestraError.httpError(409, "run_identity_mismatch")
        }
        if let detailNodeId = detail.nodeId, detailNodeId != expectedNodeId {
            throw NestraError.httpError(409, "run_identity_mismatch")
        }
        guard detail.isExplicitlyReadyForInitialStart else {
            throw NestraError.httpError(409, "run_not_ready_for_retry_start")
        }
    }

    private func draftApprovalKey(nodeId: String, draftId: String) -> String {
        "\(nodeId)::\(draftId)"
    }

    private func recordApprovedDraft(_ draft: PlanDraft, on nodeId: String, runKey: String) {
        approvedDraftRunKeys[draftApprovalKey(nodeId: nodeId, draftId: draft.draftId)] = runKey
        let updated = draft.markingApproved(runKey: runKey)
        var list = draftsByNode[nodeId] ?? []
        if let idx = list.firstIndex(where: { $0.draftId == draft.draftId }) {
            list[idx] = updated
        } else {
            list.insert(updated, at: 0)
        }
        draftsByNode[nodeId] = list
    }

    private func normalizeDrafts(_ incoming: [PlanDraft], for nodeId: String) -> [PlanDraft] {
        var result: [PlanDraft] = []
        var seen = Set<String>()
        for d in incoming where d.nodeId == nodeId {
            let key = draftApprovalKey(nodeId: nodeId, draftId: d.draftId)
            if d.approved, let rk = d.approvedRunKey, !rk.isEmpty {
                approvedDraftRunKeys[key] = rk
                result.append(d)
            } else if let knownRk = approvedDraftRunKeys[key] {
                result.append(d.markingApproved(runKey: knownRk))
            } else {
                result.append(d)
            }
            seen.insert(d.draftId)
        }
        // Preserve any locally confirmed approved draft that wasn't yet returned by a lagging host list.
        for existing in draftsByNode[nodeId] ?? [] where existing.nodeId == nodeId && !seen.contains(existing.draftId) {
            let key = draftApprovalKey(nodeId: nodeId, draftId: existing.draftId)
            if let knownRk = approvedDraftRunKeys[key] {
                result.insert(existing.markingApproved(runKey: knownRk), at: 0)
            }
        }
        return result
    }

    @discardableResult
    public func archiveRun(node: PairedNodeConfig, runKey: String) async throws -> RunActionResult {
        try await authorizeDecision(.run("archive"), on: node, reason: "Archive this Nestra run", allowAdmin: true)
        let result = try await client(for: node).archiveRun(runKey: runKey)
        guard isCurrent(node) else { return result }

        // A refresh started before the host confirmed the archive may still contain this run.
        let generation = nodeRefreshGeneration[node.id, default: 0] + 1
        nodeRefreshGeneration[node.id] = generation
        runsByNode[node.id]?.removeAll { $0.runKey == runKey }
        inboxByNode[node.id]?.removeAll { $0.runKey == runKey }
        clearClimbSnapshot(nodeId: node.id, runKey: runKey)
        clearPipelineSnapshot(nodeId: node.id, runKey: runKey)
        // The host keeps queued answers on disk. Stop showing a delivery notice for a hidden run.
        submittedDecisions = submittedDecisions.filter {
            $0.value.nodeId != node.id || $0.value.runKey != runKey
        }
        rebuildFederatedLists()
        await cache.removeRun(nodeId: node.id, runKey: runKey, generation: generation)
        return result
    }

    public func triggerRunAction(node: PairedNodeConfig, runKey: String, action: String) async throws -> RunActionResult {
        if action == "archive" { return try await archiveRun(node: node, runKey: runKey) }
        let detail = action == "start" || action == "resume"
            ? try await client(for: node).fetchRunDetail(runKey: runKey) : nil
        if let detail, !detail.identifies(run: runKey, on: node.nodeId) {
            throw NestraError.httpError(409, "run_identity_mismatch")
        }
        try await authorizeDecision(.run(action, detail: detail), on: node, reason: "Authorize Nestra \(action) action")
        let api = try client(for: node)
        if let detail {
            let current = try await api.fetchRunDetail(runKey: runKey)
            guard isCurrent(node), try client(for: node) === api,
                  current.matchesAuthorization(detail, for: action) else {
                throw NestraError.httpError(409, "run_changed")
            }
        }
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

    // MARK: - Hill Climbing (`read` + `decide` scopes)

    private func climbRunKey(nodeId: String, runKey: String) -> String {
        "\(nodeId)::\(runKey)"
    }

    public func climbSnapshot(nodeId: String, runKey: String) -> ClimbSnapshot? {
        climbSnapshotsByRun[climbRunKey(nodeId: nodeId, runKey: runKey)]
    }

    public func climbUpdatedAt(nodeId: String, runKey: String) -> Date? {
        climbUpdatedAtByRun[climbRunKey(nodeId: nodeId, runKey: runKey)]
    }

    public func clearClimbSnapshot(nodeId: String, runKey: String) {
        let key = climbRunKey(nodeId: nodeId, runKey: runKey)
        climbSnapshotsByRun.removeValue(forKey: key)
        climbUpdatedAtByRun.removeValue(forKey: key)
    }

    // MARK: - Autonomous Delivery Pipeline (`read` scope)

    public func pipelineSnapshot(nodeId: String, runKey: String) -> PipelineSnapshot? {
        pipelineSnapshotsByRun[climbRunKey(nodeId: nodeId, runKey: runKey)]
    }

    public func pipelineUpdatedAt(nodeId: String, runKey: String) -> Date? {
        pipelineUpdatedAtByRun[climbRunKey(nodeId: nodeId, runKey: runKey)]
    }

    public func clearPipelineSnapshot(nodeId: String, runKey: String) {
        let key = climbRunKey(nodeId: nodeId, runKey: runKey)
        pipelineSnapshotsByRun.removeValue(forKey: key)
        pipelineUpdatedAtByRun.removeValue(forKey: key)
    }

    /// Record or clear the additive `RunDetail.pipeline` snapshot for an authorized pairing.
    public func recordPipelineSnapshotFromDetail(_ detail: RunDetail, nodeId: String, now: Date = Date()) {
        guard let node = nodes.first(where: { $0.id == nodeId }),
              isCurrent(node),
              node.hasScope("read") else {
            clearPipelineSnapshot(nodeId: nodeId, runKey: detail.runKey)
            return
        }
        let key = climbRunKey(nodeId: nodeId, runKey: detail.runKey)
        if let pipeline = detail.pipeline {
            pipelineSnapshotsByRun[key] = pipeline
            pipelineUpdatedAtByRun[key] = now
        } else {
            pipelineSnapshotsByRun.removeValue(forKey: key)
            pipelineUpdatedAtByRun.removeValue(forKey: key)
        }
    }

    /// Apply a live SSE `event: pipeline` update when the pairing still holds `read` access.
    @discardableResult
    public func applyPipelineStreamSnapshot(
        _ snapshot: PipelineSnapshot,
        nodeId: String,
        runKey: String,
        now: Date = Date()
    ) -> Bool {
        guard let node = nodes.first(where: { $0.id == nodeId }),
              isCurrent(node),
              node.hasScope("read") else {
            clearPipelineSnapshot(nodeId: nodeId, runKey: runKey)
            return false
        }
        let key = climbRunKey(nodeId: nodeId, runKey: runKey)
        pipelineSnapshotsByRun[key] = snapshot
        pipelineUpdatedAtByRun[key] = now
        return true
    }

    /// Monotonically merge a `ClimbSnapshot` from an authoritative `RunDetail` GET.
    public func recordClimbSnapshotFromDetail(_ detail: RunDetail, nodeId: String, now: Date = Date()) {
        guard let climb = detail.climb,
              let node = nodes.first(where: { $0.id == nodeId }),
              isCurrent(node),
              node.hasScope("read") else { return }
        let key = climbRunKey(nodeId: nodeId, runKey: detail.runKey)
        if let existing = climbSnapshotsByRun[key], climb.seq < existing.seq {
            return
        }
        climbSnapshotsByRun[key] = climb
        climbUpdatedAtByRun[key] = now
    }

    /// Monotonically merge an SSE `event: climb` snapshot. Duplicates (`seq <= existing.seq`) are ignored;
    /// sequence gaps (`seq > existing.seq + 1`) are flagged so callers can issue a read-only GET refresh.
    @discardableResult
    public func applyClimbStreamSnapshot(
        _ snapshot: ClimbSnapshot,
        nodeId: String,
        runKey: String,
        now: Date = Date()
    ) -> ClimbStreamMergeResult {
        guard let node = nodes.first(where: { $0.id == nodeId }),
              isCurrent(node),
              node.hasScope("read") else {
            return .ignoredDuplicate
        }
        let key = climbRunKey(nodeId: nodeId, runKey: runKey)
        let existing = climbSnapshotsByRun[key]
        guard snapshot.isNewer(than: existing) else {
            return .ignoredDuplicate
        }
        let hadGap = snapshot.hasSequenceGap(after: existing)
        climbSnapshotsByRun[key] = snapshot
        climbUpdatedAtByRun[key] = now
        return hadGap ? .appliedWithGap : .applied
    }

    /// Read-only refresh of `GET /api/v1/runs/<key>/climb`. Safe on reconnect or SSE gap; never replays mutations.
    @discardableResult
    public func refreshClimbSnapshot(
        on node: PairedNodeConfig,
        runKey: String
    ) async throws -> ClimbSnapshot {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        let api = try client(for: live)
        do {
            let fetched = try await api.fetchClimbSnapshot(runKey: runKey)
            guard let post = currentNode(for: live), isCurrent(post), post.hasScope("read") else {
                clearClimbSnapshot(nodeId: live.id, runKey: runKey)
                throw CancellationError()
            }
            let key = climbRunKey(nodeId: post.id, runKey: runKey)
            if let existing = climbSnapshotsByRun[key], fetched.seq < existing.seq {
                climbUpdatedAtByRun[key] = Date()
                return existing
            }
            if climbSnapshotsByRun[key] != fetched {
                climbSnapshotsByRun[key] = fetched
            }
            climbUpdatedAtByRun[key] = Date()
            return fetched
        } catch let error as NestraError {
            switch error {
            case .unauthorized, .forbidden, .missingToken, .permissionsChanged:
                clearClimbSnapshot(nodeId: live.id, runKey: runKey)
            default:
                break
            }
            throw error
        }
    }

    /// Explicit owner control for a hill-climbing mission (`decide` scope).
    /// On `409 stale_climb`, refreshes the read-only snapshot and rethrows without ever auto-retrying the mutation.
    @discardableResult
    public func performClimbAction(
        on node: PairedNodeConfig,
        runKey: String,
        action: ClimbOwnerAction,
        seq: Int,
        polish: Bool = false
    ) async throws -> ClimbActionResponse {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.hasScope("decide") else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let reason = HillClimbPresentation.biometricReason(for: action, hostName: live.displayName, polish: polish)
        try await authorization.authorize(.climb(action), reason: reason)

        guard let postAuth = currentNode(for: live), isCurrent(postAuth), postAuth.hasScope("decide") else {
            throw NestraError.permissionsChanged
        }
        do {
            let response = try await client(for: postAuth).performClimbAction(
                runKey: runKey,
                action: action,
                seq: seq
            )
            guard let postApply = currentNode(for: postAuth), isCurrent(postApply) else {
                throw CancellationError()
            }
            if let updated = response.climb {
                let key = climbRunKey(nodeId: postApply.id, runKey: runKey)
                if let existing = climbSnapshotsByRun[key], updated.seq < existing.seq {
                    // Preserve higher seq if SSE already delivered a newer frame.
                } else {
                    climbSnapshotsByRun[key] = updated
                    climbUpdatedAtByRun[key] = Date()
                }
            } else {
                _ = try? await refreshClimbSnapshot(on: postApply, runKey: runKey)
            }
            await refreshNode(postApply)
            return response
        } catch NestraError.staleClimb {
            // Re-sync read-only state so the owner can review the latest snapshot; never auto-retry!
            _ = try? await refreshClimbSnapshot(on: postAuth, runKey: runKey)
            throw NestraError.staleClimb
        }
    }

    // MARK: - Project Setup (`read` + `code_read` + `chat` + `decide` scopes)

    public func browseProjectFolders(
        on node: PairedNodeConfig,
        folder: String = ""
    ) async throws -> ProjectSetupBrowseResponse {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canSetupProjects else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let response = try await client(for: live).browseProjectFolders(folder: folder)
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        return response
    }

    public func previewProjectSetup(
        on node: PairedNodeConfig,
        mode: ProjectSetupMode,
        folder: String,
        name: String = ""
    ) async throws -> ProjectSetupPreview {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canSetupProjects else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let preview = try await client(for: live).previewProjectSetup(mode: mode, folder: folder, name: name)
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        return preview
    }

    /// Biometric-gated project creation or existing-folder registration. Never creates a mission.
    public func applyProjectSetup(
        on node: PairedNodeConfig,
        preview: ProjectSetupPreview,
        polish: Bool = false
    ) async throws -> ProjectSetupApplyResponse {
        guard preview.nodeId == node.nodeId else {
            throw NestraError.nodeMismatch(expected: node.nodeId, actual: preview.nodeId)
        }
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canSetupProjects else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let reason = polish
            ? "Zatwierdź projekt \(preview.label) na \(live.displayName)"
            : "Confirm project \(preview.label) on \(live.displayName)"
        try await authorization.authorize(.sensitive, reason: reason)

        guard let postAuth = currentNode(for: live), isCurrent(postAuth), postAuth.canSetupProjects else {
            throw NestraError.permissionsChanged
        }
        let result = try await client(for: postAuth).applyProjectSetup(ticket: preview.ticket)
        guard result.project.projectId == preview.projectId else {
            throw NestraError.decodingFailed("Project setup response did not match previewed project")
        }
        guard let postApply = currentNode(for: postAuth), isCurrent(postApply) else {
            throw CancellationError()
        }
        mergeRegisteredProject(result.project, on: postApply.id)
        await refreshNode(postApply)
        if let refreshed = currentNode(for: postApply), isCurrent(refreshed),
           !(projectsByNode[refreshed.id] ?? []).contains(where: { $0.id == result.project.id }) {
            mergeRegisteredProject(result.project, on: refreshed.id)
        }
        return result
    }

    private func mergeRegisteredProject(_ project: RegisteredProject, on nodeId: String) {
        var list = projectsByNode[nodeId] ?? []
        if let idx = list.firstIndex(where: { $0.id == project.id }) {
            list[idx] = project
        } else {
            list.append(project)
        }
        reconcileProjectIdeaIdentities(nodeId: nodeId, incomingProjects: list)
        projectsByNode[nodeId] = list
    }

    // MARK: - Shared Folders (`read` + `code_read` + `chat` + `decide` scopes)

    public func listSharedFolders(on node: PairedNodeConfig) async throws -> SharedFoldersListResponse {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canManageSharedFolders else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let response = try await client(for: live).listSharedFolders()
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        sharedFoldersByNode[live.id] = response
        return response
    }

    public func browseSharedFolders(
        on node: PairedNodeConfig,
        location: String = "",
        offset: Int = 0
    ) async throws -> SharedFolderBrowseResponse {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canManageSharedFolders else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let response = try await client(for: live).browseSharedFolders(location: location, offset: offset)
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        return response
    }

    public func previewSharedFolderChange(
        on node: PairedNodeConfig,
        action: SharedFolderAction,
        target: String
    ) async throws -> SharedFolderPreview {
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canManageSharedFolders else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let preview = try await client(for: live).previewSharedFolderChange(action: action, target: target)
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        return preview
    }

    /// Biometric-gated addition or removal of a shared Mac folder.
    /// Applies globally to all owner devices on that Mac; never deletes files or unregisters projects.
    public func applySharedFolderChange(
        on node: PairedNodeConfig,
        preview: SharedFolderPreview,
        polish: Bool = false
    ) async throws -> SharedFoldersListResponse {
        guard preview.nodeId == node.nodeId else {
            throw NestraError.nodeMismatch(expected: node.nodeId, actual: preview.nodeId)
        }
        guard let live = currentNode(for: node), isCurrent(live) else {
            throw NestraError.forbidden("Unknown or replaced pairing")
        }
        guard live.canManageSharedFolders else {
            throw NestraError.forbidden("insufficient_scope")
        }
        let reason: String
        switch preview.action {
        case .add:
            reason = polish
                ? "Udostępnij folder \(preview.name) na \(live.displayName)"
                : "Share folder \(preview.name) on \(live.displayName)"
        case .remove:
            reason = polish
                ? "Przestań udostępniać folder \(preview.name) na \(live.displayName)"
                : "Stop sharing folder \(preview.name) on \(live.displayName)"
        }
        try await authorization.authorize(.sensitive, reason: reason)

        guard currentNode(for: live) == live, isCurrent(live) else {
            throw NestraError.permissionsChanged
        }
        let response = try await client(for: live).applySharedFolderChange(ticket: preview.ticket)
        // A permission refresh can purge this list while the request is in flight.
        guard currentNode(for: live) == live, isCurrent(live) else {
            throw CancellationError()
        }
        sharedFoldersByNode[live.id] = response
        return response
    }

    // MARK: - Host conversations

    public func listChatThreads(on node: PairedNodeConfig) async throws -> [ChatThread] {
        try await client(for: node).listChatThreads()
    }

    public func createChatThread(on node: PairedNodeConfig, title: String = "",
                                 projectId: String? = nil) async throws -> ChatThread {
        try await client(for: node).createChatThread(title: title, projectId: projectId)
    }

    public func listChatMessages(on node: PairedNodeConfig, threadId: String) async throws -> [ChatMessage] {
        try await client(for: node).listChatMessages(threadId: threadId)
    }

    public func sendChatMessage(on node: PairedNodeConfig, threadId: String,
                                message: String) async throws -> [ChatMessage] {
        try await client(for: node).sendChatMessage(threadId: threadId, message: message)
    }

    public func submitTurn(
        on node: PairedNodeConfig,
        threadId: String,
        message: String,
        clientTurnId: String,
        context: TurnContext? = nil,
        intent: String? = nil,
        projectId: String? = nil,
        actionId: String? = nil
    ) async throws -> TurnSubmitResponse {
        try await client(for: node).submitTurn(
            threadId: threadId,
            message: message,
            clientTurnId: clientTurnId,
            context: context,
            intent: intent,
            projectId: projectId,
            actionId: actionId
        )
    }

    public func fetchTurn(on node: PairedNodeConfig, threadId: String, turnId: String) async throws -> TurnStatusResponse {
        try await Self.recoverTurnRead {
            guard self.currentNode(for: node) == node else { throw NestraError.permissionsChanged }
            let snapshot = try await self.client(for: node).fetchTurn(threadId: threadId, turnId: turnId)
            guard self.currentNode(for: node) == node else { throw NestraError.permissionsChanged }
            guard snapshot.turn.threadId == threadId, snapshot.turn.id == turnId else {
                throw NestraError.decodingFailed("Unexpected turn identity")
            }
            return snapshot
        }
    }

    /// The stream and the first status GET often fail together after a network transition.
    /// Retry reads of the accepted turn only. Never replay a submission, action or cancellation.
    static func recoverTurnRead(
        delays: [Duration] = [.seconds(1), .seconds(2), .seconds(4), .seconds(8)],
        read: () async throws -> TurnStatusResponse
    ) async throws -> TurnStatusResponse {
        var backoff = delays.makeIterator()
        while true {
            try Task.checkCancellation()
            do {
                let snapshot = try await read()
                try Task.checkCancellation()
                return snapshot
            } catch let error as NestraError where error.isTransientTurnReadFailure {
                guard let delay = backoff.next() else { throw error }
                try await Task.sleep(for: delay)
            }
        }
    }

    public func cancelTurn(on node: PairedNodeConfig, threadId: String, turnId: String) async throws -> DurableTurn {
        try await client(for: node).cancelTurn(threadId: threadId, turnId: turnId)
    }

    public func streamTurnEvents(
        on node: PairedNodeConfig,
        threadId: String,
        turnId: String,
        afterSeq: Int = 0
    ) throws -> AsyncThrowingStream<TurnEvent, Error> {
        try client(for: node).streamTurnEvents(threadId: threadId, turnId: turnId, afterSeq: afterSeq)
    }

    public func createPlanFromChatThread(on node: PairedNodeConfig, threadId: String,
                                         projectId: String) async throws -> PlanDraft {
        let draft = try await client(for: node).createPlanFromChatThread(threadId: threadId, projectId: projectId)
        guard isCurrent(node) else { throw CancellationError() }
        draftFetchGeneration[node.id, default: 0] += 1
        draftsByNode[node.id, default: []].removeAll { $0.id == draft.id }
        draftsByNode[node.id, default: []].insert(draft, at: 0)
        return draft
    }

    // MARK: - APNs

    public private(set) var pushStatuses: [String: PushStatus] = [:]
    // iOS supplies the current token on every launch. Keep it only in RAM for subsequent pairings.
    @ObservationIgnored private var cachedPushToken: (token: String, environment: String)?
    @ObservationIgnored private var pushOperations: [String: Task<PushStatus, Error>] = [:]
    @ObservationIgnored private var removingNodes: Set<String> = []

    public func registerPushToken(_ deviceToken: String, environment: String) async {
        cachedPushToken = (deviceToken, environment)
        await withTaskGroup(of: Void.self) { group in
            for node in nodes {
                group.addTask { await self.registerCachedPushToken(on: node) }
            }
        }
    }

    private func registerCachedPushToken(on node: PairedNodeConfig) async {
        guard let cachedPushToken, !removingNodes.contains(node.id) else { return }
        _ = try? await pushOperation(on: node) { api in
            try await api.registerPushToken(cachedPushToken.token, environment: cachedPushToken.environment)
        }
    }

    @discardableResult
    public func unregisterPushToken(on node: PairedNodeConfig) async throws -> PushStatus {
        try await pushOperation(on: node) { try await $0.unregisterPushToken() }
    }

    @discardableResult
    public func fetchPushStatus(on node: PairedNodeConfig) async throws -> PushStatus {
        try await pushOperation(on: node) { try await $0.fetchPushStatus() }
    }

    // Serialize per pairing so a token rotation or late register cannot race the final DELETE.
    private func pushOperation(on node: PairedNodeConfig,
                               perform: @escaping @Sendable (NestraAPIClient) async throws -> PushStatus) async throws -> PushStatus {
        guard let node = currentNode(for: node) else { throw CancellationError() }
        let api = try client(for: node)
        let previous = pushOperations[node.id]
        let operation = Task {
            _ = await previous?.result
            guard currentNode(for: node) != nil else { throw CancellationError() }
            do {
                let status = try await perform(api)
                if currentNode(for: node) != nil, nodeStatuses[node.id]?.unauthorized != true { pushStatuses[node.id] = status }
                return status
            } catch {
                if currentNode(for: node) != nil, nodeStatuses[node.id]?.unauthorized != true { pushStatuses[node.id] = nil }
                throw error
            }
        }
        pushOperations[node.id] = operation
        defer {
            if pushOperations[node.id] == operation { pushOperations[node.id] = nil }
        }
        return try await operation.value
    }

    // MARK: - Idea Hive (`v0.11.0`)

    private func slugKey(nodeId: String, projectId: String) -> String {
        "\(nodeId)::\(projectId)"
    }

    /// Cache key bound to immutable `project_uid` whenever known (falls back to `projectId` only on legacy hosts).
    public func ideaProjectKey(nodeId: String, projectId: String, projectUid: String? = nil) -> String {
        let resolvedUid: String?
        if let explicit = projectUid, !explicit.isEmpty {
            resolvedUid = explicit
        } else if let known = (projectsByNode[nodeId] ?? []).first(where: { $0.projectId == projectId })?.projectUid,
                  !known.isEmpty {
            resolvedUid = known
        } else if let tracked = knownProjectUidBySlug[slugKey(nodeId: nodeId, projectId: projectId)],
                  !tracked.isEmpty {
            resolvedUid = tracked
        } else {
            resolvedUid = nil
        }
        if let uid = resolvedUid {
            return "\(nodeId)::uid::\(uid)"
        }
        return "\(nodeId)::slug::\(projectId)"
    }

    private func reconcileProjectIdeaIdentities(nodeId: String, incomingProjects: [RegisteredProject]) {
        let activeSlugs = Set(incomingProjects.map(\.projectId))
        let nodePrefix = "\(nodeId)::"
        // Evict caches for removed slugs on this node
        for (sKey, oldUid) in knownProjectUidBySlug where sKey.hasPrefix(nodePrefix) {
            let slug = String(sKey.dropFirst(nodePrefix.count))
            if !activeSlugs.contains(slug) {
                evictIdeaCache(nodeId: nodeId, slug: slug, uid: oldUid)
                knownProjectUidBySlug.removeValue(forKey: sKey)
            }
        }
        for proj in incomingProjects {
            let sKey = slugKey(nodeId: nodeId, projectId: proj.projectId)
            let newUid = proj.projectUid?.isEmpty == false ? proj.projectUid : nil
            if let oldUid = knownProjectUidBySlug[sKey], let newUid, oldUid != newUid {
                // Project slug was rebound to a DIFFERENT repo -> evict old immutable UID cache immediately!
                evictIdeaCache(nodeId: nodeId, slug: proj.projectId, uid: oldUid)
            }
            if let newUid {
                knownProjectUidBySlug[sKey] = newUid
                // Drop any legacy slug-only entry now that immutable UID is known
                let legacyKey = "\(nodeId)::slug::\(proj.projectId)"
                ideasByProject.removeValue(forKey: legacyKey)
                ideaCaptureMutedByProject.removeValue(forKey: legacyKey)
                ideaFetchGeneration.removeValue(forKey: legacyKey)
            }
        }
    }

    private func evictIdeaCache(nodeId: String, slug: String, uid: String?) {
        let legacyKey = "\(nodeId)::slug::\(slug)"
        ideasByProject.removeValue(forKey: legacyKey)
        ideaCaptureMutedByProject.removeValue(forKey: legacyKey)
        ideaFetchGeneration.removeValue(forKey: legacyKey)
        if let uid, !uid.isEmpty {
            let uidKey = "\(nodeId)::uid::\(uid)"
            ideasByProject.removeValue(forKey: uidKey)
            ideaCaptureMutedByProject.removeValue(forKey: uidKey)
            ideaFetchGeneration.removeValue(forKey: uidKey)
        }
    }

    @discardableResult
    private func bumpIdeaGeneration(for key: String) -> Int {
        let next = (ideaFetchGeneration[key] ?? 0) + 1
        ideaFetchGeneration[key] = next
        return next
    }

    public func ideas(for nodeId: String, projectId: String?) -> [ProjectIdea] {
        guard let pid = projectId, !pid.isEmpty else { return [] }
        guard let proj = (projectsByNode[nodeId] ?? []).first(where: { $0.projectId == pid }) else {
            return ideasByProject[ideaProjectKey(nodeId: nodeId, projectId: pid)] ?? []
        }
        return ideasByProject[ideaProjectKey(nodeId: nodeId, projectId: pid, projectUid: proj.projectUid)] ?? []
    }

    public func isIdeaCaptureMuted(nodeId: String, projectId: String?) -> Bool {
        guard let pid = projectId, !pid.isEmpty else { return false }
        let proj = (projectsByNode[nodeId] ?? []).first(where: { $0.projectId == pid })
        let key = ideaProjectKey(nodeId: nodeId, projectId: pid, projectUid: proj?.projectUid)
        if let explicit = ideaCaptureMutedByProject[key] {
            return explicit
        }
        return proj?.ideaCaptureMuted ?? false
    }

    @discardableResult
    public func refreshIdeas(
        for node: PairedNodeConfig,
        projectId: String,
        source: String = "all",
        state: String = "active",
        recurringOnly: Bool = false,
        includeStale: Bool = false
    ) async throws -> [ProjectIdea] {
        let startKey = ideaProjectKey(nodeId: node.nodeId, projectId: projectId)
        let startGen = bumpIdeaGeneration(for: startKey)
        let api = try client(for: node)
        let res = try await api.fetchIdeas(
            projectId: projectId,
            source: source,
            state: state,
            recurringOnly: recurringOnly,
            includeStale: includeStale
        )
        // Guard against node removal, rebind, or any newer refresh/mutation that happened while GET was in flight!
        guard isCurrent(node) else { return [] }
        let respUid = res.projectUid.isEmpty ? nil : res.projectUid
        let finalKey = ideaProjectKey(nodeId: node.nodeId, projectId: projectId, projectUid: respUid)
        // Check generation FIRST before mutating any slug->UID mappings so a stale GET can NEVER revert a rebind!
        if finalKey == startKey {
            guard ideaFetchGeneration[startKey] == startGen else {
                return ideasByProject[finalKey] ?? []
            }
        } else {
            guard ideaFetchGeneration[startKey] == startGen, (ideaFetchGeneration[finalKey] ?? 0) == 0 else {
                return ideasByProject[finalKey] ?? []
            }
        }
        if let respUid {
            let sKey = slugKey(nodeId: node.nodeId, projectId: projectId)
            if let liveUid = (projectsByNode[node.nodeId] ?? []).first(where: { $0.projectId == projectId })?.projectUid,
               !liveUid.isEmpty, liveUid != respUid {
                // Live project list already moved to a newer UID; discard this stale GET response!
                return ideasByProject[ideaProjectKey(nodeId: node.nodeId, projectId: projectId, projectUid: liveUid)] ?? []
            }
            if let prevUid = knownProjectUidBySlug[sKey], prevUid != respUid {
                evictIdeaCache(nodeId: node.nodeId, slug: projectId, uid: prevUid)
            }
            knownProjectUidBySlug[sKey] = respUid
        }
        ideasByProject[finalKey] = res.ideas
        ideaCaptureMutedByProject[finalKey] = res.ideaCaptureMuted
        return res.ideas
    }

    private func shouldCommitIdeaMutation(nodeId: String, projectId: String, responseUid: String?) -> Bool {
        guard nodes.contains(where: { $0.nodeId == nodeId }) else {
            return false
        }
        if let projs = projectsByNode[nodeId] {
            guard let liveProj = projs.first(where: { $0.projectId == projectId }) else {
                return false
            }
            if let liveUid = liveProj.projectUid, !liveUid.isEmpty,
               let respUid = responseUid, !respUid.isEmpty,
               respUid != liveUid {
                return false
            }
        }
        if let knownUid = knownProjectUidBySlug[slugKey(nodeId: nodeId, projectId: projectId)],
           !knownUid.isEmpty,
           let respUid = responseUid, !respUid.isEmpty,
           respUid != knownUid {
            return false
        }
        return true
    }

    /// Quick 3-second capture (`chat` scope — intentionally requires NO Face ID and creates NO task!).
    public func captureIdea(
        on node: PairedNodeConfig,
        projectId: String,
        text: String,
        kind: String = "idea",
        why: String = ""
    ) async throws -> IdeaCreateResponse {
        let preKey = ideaProjectKey(nodeId: node.nodeId, projectId: projectId)
        bumpIdeaGeneration(for: preKey)
        let api = try client(for: node)
        let res = try await api.createIdea(projectId: projectId, text: text, kind: kind, why: why)
        let respUid = res.idea.projectUid.isEmpty ? nil : res.idea.projectUid
        guard isCurrent(node), shouldCommitIdeaMutation(nodeId: node.nodeId, projectId: projectId, responseUid: respUid) else {
            return res
        }
        let key = ideaProjectKey(nodeId: node.nodeId, projectId: projectId, projectUid: respUid)
        if let respUid {
            knownProjectUidBySlug[slugKey(nodeId: node.nodeId, projectId: projectId)] = respUid
        }
        // Invalidate any earlier in-flight refreshIdeas on BOTH preKey and resolved immutable key!
        bumpIdeaGeneration(for: preKey)
        bumpIdeaGeneration(for: key)
        var current = ideasByProject[key] ?? []
        if let idx = current.firstIndex(where: { $0.id == res.idea.id }) {
            current[idx] = res.idea
        } else {
            current.insert(res.idea, at: 0)
        }
        ideasByProject[key] = current
        return res
    }

    /// Project-level read-only exploration ("Rozkmiń" / "Rozkmiń razem", 1-5 ideas, works with 0 runs!).
    public func exploreIdeas(
        on node: PairedNodeConfig,
        projectId: String,
        ideaIds: [String],
        question: String = ""
    ) async throws -> ProjectConsultExchange {
        let api = try client(for: node)
        let res = try await api.exploreIdeas(projectId: projectId, ideaIds: ideaIds, question: question)
        return res.exchange
    }

    /// Mark Candidate / Restore / Archive (`decide` scope).
    public func setIdeaState(
        on node: PairedNodeConfig,
        projectId: String,
        ideaId: String,
        state: String,
        candidateVersion: String? = nil,
        candidateNote: String? = nil
    ) async throws -> ProjectIdea {
        try await authorizeDecision(.idea(state), on: node, reason: "Update Nestra Idea Hive state (\(state))")
        let preKey = ideaProjectKey(nodeId: node.nodeId, projectId: projectId)
        bumpIdeaGeneration(for: preKey)
        let api = try client(for: node)
        let updated = try await api.updateIdeaState(
            projectId: projectId,
            ideaId: ideaId,
            state: state,
            candidateVersion: candidateVersion,
            candidateNote: candidateNote
        )
        let respUid = updated.projectUid.isEmpty ? nil : updated.projectUid
        guard isCurrent(node), shouldCommitIdeaMutation(nodeId: node.nodeId, projectId: projectId, responseUid: respUid) else {
            return updated
        }
        let key = ideaProjectKey(nodeId: node.nodeId, projectId: projectId, projectUid: respUid)
        if let respUid {
            knownProjectUidBySlug[slugKey(nodeId: node.nodeId, projectId: projectId)] = respUid
        }
        bumpIdeaGeneration(for: preKey)
        bumpIdeaGeneration(for: key)
        var current = ideasByProject[key] ?? []
        if let idx = current.firstIndex(where: { $0.id == updated.id }) {
            current[idx] = updated
        } else {
            current.insert(updated, at: 0)
        }
        ideasByProject[key] = current
        return updated
    }

    /// Per-project mute switch for agent observations (`decide` scope).
    public func setIdeaCaptureMuted(
        on node: PairedNodeConfig,
        projectId: String,
        muted: Bool
    ) async throws -> IdeaSettingsResponse {
        try await authorizeDecision(.routine, on: node, reason: muted ? "Mute agent observations for \(projectId)" : "Enable agent observations for \(projectId)")
        let preKey = ideaProjectKey(nodeId: node.nodeId, projectId: projectId)
        bumpIdeaGeneration(for: preKey)
        let api = try client(for: node)
        let res = try await api.setIdeaCaptureMuted(projectId: projectId, muted: muted)
        let respUid = res.projectUid.isEmpty ? nil : res.projectUid
        guard isCurrent(node), shouldCommitIdeaMutation(nodeId: node.nodeId, projectId: projectId, responseUid: respUid) else {
            return res
        }
        let key = ideaProjectKey(nodeId: node.nodeId, projectId: projectId, projectUid: respUid)
        if let respUid {
            knownProjectUidBySlug[slugKey(nodeId: node.nodeId, projectId: projectId)] = respUid
        }
        bumpIdeaGeneration(for: preKey)
        bumpIdeaGeneration(for: key)
        ideaCaptureMutedByProject[key] = res.ideaCaptureMuted
        return res
    }

    private func decisionKey(nodeId: String, runKey: String, questionId: String, seq: Int) -> String {
        "\(nodeId)::\(runKey)::\(questionId)::\(seq)"
    }
}
