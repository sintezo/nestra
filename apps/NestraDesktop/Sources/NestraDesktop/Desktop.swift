import AppKit
import Darwin
import LocalAuthentication
import NestraCore
import SwiftUI

private struct MacOwnerGate: BiometricAuthorizer {
    func authorize(reason: String) async throws {
        // Local interactive Mac owner, including Macs without Touch ID.
        guard try await LAContext().evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)
        else { throw DesktopError("Authorization cancelled.") }
    }
}

@MainActor @Observable
final class Desktop {
    #if NESTRA_DIRECT && !NESTRA_SANDBOX
    var updates = DirectUpdates()
    #endif
    let authorization: DeviceAuthorization
    private let pairedGate: any BiometricAuthorizer
    let defaults: UserDefaults
    let tokens: any SecretTokenStore
    let continuity: ContinuityStore
    let localUserID: String
    var hosts: [PairedNodeConfig]
    var selected: String
    var port: Int
    var api: NestraAPIClient?
    var info: NodeInfo?
    var projects: [RegisteredProject] = []
    var threads: [ChatThread] = []
    var runs: [RunSummary] = []
    var activeID: String?
    var compositions: [String: Composition] = [:]
    var cachedMessages: [String: [ChatMessage]] = [:]
    var offlineSnapshot: OfflineHostSnapshot?
    var restoredOffline = false
    var offline: String?
    var chatError: String?
    var issue: String?
    var busy = false
    var refreshing = false
    var lastSync: Date?
    var showSidebar = true
    var showWork = false
    var sheet: Panel?
    private var generation = UUID()

    init(
        defaults: UserDefaults = .standard,
        tokens: any SecretTokenStore = KeychainTokenStore(service: "dev.nestra.desktop.tokens"),
        storageDirectory: URL? = nil,
        localUserID: String? = nil,
        ownerGate: any BiometricAuthorizer = MacOwnerGate(),
        pairedGate: any BiometricAuthorizer = LocalAuthBiometricGate()
    ) {
        self.authorization = DeviceAuthorization(gate: ownerGate, defaults: defaults)
        self.pairedGate = pairedGate
        self.defaults = defaults
        self.tokens = tokens
        self.continuity = ContinuityStore(directory: storageDirectory ?? ContinuityStore.defaultDirectory(for: defaults))
        self.localUserID = localUserID ?? String(getuid())
        hosts = (try? JSONDecoder().decode([PairedNodeConfig].self, from: defaults.data(forKey: "hosts") ?? Data())) ?? []
        selected = defaults.string(forKey: "host") ?? ""
        port = defaults.object(forKey: "port") as? Int ?? 8787
    }

    var local: Bool { selected.isEmpty }
    var selectedHost: PairedNodeConfig? { local ? nil : hosts.first { $0.id == selected } }
    var name: String { local ? "This Mac" : selectedHost?.displayName ?? offlineSnapshot?.displayName ?? "Unknown host" }
    var online: Bool { api != nil && offline == nil }
    var active: ChatThread? { threads.first { $0.id == activeID } }
    var project: RegisteredProject? { projects.first { $0.id == active?.projectId } }
    var activeOrigin: String? {
        api?.approvedOrigin ?? offlineSnapshot?.origin ?? (local ? "http://127.0.0.1:\(port)" : selectedHost?.origin)
    }
    var activeNodeId: String? {
        api?.nodeId ?? offlineSnapshot?.nodeId ?? selectedHost?.nodeId
    }
    var currentOwnerIdentity: String? {
        if local {
            return "local-owner:\(localUserID)"
        }
        if let deviceId = info?.deviceId?.trimmed, !deviceId.isEmpty {
            return "device:\(deviceId)"
        }
        if let host = selectedHost, hasStoredToken(for: host) {
            return "device:\(host.deviceId)"
        }
        return nil
    }
    var currentScopes: [String] {
        if let scopes = info?.scopes {
            return Array(Set(scopes)).sorted()
        }
        if let snap = offlineSnapshot {
            return snap.scopes
        }
        if let host = selectedHost {
            return host.scopes.sorted()
        }
        return []
    }
    var currentPermissionsRevision: Int {
        info?.permissionsRevision ?? offlineSnapshot?.permissionsRevision ?? selectedHost?.permissionsRevision ?? 0
    }
    var currentCredentialGeneration: Int {
        info?.credentialGeneration ?? offlineSnapshot?.credentialGeneration ?? selectedHost?.credentialGeneration ?? 0
    }
    var canSetup: Bool { local || Set(info?.scopes ?? []).isSuperset(of: ["read", "chat", "code_read", "decide"]) }
    var canReadCode: Bool { local || currentScopes.contains("code_read") }
    var canDecide: Bool { local || currentScopes.contains("decide") }
    var supportsComputer: Bool {
        local && online && info?.nodeId == api?.nodeId && info?.capabilities?.contains("computer_agent") == true
    }
    var supportsWork: Bool { info?.capabilities?.contains("conversation_workspace") == true }
    var selectionKey: String { "selection." + (activeOrigin ?? "") + "." + (activeNodeId ?? "") }
    var draftKey: String {
        if let active, let scope = draftScope(for: active) {
            return scope.storageKey
        }
        return selectionKey + "." + (activeID ?? "")
    }

