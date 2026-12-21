import AppKit
import LocalAuthentication
import NestraCore
import SwiftUI

@MainActor @Observable
final class Desktop {
    let defaults: UserDefaults
    let tokens: any SecretTokenStore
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
    var offline: String?
    var chatError: String?
    var issue: String?
    var busy = false
    var refreshing = false
    var lastSync: Date?
    var showWork = false
    var sheet: Panel?
    private var generation = UUID()

    init(defaults: UserDefaults = .standard, tokens: any SecretTokenStore = KeychainTokenStore(service: "dev.nestra.desktop.tokens")) {
        self.defaults = defaults
        self.tokens = tokens
        hosts = (try? JSONDecoder().decode([PairedNodeConfig].self, from: defaults.data(forKey: "hosts") ?? Data())) ?? []
        selected = defaults.string(forKey: "host") ?? ""
        port = defaults.object(forKey: "port") as? Int ?? 8787
    }

    var local: Bool { selected.isEmpty }
    var name: String { local ? "This Mac" : hosts.first { $0.id == selected }?.displayName ?? "Unknown host" }
    var online: Bool { api != nil && offline == nil }
    var active: ChatThread? { threads.first { $0.id == activeID } }
    var project: RegisteredProject? { projects.first { $0.id == active?.projectId } }
    var canSetup: Bool { local || Set(info?.scopes ?? []).isSuperset(of: ["read","chat","code_read","decide"]) }
    var supportsWork: Bool { info?.capabilities?.contains("conversation_workspace") == true }
    var selectionKey: String { "selection." + (api?.approvedOrigin ?? "") + "." + (api?.nodeId ?? "") }
    var draftKey: String { selectionKey + "." + (activeID ?? "") }

    func choose(_ id: String?) {
        activeID = id
        defaults.set(id, forKey: selectionKey)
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
        activeID = nil
        offline = nil
        lastSync = nil
        issue = nil
        chatError = nil
        refreshing = false
        sheet = nil
        Task { await refresh() }
    }

    func forget(_ host: PairedNodeConfig) throws {
        try tokens.deleteToken(for: host.id)
        hosts.removeAll { $0.id == host.id }
        defaults.set(try JSONEncoder().encode(hosts), forKey: "hosts")
        compositions = compositions.filter { !$0.key.hasPrefix("selection." + host.origin + "." + host.nodeId + ".") }
        if selected == host.id { switchHost("") }
    }

    func pair(_ payload: PairingPayload) async throws {
        if hosts.contains(where: { $0.nodeId == payload.nodeId && $0.origin != payload.origin }) {
            throw DesktopError("Forget this Mac before changing its approved origin.")
        }
        let config = try await NestraAPIClient.completePairing(payload: payload, deviceLabel: "Nestra Desktop", tokenStore: tokens, allowHTTPLoopback: false)
        hosts.removeAll { $0.id == config.id }
        hosts.append(config)
        defaults.set(try JSONEncoder().encode(hosts), forKey: "hosts")
        switchHost(config.id)
    }

    func refresh() async {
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
            if let previous = api, previous.nodeId != client.nodeId {
                activeID = nil
                sheet = nil
            }
            api = client
            lastSync = Date()
            info = node
            offline = nil
            projects = folders
            runs = work
            threads = history
            chatError = denied
            let previous = activeID ?? defaults.string(forKey: selectionKey)
            activeID = history.first(where: { $0.id == previous })?.id ?? history.first?.id
        } catch {
            guard cycle == generation, !Task.isCancelled else { return }
            offline = error.localizedDescription
            if let failure = error as? NestraError {
                switch failure {
                case .unauthorized, .forbidden, .missingToken, .permissionsChanged, .nodeMismatch:
                    threads = []
                    projects = []
                    runs = []
                    api = nil
                    activeID = nil
                    sheet = nil
                default: break
                }
            }
        }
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

    func authorize(_ reason: String, on client: NestraAPIClient) async throws {
        let prompt = "\(reason) on \(name)"
        if local {
            // Local interactive Mac owner, including Macs without Touch ID.
            guard try await LAContext().evaluatePolicy(.deviceOwnerAuthentication, localizedReason: prompt)
            else { throw DesktopError("Authorization cancelled.") }
        } else {
            try await LocalAuthBiometricGate().authorize(reason: prompt)
        }
        guard api === client, online else { throw DesktopError("Host changed. Review the action again.") }
    }
}