    func hasStoredToken(for host: PairedNodeConfig) -> Bool {
        guard let token = try? tokens.loadToken(for: host.id) else { return false }
        return !token.isEmpty
    }

    func draftScope(for thread: ChatThread) -> DraftScope? {
        guard let origin = activeOrigin, let nodeId = activeNodeId, let owner = currentOwnerIdentity else {
            return nil
        }
        if !local {
            if api == nil {
                guard let host = selectedHost, hasStoredToken(for: host) else { return nil }
            }
        }
        let verifiedUid: String?
        if let projectId = thread.projectId {
            guard let uid = thread.projectUid?.trimmed, !uid.isEmpty else { return nil }
            if let registered = projects.first(where: { $0.id == projectId }),
               let regUid = registered.projectUid?.trimmed, !regUid.isEmpty, regUid != uid {
                return nil
            }
            verifiedUid = uid
        } else {
            verifiedUid = nil
        }
        return DraftScope.make(
            origin: origin,
            nodeId: nodeId,
            owner: owner,
            scopes: currentScopes,
            permissionsRevision: currentPermissionsRevision,
            credentialGeneration: currentCredentialGeneration,
            projectId: thread.projectId,
            projectUid: verifiedUid,
            threadId: thread.id
        )
    }

    func draft(for thread: ChatThread? = nil) -> Composition {
        let target = thread ?? active
        if let target, let scope = draftScope(for: target) {
            if let existing = compositions[scope.storageKey] {
                return existing
            }
            if let persisted = continuity.loadDraft(for: scope) {
                compositions[scope.storageKey] = persisted
                return persisted
            }
            return Composition()
        }
        if thread == nil || thread?.id == activeID {
            return compositions[draftKey] ?? Composition()
        }
        return Composition()
    }

    func updateDraft(_ composition: Composition, for thread: ChatThread? = nil) {
        let target = thread ?? active
        if let target, let scope = draftScope(for: target) {
            if composition.isEmpty {
                compositions.removeValue(forKey: scope.storageKey)
                continuity.deleteDraft(for: scope)
            } else {
                compositions[scope.storageKey] = composition
                continuity.saveDraft(composition, for: scope)
            }
            return
        }
        if thread == nil || thread?.id == activeID {
            if composition.isEmpty {
                compositions.removeValue(forKey: draftKey)
            } else {
                compositions[draftKey] = composition
            }
        }
    }

    func clearDraft(for scope: DraftScope?) {
        if let scope {
            compositions.removeValue(forKey: scope.storageKey)
            continuity.deleteDraft(for: scope)
        } else {
            compositions.removeValue(forKey: draftKey)
        }
    }

    func hasDraft(for thread: ChatThread) -> Bool {
        guard let scope = draftScope(for: thread) else { return false }
        if let inMem = compositions[scope.storageKey] {
            return !inMem.isEmpty
        }
        return continuity.hasDraft(for: scope)
    }

    func hasUnreadUpdates(for thread: ChatThread) -> Bool {
        guard thread.id != activeID,
              let scope = draftScope(for: thread),
              let marker = continuity.loadVisit(for: scope) else {
            return false
        }
        return thread.messageCount > marker.lastMessageCount || thread.updatedAt != marker.threadUpdatedAt
    }

    func preloadActiveDraft() -> Bool {
        guard let active, let scope = draftScope(for: active) else { return false }
        if let existing = compositions[scope.storageKey], !existing.isEmpty {
            return true
        }
        if let saved = continuity.loadDraft(for: scope), !saved.isEmpty {
            compositions[scope.storageKey] = saved
            return true
        }
        return false
    }

    func recordLoadedMessages(_ messages: [ChatMessage], for thread: ChatThread) {
        cachedMessages[thread.id] = Array(messages.suffix(80))
        persistOfflineSnapshot()
    }

    func persistOfflineSnapshot() {
        guard online,
              let origin = activeOrigin,
              let nodeId = activeNodeId,
              let owner = currentOwnerIdentity else {
            return
        }
        let snapshot = OfflineHostSnapshot(
            origin: origin,
            nodeId: nodeId,
            displayName: name,
            owner: owner,
            scopes: currentScopes,
            permissionsRevision: currentPermissionsRevision,
            credentialGeneration: currentCredentialGeneration,
            savedAt: lastSync ?? Date(),
            projects: projects,
            threads: threads,
            runs: runs,
            activeThreadId: activeID,
            messagesByThread: cachedMessages
        )
        continuity.saveSnapshot(snapshot)
    }

    func choose(_ id: String?) {
        activeID = id
        defaults.set(id, forKey: selectionKey)
        _ = preloadActiveDraft()
        persistOfflineSnapshot()
    }

    func switchHost(_ id: String) {
        generation = UUID()
        selected = id
        defaults.set(id, forKey: "host")
        defaults.set(port, forKey: "port")
        api = nil
        info = nil
        projects = []
        threads = []
        runs = []
        compositions = [:]
        cachedMessages = [:]
        offlineSnapshot = nil
        restoredOffline = false
        activeID = nil
        offline = nil
        lastSync = nil
        issue = nil
        chatError = nil
        refreshing = false
        sheet = nil
        Task { await refresh() }
    }

    func forget(_ host: PairedNodeConfig) async throws {
        try await authorization.authorize(.sensitive, reason: "Forget \(host.displayName) and delete its local data")
        guard hosts.contains(host) else { throw DesktopError("Pairing changed. Check the host again.") }
        try tokens.deleteToken(for: host.id)
        hosts.removeAll { $0.id == host.id }
        defaults.set(try JSONEncoder().encode(hosts), forKey: "hosts")
        continuity.purgeHost(origin: host.origin, nodeId: host.nodeId)
        ReceiptBook.purgeHost(origin: host.origin, nodeId: host.nodeId, defaults: defaults)
        defaults.removeObject(forKey: "selection." + host.origin + "." + host.nodeId)
        if activeNodeId == host.nodeId && activeOrigin == host.origin {
            compositions = [:]
            cachedMessages = [:]
            offlineSnapshot = nil
            restoredOffline = false
        } else {
            compositions = compositions.filter { !$0.key.hasPrefix("selection." + host.origin + "." + host.nodeId + ".") }
        }
        if selected == host.id { switchHost("") }
    }

    func pair(_ payload: PairingPayload) async throws {
        if hosts.contains(where: { $0.nodeId == payload.nodeId && $0.origin != payload.origin }) {
            throw DesktopError("Forget this Mac before changing its approved origin.")
        }
        try await authorization.authorize(.sensitive, reason: "Pair this Mac with \(payload.origin)")
        let config = try await NestraAPIClient.completePairing(payload: payload, deviceLabel: "Nestra Desktop", tokenStore: tokens, allowHTTPLoopback: false)
        hosts.removeAll { $0.id == config.id }
        hosts.append(config)
        defaults.set(try JSONEncoder().encode(hosts), forKey: "hosts")
        switchHost(config.id)
    }

    func refresh() async {
        #if NESTRA_DIRECT && !NESTRA_SANDBOX
        guard !updates.restarting else { return }
        #endif
        guard !refreshing else { return }
        refreshing = true
        let cycle = generation
        defer { if generation == cycle { refreshing = false } }
        do {
            let client: NestraAPIClient
            if let api, !local || offline == nil { client = api }
            else if local { client = try await .localOwner(port: port) }
            else if let host = hosts.first(where: { $0.id == selected }) {
                client = try NestraAPIClient(nodeId: host.nodeId, origin: host.origin, tokenStore: tokens, allowHTTPLoopback: false)
            } else { throw DesktopError("Choose a paired host.") }
            let node = try await client.fetchNodeInfo()
            let folders = try await client.fetchProjects()
            let work = try await client.fetchRuns()
            var history: [ChatThread] = []
            var denied: String?
            do { history = try await client.listChatThreads() }
            catch let e as NestraError {
                guard case .forbidden = e else { throw e }
                denied = e.localizedDescription
            }
            guard cycle == generation, !Task.isCancelled else { return }

            let liveOwner = local
                ? "local-owner:\(localUserID)"
                : (node.deviceId?.trimmed.nonempty.map { "device:\($0)" } ?? selectedHost.map { "device:\($0.deviceId)" })
            let liveScopes = Array(Set(node.scopes ?? selectedHost?.scopes ?? [])).sorted()
            let livePermRev = node.permissionsRevision ?? selectedHost?.permissionsRevision ?? 0
            let liveCredGen = node.credentialGeneration ?? selectedHost?.credentialGeneration ?? 0
            let liveOwnerKey = liveOwner.map {
                DraftScope.ownerKey(
                    origin: client.approvedOrigin,
                    nodeId: client.nodeId,
                    owner: $0,
                    scopes: liveScopes,
                    permissionsRevision: livePermRev,
                    credentialGeneration: liveCredGen
                )
            }

            // Update stored paired host permissions so future offline relaunches stay aligned with the latest revision.
            if !local, let idx = hosts.firstIndex(where: { $0.id == selected }) {
                let existing = hosts[idx]
                let updated = existing.withUpdatedPermissions(
                    scopes: liveScopes,
                    role: node.role ?? existing.role,
                    permissionsRevision: livePermRev,
                    credentialGeneration: liveCredGen
                )
                if updated != existing {
                    ReceiptBook.purgeHost(origin: existing.origin, nodeId: existing.nodeId, defaults: defaults)
                    hosts[idx] = updated
                    if let encoded = try? JSONEncoder().encode(hosts) {
                        defaults.set(encoded, forKey: "hosts")
                    }
                    compositions = [:]
                    cachedMessages = [:]
                }
            }
            if let liveOwner, let liveOwnerKey {
                continuity.purgeStaleOwnerEntries(
                    origin: client.approvedOrigin,
                    nodeId: client.nodeId,
                    owner: liveOwner,
                    keepingOwnerKey: liveOwnerKey
                )
            }

            if let previous = api, previous.nodeId != client.nodeId {
                activeID = nil
                sheet = nil
                cachedMessages = [:]
                compositions = [:]
            }
            if let snap = offlineSnapshot,
               snap.nodeId != client.nodeId || snap.owner != liveOwner || snap.ownerKey != liveOwnerKey {
                activeID = nil
                cachedMessages = [:]
                compositions = [:]
            }
            api = client
            lastSync = Date()
            info = node
            offline = nil
            offlineSnapshot = nil
            restoredOffline = false
            projects = folders
            runs = work
            threads = history
            chatError = denied
            let previous = activeID ?? defaults.string(forKey: selectionKey)
            activeID = history.first(where: { $0.id == previous })?.id ?? history.first?.id
            _ = preloadActiveDraft()
            persistOfflineSnapshot()
        } catch {
            guard cycle == generation, !Task.isCancelled else { return }
            offline = error.localizedDescription
            if let failure = error as? NestraError, clearIfAccessLost(failure) { return }
            restoreOfflineSnapshotIfNeeded()
        }
    }