enum Panel: Identifiable {
    case hosts, setup, work, tools(Tool), run(String), proposal(WorkspaceJob), draft(ChatPlanCard), attachment(Attachment)
    var id: String { String(describing: self).digest }
}

@MainActor @Observable
final class Conversation {
    let api: NestraAPIClient
    let thread: ChatThread
    let receipts: ReceiptBook
    var messages: [ChatMessage] = []
    var workspace: ConversationWorkspace?
    var workError: String?
    var historyError: String?
    var loading = true
    var sending = false
    var activeTurn: String?
    var live = LiveReply()
    var revision = 0

    init(api: NestraAPIClient, thread: ChatThread, defaults: UserDefaults) {
        self.api = api
        self.thread = thread
        receipts = ReceiptBook(api, thread: thread.id, defaults: defaults)
        activeTurn = receipts.active
    }

    func reload(_ app: Desktop) async {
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
        } catch {
            guard revision == stamp, !Task.isCancelled else { return }
            historyError = error.localizedDescription
            if let failure = error as? NestraError {
                switch failure {
                case .unauthorized, .forbidden, .missingToken, .permissionsChanged, .nodeMismatch:
                    messages = []
                    workspace = nil
                    live = LiveReply()
                    activeTurn = nil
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
        guard thread.projectId != nil, app.supportsWork, app.canSetup else { return }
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

    func send(_ draft: Composition, app: Desktop) async throws {
        guard !sending, draft.valid, activeTurn == nil, app.online, app.api === api,
              app.activeID == thread.id else { throw DesktopError("Check the conversation and reconnect.") }
        if thread.projectId != nil && (thread.projectUid == nil || thread.projectUid != app.project?.projectUid) {
            throw DesktopError("This thread points to a different project. Open a new thread.")
        }
        sending = true
        defer { sending = false }
        revision += 1
        let key = app.draftKey
        if draft.method == .architect {
            guard workspace?.matches(thread, project: app.project) == true else { throw DesktopError("A current project workspace is required.") }
            try await app.authorize("Generate a plan with up to five model calls", on: api)
            guard app.activeID == thread.id else { throw DesktopError("Conversation changed.") }
            let id = receipts.requestID(["plan", draft.message, draft.scope, String(draft.wall), String(draft.sessions), String(draft.seconds), String(draft.retries)])
            let result = try await api.workspaceAction(threadId: thread.id, action: "plan", requestId: id,
                goal: draft.message, scope: draft.paths, wallSeconds: draft.wall, sessions: draft.sessions,
                sessionSeconds: draft.seconds, retries: draft.retries)
            receipts.received(id)
            if result.matches(thread, project: app.project) { workspace = result }
        } else {
            try await submit(message: draft.message, intent: draft.method.intent,
                             fields: ["chat", draft.method.rawValue, draft.message])
        }
        app.compositions[key] = nil
        revision += 1
    }

    func choose(_ action: SuggestedAction, from messageID: String, app: Desktop) async throws {
        guard !sending, !loading, historyError == nil, activeTurn == nil, app.online,
              app.api === api, app.activeID == thread.id, let project = app.project,
              thread.projectId == project.id, let uid = thread.projectUid, uid == project.projectUid,
              let last = messages.last, last.id == messageID, last.availableActions.contains(action),
              let label = NegotiatePresentation.safeActionLabel(for: action, polish: thread.language == "pl")
        else { throw DesktopError("Reopen the latest reply in this project.") }
        sending = true
        revision += 1
        defer { sending = false; revision += 1 }
        // Keep the composer's unsent text and attachments separate from the host-issued choice.
        try await submit(message: label, intent: action.kind, actionID: action.id,
                         fields: ["action", messageID, action.id, action.kind, label])
    }

    private func submit(message: String, intent: String?, actionID: String? = nil, fields: [String]) async throws {
        let id = receipts.requestID(fields)
        let response = try await api.submitTurn(threadId: thread.id, message: message, clientTurnId: id,
            intent: intent, projectId: thread.projectId, actionId: actionID)
        guard response.turn.threadId == thread.id else { throw DesktopError("Unexpected conversation returned by host.") }
        receipts.active = response.turn.id
        receipts.received(id)
        activeTurn = response.turn.id
        live = LiveReply()
        if let user = response.userMessage, !messages.contains(where: { $0.id == user.id }) { messages.append(user) }
    }
}