    func clearIfAccessLost(_ failure: NestraError) -> Bool {
        switch failure {
        case .unauthorized, .forbidden, .missingToken, .permissionsChanged, .nodeMismatch:
            let revokedOrigin = activeOrigin
            let revokedNode = activeNodeId
            threads = []
            projects = []
            runs = []
            cachedMessages = [:]
            offlineSnapshot = nil
            restoredOffline = false
            api = nil
            info = nil
            activeID = nil
            sheet = nil
            compositions = [:]
            if let revokedOrigin, let revokedNode {
                continuity.purgeHost(origin: revokedOrigin, nodeId: revokedNode)
                ReceiptBook.purgeHost(origin: revokedOrigin, nodeId: revokedNode, defaults: defaults)
            }
            return true
        default: return false
        }
    }

    private func restoreOfflineSnapshotIfNeeded() {
        guard threads.isEmpty, !restoredOffline else { return }
        let snapshot: OfflineHostSnapshot?
        if local {
            snapshot = continuity.loadLatestLocalSnapshot(
                origin: "http://127.0.0.1:\(port)",
                owner: "local-owner:\(localUserID)"
            )
        } else if let host = selectedHost, hasStoredToken(for: host) {
            snapshot = continuity.loadSnapshot(
                origin: host.origin,
                nodeId: host.nodeId,
                owner: "device:\(host.deviceId)",
                scopes: host.scopes,
                permissionsRevision: host.permissionsRevision,
                credentialGeneration: host.credentialGeneration
            )
        } else {
            snapshot = nil
        }
        guard let snapshot else { return }
        offlineSnapshot = snapshot
        restoredOffline = true
        lastSync = snapshot.savedAt
        projects = snapshot.projects
        threads = snapshot.threads
        runs = snapshot.runs
        cachedMessages = snapshot.messagesByThread
        let preferred = defaults.string(forKey: selectionKey) ?? snapshot.activeThreadId
        activeID = snapshot.threads.first(where: { $0.id == preferred })?.id ?? snapshot.threads.first?.id
        _ = preloadActiveDraft()
    }

    func newThread(_ projectID: String?, title: String = "") async throws {
        guard let api, online else { throw DesktopError("Reconnect before starting a conversation.") }
        let thread = try await api.createChatThread(title: title, projectId: projectID)
        guard self.api === api else { return }
        // An older list request may still be in flight.
        generation = UUID()
        refreshing = false
        threads.removeAll { $0.id == thread.id }
        threads.insert(thread, at: 0)
        choose(thread.id)
        sheet = nil
    }

    func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        busy = true
        issue = nil
        Task {
            defer { busy = false }
            do { try await action() }
            catch { issue = error.localizedDescription }
        }
    }

    func authorize(_ action: AuthorizationAction, _ reason: String, on client: NestraAPIClient) async throws {
        let host = selected
        let owner = currentOwnerIdentity
        let permissions = currentPermissionsRevision
        let credentials = currentCredentialGeneration
        guard api === client, online, owner != nil else { throw DesktopError("Reconnect before continuing.") }
        let prompt = "\(reason) on \(name)"
        if local {
            try await authorization.authorize(action, reason: prompt)
        } else if action == .boundedApproval || authorization.profile.requiresAuthentication(for: action) {
            try await pairedGate.authorize(reason: prompt)
        }
        try Task.checkCancellation()
        guard api === client, online, selected == host, currentOwnerIdentity == owner,
              currentPermissionsRevision == permissions, currentCredentialGeneration == credentials
        else { throw DesktopError("Host changed. Review the action again.") }
    }
}

enum Panel: Identifiable {
    case hosts, setup, search, work, library(ConversationWorkspace), run(String), proposal(WorkspaceJob), draft(ChatPlanCard), attachment(Attachment)
    #if !NESTRA_SANDBOX
    case tools(Tool)
    #if NESTRA_DIRECT
    case updates
    #endif
    #endif
    var showsDoneButton: Bool {
        #if !NESTRA_SANDBOX
        if case .tools = self { return false }
        #endif
        return true
    }
    var id: String { String(describing: self).digest }
}

struct LoadedLinkedOutcome {
    var detail: RunDetail
    var changes: RunChanges?
    var previewImage: NSImage?
    var previewFilename: String?
    var previewError: String?
}

@MainActor @Observable
final class Conversation {
    let api: NestraAPIClient?
    let thread: ChatThread
    let scope: DraftScope?
    let continuity: ContinuityStore?
    let receipts: ReceiptBook
    var messages: [ChatMessage] = []
    var workspace: ConversationWorkspace?
    var completedOutcomes: [String: LoadedLinkedOutcome] = [:]
    var workError: String?
    var historyError: String?
    var loading = true
    var sending = false
    var activeTurn: String?
    var unconfirmed: UnconfirmedSubmission?
    var computer: ComputerFolder?
    let mac: MacSession
    var visitChange: VisitChange?
    var live = LiveReply()
    var revision = 0
    private let restoredDraft: Bool
    private var visitBaselineLoaded = false
    private var visitBaseline: VisitMarker?
    private var visitAcknowledged = false

    convenience init(api: NestraAPIClient, thread: ChatThread, defaults: UserDefaults) {
        self.init(api: Optional(api), thread: thread, defaults: defaults)
    }

    init(
        api: NestraAPIClient?,
        thread: ChatThread,
        defaults: UserDefaults,
        scope: DraftScope? = nil,
        continuity: ContinuityStore? = nil,
        cachedMessages: [ChatMessage] = [],
        restoredDraft: Bool = false,
        mac: MacSession = MacSession()
    ) {
        self.api = api
        self.thread = thread
        self.scope = scope
        self.continuity = continuity
        self.restoredDraft = restoredDraft
        self.mac = mac
        if let api {
            receipts = ReceiptBook(
                api,
                thread: thread.id,
                defaults: defaults,
                owner: scope?.ownerKey ?? "",
                projectUid: scope?.projectUid ?? ""
            )
        } else {
            receipts = ReceiptBook(
                origin: scope?.origin ?? "",
                nodeId: scope?.nodeId ?? "",
                thread: thread.id,
                defaults: defaults,
                owner: scope?.ownerKey ?? "",
                projectUid: scope?.projectUid ?? ""
            )
        }
        activeTurn = receipts.active
        unconfirmed = receipts.unconfirmed
        messages = cachedMessages
        loading = api != nil && cachedMessages.isEmpty
    }

    func reload(_ app: Desktop) async {
        guard let api else {
            loading = false
            return
        }
        let stamp = revision
        defer { loading = false }
        do {
            if let id = activeTurn {
                let snapshot = try await api.fetchTurn(threadId: thread.id, turnId: id)
                guard revision == stamp, !Task.isCancelled else { return }
                for event in snapshot.events { live.receive(event) }
                if snapshot.turn.isTerminal {
                    activeTurn = nil
                    receipts.active = nil
                    if let error = snapshot.turn.error, !error.isEmpty { app.issue = error }
                }
            }
            let history = try await api.listChatMessages(threadId: thread.id)
            guard revision == stamp, !Task.isCancelled else { return }
            historyError = nil
            messages = history
            try await reconcileUnconfirmed(history: history, api: api, app: app, stamp: stamp)
            guard revision == stamp, !Task.isCancelled else { return }
            if let scope {
                guard app.draftScope(for: thread) == scope else { return }
                app.recordLoadedMessages(history, for: thread)
            }
        } catch {
            guard revision == stamp, !Task.isCancelled else { return }
            mac.clear()
            historyError = error.localizedDescription
            if let failure = error as? NestraError {
                switch failure {
                case .unauthorized, .forbidden, .missingToken, .permissionsChanged, .nodeMismatch:
                    messages = []
                    workspace = nil
                    completedOutcomes = [:]
                    live = LiveReply()
                    activeTurn = nil
                    computer = nil
                    unconfirmed = nil
                    app.sheet = nil
                    return
                default: break
                }
            }
            if case NestraError.httpError(404, _) = error, activeTurn != nil {
                activeTurn = nil
                receipts.active = nil
            }
        }
        if thread.projectId != nil, app.supportsWork, app.canSetup {
            do {
                let result = try await api.fetchWorkspace(threadId: thread.id)
                guard revision == stamp, !Task.isCancelled else { return }
                guard result.matches(thread, project: app.project) else { throw DesktopError("The project identity changed. Open a new thread.") }
                workspace = result
                workError = nil
            } catch {
                guard revision == stamp, !Task.isCancelled else { return }
                workError = error.localizedDescription
                workspace = nil
            }
        }
        if historyError == nil {
            if canControl(app) {
                await mac.poll(self, app)
                guard revision == stamp, !Task.isCancelled else { return }
            }
            await loadCompletedOutcomes(in: app, api: api, stamp: stamp)
            evaluateVisitDeltaIfNeeded(app: app)
        }
    }

    func completedLinkedKeys(in app: Desktop) -> [String] {
        let linked = linkedKeys(in: app)
        let runsByKey = Dictionary(app.runs.map { ($0.runKey, $0) }, uniquingKeysWith: { first, _ in first })
        let wsByKey = Dictionary((workspace?.runs ?? []).map { ($0.runKey, $0) }, uniquingKeysWith: { first, _ in first })
        return linked.filter { key in
            if let summary = runsByKey[key] {
                return !summary.isRunning && CompletedOutcome.isCompletedStatus(summary.status)
            }
            if let wsRun = wsByKey[key] {
                return CompletedOutcome.isCompletedStatus(wsRun.status)
            }
            return false
        }
    }

    func loadCompletedOutcomes(in app: Desktop, api: NestraAPIClient? = nil, stamp: Int? = nil) async {
        guard let client = api ?? self.api, client === app.api, app.online else { return }
        let checkStamp = stamp ?? revision
        let keys = Array(completedLinkedKeys(in: app).prefix(5))
        let keySet = Set(keys)
        completedOutcomes = completedOutcomes.filter { keySet.contains($0.key) }
        if !app.canReadCode {
            for key in completedOutcomes.keys {
                completedOutcomes[key]?.changes = nil
            }
        }
        for key in keys {
            guard revision == checkStamp, !Task.isCancelled else { return }
            let summary = app.runs.first { $0.runKey == key }
            let existing = completedOutcomes[key]
            let needsDetail = existing == nil
                || (summary != nil && (existing?.detail.status != summary?.status
                                       || existing?.detail.milestonesDone != summary?.milestonesDone
                                       || existing?.detail.sessionsUsed != summary?.sessionsUsed))
            let detail: RunDetail
            if needsDetail {
                guard let fetched = try? await client.fetchRunDetail(runKey: key),
                      revision == checkStamp, !Task.isCancelled else { continue }
                detail = fetched
            } else if let existing {
                detail = existing.detail
            } else {
                continue
            }

            var loaded = existing ?? LoadedLinkedOutcome(detail: detail)
            loaded.detail = detail

            // Strictly gate code-diff API calls on `canReadCode`.
            if app.canReadCode {
                if needsDetail || loaded.changes == nil {
                    if let fetchedChanges = try? await client.fetchRunChanges(runKey: key),
                       revision == checkStamp, !Task.isCancelled {
                        loaded.changes = fetchedChanges
                    }
                }
            } else {
                loaded.changes = nil
            }

            let targetImage = CompletedOutcome.primaryPreviewImage(for: detail)
            if let filename = targetImage {
                if loaded.previewFilename != filename || loaded.previewImage == nil {
                    do {
                        let pngData = try await client.fetchEvidencePNG(runKey: key, filename: filename)
                        guard revision == checkStamp, !Task.isCancelled else { return }
                        if let image = NSImage(data: pngData) {
                            loaded.previewImage = image
                            loaded.previewFilename = filename
                            loaded.previewError = nil
                        } else {
                            loaded.previewImage = nil
                            loaded.previewFilename = filename
                            loaded.previewError = "Preview image could not be rendered."
                        }
                    } catch {
                        guard revision == checkStamp, !Task.isCancelled else { return }
                        loaded.previewImage = nil
                        loaded.previewFilename = filename
                        loaded.previewError = "Preview image unavailable right now."
                    }
                }
            } else {
                loaded.previewImage = nil
                loaded.previewFilename = nil
                loaded.previewError = nil
            }

            completedOutcomes[key] = loaded
        }
    }

    private func reconcileUnconfirmed(
        history: [ChatMessage],
        api: NestraAPIClient,
        app: Desktop,
        stamp: Int
    ) async throws {
        guard let pending = unconfirmed else { return }
        let trailing: ArraySlice<ChatMessage>
        if let priorId = pending.priorLastMessageId,
           let idx = history.lastIndex(where: { $0.id == priorId }) {
            let next = history.index(after: idx)
            trailing = next < history.endIndex ? history[next...] : history[history.endIndex...]
        } else if pending.priorLastMessageId == nil {
            trailing = history[...]
        } else if history.count > pending.priorMessageCount {
            trailing = history.suffix(history.count - pending.priorMessageCount)
        } else {
            trailing = history[history.endIndex...]
        }

        // A second device can submit the same text. Only the host's exact receipt confirms ours.
        for candidate in trailing.reversed() where candidate.role == .user && candidate.content.trimmed.digest == pending.messageDigest {
            guard let turnId = candidate.turnId else { continue }
            let snapshot = try await api.fetchTurn(threadId: thread.id, turnId: turnId)
            guard revision == stamp, !Task.isCancelled, unconfirmed == pending,
                  app.draftScope(for: thread) == scope else { return }
            guard snapshot.turn.clientTurnId == pending.clientTurnId else { continue }
            receipts.received(pending.clientTurnId)
            receipts.unconfirmed = nil
            unconfirmed = nil
            if let draftDigest = pending.draftDigest, app.draft(for: thread).digest == draftDigest,
               computer == nil || pending.folderDigest == computer?.fingerprint {
                computer = nil
                app.clearDraft(for: scope)
            }
            guard activeTurn == nil, !history.contains(where: { $0.role == .assistant && $0.turnId == turnId }) else { return }
            for event in snapshot.events { live.receive(event) }
            if !snapshot.turn.isTerminal {
                activeTurn = turnId
                receipts.active = turnId
            } else if let err = snapshot.turn.error, !err.isEmpty {
                app.issue = err
            }
            return
        }
    }

    private func evaluateVisitDeltaIfNeeded(app: Desktop) {
        guard !visitAcknowledged, let scope, let continuity else { return }
        if !visitBaselineLoaded {
            visitBaselineLoaded = true
            visitBaseline = continuity.loadVisit(for: scope)
        }
        let linkedKeySet = Set(linkedKeys(in: app))
        let linkedRuns = app.runs.filter { linkedKeySet.contains($0.runKey) }
        let jobs = workspace?.jobs ?? []
        if let delta = VisitChange.compute(
            previous: visitBaseline,
            messages: messages,
            linkedRuns: linkedRuns,
            jobs: jobs,
            restoredDraft: restoredDraft
        ) {
            visitChange = delta
        } else if activeTurn == nil {
            visitAcknowledged = true
            saveCurrentVisitMarker(app: app)
        }
    }

    func acknowledgeVisit(_ app: Desktop) {
        visitAcknowledged = true
        visitBaselineLoaded = true
        visitBaseline = nil
        visitChange = nil
        saveCurrentVisitMarker(app: app)
    }

    func saveCurrentVisitMarker(app: Desktop) {
        guard let scope, let continuity, historyError == nil,
              let api, api === app.api, scope == app.draftScope(for: thread) else { return }
        // The sidebar selection can already point at the next conversation.
        let source = app.threads.first(where: { $0.id == thread.id }) ?? thread
        var linkedKeySet = Set((workspace?.runs ?? []).filter(\.linked).map(\.runKey))
        for link in source.linkedRuns ?? [] where link.nodeId == api.nodeId {
            linkedKeySet.insert(link.runKey)
        }
        let runStatuses = Dictionary(
            uniqueKeysWithValues: app.runs
                .filter { linkedKeySet.contains($0.runKey) }
                .map { ($0.runKey, $0.status.uppercased()) }
        )
        let jobStages = Dictionary(
            uniqueKeysWithValues: (workspace?.jobs ?? []).map { ($0.id, $0.stage) }
        )
        let latestUpdatedAt = app.threads.first(where: { $0.id == thread.id })?.updatedAt ?? thread.updatedAt
        let marker = VisitMarker(
            scope: scope,
            lastMessageId: messages.last?.id,
            lastMessageCount: messages.count,
            threadUpdatedAt: latestUpdatedAt,
            runStatuses: runStatuses,
            jobStages: jobStages,
            visitedAt: Date()
        )
        continuity.saveVisit(marker)
    }

    func dismissUnconfirmed() {
        if let pending = unconfirmed {
            receipts.received(pending.clientTurnId)
        }
        receipts.unconfirmed = nil
        unconfirmed = nil
    }

    func canUseComputer(_ app: Desktop) -> Bool {
        app.supportsComputer && api === app.api && scope != nil && scope == app.draftScope(for: thread)
            && thread.projectId == nil && thread.projectUid == nil && app.active?.id == thread.id
            && app.active?.projectId == nil && app.active?.projectUid == nil
    }

    func method(for draft: Composition, app: Desktop) -> ConversationMode {
        if computer != nil || mac.selection != nil { return .solo }
        return thread.projectId != nil && app.supportsWork && app.canSetup ? draft.method : draft.mode
    }

    func checkFolder(_ folder: ComputerFolder, draft: Composition, pending: UnconfirmedSubmission?,
                     app: Desktop) throws {
        guard canUseComputer(app), !Task.isCancelled, activeTurn == nil, historyError == nil,
              computer?.fingerprint == folder.fingerprint, folder.stillMatches,
              app.draft(for: thread).digest == draft.digest, unconfirmed == pending,
              receipts.unconfirmed == pending, receipts.active == nil else {
            throw DesktopError("The folder, conversation or request changed. Review it before sending.")
        }
    }

    func send(_ draft: Composition, app: Desktop, folder: ComputerFolder? = nil,
              grantID: UUID? = nil) async throws {
        let method = method(for: draft, app: app)
        guard let api, !sending, draft.valid(for: method), activeTurn == nil, app.online, app.api === api,
              computer?.fingerprint == folder?.fingerprint, grantID == mac.grant?.id,
              (grantID != nil) == (mac.selection != nil), grantID == nil || folder == nil,
              app.activeID == thread.id else { throw DesktopError("Check the conversation and reconnect.") }
        if thread.projectId != nil && (thread.projectUid == nil || thread.projectUid != app.project?.projectUid) {
            throw DesktopError("This thread points to a different project. Open a new thread.")
        }
        let pending = unconfirmed
        guard receipts.unconfirmed == pending, pending?.matches(draft, folder: folder, selection: mac.selection) != false else {
            throw DesktopError("A previous message lost connection before confirmation. Check status or retry it before sending a different message.")
        }
        sending = true
        defer { sending = false }
        revision += 1
        let key = app.draftKey
        if let grant = mac.grant {
            guard !Task.isCancelled, !loading, receipts.active == nil, mac.valid(self, app),
                  app.draft(for: thread).digest == draft.digest else {
                mac.invalidate()
                throw DesktopError("Mac Session changed or expired. Review the selection and start again.")
            }
            try await submit(api: api, message: draft.message, intent: nil, grant: grant,
                             fields: ["control", grant.selection.fingerprint, draft.message],
                             draftDigest: draft.digest, kind: "control", app: app)
        } else if let folder {
            try checkFolder(folder, draft: draft, pending: pending, app: app)
            try await app.authorize(.sensitive, folder.authorizationReason, on: api)
            try checkFolder(folder, draft: draft, pending: pending, app: app)
            // Consume before the POST. A dropped response requires a new selection and authorization.
            computer = nil
            try await submit(api: api, message: draft.message, intent: nil, folder: folder,
                             fields: ["computer", folder.fingerprint, draft.message],
                             draftDigest: draft.digest, kind: "computer", app: app)
        } else if method == .architect {
            guard workspace?.matches(thread, project: app.project) == true else { throw DesktopError("A current project workspace is required.") }
            try await app.authorize(.workspace("plan"), "Generate a plan with up to five model calls", on: api)
            guard app.activeID == thread.id else { throw DesktopError("Conversation changed.") }
            let result = try await receipts.submit(["plan", draft.message, draft.scope, String(draft.wall), String(draft.sessions), String(draft.seconds), String(draft.retries)]) { id in
                try await api.workspaceAction(threadId: thread.id, action: "plan", requestId: id,
                    goal: draft.message, scope: draft.paths, wallSeconds: draft.wall, sessions: draft.sessions,
                    sessionSeconds: draft.seconds, retries: draft.retries)
            }
            if result.matches(thread, project: app.project) { workspace = result }
        } else {
            try await submit(
                api: api,
                message: draft.message,
                intent: method.intent,
                fields: ["chat", method.rawValue, draft.message],
                draftDigest: draft.digest,
                kind: "chat",
                app: app
            )
        }
        app.clearDraft(for: scope)
        app.compositions[key] = nil
        acknowledgeVisit(app)
        revision += 1
    }

    func choose(_ action: SuggestedAction, from messageID: String, app: Desktop) async throws {
        guard let api, !sending, !loading, historyError == nil, activeTurn == nil, app.online,
              app.api === api, app.activeID == thread.id, let project = app.project,
              thread.projectId == project.id, let uid = thread.projectUid, uid == project.projectUid,
              let last = messages.last, last.id == messageID, last.availableActions.contains(action),
              let label = NegotiatePresentation.safeActionLabel(for: action, polish: thread.language == "pl")
        else { throw DesktopError("Reopen the latest reply in this project.") }
        sending = true
        revision += 1
        defer { sending = false; revision += 1 }
        // Keep the composer's unsent text and attachments separate from the host-issued choice.
        try await submit(
            api: api,
            message: label,
            intent: action.kind,
            actionID: action.id,
            fields: ["action", messageID, action.id, action.kind, label],
            draftDigest: nil,
            kind: "action",
            app: app
        )
        acknowledgeVisit(app)
    }

    private func submit(
        api: NestraAPIClient,
        message: String,
        intent: String?,
        actionID: String? = nil,
        folder: ComputerFolder? = nil,
        grant: MacGrant? = nil,
        fields: [String],
        draftDigest: String?,
        kind: String,
        app: Desktop
    ) async throws {
        let id = receipts.requestID(fields)
        if let pending = unconfirmed, pending.clientTurnId != id {
            throw DesktopError("Check the previous request before sending again.")
        }
        let submission = UnconfirmedSubmission(
            clientTurnId: id,
            kind: kind,
            messageDigest: message.trimmed.digest,
            draftDigest: draftDigest,
            priorLastMessageId: messages.last?.id,
            priorMessageCount: messages.count,
            createdAt: Date(),
            folderDigest: grant?.selection.fingerprint ?? folder?.fingerprint
        )
        receipts.unconfirmed = submission
        unconfirmed = submission
        do {
            let response: TurnSubmitResponse
            mac.resetTurn()
            if let grant {
                response = try await api.submitControlTurn(threadId: thread.id, message: message, clientTurnId: id,
                                                          folder: grant.selection.folder, app: grant.selection.target?.identity)
            } else if let folder {
                response = try await api.submitComputerTurn(threadId: thread.id, message: message,
                                                            clientTurnId: id, folder: folder)
            } else {
                response = try await api.submitTurn(threadId: thread.id, message: message, clientTurnId: id,
                                                    intent: intent, projectId: thread.projectId, actionId: actionID)
            }
            guard response.turn.threadId == thread.id else {
                throw DesktopError("Unexpected conversation returned by host.")
            }
            receipts.unconfirmed = nil
            unconfirmed = nil
            receipts.received(id)
            if let user = response.userMessage, !messages.contains(where: { $0.id == user.id }) {
                messages.append(user)
                app.recordLoadedMessages(messages, for: thread)
            }
            if response.turn.isTerminal {
                receipts.active = nil
                activeTurn = nil
                if let error = response.turn.error, !error.isEmpty { app.issue = error }
            } else {
                receipts.active = response.turn.id
                activeTurn = response.turn.id
                if let grant { mac.bind(response.turn.id, to: grant.id) }
                live = LiveReply()
            }
        } catch {
            if grant != nil { mac.clear() }
            if ReceiptBook.isDefinitiveRejection(error) {
                receipts.received(id)
                receipts.unconfirmed = nil
                unconfirmed = nil
            }
            throw error
        }
    }
}
