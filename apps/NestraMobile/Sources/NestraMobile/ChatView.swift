import NestraCore
import SwiftUI

enum Workspace: Hashable {
    case work
    case ideas(node: PairedNodeConfig? = nil, projectID: String? = nil, attaching: Bool = false)
}

private struct ArchitectBrief: Hashable, Codable {
    var goal: String
    var projectUID: String?
    var scope = ""
    var wallMinutes = 120
    var sessions = 20
    var sessionMinutes = 10
    var retries = 2

    var paths: [String] {
        scope.split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
    var valid: Bool {
        !goal.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && goal.unicodeScalars.count <= 4000 &&
        !paths.isEmpty && paths.allSatisfy {
            $0 != "worktree" && $0.rangeOfCharacter(from: CharacterSet(charactersIn: "\\\0*?[]")) == nil &&
            Set($0.lowercased().components(separatedBy: "/")).isDisjoint(with: ["", ".", "..", ".git"])
        }
    }
}

private enum OwnerRequest {
    // Match the exact wire payload. A status or presentation change must not invent a new request.
    struct Identity: Hashable, Codable {
        let thread: String
        let action: String
        let brief: ArchitectBrief?
        let jobID: String?
        let sha: String?
        let runKey: String?
    }

    func identity(in thread: ChatThread) -> Identity {
        var normalized = brief
        normalized?.scope = brief?.paths.joined(separator: "\n") ?? ""
        return Identity(thread: thread.id, action: action, brief: normalized,
                        jobID: job?.id, sha: job?.sha256, runKey: run?.runKey)
    }

    case plan(ArchitectBrief)
    case assess(WorkspaceJob)
    case review(WorkspaceJob)
    case approve(WorkspaceJob)
    case decline(WorkspaceJob)
    case link(WorkspaceRun)

    var action: String {
        switch self {
        case .plan: "plan"
        case .assess: "assess"
        case .review: "review"
        case .approve: "approve"
        case .decline: "decline"
        case .link: "link"
        }
    }

    var job: WorkspaceJob? {
        switch self {
        case let .assess(job), let .review(job), let .approve(job), let .decline(job): job
        default: nil
        }
    }

    var brief: ArchitectBrief? {
        if case .plan(let value) = self { return value }
        return nil
    }

    var run: WorkspaceRun? {
        if case .link(let value) = self { return value }
        return nil
    }

    func title(_ pl: Bool) -> String {
        switch self {
        case .plan: pl ? "Przygotuj plan" : "Create plan"
        case .assess: pl ? "Oceń zadania" : "Assess tasks"
        case .review: pl ? "Uruchom recenzję i eksperymenty" : "Run review & experiments"
        case .approve: pl ? "Zatwierdź plan" : "Approve plan"
        case .decline: pl ? "Odrzuć plan" : "Decline plan"
        case .link: pl ? "Powiąż zadanie" : "Link task"
        }
    }
}

private func usePolish(_ goal: String) -> Bool {
    HillClimbPresentation.preferPolish(text: goal) ||
        goal.lowercased().range(of: #"\b(zaprojektuj|zbuduj|napisz|stwórz|opracuj|zrób)\b"#, options: .regularExpression) != nil
}

// Each session owns one host and one thread. Late callbacks from another thread
// can only update their original session, even during navigation or unpairing.
@MainActor @Observable
private final class AgentThread {
    let coordinator: NestraCoordinator
    let pairing: PairedNodeConfig
    var node: PairedNodeConfig { coordinator.currentNode(for: pairing) ?? pairing }
    var locked: Bool { coordinator.nodeStatuses[node.id]?.unauthorized == true }
    private var invalidated = false
    private var visited = false
    private var awaitingFirstThread = false
    private var parked = false
    var canChat: Bool {
        !invalidated && !locked && coordinator.currentNode(for: pairing) == pairing && pairing.hasScope("chat")
    }
    struct IncomingProjectSetup: Equatable {
        let messageID: String
        let instruction: ProjectSetupInstruction
        let content: String
    }

    struct IncomingSharedFolders: Equatable {
        let messageID: String
        let instruction: SharedFoldersInstruction
        let content: String
    }

    @ObservationIgnored private var turnTask: Task<Void, Never>?
    var mode: ConversationMode = .auto { didSet { scheduleSave() } }
    var brief: ArchitectBrief? { didSet { scheduleSave() } }
    var workspace: ConversationWorkspace?
    var workError: String?
    var authorizing = false
    var checking = false
    var refreshToken = UUID()
    private var generation = 0
    // Keep an ambiguous POST replayable even after looking at other work.
    private var unconfirmed: [OwnerRequest.Identity: String] = [:]

    var status: NodeRuntimeStatus? { coordinator.nodeStatuses[node.id] }
    var supportsWorkspace: Bool { status?.supportsCapability("conversation_workspace") == true }
    var workspaceAccess: Bool {
        canChat && ["read", "code_read", "decide"].allSatisfy { pairing.hasScope($0) }
    }
    var bound: RegisteredProject? {
        coordinator.projectsByNode[node.id]?.first { $0.id == projectID }
    }
    var polish: Bool {
        HillClimbPresentation.preferPolish(threadLanguage: thread?.language, text: workspace?.jobs.first?.goal)
    }
    var linkedKeys: [String] {
        if let workspace { return workspace.runs.filter(\.linked).map(\.runKey) }
        return thread?.linkedRuns?.filter { $0.nodeId == node.id }.map(\.runKey) ?? []
    }

    func mission(_ key: String) -> FederatedRunItem? {
        guard !key.isEmpty, let item = coordinator.federatedRun(nodeId: pairing.id, runKey: key),
              item.node == pairing else { return nil }
        return item
    }

    private func matches(_ value: ConversationWorkspace, _ thread: ChatThread) -> Bool {
        guard workspaceAccess, supportsWorkspace, self.thread?.id == thread.id,
              value.nodeId == pairing.id, value.threadId == thread.id,
              value.projectId == projectID, value.projectId == thread.projectId,
              !value.projectUid.isEmpty, value.projectUid == thread.projectUid,
              value.projectUid == bound?.projectUid else { return false }
        return true
    }

    func updateWorkspace() async {
        guard !authorizing, supportsWorkspace, workspaceAccess, let thread, thread.projectId != nil else { return }
        generation += 1
        let ticket = generation
        checking = true
        defer { if ticket == generation { checking = false } }
        do {
            let value = try await coordinator.client(for: pairing).fetchWorkspace(threadId: thread.id)
            guard ticket == generation, !Task.isCancelled else { return }
            guard matches(value, thread) else { throw NestraError.httpError(409, "project_changed") }
            workspace = value
            if brief == nil { workError = nil }
        } catch {
            guard ticket == generation, !Task.isCancelled else { return }
            workError = mobileMessage(error)
            workspace = nil
        }
    }

    func monitorWorkspace() async {
        repeat {
            let previous = workspace?.jobs ?? []
            await updateWorkspace()
            guard !Task.isCancelled, !authorizing, let current = workspace, let item = thread else { return }
            let finished = current.jobs.contains { job in
                !job.isBusy && previous.contains { $0.id == job.id && $0.isBusy }
            }
            if finished || current.jobs.contains(where: { $0.stage == "approved" && mission($0.runKey) == nil }) {
                await coordinator.refreshNode(pairing)
                if !busy, pending == nil, !Task.isCancelled,
                   let history = try? await coordinator.listChatMessages(on: node, threadId: item.id),
                   !busy, pending == nil, matches(current, item), !Task.isCancelled {
                    messages = history
                }
            }
            guard !Task.isCancelled, !authorizing, workspace?.jobs.contains(where: \.isBusy) == true else { return }
            try? await Task.sleep(for: .seconds(2))
        } while !Task.isCancelled
    }

    func createWorkThread() async {
        guard thread == nil, !busy, workspaceAccess, let project = bound else { return }
        loading = true
        defer { loading = false }
        do {
            let item = try await coordinator.createChatThread(on: pairing, title: project.name, projectId: project.id)
            guard workspaceAccess, item.projectUid == project.projectUid,
                  project.projectUid == bound?.projectUid else { throw NestraError.httpError(409, "project_changed") }
            thread = item
        } catch { workError = mobileMessage(error) }
    }

    func perform(_ request: OwnerRequest) async -> Bool {
        guard !busy, workspaceAccess, supportsWorkspace, status?.online == true,
              let project = bound, let uid = project.projectUid, !uid.isEmpty else { return false }
        if let plan = request.brief {
            guard plan == brief, plan.projectUID == uid, plan.valid else {
                workError = mobileMessage(NestraError.httpError(409, "project_changed"))
                return false
            }
        }
        authorizing = true
        generation += 1
        checking = false
        workError = nil
        defer { authorizing = false }
        let brief = request.brief
        let pl = (brief?.goal ?? request.job?.goal).map(usePolish) ?? polish
        do {
            try await coordinator.authorization.authorize(
                .workspace(request.action, job: request.job), reason: "\(request.title(pl)) · \(project.name) · \(pairing.displayName)")
            guard workspaceAccess, supportsWorkspace, project.projectUid == bound?.projectUid,
                  status?.online == true, !Task.isCancelled else { throw NestraError.httpError(409, "project_changed") }
            let previousPlace = place
            if thread == nil, let brief, brief.valid {
                thread = try await coordinator.createChatThread(on: pairing, title: String(brief.goal.prefix(70)), projectId: project.id)
            }
            guard let thread, thread.projectUid == uid, thread.projectId == project.id,
                  workspaceAccess else { throw NestraError.httpError(409, "project_changed") }
            let api = try coordinator.client(for: pairing)
            let current = try await api.fetchWorkspace(threadId: thread.id)
            guard matches(current, thread), !Task.isCancelled else { throw NestraError.httpError(409, "project_changed") }
            workspace = current
            if let job = request.job {
                guard current.jobs.contains(where: job.matchesDecision), !job.isBusy else { throw NestraError.httpError(409, "changed") }
            }
            if let run = request.run {
                guard current.runs.contains(run), !run.linked else { throw NestraError.httpError(409, "changed") }
            }
            let key = request.identity(in: thread)
            let id = unconfirmed[key] ?? UUID().uuidString
            unconfirmed[key] = id
            guard save() else { return false }
            if let previousPlace, previousPlace.thread == nil { memory.remove(previousPlace) }
            let updated = try await api.workspaceAction(
                threadId: thread.id, action: request.action, requestId: id, job: request.job,
                runKey: request.run?.runKey, goal: brief?.goal, scope: brief?.paths ?? [],
                wallSeconds: (brief?.wallMinutes ?? 120) * 60, sessions: brief?.sessions ?? 20,
                sessionSeconds: (brief?.sessionMinutes ?? 10) * 60, retries: brief?.retries ?? 2
            )
            guard matches(updated, thread) else { throw NestraError.httpError(409, "project_changed") }
            workspace = updated
            unconfirmed.removeValue(forKey: key)
            defer { save() }
            if brief != nil {
                self.brief = nil
                text = ""
                mode = .auto
            }
            if request.action == "approve" { await coordinator.refreshNode(pairing) }
            refreshToken = UUID()
            return true
        } catch {
            workError = mobileMessage(error)
            return false
        }
    }

    var projectID: String?
    var thread: ChatThread?
    var messages: [ChatMessage] = []
    var text = "" { didSet { scheduleSave() } }
    var context: TurnContext? { didSet { scheduleSave() } }
    var intent: String? { didSet { scheduleSave() } }
    var failure: String?
    var loading = false
    private var reconnecting = false
    var loadingThread: Bool { loading && !reconnecting }
    var live: LiveTurn?
    var incomingProjectSetup: IncomingProjectSetup?
    var incomingSharedFolders: IncomingSharedFolders?
    var folderReceipts: [String: String] = [:]

    // If the 202 response was lost, retrying this exact request must reuse the
    // host turn. A changed message, thread, intent or attachment is a new send.
    private typealias Receipt = ConversationMemory.Receipt
    private var retryReceipt: Receipt? {
        guard let pending, pending.matches(threadID: thread?.id, projectID: projectID, content: input,
                                           context: context, mode: mode, intent: intent) else { return nil }
        return pending
    }

    var suggestedMode: ConversationMode {
        if retryReceipt != nil { return mode }
        return mode == .auto && intent == nil && supportsWorkspace ? .suggested(for: input) : mode
    }
    private var pending: Receipt?
    // Reload ordinary drafts from disk. Keep ambiguous operations in their original session.
    var needsLiveSession: Bool {
        pending != nil || !unconfirmed.isEmpty || place == nil || failure != nil || !folderReceipts.isEmpty
    }
    private struct Bookmark: Codable {
        var text: String
        var context: TurnContext?
        var intent: String?
        var mode: String
        var brief: ArchitectBrief?
        var receipt: Receipt?
        var decisions: [OwnerRequest.Identity: String]
        var seen: String?
    }
    var restored = false
    var newReplies = 0
    @ObservationIgnored private var saving: Task<Void, Never>?
    private var memory: ConversationMemory { ConversationMemory(node: pairing) }
    func moveFirstPrompt(to id: String) {
        let previous = place
        projectID = id
        brief?.projectUID = bound?.projectUid
        if let previous, save() { memory.remove(previous) }
    }
    private var place: ConversationMemory.Place? {
        guard canChat else { return nil }
        if let thread {
            guard thread.projectId == projectID,
                  thread.projectUid == bound?.projectUid else { return nil }
        }
        return .init(project: projectID, uid: bound?.projectUid, thread: thread?.id)
    }

    private func scheduleSave() {
        saving?.cancel()
        saving = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(260))
            guard !Task.isCancelled else { return }
            self?.save()
        }
    }

    @discardableResult
    func save() -> Bool {
        saving?.cancel()
        guard !parked, !awaitingFirstThread, let place else { return false }
        // The user can leave a newly selected thread before its history and draft arrive.
        if thread != nil, !visited, messages.isEmpty, text.isEmpty, brief == nil,
           pending == nil, unconfirmed.isEmpty { return false }
        let unsent = pending.flatMap { live != nil && $0.request.actionID == nil ? $0.request : nil }
        let seen = messages.last(where: { $0.role == .assistant })?.id ??
            messages.last(where: { $0.role == .user && $0.turnId != nil })?.id
        if thread == nil && text.isEmpty && brief == nil && context == nil {
            memory.remove(place)
            return true
        }
        let value = Bookmark(text: text.isEmpty ? unsent?.content ?? "" : text, context: context,
                             intent: intent, mode: mode.rawValue, brief: brief, receipt: pending,
                             decisions: unconfirmed, seen: seen)
        do { try memory.save(value, at: place); return true }
        catch { failure = polish ? "Nie udało się zapisać szkicu na urządzeniu." : "Couldn't save the draft on this device."; return false }
    }

    func restore() {
        guard let place, let saved = memory.restore(Bookmark.self, at: place) else { return }
        newReplies = ConversationMemory.newReplies(since: saved.seen, in: messages)
        guard !visited, text.isEmpty, context == nil, brief == nil, pending == nil else { return }
        visited = true
        text = saved.text
        context = saved.context
        intent = saved.intent
        mode = ConversationMode(rawValue: saved.mode) ?? .auto
        if let receipt = saved.receipt, receipt.request.actionID == nil, saved.text == receipt.request.content {
            mode = ConversationMode(rawValue: receipt.mode) ?? .auto
            intent = receipt.intent
        }
        brief = saved.brief
        pending = saved.receipt
        unconfirmed = saved.decisions
        restored = !text.isEmpty || brief != nil
    }

    func returnToLastChat() async {
        guard !visited, !parked, projectID == nil, status?.online == true, context == nil, brief == nil else { return }
        guard canChat, thread == nil, text.isEmpty, !busy, let last = memory.last,
              last.uid == coordinator.projectsByNode[pairing.id]?.first(where: { $0.id == last.project })?.projectUid
        else { return }
        if let id = last.thread {
            guard status?.online == true,
                  let item = try? await coordinator.listChatThreads(on: pairing).first(where: { $0.id == id }),
                  item.projectId == last.project, item.projectUid == last.uid,
                  thread == nil, projectID == nil, text.isEmpty, !busy, !parked, !visited else { return }
            await open(item)
        } else {
            projectID = last.project
            restore()
        }
    }

    init(_ coordinator: NestraCoordinator, node: PairedNodeConfig, projectID: String? = nil) {
        self.coordinator = coordinator
        self.pairing = node
        self.projectID = projectID
    }

    var busy: Bool { loading || live != nil || authorizing }
    var input: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    var canSend: Bool { !busy && canChat && brief == nil && status?.online == true && !input.isEmpty && input.unicodeScalars.count <= 4000 }

    func suspend() {
        parked = true
        // A cancelled POST may have reached the host. Keep its exact retry in the parked composer.
        if live != nil, let pending, pending.request.actionID == nil, text.isEmpty {
            text = pending.request.content
            mode = ConversationMode(rawValue: pending.mode) ?? .auto
            intent = pending.intent
            restored = true
        }
        saving?.cancel()
        turnTask?.cancel()
        turnTask = nil
        live = nil
        messages = []
        workspace = nil
        generation += 1
        checking = false
    }

    func invalidate() {
        saving?.cancel()
        invalidated = true
        clearThread()
    }

    private func clearThread() {
        workspace = nil
        workError = nil
        generation += 1
        checking = false
        unconfirmed.removeAll()
        brief = nil
        mode = .auto
        folderReceipts = [:]
        turnTask?.cancel()
        turnTask = nil
        live = nil
        thread = nil
        messages = []
        pending = nil
        context = nil
        intent = nil
        text = ""
        projectID = nil
        incomingProjectSetup = nil
        incomingSharedFolders = nil
    }

    private func report(_ error: Error) {
        switch error as? NestraError {
        case .forbidden, .unauthorized, .permissionsChanged, .missingToken:
            memory.forgetNode()
            failure = mobileMessage(error)
            clearThread()
        default: failure = mobileMessage(error)
        }
    }

    func open(_ item: ChatThread, reconnect: Bool = false) async {
        guard canChat, !busy, !reconnect || !parked else { return }
        parked = false
        // Refresh an existing thread without disabling the text field or
        // dismissing the keyboard. Keep Send gated until receipts reconcile.
        reconnecting = reconnect
        loading = true
        failure = nil
        defer { loading = false; reconnecting = false }
        do {
            let fetchStart = ContinuousClock.now
            let (history, networkDecodeMs) = try await AppPerformanceMonitor.shared.measureAsync("ChatThreadOpenFetch") {
                try await coordinator.listChatMessages(on: node, threadId: item.id)
            }
            guard pairing == node, canChat, !parked else { return }
            let applyStart = ContinuousClock.now
            if thread?.id != item.id {
                text = ""
                context = nil
                intent = nil
                pending = nil
            }
            thread = item
            refreshToken = UUID()
            projectID = item.projectId
            messages = history
            restore()
            visited = true
            save()
            let applyMs = AppPerformanceMonitor.milliseconds(from: applyStart.duration(to: ContinuousClock.now))
            let totalMs = AppPerformanceMonitor.milliseconds(from: fetchStart.duration(to: ContinuousClock.now))
            AppPerformanceMonitor.shared.record(
                PerformanceSample(totalMs: totalMs, phasesMs: ["network": networkDecodeMs, "render": applyMs]),
                for: .appChat
            )
            if let last = history.last, let id = last.turnId, last.role == .user || pending != nil {
                let snapshot = try await coordinator.fetchTurn(on: node, threadId: item.id, turnId: id)
                guard pairing == node, canChat, !parked, thread?.id == item.id else { return }
                if let pending, snapshot.turn.clientTurnId == pending.id {
                    let unchanged = retryReceipt != nil
                    self.pending = nil
                    if unchanged {
                        restored = false
                        text = ""
                        intent = nil
                        mode = .auto
                    }
                    save()
                }
                guard last.role == .user else { return }
                // A prior app launch may have ended after the host saved the user half.
                let turn = LiveTurn()
                turn.id = id
                if try await reconcile(snapshot, turn, item.id) { return }
                live = turn
                turnTask = Task { await watch(turn, threadID: item.id, turnID: id) }
            }
        } catch {
            if !parked, !invalidated { report(error) }
        }
    }

    func send(action: SuggestedAction? = nil, label: String? = nil) {
        if let action {
            guard !busy, canChat, brief == nil, !action.isConsumed, let last = messages.last, last.role == .assistant,
                  last.planCard == nil, last.suggestedActions?.contains(action) == true else { return }
        } else if !canSend { return }
        restored = false
        newReplies = 0
        let originalPlace = place
        let original = text
        let content = action != nil ? (label ?? action!.label) : input
        let request = ChatMessage(messageId: UUID().uuidString, role: .user, content: content,
                                  createdAt: "", context: context)
        let sentMode = mode
        let explicitIntent = intent
        let requestedIntent: String?
        if action == nil, let receipt = retryReceipt {
            requestedIntent = receipt.request.intent
        } else {
            requestedIntent = action?.kind ?? intent ?? suggestedMode.intent
        }
        let turn = LiveTurn()
        live = turn
        messages.append(request)
        if thread == nil { save(); awaitingFirstThread = true }
        if action == nil {
            text = ""
            intent = nil
            mode = .auto
        }
        failure = nil
        turnTask = Task {
            do {
                if thread == nil {
                    thread = try await coordinator.createChatThread(on: node, title: "", projectId: projectID)
                }
                awaitingFirstThread = false
                guard !Task.isCancelled, let thread else { live = nil; return }
                let submission = Receipt.Submission(
                    threadID: thread.id, projectID: projectID, content: request.content,
                    context: request.context, intent: requestedIntent, actionID: action?.id
                )
                let clientID = pending.flatMap { $0.request == submission ? $0.id : nil } ?? request.id
                pending = Receipt(mode: sentMode.rawValue, intent: explicitIntent, request: submission, id: clientID)
                if place != nil, !save() { throw NestraError.httpError(500, "local_draft_unavailable") }
                if let originalPlace, originalPlace.thread == nil, place != nil { memory.remove(originalPlace) }
                let response = try await coordinator.submitTurn(
                    on: node, threadId: thread.id, message: request.content, clientTurnId: clientID,
                    context: request.context, intent: requestedIntent, projectId: projectID, actionId: action?.id)
                try Task.checkCancellation()
                pending = nil
                save()
                if let updated = response.thread, updated.id == thread.id { self.thread = updated }
                turn.id = response.turn.id
                if let saved = response.userMessage, let index = messages.firstIndex(where: { $0.id == request.id }) {
                    messages[index] = saved
                }
                if turn.stopping { await cancel(turn, thread.id, response.turn.id) }
                await watch(turn, threadID: thread.id, turnID: response.turn.id)
            } catch {
                guard !Task.isCancelled else { return }
                live = nil
                messages.removeAll { $0.id == request.id }
                awaitingFirstThread = false
                if action == nil, text.isEmpty { text = original; mode = sentMode; intent = explicitIntent }
                report(error)
            }
        }
    }

    func stop() {
        guard let live, !live.stopping else { return }
        live.stopping = true
        // If the 202 is still in flight, send() will cancel as soon as it has the ID.
        if let thread, let id = live.id { Task { await cancel(live, thread.id, id) } }
    }

    private func cancel(_ turn: LiveTurn, _ threadID: String, _ id: String) async {
        do {
            _ = try await coordinator.cancelTurn(on: node, threadId: threadID, turnId: id)
        } catch {
            guard live === turn else { return }
            turn.stopping = false
            report(error)
        }
    }

    func reconnect() {
        guard canChat, !loading, !parked, let thread else { return }
        if let turn = live {
            guard let id = turn.id, !turn.stopping else { return }
            turnTask?.cancel()
            turnTask = Task { await watch(turn, threadID: thread.id, turnID: id, refreshFirst: true) }
        } else {
            Task { await open(thread, reconnect: true) }
        }
    }

    private func watch(_ turn: LiveTurn, threadID: String, turnID: String, refreshFirst: Bool = false) async {
        // A foreground reconnect can replace this task while keeping the same turn.
        defer { if !Task.isCancelled, live === turn { live = nil } }
        do {
            if refreshFirst {
                let snapshot = try await coordinator.fetchTurn(on: pairing, threadId: threadID, turnId: turnID)
                if try await reconcile(snapshot, turn, threadID) { return }
            }
            while !Task.isCancelled && canChat {
                do {
                    let stream = try coordinator.streamTurnEvents(on: node, threadId: threadID,
                                                                  turnId: turnID, afterSeq: turn.sequence)
                    for try await event in stream {
                        guard !Task.isCancelled, canChat else { return }
                        if consume(event, turn) { return }
                    }
                } catch let error as NestraError {
                    switch error {
                    case .permissionsChanged, .unauthorized, .forbidden, .missingToken, .nodeMismatch, .redirectBlocked: throw error
                    default: break // Reconcile transport failures just like an early EOF.
                    }
                } catch { /* Reconcile a dropped connection like an early EOF. */ }
                try Task.checkCancellation()
                guard canChat else { return }
                let snapshot = try await coordinator.fetchTurn(on: pairing, threadId: threadID, turnId: turnID)
                if try await reconcile(snapshot, turn, threadID) { return }
                try await Task.sleep(for: .seconds(1))
            }
        } catch {
            guard !Task.isCancelled, live === turn else { return }
            if let error = error as? NestraError, error.isTransientTurnReadFailure {
                failure = thread?.language == "pl"
                    ? "Mac odebrał wiadomość. Przeciągnij w dół, aby pobrać odpowiedź."
                    : "Your Mac received the message. Pull down to retrieve the reply."
            } else {
                report(error)
            }
        }
    }

    private func reconcile(_ snapshot: TurnStatusResponse, _ turn: LiveTurn, _ threadID: String) async throws -> Bool {
        guard !Task.isCancelled, canChat, thread?.id == threadID else { return true }
        for event in snapshot.events {
            if consume(event, turn) { return true }
        }
        guard snapshot.turn.isTerminal else { return false }
        if snapshot.turn.status == "completed" {
            let existingIDs = Set(messages.map(\.id))
            let history = try await coordinator.listChatMessages(on: pairing, threadId: threadID)
            guard !Task.isCancelled, canChat, thread?.id == threadID else { return true }
            messages = history
            if let reply = history.last,
               reply.role == .assistant,
               !existingIDs.contains(reply.id) {
                if let setup = reply.projectSetup {
                    incomingProjectSetup = IncomingProjectSetup(
                        messageID: reply.id,
                        instruction: setup,
                        content: reply.content
                    )
                }
                if let shared = reply.sharedFolders {
                    incomingSharedFolders = IncomingSharedFolders(
                        messageID: reply.id,
                        instruction: shared,
                        content: reply.content
                    )
                }
            }
        } else if snapshot.turn.status == "failed" {
            reportFailure(snapshot.turn.error)
        }
        return true
    }

    private func consume(_ event: TurnEvent, _ turn: LiveTurn) -> Bool {
        guard event.seq > turn.sequence else { return false }
        turn.sequence = event.seq
        switch event.event {
        case "activity":
            if let text = event.text, !text.isEmpty { turn.progress.receive(text, polish: polish) }
        case "answer.delta": turn.answer += event.delta ?? ""
        case "negotiate.summary": turn.summary = event.negotiateSummary
        case "draft.failed": turn.draftFailure = event.draftFailed
        case "completed":
            guard let reply = event.assistantMessage else { return false }
            messages.append(reply)
            if let setup = reply.projectSetup {
                incomingProjectSetup = IncomingProjectSetup(
                    messageID: reply.id,
                    instruction: setup,
                    content: reply.content
                )
            }
            if let shared = reply.sharedFolders {
                incomingSharedFolders = IncomingSharedFolders(
                    messageID: reply.id,
                    instruction: shared,
                    content: reply.content
                )
            }
            return true
        case "failed":
            reportFailure(event.error)
            return true
        case "cancelled": return true
        default: break
        }
        return false
    }

    private func reportFailure(_ reason: String?) {
        failure = reason == "model_unavailable" ? mobileMessage(NestraError.httpError(503, "model_unavailable"))
            : "Your Mac couldn’t finish the reply. Try again."
    }
}

@MainActor @Observable
private final class LiveTurn {
    let started = Date()
    var id: String?
    var stopping = false
    var progress = TurnTimeline()
    var sequence = 0
    var answer = ""
    var summary: NegotiateSummary?
    var draftFailure: DraftFailureInfo?
}

/// A quick host replacement can finish between two polls without an offline sample.
private struct ChatConnection: Equatable {
    let version: String?
    let capabilities: Set<String>?
    let recovery: Int

    init?(_ status: NodeRuntimeStatus?) {
        guard let status, status.online else { return nil }
        version = status.version
        capabilities = status.capabilities
        recovery = status.recoveryGeneration
    }
}

private struct WorkspaceRefresh: Equatable {
    let session: ObjectIdentifier
    let token: UUID
    let thread: ChatThread?
    let active: Bool
    let available: Bool
    let uid: String?
}

struct ChatView: View {
    let coordinator: NestraCoordinator
    @Binding var path: NavigationPath
    let openFixtureThread: Bool
    let onPlan: (IdeaVisionHandoff?) -> Void
    @Environment(\.demoPreview) private var preview
    @State private var chat: AgentThread
    @State private var showingThreads = false
    @State private var browsingProjects = false
    @State private var setupHost: PairedNodeConfig?
    @State private var parked: [ThreadKey: AgentThread] = [:]
    @State private var showingWork = false
    @State private var inspecting: WorkspaceJob?
    @State private var reviewing: PlanDraft?
    @Environment(\.scenePhase) private var scenePhase
    @State private var wasBackgrounded = false
    @State private var choosingTarget = false
    @State private var targetAction: SuggestedAction?
    @State private var projectSetupRequest: ProjectSetupRequest?
    @State private var autoPresentedSetupMessageIDs: Set<String> = []
    @State private var sharedFoldersRequest: SharedFoldersRequest?
    @State private var autoPresentedSharedFoldersMessageIDs: Set<String> = []
    @State private var fixtureLoaded = false
    @State private var visibleMessageLimit = ChatMessageWindow.defaultPageSize
    @FocusState private var editing: Bool

    init(coordinator: NestraCoordinator, node: PairedNodeConfig, path: Binding<NavigationPath>,
         openFixtureThread: Bool, onPlan: @escaping (IdeaVisionHandoff?) -> Void) {
        self.coordinator = coordinator
        _path = path
        _chat = State(initialValue: AgentThread(coordinator, node: node))
        self.openFixtureThread = openFixtureThread
        self.onPlan = onPlan
    }

    private var projects: [RegisteredProject] { coordinator.projectsByNode[chat.node.id] ?? [] }
    private func name(_ id: String?) -> String {
        projects.first { $0.id == id }?.name ?? id ?? (chat.polish ? "Bez projektu" : "General")
    }

    private var conversation: some View {
        VStack(spacing: 0) {
            attention
            if chat.canChat {
                transcript
            } else {
                ContentUnavailableView(chat.locked ? "Mac access revoked" : "Chat access required",
                    systemImage: "lock",
                    description: Text(chat.locked ? "Pair this device with your Mac again."
                                      : "Open Work to view missions, or ask the Mac owner for chat access."))
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if chat.canChat, chat.brief == nil {
                ChatComposerBar(
                    chat: chat,
                    editing: $editing,
                    isPreview: preview != nil,
                    onSubmit: compose,
                    onAttachIdea: { path.append(Workspace.ideas(attaching: true)) },
                    onDraftPlan: {
                        if let id = chat.projectID { draftPlan(id) }
                        else { chooseProject(for: nil) }
                    },
                    onNewChat: { newChat(chat.node, chat.projectID) }
                )
                .onChange(of: path.count) { _, depth in
                    if depth > 0 { editing = false }
                }
            }
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle("Nestra").navigationBarTitleDisplayMode(.inline)
        .toolbar { navigation }
    }

    private var workspacePresentation: some View {
        conversation
        .sheet(isPresented: $showingThreads, onDismiss: {
            browsingProjects = false
            if let host = setupHost {
                setupHost = nil
                openProjectSetup(on: host, instruction: nil, sourceMessageID: nil)
            }
        }) { threadPicker }
        .sheet(isPresented: $showingWork) {
            LinkedWorkSheet(session: chat) { item in
                showingWork = false
                if let item { path.append(item) } else { path.append(Workspace.work) }
            }
        }
        .sheet(item: $inspecting) { job in
            ArchitectReview(session: chat, job: job)
        }
        .task(id: WorkspaceRefresh(session: ObjectIdentifier(chat), token: chat.refreshToken,
                                   thread: chat.thread, active: scenePhase == .active && path.isEmpty,
                                   available: chat.supportsWorkspace && chat.workspaceAccess && chat.status?.online == true,
                                   uid: chat.bound?.projectUid)) {
            guard preview == nil, scenePhase == .active, path.isEmpty, chat.status?.online == true else { return }
            await chat.monitorWorkspace()
        }
    }

    private var reviewPresentation: some View {
        workspacePresentation
        .sheet(item: $reviewing, onDismiss: refreshAfterReview) { draft in
            NavigationStack {
                let polishReview = draft.isHillClimb
                    ? HillClimbPresentation.preferPolish(threadLanguage: chat.thread?.language, text: draft.goal)
                    : false
                PlanPreview(coordinator: coordinator, draft: draft, preferPolish: draft.isHillClimb ? polishReview : nil)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button(draft.isHillClimb && polishReview ? "Gotowe" : "Done") { reviewing = nil }
                                .accessibilityIdentifier("plan-review-done-button")
                        }
                    }
            }
        }
        .sheet(item: $projectSetupRequest) { request in
            ProjectSetupSheet(coordinator: coordinator, request: request, onComplete: completeProjectSetup)
        }
        .sheet(item: $sharedFoldersRequest) { request in
            SharedFoldersSheet(coordinator: coordinator, request: request) { [chat] applied in
                guard let id = request.sourceMessageID, chat.canChat, chat.node.canManageSharedFolders,
                      applied.nodeId == chat.node.id else { return }
                chat.folderReceipts[id] = SharedFoldersPresentation.appliedNotice(for: applied, polish: request.polish)
            }
        }
    }

    private var projectNavigation: some View {
        reviewPresentation
        .confirmationDialog(chat.thread?.language == "pl" ? "Wybierz projekt" : "Draft for which project?",
                            isPresented: $choosingTarget, titleVisibility: .visible) {
            ForEach(projects) { project in
                Button(project.name) {
                    if let action = targetAction {
                        guard chat.canChat, !chat.busy, chat.messages.last?.suggestedActions?.contains(action) == true,
                              let label = NegotiatePresentation.safeActionLabel(for: action, polish: chat.thread?.language == "pl")
                        else { return }
                        chat.projectID = project.id
                        chat.send(action: action, label: label)
                    } else { draftPlan(project.id) }
                }
            }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { if preview == nil { chat.save() }; wasBackgrounded = true }
            if phase == .active, wasBackgrounded {
                wasBackgrounded = false
                if preview == nil { chat.reconnect() }
            }
        }
        .navigationDestination(for: Workspace.self) { destination in
            switch destination {
            case .work: CommandView(coordinator: coordinator, onCreate: onPlan)
            case let .ideas(node, projectID, attaching):
                IdeaHiveView(coordinator: coordinator, node: node ?? chat.node, projectId: node == nil ? chat.projectID : projectID,
                             attaching: attaching, onSelect: { node, project, context in
                    select(node, project, context, explore: !attaching)
                }, onHandoffToVision: onPlan)
            }
        }
    }

    private func updatePairings(_ nodes: [PairedNodeConfig]) {
        parked = parked.filter { nodes.contains($0.key.host) }
        if let req = projectSetupRequest,
           coordinator.currentNode(for: req.node) == nil
            || coordinator.nodeStatuses[req.node.id]?.unauthorized == true {
            projectSetupRequest = nil
        }
        if let req = sharedFoldersRequest,
           coordinator.currentNode(for: req.node) == nil
            || coordinator.nodeStatuses[req.node.id]?.unauthorized == true {
            sharedFoldersRequest = nil
        }
        guard !nodes.contains(chat.pairing) else { return }
        let current = coordinator.currentNode(for: chat.pairing)
        if current == nil { path = NavigationPath() }
        if let current, current.hasScope("chat"), !chat.locked,
           current.credentialGeneration == chat.pairing.credentialGeneration,
           Set(chat.pairing.scopes).isSubset(of: current.scopes) {
            // Keep unsent text across an upgrade. Reopen saved history under the new grant.
            let previous = chat.thread
            let text = chat.text
            newChat(current, chat.projectID)
            let session = chat
            session.text = text
            if let previous {
                session.thread = previous
                Task { await session.open(previous) }
            }
        } else if let node = current ?? nodes.first {
            newChat(node, nil)
        } else {
            chat.invalidate()
        }
    }

    private var lockedNodes: [PairedNodeConfig] {
        coordinator.nodes.filter { coordinator.nodeStatuses[$0.id]?.unauthorized == true }
    }

    private var pairingNavigation: some View {
        projectNavigation
        .onChange(of: coordinator.nodes) { _, nodes in updatePairings(nodes) }
        .onChange(of: lockedNodes) { _, locked in
            parked = parked.filter { !locked.contains($0.key.host) }
        }
    }

    private var connectedNavigation: some View {
        pairingNavigation
        .onChange(of: ChatConnection(chat.status)) { _, connection in
            guard connection != nil, preview == nil else { return }
            if !chat.supportsWorkspace { chat.workspace = nil }
            if chat.thread == nil, !openFixtureThread {
                let current = chat
                Task { await current.returnToLastChat() }
            } else { chat.reconnect() }
        }
        .onChange(of: projects.map { $0.projectUid }) { _, _ in
            if !openFixtureThread, preview == nil, chat.thread == nil {
                let current = chat
                Task { await current.returnToLastChat() }
            }
        }
        .onChange(of: chat.locked) { _, locked in
            if locked { newChat(chat.node, nil) }
        }
    }

    var body: some View {
        connectedNavigation
        .onChange(of: chat.incomingProjectSetup) { _, _ in
            presentIncomingProjectSetupIfReady()
        }
        .onChange(of: chat.incomingSharedFolders) { _, _ in
            presentIncomingSharedFoldersIfReady()
        }
        .onChange(of: chat.busy) { _, busy in
            if !busy {
                presentIncomingProjectSetupIfReady()
                presentIncomingSharedFoldersIfReady()
            }
        }
        .task {
            guard !fixtureLoaded else { return }
            fixtureLoaded = true
            if let preview, preview.screen == .chat {
                chat.thread = preview.chatThread
                chat.projectID = preview.chatThread.projectId
                chat.messages = preview.chatMessages
            } else if openFixtureThread, let item = try? await coordinator.listChatThreads(on: chat.node).first {
                await chat.open(item)
            } else if preview == nil {
                await chat.returnToLastChat()
            }
        }
        .onDisappear { if preview == nil { chat.save() } }
    }

    private var threadTitle: String {
        if let title = chat.thread?.title, !title.isEmpty, title != "New chat" { return title }
        if let job = chat.workspace?.jobs.first { return job.goal }
        return chat.polish ? "Nowa rozmowa" : "New chat"
    }

    @ToolbarContentBuilder private var navigation: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button { editing = false; browsingProjects = false; showingThreads = true } label: {
                Label(chat.polish ? "Rozmowy" : "Chats", systemImage: "sidebar.left")
            }
            .accessibilityIdentifier("Threads")
                .disabled(chat.authorizing || chat.loading || (chat.live != nil && chat.live?.id == nil) || !chat.canChat)
        }
        ToolbarItem(placement: .principal) {
            Button {
                editing = false
                browsingProjects = true
                showingThreads = true
            } label: {
                VStack(spacing: 1) {
                    HStack(spacing: 4) {
                        Text(threadTitle).font(.subheadline.weight(.semibold))
                        Image(systemName: "chevron.down").font(.caption2.bold())
                    }.foregroundStyle(NestraTheme.ink)
                    Text("\(name(chat.projectID)) · \(chat.node.displayName)")
                        .font(.caption).foregroundStyle(NestraTheme.muted)
                }
                .lineLimit(1).minimumScaleFactor(0.9).frame(maxWidth: 160)
            }
            .accessibilityLabel("\(chat.polish ? "Projekt" : "Project"), \(name(chat.projectID)), \(chat.node.displayName), \(threadTitle)")
            .accessibilityIdentifier("conversation-project")
            .disabled(chat.authorizing || chat.loading || (chat.live != nil && chat.live?.id == nil))
        }
        ToolbarItemGroup(placement: .topBarTrailing) {
            Button(chat.polish ? "Zadania" : "Tasks") {
                editing = false
                if chat.projectID != nil && chat.supportsWorkspace && chat.canChat {
                    showingWork = true
                } else { path.append(Workspace.work) }
            }.disabled(chat.authorizing).accessibilityIdentifier("Work")
            ClusterButton(coordinator: coordinator)
        }
    }

    @ViewBuilder private var attention: some View {
        if let status = chat.status, !status.online, !status.unauthorized, status.errorMessage != nil {
            Button {
                let current = chat
                Task {
                    await coordinator.refreshNode(current.pairing)
                }
            } label: {
                Label("\(chat.node.displayName) · \(chat.polish ? "Połącz ponownie" : "Offline · Reconnect")",
                      systemImage: "wifi.slash")
                    .font(.footnote.weight(.semibold)).frame(maxWidth: .infinity, minHeight: 44)
                    .foregroundStyle(NestraTheme.amber)
            }
        } else if chat.canChat, chat.thread == nil, chat.projectID == nil,
                  let decision = coordinator.inboxItems.first(where: { $0.node == chat.pairing && $0.deliveryState == .open }) {
            NavigationLink(value: decision) {
                strip(chat.polish ? "Czeka na Ciebie" : "Resolve decision", decision.item.openQuestion.prompt, decision.node.displayName, decision: true)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Resolve decision")
            .accessibilityValue(decision.item.openQuestion.prompt)
        }
    }

    private func strip(_ title: String, _ subtitle: String, _ host: String, decision: Bool) -> some View {
        HStack(spacing: 12) {
            if decision {
                HStack(spacing: 2) { NestraTheme.neon; NestraTheme.astra }
                    .frame(width: 6, height: 32).clipShape(Capsule())
            } else { Image(systemName: "shippingbox").foregroundStyle(NestraTheme.emerald) }
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(title).font(.subheadline.bold())
                    Text(host).font(.caption).foregroundStyle(NestraTheme.muted)
                }
                Text(subtitle).font(.footnote).foregroundStyle(NestraTheme.muted).lineLimit(2)
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(NestraTheme.muted)
        }
        .foregroundStyle(NestraTheme.ink).multilineTextAlignment(.leading)
        .nestraCard(padding: 12, radius: 16).padding(.horizontal, 16).padding(.vertical, 6)
    }

    @ViewBuilder private var workspaceResults: some View {
        let keys = chat.linkedKeys
        let jobs = chat.workspace?.jobs ?? []
        let pl = chat.polish
        if let library = chat.workspace?.library, !library.summary.isEmpty || library.conflicts > 0 {
            VStack(alignment: .leading, spacing: 8) {
                Label(pl ? "Propozycja usprawnienia" : "Suggested improvement", systemImage: "wrench.and.screwdriver")
                    .font(.headline)
                if !library.summary.isEmpty { Text(library.summary) }
                if library.conflicts > 0 {
                    Text(pl ? "Rozbieżne wersje w bibliotece Git · \(library.conflicts)" : "Git library conflicts · \(library.conflicts)")
                }
                Text(pl ? "Wybierz miejsce zapisu w panelu Tasks & tools na Macu. Niczego jeszcze nie wysłano."
                        : "Choose storage in Tasks & tools on your Mac. Nothing has been sent.")
                    .foregroundStyle(.secondary).font(.footnote)
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
        if let message = chat.workError {
            MessageFailureBanner(message: message)
            Button(pl ? "Odśwież zadania" : "Reload work") { chat.refreshToken = UUID() }
        }
        if let question = coordinator.inboxItems.first(where: {
            $0.node == chat.pairing && keys.contains($0.item.runKey) && $0.deliveryState == .open
        }) {
            NavigationLink(value: question) {
                strip(pl ? "Potrzebna decyzja" : "Resolve decision", question.item.openQuestion.prompt,
                      chat.node.displayName, decision: true)
            }.buttonStyle(.plain)
        }
        if jobs.count > 1 {
            DisclosureGroup(pl ? "Poprzednie plany (\(jobs.count - 1))" : "Earlier plans (\(jobs.count - 1))") {
                ForEach(jobs.dropFirst()) { job in jobResult(job) }
            }
        }
        if let job = jobs.first { jobResult(job) }
        ForEach(keys.filter { key in
            !jobs.contains(where: { $0.runKey == key }) &&
            !chat.messages.contains(where: { $0.planCard?.approvedRunKey == key })
        }, id: \.self) { key in
            missionResult(key, polish: pl)
        }
    }

    private func jobResult(_ job: WorkspaceJob) -> some View {
        let pl = usePolish(job.goal)
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                if job.isBusy { ProgressView().controlSize(.small) }
                Label("Plan · \(job.stageLabel(pl))", systemImage: "list.bullet.indent")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(NestraTheme.cyan)
                Spacer()
                Text(chat.node.displayName).font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            Text(job.goal).font(.headline)
            if !job.summary.isEmpty && job.stage != "declined" {
                Text(verbatim: job.summary).font(.subheadline).lineSpacing(3).fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled).accessibilityIdentifier("architect-summary")
            }
            if job.stage == "declined" {
                Text(pl ? "Plan odrzucony. Możesz opisać nowy cel w tej rozmowie." : "Plan declined. You can describe a new goal in this chat.")
                    .font(.subheadline).foregroundStyle(NestraTheme.muted)
            } else if job.stage != "approved" {
                TaskReadinessView(job: job, polish: pl) {
                    Task { _ = await chat.perform(.assess(job)) }
                }.disabled(chat.busy || chat.status?.online != true)
            }
            if !job.error.isEmpty { MessageFailureBanner(message: job.error) }
            if !job.isBusy && !job.details.isEmpty {
                Button { editing = false; inspecting = job } label: {
                    Label(job.reviewLabel(pl), systemImage: "doc.text.magnifyingglass")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .accessibilityIdentifier("architect-inspect")
            }
            if job.stage == "approved", !job.runKey.isEmpty {
                missionResult(job.runKey, polish: pl)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .nestraCard()
    }

    @ViewBuilder private func missionResult(_ key: String, polish: Bool) -> some View {
        if let item = chat.mission(key) {
            if item.run.status == "COMPLETED", !item.run.isRunning {
                ConversationDelivery(coordinator: coordinator, item: item, pl: polish)
            } else {
                NavigationLink(value: item) {
                    HStack(spacing: 12) {
                        Image(systemName: "doc.text").font(.title3).foregroundStyle(NestraTheme.cyan)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(item.missionTitle).font(.headline).lineLimit(2)
                            let ready = item.run.status == "READY"
                            Text(ready ? (polish ? "Otwórz, aby uruchomić" : "Open to start")
                                 : "\(taskStatus(item.run.status, polish: polish)) · \(item.run.milestonesDone)/\(item.run.milestonesTotal)")
                                .font(.footnote).foregroundStyle(NestraTheme.muted)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption.bold())
                    }.contentShape(Rectangle()).multilineTextAlignment(.leading).padding(.vertical, 8)
                }.buttonStyle(.plain).accessibilityIdentifier("conversation-mission")
            }
        } else {
            Button(polish ? "Odśwież, aby otworzyć zadanie" : "Refresh to open mission") {
                let node = chat.pairing
                Task { await coordinator.refreshNode(node) }
            }
        }
    }

    private func displayText(_ message: ChatMessage) -> String {
        guard message.role == .assistant, message.negotiateSummary?.vetoes.contains("stale_context") == true else {
            return message.content
        }
        switch message.content {
        case "Projekt uległ zmianie. Rozpocznij nowe negocjacje.":
            return "Projekt zmienił się w trakcie pracy. Odłożyłem nieaktualny plan. Aby zacząć od nowa, wybierz „Porównaj podejścia” pod ostatnią odpowiedzią lub napisz, co mam zaplanować."
        case "The project changed. Start a new negotiation.":
            return "The project changed while I was working. I set aside the outdated plan. Choose “Compare approaches” below the latest reply or describe what to plan next."
        default: return message.content
        }
    }

    private var transcript: some View {
        let window = ChatMessageWindow(totalCount: chat.messages.count, visibleLimit: visibleMessageLimit)
        let visibleMessages = window.slice(chat.messages)
        let polishThread = chat.thread?.language == "pl"

        return ScrollViewReader { reader in
            ScrollView {
                LazyVStack(spacing: 16) {
                    if chat.messages.isEmpty && !chat.busy && !chat.checking && chat.brief == nil &&
                        chat.workspace?.jobs.isEmpty != false && chat.linkedKeys.isEmpty &&
                        chat.workError == nil && chat.failure == nil && chat.status?.online == true {
                        StudioWelcome(chat: chat, compact: editing, preview: preview != nil) {
                            browsingProjects = false
                            showingThreads = true
                        }
                    }
                    if window.hiddenCount > 0 {
                        Button {
                            visibleMessageLimit = ChatMessageWindow.expandedLimit(
                                current: visibleMessageLimit,
                                totalCount: chat.messages.count
                            )
                        } label: {
                            Label(
                                polishThread
                                    ? "Wczytaj wcześniejsze wiadomości (\(window.hiddenCount))"
                                    : "Load earlier messages (\(window.hiddenCount))",
                                systemImage: "arrow.up.circle"
                            )
                            .font(.footnote.weight(.semibold))
                            .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(NestraSecondaryButtonStyle())
                        .accessibilityIdentifier("chat-load-earlier-button")
                    }
                    ForEach(visibleMessages) { message in
                        if message.role == .user
                            || NegotiatePresentation.shouldShowAssistantBubble(
                                content: message.content,
                                summary: message.negotiateSummary,
                                draftFailed: message.draftFailed
                            ) {
                            ChatBubble(content: displayText(message), user: message.role == .user,
                                       tag: message.context?.title, polish: chat.polish)
                                .equatable()
                        }
                        if message.role == .assistant {
                            turnDetails(message.negotiateSummary, message.draftFailed)
                            if let setup = message.projectSetup {
                                projectSetupCard(setup, message: message)
                            }
                            if let shared = message.sharedFolders {
                                sharedFoldersCard(shared, message: message)
                            }
                            if let control = message.climbControl {
                                let polishControl = HillClimbPresentation.preferPolish(
                                    threadLanguage: chat.thread?.language,
                                    text: message.content
                                )
                                ClimbControlChatCard(
                                    coordinator: coordinator,
                                    node: chat.node,
                                    control: control,
                                    polish: polishControl,
                                    disabled: chat.busy || !chat.canChat || preview != nil
                                )
                            }
                            if let card = message.planCard {
                                planCard(card)
                            } else if message.id == chat.messages.last?.id, !chat.busy, chat.canChat, preview == nil {
                                suggestions(message.suggestedActions ?? [])
                            }
                        }
                    }
                    if let live = chat.live {
                        if NegotiatePresentation.shouldShowAssistantBubble(
                            content: live.answer,
                            summary: live.summary,
                            draftFailed: live.draftFailure
                        ) {
                            ChatBubble(content: live.answer, user: false, polish: chat.polish)
                                .equatable()
                        }
                        turnDetails(live.summary, live.draftFailure)
                        TurnProgress(live: live, polish: chat.polish)
                            .id(ObjectIdentifier(live))
                    }
                    if chat.loadingThread || (chat.checking && chat.workspace == nil) { ProgressView() }
                    if let brief = chat.brief {
                        // SwiftUI can send a final field edit while removing its keyboard.
                        // A dismissed editor must never restore its draft or update a different thread.
                        let session = chat
                        ArchitectEditor(session: session, brief: Binding(get: { session.brief ?? brief }, set: {
                            guard session.brief != nil, !session.authorizing else { return }
                            session.brief = $0
                        }),
                                        projects: projects, select: targetProject,
                                        create: { openProjectSetup(on: chat.node, instruction: nil, sourceMessageID: nil) })
                            .id("brief")
                    } else {
                        workspaceResults
                    }
                    Color.clear.frame(height: 1).id("end")
                }
                .frame(maxWidth: 720).frame(maxWidth: .infinity)
                .padding(.horizontal, 16).padding(.top, 12)
            }
            .scrollDismissesKeyboard(.interactively)
            .refreshable {
                guard preview == nil, !chat.busy else { return }
                if let thread = chat.thread { await chat.open(thread) }
                await coordinator.refreshAndNotify()
            }
            .onChange(of: chat.thread?.id) { _, _ in
                visibleMessageLimit = ChatMessageWindow.defaultPageSize
            }
            .onChange(of: chat.brief != nil) { _, open in
                if open { reader.scrollTo("brief", anchor: .top) }
            }
            .onChange(of: chat.workspace?.jobs.map { $0.stage }) { _, stages in
                if chat.brief == nil, stages?.isEmpty == false { reader.scrollTo("end", anchor: .bottom) }
            }
            .onChange(of: editing) { _, focused in
                if focused { reader.scrollTo("end", anchor: .bottom) }
            }
            .onChange(of: chat.messages.last?.id) { _, _ in reader.scrollTo("end", anchor: .bottom) }
            .onChange(of: chat.live?.summary) { _, _ in reader.scrollTo("end", anchor: .bottom) }
            .onChange(of: chat.live?.draftFailure) { _, _ in reader.scrollTo("end", anchor: .bottom) }
            .onChange(of: chat.live?.answer) { _, _ in reader.scrollTo("end", anchor: .bottom) }
        }
    }

    @ViewBuilder private func suggestions(_ actions: [SuggestedAction]) -> some View {
        let polish = chat.thread?.language == "pl"
        ForEach(actions) { action in
            if let title = NegotiatePresentation.safeActionLabel(for: action, polish: polish) {
                if action.kind == "resume_negotiate" {
                    Button {
                        editing = false
                        chat.send(action: action, label: title)
                    } label: {
                        Label(title, systemImage: "arrow.clockwise")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                } else {
                    let dual = action.kind == "negotiate_and_plan"
                    Button {
                        editing = false
                        if chat.projectID == nil {
                            chooseProject(for: action)
                        } else {
                            chat.send(action: action, label: title)
                        }
                    } label: {
                        Label(chat.projectID == nil && actions.count == 1 && !dual
                              ? (polish ? "Wybierz projekt" : "Choose project") : title,
                              systemImage: dual ? "bubble.left.and.bubble.right" : "doc.badge.plus")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraSecondaryButtonStyle())
                }
            }
        }
    }

    @ViewBuilder private func turnDetails(_ summary: NegotiateSummary?, _ failure: DraftFailureInfo?) -> some View {
        let polish = chat.thread?.language == "pl"
        if let summary, NegotiatePresentation.isRevisionPause(summary) {
            Label(NegotiatePresentation.headerTitle(for: summary, polish: polish), systemImage: "pause.circle")
                .font(.footnote.weight(.medium)).foregroundStyle(NestraTheme.muted)
        } else if let summary, !summary.vetoes.contains("stale_context") {
            NegotiateSummaryCard(summary: summary, polish: polish)
        }
        if NegotiatePresentation.shouldShowDraftFailureBanner(summary: summary, draftFailed: failure), let failure {
            MessageFailureBanner(message: NegotiatePresentation.safeDraftFailureMessage(failure, polish: polish))
                .accessibilityIdentifier("draft-failure-banner")
        }
    }

    private func matchingDraft(_ card: ChatPlanCard) -> PlanDraft? {
        guard (card.nodeId ?? chat.node.id) == chat.node.id else { return nil }
        return coordinator.drafts(for: chat.node.id, projectId: card.projectId)
            .first { $0.draftId == card.draftId && $0.planSha256 == card.planSha256 }
    }

    @ViewBuilder private func planCard(_ card: ChatPlanCard) -> some View {
        let draft = matchingDraft(card)
        let phase = draft.map { coordinator.lifecyclePhase(for: $0) }
        let explicitKey = card.approvedRunKey.flatMap { $0.isEmpty ? nil : $0 }
        let polish = HillClimbPresentation.preferPolish(threadLanguage: chat.thread?.language, text: card.goal)
        if let key = explicitKey ?? phase?.runKey {
            let nodeID = card.nodeId ?? chat.node.id
            if let item = coordinator.federatedRun(nodeId: nodeID, runKey: key) {
                if card.isHillClimb {
                    InlineLiveClimbCard(
                        coordinator: coordinator,
                        item: item,
                        objectiveHint: card.climb,
                        polish: polish,
                        highlightTrial: nil,
                        highlightAuthor: nil,
                        disabled: chat.busy || !chat.canChat || preview != nil
                    )
                } else if item.node == chat.pairing, item.run.status == "COMPLETED", !item.run.isRunning {
                    ConversationDelivery(coordinator: coordinator, item: item, pl: polish)
                } else {
                    missionCard(item, draft: draft, phase: phase)
                }
            } else {
                Label(
                    card.isHillClimb && polish
                        ? "Zatwierdzono. Odśwież, aby znaleźć tę misję na Macu."
                        : "Approved. Refresh to find this mission on your Mac.",
                    systemImage: "arrow.clockwise"
                )
                .font(.footnote).nestraCard()
            }
        } else if let climb = card.climb {
            HillClimbDraftCard(
                card: card,
                climb: climb,
                projectName: chat.projectID != card.projectId ? name(card.projectId) : nil,
                polish: polish,
                hostUnsupported: coordinator.nodeStatuses[chat.node.id]?.supportsHillClimb == false,
                disabled: chat.busy || !chat.canChat || preview != nil,
                onReview: { review(card) },
                onRevise: {
                    chat.intent = "revise_plan"
                    chat.projectID = card.projectId
                    chat.context = TurnContext(title: card.goal)
                    editing = true
                }
            )
        } else {
            draftCard(card)
        }
    }

    private func missionCard(_ item: FederatedRunItem, draft: PlanDraft?, phase: DraftLifecyclePhase?) -> some View {
        let run = item.run
        let online = coordinator.nodeStatuses[item.node.id]?.online == true
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                StatusPill(status: online ? run.status : "OFFLINE")
                Spacer()
                Text(item.node.displayName).font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            Text(run.goal).font(.title3.bold())
            ProgressView(value: run.progressFraction) {
                Text("\(run.milestonesDone) / \(run.milestonesTotal) milestones").font(.footnote)
            }
            if run.status == "WAITING_FOR_OWNER" {
                Label("Seam · Decision needed", systemImage: "person.crop.circle.badge.questionmark")
                    .font(.footnote.bold()).foregroundStyle(NestraTheme.amber)
            }
            if let draft, case .approvedReady(let key) = phase, key == run.runKey {
                let retryBlocked = draft.executionGate == "manual_review_required" && !draft.reviewedOnMac
                if retryBlocked {
                    MessageFailureBanner(message: "Review and approve custom verification checks on your Mac first.")
                }
                Button { retryStart(draft, item: item) } label: {
                    Label("Retry Start", systemImage: "play.fill").frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle(tint: NestraTheme.amber))
                .disabled(!online || !item.node.hasScope("decide") || retryBlocked)
            }
            NavigationLink(value: item) {
                Label("Open Mission", systemImage: "arrow.up.right.square").frame(maxWidth: .infinity)
            }.buttonStyle(NestraSecondaryButtonStyle())
        }.nestraCard().disabled(chat.busy || !chat.canChat || preview != nil)
    }

    private func retryStart(_ draft: PlanDraft, item: FederatedRunItem) {
        let session = chat
        let retryBlocked = draft.executionGate == "manual_review_required" && !draft.reviewedOnMac
        guard !session.busy, session.canChat, !retryBlocked,
              case .approvedReady(let key) = coordinator.lifecyclePhase(for: draft), key == item.run.runKey,
              draft.nodeId == item.node.id else { return }
        session.loading = true
        session.failure = nil
        Task {
            defer { session.loading = false }
            do {
                _ = try await coordinator.retryStartApprovedDraft(node: item.node, draft: draft)
            } catch { session.failure = mobileMessage(error) }
        }
    }

    private func draftCard(_ card: ChatPlanCard) -> some View {
        let gate = card.executionGate ?? "manual_review_required"
        let polish = chat.thread?.language == "pl"
        let count = card.milestoneCount
        let steps = polish ? "Liczba etapów: \(count)" : (count == 1 ? "1 milestone" : "\(count) milestones")
        let status = polish ? (gate == "ready" ? "Gotowy" : "Do sprawdzenia")
            : gate.replacingOccurrences(of: "_", with: " ").capitalized
        return VStack(alignment: .leading, spacing: 12) {
            Label(polish ? "Szkic planu" : "Plan draft", systemImage: "doc.text").font(.subheadline.bold()).foregroundStyle(NestraTheme.muted)
            if chat.projectID != card.projectId {
                Text(name(card.projectId)).font(.subheadline.weight(.medium))
            }
            Text(card.goal).font(.title3.bold())
            HStack {
                Text(steps)
                Text(status)
                    .padding(.horizontal, 10).padding(.vertical, 6)
                    .foregroundStyle(gate == "ready" ? NestraTheme.emerald : NestraTheme.amber)
                    .background(NestraTheme.secondarySurface, in: Capsule())
            }.font(.footnote.weight(.medium))
            if gate != "ready", let reason = card.executionGateReason {
                Text(reason).font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            Button { review(card) } label: {
                Label(polish ? "Sprawdź i uruchom" : "Review & Launch", systemImage: "doc.text.magnifyingglass").frame(maxWidth: .infinity)
            }.buttonStyle(NestraPrimaryButtonStyle())
            Button(polish ? "Popraw w czacie" : "Revise in chat") {
                chat.intent = "revise_plan"
                chat.projectID = card.projectId
                chat.context = TurnContext(title: card.goal)
                editing = true
            }.frame(maxWidth: .infinity, minHeight: 44)
        }
        .nestraCard().disabled(chat.busy || !chat.canChat || preview != nil)
    }

    private func review(_ card: ChatPlanCard) {
        let session = chat
        editing = false
        session.loading = true
        session.failure = nil
        Task {
            defer { session.loading = false }
            await coordinator.refreshDrafts(for: session.node)
            guard chat === session, path.isEmpty else { return }
            guard !coordinator.unavailableDraftNodes.contains(session.node.id),
                  let draft = matchingDraft(card) else {
                session.failure = "This plan couldn’t be verified. Check Plan Drafts in Work."
                return
            }
            reviewing = draft
        }
    }

    private func refreshAfterReview() {
        let session = chat
        guard let thread = session.thread, session.canChat else { return }
        Task {
            await session.open(thread)
            await coordinator.refreshNode(session.node)
        }
    }

    private var threadPicker: some View {
        ThreadBrowser(session: chat, preview: preview, projects: $browsingProjects,
                      choose: { host, project in
            showingThreads = false
            if let project { chooseDestination(host, project) }
            else { newChat(host, nil) }
        }, create: { host in
            setupHost = host
            showingThreads = false
        }, openTask: { item in
            guard item.node == chat.pairing, chat.status?.online == true,
                  chat.status?.unauthorized == false, chat.mission(item.run.runKey) == item else { return }
            showingThreads = false
            path.append(item)
        }) { item in
            let node = chat.pairing
            guard let item else {
                newChat(node, chat.projectID)
                return
            }
            showingThreads = false
            if chat.thread?.id != item.id {
                newChat(node, item.projectId, opening: item)
            }
            let session = chat
            Task { await session.open(item) }
        }
    }

    private func chooseDestination(_ host: PairedNodeConfig, _ projectID: String) {
        // A project chosen after typing a first prompt should not erase it or ship it to another Mac.
        if chat.thread == nil, chat.pairing == host, chat.projectID == nil, chat.context == nil,
           !chat.input.isEmpty || chat.brief != nil {
            chat.moveFirstPrompt(to: projectID)
            chat.failure = nil
        } else {
            newChat(host, projectID)
        }
    }

    private func newChat(_ node: PairedNodeConfig, _ projectID: String?, opening: ChatThread? = nil) {
        chat.save()
        if chat.canChat, let thread = chat.thread {
            chat.suspend()
            if chat.needsLiveSession {
                parked[ThreadKey(host: chat.pairing, id: thread.id)] = chat
            }
        } else {
            chat.invalidate()
        }
        visibleMessageLimit = ChatMessageWindow.defaultPageSize
        reviewing = nil
        inspecting = nil
        showingWork = false
        showingThreads = false
        choosingTarget = false
        targetAction = nil
        projectSetupRequest = nil
        sharedFoldersRequest = nil
        if let opening, let saved = parked.removeValue(forKey: ThreadKey(host: node, id: opening.id)),
           saved.canChat, opening.projectUid == saved.thread?.projectUid {
            chat = saved
        } else {
            chat = AgentThread(coordinator, node: node, projectID: projectID)
            chat.thread = opening
            if opening == nil { chat.restore() }
        }
    }

    private func compose() {
        editing = false
        guard chat.canSend else { return }
        guard chat.suggestedMode == .architect else { chat.send(); return }
        let pl = usePolish(chat.input)
        guard chat.context == nil else {
            chat.failure = pl ? "Wklej treść pomysłu do celu i usuń załącznik."
                              : "Paste the idea into your goal and remove the attachment first."
            return
        }
        chat.failure = nil
        chat.brief = ArchitectBrief(goal: chat.input, projectUID: chat.bound?.projectUid)
    }

    private func targetProject(_ project: RegisteredProject) {
        let brief = chat.brief
        newChat(chat.pairing, project.id)
        chat.brief = brief
        chat.brief?.projectUID = project.projectUid
        chat.text = brief?.goal ?? ""
    }

    private func sharedFoldersCard(_ instruction: SharedFoldersInstruction, message: ChatMessage) -> some View {
        let polish = SharedFoldersPresentation.preferPolish(
            threadLanguage: chat.thread?.language,
            messageContent: message.content
        )
        let receipt = chat.folderReceipts[message.id]
        let next = receipt == nil ? instruction : SharedFoldersInstruction(action: .list)
        let title = SharedFoldersPresentation.reopenButtonTitle(for: next, polish: polish)
        return VStack(alignment: .leading, spacing: 10) {
            if let receipt, chat.node.canManageSharedFolders {
                Label(receipt, systemImage: "checkmark.circle.fill")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(NestraTheme.emerald)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("shared-folders-chat-result")
            }
            Button {
                editing = false
                openSharedFolders(
                    on: chat.node,
                    instruction: next,
                    sourceMessageID: message.id,
                    messageContent: message.content
                )
            } label: {
                Label(title, systemImage: next.action == .browse ? "folder.fill" : "folder.badge.gearshape")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraSecondaryButtonStyle())
            .accessibilityIdentifier("reopen-shared-folders-button")
            .disabled(chat.busy || !chat.canChat || preview != nil)
        }
    }

    private func openSharedFolders(
        on host: PairedNodeConfig,
        instruction: SharedFoldersInstruction?,
        sourceMessageID: String?,
        messageContent: String? = nil
    ) {
        guard preview == nil, !chat.busy else { return }
        let resolvedHost = coordinator.currentNode(for: host) ?? host
        let threadLang = resolvedHost == chat.node ? chat.thread?.language : nil
        let polish = SharedFoldersPresentation.preferPolish(
            threadLanguage: threadLang,
            messageContent: messageContent
        )
        editing = false
        sharedFoldersRequest = SharedFoldersRequest(
            node: resolvedHost,
            initialInstruction: instruction,
            polish: polish,
            sourceMessageID: sourceMessageID
        )
    }

    private func presentIncomingSharedFoldersIfReady() {
        guard preview == nil,
              !chat.busy,
              chat.canChat,
              projectSetupRequest == nil,
              sharedFoldersRequest == nil,
              let incoming = chat.incomingSharedFolders else { return }
        chat.incomingSharedFolders = nil
        guard autoPresentedSharedFoldersMessageIDs.insert(incoming.messageID).inserted else { return }
        openSharedFolders(
            on: chat.node,
            instruction: incoming.instruction,
            sourceMessageID: incoming.messageID,
            messageContent: incoming.content
        )
    }

    private func projectSetupCard(_ instruction: ProjectSetupInstruction, message: ChatMessage) -> some View {
        let polish = ProjectSetupPresentation.preferPolish(
            threadLanguage: chat.thread?.language,
            messageContent: message.content
        )
        let title = ProjectSetupPresentation.reopenButtonTitle(for: instruction, polish: polish)
        return Button {
            editing = false
            openProjectSetup(
                on: chat.node,
                instruction: instruction,
                sourceMessageID: message.id,
                messageContent: message.content
            )
        } label: {
            Label(title, systemImage: "folder.badge.plus")
                .frame(maxWidth: .infinity)
        }
        .buttonStyle(NestraSecondaryButtonStyle())
        .accessibilityIdentifier("reopen-project-setup-button")
        .disabled(chat.busy || !chat.canChat || preview != nil)
    }

    private func openProjectSetup(
        on host: PairedNodeConfig,
        instruction: ProjectSetupInstruction?,
        sourceMessageID: String?,
        messageContent: String? = nil
    ) {
        guard preview == nil, !chat.busy else { return }
        let resolvedHost = coordinator.currentNode(for: host) ?? host
        let threadLang = resolvedHost == chat.node ? chat.thread?.language : nil
        let polish = ProjectSetupPresentation.preferPolish(
            threadLanguage: threadLang,
            messageContent: messageContent
        )
        editing = false
        projectSetupRequest = ProjectSetupRequest(
            node: resolvedHost,
            initialInstruction: instruction,
            polish: polish,
            sourceMessageID: sourceMessageID
        )
    }

    private func presentIncomingProjectSetupIfReady() {
        guard preview == nil,
              !chat.busy,
              chat.canChat,
              projectSetupRequest == nil,
              sharedFoldersRequest == nil,
              let incoming = chat.incomingProjectSetup else { return }
        chat.incomingProjectSetup = nil
        guard autoPresentedSetupMessageIDs.insert(incoming.messageID).inserted else { return }
        openProjectSetup(
            on: chat.node,
            instruction: incoming.instruction,
            sourceMessageID: incoming.messageID,
            messageContent: incoming.content
        )
    }

    private func completeProjectSetup(on host: PairedNodeConfig, result: ProjectSetupApplyResponse) {
        projectSetupRequest = nil
        guard let currentHost = coordinator.currentNode(for: host),
              coordinator.nodeStatuses[currentHost.id]?.unauthorized != true,
              currentHost.hasScope("chat"),
              !chat.busy else { return }
        editing = false
        let brief = chat.brief
        newChat(currentHost, result.project.id)
        if let brief {
            chat.brief = brief
            chat.brief?.projectUID = result.project.projectUid
            chat.text = brief.goal
        }
    }

    private func chooseProject(for action: SuggestedAction?) {
        guard !projects.isEmpty else {
            chat.failure = chat.thread?.language == "pl"
                ? "Dodaj projekt na Macu, aby przygotować plan."
                : "Add a project on your Mac to draft a plan."
            return
        }
        targetAction = action
        choosingTarget = true
    }

    private func draftPlan(_ id: String) {
        chat.projectID = id
        chat.intent = "draft_plan"
        if chat.input.isEmpty {
            chat.text = "Draft a plan"
            if chat.messages.isEmpty && chat.context == nil {
                chat.text += " for "
                chat.intent = nil
                editing = true
                return
            }
        }
        editing = false
        chat.send()
    }

    private func select(_ node: PairedNodeConfig, _ project: RegisteredProject, _ context: TurnContext, explore: Bool) {
        guard preview == nil else { return }
        if explore || chat.node != node || chat.projectID != project.id {
            let draft = chat.text
            newChat(node, project.id)
            if !explore { chat.text = draft }
        }
        chat.context = context
        path = NavigationPath()
        if explore {
            chat.text = context.ideaIds?.count == 1 ? "Explore this idea." : "Explore these ideas together."
            chat.send()
        } else { editing = true }
    }
}

private extension WorkspaceJob {
    func stageLabel(_ pl: Bool) -> String {
        switch stage {
        case "planning": pl ? "Planowanie" : "Planning"
        case "draft": pl ? "Szkic" : "Draft"
        case "assessing": pl ? "Ocena gotowości" : "Checking readiness"
        case "reviewing": pl ? "Recenzja i eksperymenty" : "Review & experiments"
        case "reviewed": pl ? "Po recenzji" : "Reviewed"
        case "approving": pl ? "Zatwierdzanie" : "Approving"
        case "approved": pl ? "Zatwierdzono" : "Approved"
        case "declined": pl ? "Odrzucono" : "Declined"
        case "failed": pl ? "Niepowodzenie" : "Failed"
        case "interrupted": pl ? "Przerwano" : "Interrupted"
        default: stage
        }
    }

    func reviewLabel(_ pl: Bool) -> String {
        switch stage {
        case "draft": pl ? "Sprawdź eksperymenty" : "Inspect experiments"
        case "reviewed": pl ? "Sprawdź plan i zdecyduj" : "Review plan & decide"
        default: pl ? "Pokaż szczegóły" : "Show details"
        }
    }
}

private struct ArchitectEditor: View {
    let session: AgentThread
    @Binding var brief: ArchitectBrief
    let projects: [RegisteredProject]
    let select: (RegisteredProject) -> Void
    let create: () -> Void
    private var pl: Bool { usePolish(brief.goal) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("ARCHITECT").font(.footnote.bold()).foregroundStyle(NestraTheme.cyan)
                Spacer()
                Button(pl ? "Wróć do czatu" : "Back to chat") {
                    session.text = brief.goal
                    session.brief = nil
                    session.mode = .auto
                }
            }
            Text(pl ? "Co ma powstać?" : "What should we build?").font(.title2.weight(.semibold))
            TextField(pl ? "Cel" : "Goal", text: $brief.goal, axis: .vertical)
                .textFieldStyle(.plain).nestraCard(padding: 12, radius: 12).accessibilityIdentifier("architect-goal")
            Label("\(session.bound?.name ?? "General") · \(session.pairing.displayName)", systemImage: "desktopcomputer")
                .font(.subheadline.weight(.medium))
            if !session.workspaceAccess {
                MessageFailureBanner(message: pl ? "Mac musi zezwolić na odczyt kodu i decyzje."
                                                 : "Ask the Mac owner for code and decision access.")
            } else if session.bound == nil || (session.thread != nil && session.thread?.projectId == nil) {
                Text(pl ? "Otwórz nową rozmowę w projekcie." : "Choose a project for a new conversation.")
                ForEach(projects) { project in
                    Button(project.name) { select(project) }.frame(minHeight: 44)
                }
                Button(pl ? "Nowy projekt…" : "New Project…", action: create)
            } else if brief.projectUID == nil || session.bound?.projectUid != brief.projectUID ||
                        (session.thread != nil && session.thread?.projectUid != brief.projectUID) {
                MessageFailureBanner(message: pl ? "Projekt się zmienił. Wybierz go ponownie."
                                                 : "Project changed. Choose it again before planning.")
                ForEach(projects) { project in
                    Button(project.name) { select(project) }.frame(minHeight: 44)
                }
            } else {
                Text(pl ? "Dozwolone pliki i katalogi" : "Allowed files & folders").font(.headline)
                TextField("Sources", text: $brief.scope, axis: .vertical).lineLimit(1...6)
                    .textFieldStyle(.plain).font(.system(.subheadline, design: .monospaced))
                    .nestraCard(padding: 12, radius: 12).autocorrectionDisabled().textInputAutocapitalization(.never)
                    .accessibilityIdentifier("architect-scope")
                Text(pl ? "Po jednej ścieżce względem projektu w wierszu, bez symboli wieloznacznych."
                        : "One project-relative path per line. No wildcards.")
                    .font(.footnote).foregroundStyle(NestraTheme.muted)
                limits.font(.subheadline).nestraCard(padding: 12, radius: 14)
                Text(pl ? "Planowanie wymaga do 5 wywołań modeli. Eksperymenty i wykonanie wymagają osobnych zgód."
                        : "Planning uses up to 5 model calls. Experiments and execution need separate approval.")
                    .font(.subheadline)
                if !brief.valid && !brief.paths.isEmpty {
                    MessageFailureBanner(message: pl ? "Sprawdź cel i ścieżki projektu." : "Check the goal and project paths.")
                }
                if let error = session.workError { MessageFailureBanner(message: error).accessibilityElement(children: .combine).accessibilityIdentifier("architect-error") }
                Button {
                    let request = OwnerRequest.plan(brief)
                    Task { _ = await session.perform(request) }
                } label: {
                    Label(OwnerRequest.plan(brief).title(pl), systemImage: "list.bullet.rectangle").frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle())
                .accessibilityIdentifier("architect-plan")
                .disabled(!brief.valid || session.busy || session.status?.online != true || !session.supportsWorkspace)
                if session.authorizing { ProgressView() }
            }
        }
        .disabled(session.authorizing).padding(.vertical, 12)
    }

    private var limits: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(pl ? "Limity wykonania" : "Execution limits").font(.headline)
            Stepper("\(pl ? "Łącznie" : "Total") · \(brief.wallMinutes) min", value: $brief.wallMinutes, in: 15...1440, step: 15)
            Stepper("\(pl ? "Sesje" : "Sessions") · \(brief.sessions)", value: $brief.sessions, in: 1...100)
            Stepper("\(pl ? "Na sesję" : "Per session") · \(brief.sessionMinutes) min", value: $brief.sessionMinutes, in: 1...60)
            Stepper("\(pl ? "Ponowienia" : "Retries") · \(brief.retries)", value: $brief.retries, in: 1...10)
        }.monospacedDigit()
    }
}

private struct ArchitectReview: View {
    let session: AgentThread
    let job: WorkspaceJob
    @Environment(\.dismiss) private var dismiss
    private var pl: Bool { usePolish(job.goal) }
    private var current: Bool { session.workspace?.jobs.contains(where: job.matchesDecision) == true && session.workspaceAccess }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Label("\(session.bound?.name ?? "") · \(session.pairing.displayName)", systemImage: "desktopcomputer")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(NestraTheme.neon)
                    Text(job.goal).font(.title2.weight(.semibold))
                    Text(pl ? "Zakres, limity i polecenia" : "Scope, limits & commands").font(.headline)
                    ArchitectTermsView(job: job, polish: pl)
                        .padding(12)
                        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12))
                    Text(verbatim: job.summary).font(.subheadline).lineSpacing(3)
                        .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    Divider()
                    if let error = session.workError { MessageFailureBanner(message: error).accessibilityElement(children: .combine).accessibilityIdentifier("architect-error") }
                    if !current {
                        MessageFailureBanner(message: pl ? "Plan się zmienił. Otwórz go ponownie." : "Plan changed. Reopen to review.")
                    } else if job.stage == "draft" || job.stage == "reviewed" {
                        actions
                    }
                    if session.authorizing { ProgressView() }
                }.padding(20)
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle(job.stageLabel(pl)).navigationBarTitleDisplayMode(.inline)
            .toolbar { Button(pl ? "Gotowe" : "Done") { dismiss() }.disabled(session.authorizing) }
        }.interactiveDismissDisabled(session.authorizing)
    }

    @ViewBuilder private var actions: some View {
        let review = job.stage == "draft"
        if job.macOnly {
            MessageFailureBanner(message: pl ? "Wymagane potwierdzenie na Macu." : "Continue on the Mac to authorize this plan.")
        } else {
            Text(review
                 ? (pl ? "Mac uruchomi pokazane eksperymenty i wykona do 4 wywołań modeli. Plan pozostanie niezatwierdzony."
                       : "The Mac will run the listed experiments and make up to 4 model calls. The plan stays unapproved.")
                 : (pl ? "Zgoda dotyczy tej wersji, zakresu i limitów. Start wymaga osobnego potwierdzenia."
                       : "Approval covers this revision, scope and budget. Starting work requires a separate confirmation."))
            decision(review ? .review(job) : .approve(job))
                .buttonStyle(NestraPrimaryButtonStyle())
        }
        decision(.decline(job)).foregroundStyle(NestraTheme.rose)
    }

    private func decision(_ request: OwnerRequest) -> some View {
        let perform = { () -> Void in
            Task { if await session.perform(request) { dismiss() } }
        }
        return Group {
            if case .decline = request {
                Button(action: perform) {
                    Label(request.title(pl), systemImage: "xmark").frame(maxWidth: .infinity, minHeight: 44)
                }
            } else {
                PlanConsentButton(target: "\(session.pairing.displayName) · \(job.goal.prefix(120)) · \(job.sha256.prefix(10))",
                                  polish: pl, review: job.stage == "draft", perform: perform) {
                    Label(request.title(pl), systemImage: "checkmark.shield").frame(maxWidth: .infinity, minHeight: 44)
                }
            }
        }
        .disabled(session.busy || !current || session.status?.online != true || job.sha256.isEmpty || !session.supportsWorkspace)
        .accessibilityIdentifier("architect-\(request.action)")
    }
}

private func taskStatus(_ status: String, polish: Bool) -> String {
    switch status {
    case "COMPLETED": polish ? "Gotowe" : "Completed"
    case "READY": polish ? "Do uruchomienia" : "Ready to start"
    case "RUNNING": polish ? "W toku" : "Running"
    case "PAUSED": polish ? "Wstrzymano" : "Paused"
    case "BLOCKED": polish ? "Wymaga uwagi" : "Needs attention"
    case "WAITING_FOR_OWNER": polish ? "Czeka na Ciebie" : "Waiting for you"
    case "OBSERVING": polish ? "Podgląd" : "Following"
    default: status.replacingOccurrences(of: "_", with: " ").capitalized
    }
}

private struct StudioTaskRow: View {
    let item: FederatedRunItem
    let pl: Bool

    var body: some View {
        let run = item.run
        let done = run.status == "COMPLETED"
        let needsOwner = ["WAITING_FOR_OWNER", "BLOCKED"].contains(run.status)
        let color = done ? NestraTheme.emerald : (needsOwner ? NestraTheme.amber : NestraTheme.neon)
        HStack(spacing: 12) {
            Image(systemName: done ? "checkmark" : (needsOwner ? "hand.raised" : "checklist"))
                .font(.subheadline.weight(.semibold)).foregroundStyle(color)
                .frame(width: 34, height: 34).background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 10))
            VStack(alignment: .leading, spacing: 5) {
                Text(item.missionTitle).font(.callout.weight(.medium)).foregroundStyle(NestraTheme.ink).lineLimit(2)
                Text(taskStatus(run.status, polish: pl)).font(.footnote).foregroundStyle(NestraTheme.muted)
                if run.hasLiveActivity && run.milestonesTotal > 0 {
                    ProgressView(value: Double(run.milestonesDone), total: Double(run.milestonesTotal))
                        .tint(color).accessibilityLabel(pl ? "Postęp" : "Progress")
                }
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(NestraTheme.muted)
        }.multilineTextAlignment(.leading).frame(minHeight: 44).padding(.vertical, 8).contentShape(Rectangle())
    }
}

private struct LinkedWorkSheet: View {
    let session: AgentThread
    let open: (FederatedRunItem?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var linking: WorkspaceRun?
    private var pl: Bool { session.polish }

    var body: some View {
        NavigationStack {
            List {
                Section("\(session.bound?.name ?? "") · \(session.node.displayName)") {
                    if !session.workspaceAccess {
                        Text(pl ? "Brak uprawnień do kodu lub decyzji." : "Code and decision access required to link tasks.")
                    } else if let error = session.workError {
                        MessageFailureBanner(message: error)
                        Button(pl ? "Odśwież" : "Refresh") {
                            session.workError = nil
                            session.refreshToken = UUID()
                        }
                    } else if session.status?.online != true {
                        Label(pl ? "Mac jest offline" : "Mac offline", systemImage: "wifi.slash")
                    } else if session.thread == nil {
                        Button(pl ? "Utwórz rozmowę, aby powiązać zadania" : "Create conversation to link tasks") {
                            Task { await session.createWorkThread() }
                        }.disabled(session.busy || session.bound == nil)
                    } else if session.checking || session.authorizing {
                        ProgressView()
                    } else if session.linkedKeys.isEmpty {
                        Text(pl ? "Brak powiązanych zadań." : "No tasks linked yet.")
                    }
                    ForEach(session.linkedKeys, id: \.self) { key in
                        if let item = session.mission(key) {
                            Button { open(item) } label: {
                                StudioTaskRow(item: item, pl: pl)
                            }.accessibilityIdentifier("work-linked-item")
                        } else {
                            Button(pl ? "Odśwież zadanie" : "Refresh mission") {
                                Task { await session.coordinator.refreshNode(session.pairing) }
                            }
                        }
                    }
                }.listRowBackground(NestraTheme.surface)
                if let workspace = session.workspace, session.workspaceAccess {
                    let others = workspace.runs.filter { !$0.linked }
                    if !others.isEmpty {
                        Section(pl ? "Dodaj do rozmowy" : "Add to conversation") {
                            ForEach(others) { run in
                                Button { linking = run } label: {
                                    HStack {
                                        VStack(alignment: .leading, spacing: 5) {
                                            Text(run.title).foregroundStyle(NestraTheme.ink)
                                            Text(taskStatus(run.status, polish: pl)).font(.footnote).foregroundStyle(NestraTheme.muted)
                                        }
                                        Spacer()
                                        Label(pl ? "Powiąż" : "Link", systemImage: "link")
                                    }
                                }.accessibilityIdentifier("conversation-link")
                                    .disabled(session.busy || session.status?.online != true)
                            }
                        }
                    }
                }
                Button(pl ? "Zadania ze wszystkich projektów" : "Tasks across all projects") { open(nil) }
                    .listRowBackground(NestraTheme.surface)
            }
            .scrollContentBackground(.hidden).background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle(pl ? "Zadania" : "Tasks")
            .toolbar { Button(pl ? "Gotowe" : "Done") { dismiss() } }
            .refreshable {
                await session.coordinator.refreshNode(session.pairing)
                session.refreshToken = UUID()
            }
            .confirmationDialog(linking?.title ?? "", isPresented: Binding(
                get: { linking != nil }, set: { if !$0 { linking = nil } }
            ), titleVisibility: .visible, presenting: linking) { run in
                Button(pl ? "Powiąż z tą rozmową" : "Link to this conversation") {
                    Task { _ = await session.perform(.link(run)) }
                }
            } message: { _ in Text(session.node.displayName) }
        }
        .interactiveDismissDisabled(session.authorizing)
    }
}

private struct ThreadKey: Hashable {
    let host: PairedNodeConfig
    let id: String
}

private struct ThreadBrowser: View {
    let session: AgentThread
    let preview: DemoPreviewState?
    @Binding var projects: Bool
    let choose: (PairedNodeConfig, String?) -> Void
    let create: (PairedNodeConfig) -> Void
    let openTask: (FederatedRunItem) -> Void
    let select: (ChatThread?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var threads: [ChatThread]?
    @State private var failure: String?
    @State private var search = ""
    @State private var projectOnly = false

    @Environment(\.dynamicTypeSize) private var typeSize
    private var pl: Bool { session.polish }
    private var hosts: [PairedNodeConfig] { session.coordinator.nodes }
    private var query: String { search.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var newProject: String { pl ? "Nowy projekt…" : "New Project…" }
    private var general: String { pl ? "Bez projektu" : "General" }

    private func name(_ item: ChatThread) -> String {
        session.coordinator.projectsByNode[session.node.id]?.first {
            $0.id == item.projectId && (item.projectUid == nil || item.projectUid == $0.projectUid)
        }?.name ?? item.projectId ?? general
    }

    private func tint(_ project: String?) -> Color {
        guard let project else { return NestraTheme.muted }
        let colors = [NestraTheme.neon, NestraTheme.emerald, NestraTheme.astra, NestraTheme.rose]
        return colors[project.utf8.reduce(0) { ($0 * 31 + Int($1)) % colors.count }]
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if projects { projectList } else { conversationList }
                }
                .padding(.horizontal, 18)
                .padding(.top, 12)
                .padding(.bottom, 28)
                .frame(maxWidth: 720)
                .frame(maxWidth: .infinity)
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .scrollDismissesKeyboard(.interactively)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(pl ? "Gotowe" : "Done", systemImage: "xmark") { dismiss() }
                        .labelStyle(.iconOnly)
                }
                ToolbarItem(placement: .principal) {
                    Picker(pl ? "Pokaż" : "Show", selection: $projects) {
                        Text(pl ? "Rozmowy" : "Chats").tag(false)
                        Text(pl ? "Projekty" : "Projects").tag(true)
                    }
                    .pickerStyle(.segmented)
                    .frame(idealWidth: 230, maxWidth: 260)
                }
                ToolbarItem(placement: .primaryAction) {
                    if projects {
                        hostAction(adding: true).labelStyle(.iconOnly)
                    } else {
                        Button(pl ? "Nowa rozmowa" : "New chat", systemImage: "square.and.pencil") { select(nil) }
                            .labelStyle(.iconOnly)
                    }
                }
            }
            .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .always),
                        prompt: projects ? (pl ? "Projekt lub Mac" : "Project or Mac") : (pl ? "Rozmowa lub zadanie" : "Chats or tasks"))
            .onChange(of: projects) { _, _ in search = "" }
            .task(id: projects) { if !projects { await load() } }
            .refreshable {
                if projects && preview == nil { await session.coordinator.refreshAndNotify() }
                else if !projects { await load() }
            }
        }
        .presentationDragIndicator(.visible)
    }

    private func mayCreate(_ host: PairedNodeConfig) -> Bool {
        preview == nil && !session.busy && session.coordinator.nodeStatuses[host.id]?.unauthorized != true
    }

    private func availability(_ host: PairedNodeConfig) -> String? {
        guard let status = session.coordinator.nodeStatuses[host.id] else { return nil }
        if status.unauthorized { return pl ? "Brak dostępu" : "Access denied" }
        return status.online ? nil : "Offline"
    }

    private func destinationTitle(_ host: PairedNodeConfig) -> String {
        guard let state = availability(host) else { return host.displayName }
        return host.displayName + " · " + state
    }

    @ViewBuilder private func actionLabel(adding: Bool) -> some View {
        if adding {
            Label(newProject, systemImage: "plus")
        } else {
            HStack(spacing: 12) {
                Image(systemName: "bubble.left").foregroundStyle(NestraTheme.neon)
                    .frame(width: 36, height: 36)
                Text(general).font(.body.weight(.medium))
                Spacer(minLength: 4)
                if session.projectID == nil {
                    if hosts.count > 1 {
                        Text(session.node.displayName).font(.subheadline)
                            .foregroundStyle(NestraTheme.muted).lineLimit(1)
                    }
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(NestraTheme.neon)
                }
                if hosts.count > 1 {
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.caption.weight(.semibold)).foregroundStyle(NestraTheme.muted)
                }
            }
            .foregroundStyle(NestraTheme.ink)
            .padding(.horizontal, 14).padding(.vertical, 8)
            .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 18))
            .contentShape(Rectangle())
        }
    }

    @ViewBuilder private func hostAction(adding: Bool) -> some View {
        if hosts.count == 1, let host = hosts.first {
            Button { adding ? create(host) : choose(host, nil) } label: { actionLabel(adding: adding) }
                .disabled(adding && !mayCreate(host))
        } else {
            Menu {
                Section(pl ? "Wybierz Maca" : "Choose Mac") {
                    ForEach(hosts) { host in
                        let selected = !adding && session.projectID == nil && host == session.node
                        Button(destinationTitle(host), systemImage: selected ? "checkmark" : hostIcon(host)) {
                            adding ? create(host) : choose(host, nil)
                        }.disabled(adding && !mayCreate(host))
                    }
                }
            } label: {
                actionLabel(adding: adding)
            }
            .disabled(hosts.isEmpty || (adding && !hosts.contains { mayCreate($0) }))
        }
    }

    private func hostIcon(_ host: PairedNodeConfig) -> String {
        host.displayName.localizedCaseInsensitiveContains("macbook") ? "laptopcomputer" : "desktopcomputer"
    }

    private func hostHeading(_ host: PairedNodeConfig) -> some View {
        HStack(spacing: 7) {
            Image(systemName: hostIcon(host))
            Text(host.displayName).lineLimit(2)
            if let state = availability(host) {
                Text(state).foregroundStyle(NestraTheme.amber)
            }
        }
        .font(.subheadline.weight(.medium))
        .foregroundStyle(NestraTheme.muted)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private var groups: [(host: PairedNodeConfig, projects: [RegisteredProject])] {
        hosts.compactMap { host in
            let all = session.coordinator.projectsByNode[host.id] ?? []
            let matchesHost = query.isEmpty || host.displayName.localizedStandardContains(query)
            let result = all.filter { matchesHost || $0.name.localizedStandardContains(query) || $0.id.localizedStandardContains(query) }
                .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
            return matchesHost || !result.isEmpty ? (host, result) : nil
        }
    }

    @ViewBuilder private var projectList: some View {
        let found = groups
        if query.isEmpty {
            hostAction(adding: false)
                .buttonStyle(.plain)
                .accessibilityLabel(general)
                .accessibilityValue(session.projectID == nil ? session.node.displayName : "")
                .accessibilityAddTraits(session.projectID == nil ? .isSelected : [])
                .padding(.bottom, 20)
        }
        if found.isEmpty, !query.isEmpty {
            ContentUnavailableView {
                Label(pl ? "Brak wyników" : "No matches", systemImage: "magnifyingglass")
            } actions: {
                Button(pl ? "Wyczyść wyszukiwanie" : "Clear search") { search = "" }
            }
        }
        ForEach(found, id: \.host.id) { group in
            hostHeading(group.host)
                .padding(.top, group.host.id == found.first?.host.id ? 0 : 22)
                .padding(.bottom, 10)
            if group.projects.isEmpty {
                let known = session.coordinator.projectsByNode[group.host.id] != nil
                Text(known ? (pl ? "Na tym Macu nie ma projektów." : "No projects on this Mac.") :
                        (pl ? "Lista projektów jest niedostępna." : "Project list unavailable."))
                    .font(.subheadline).foregroundStyle(NestraTheme.muted).padding(.vertical, 8)
            } else {
                VStack(spacing: 0) {
                    ForEach(group.projects) { project in
                        if project.id != group.projects.first?.id { Divider().padding(.leading, 64) }
                        projectRow(project, host: group.host)
                    }
                }
                .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 18))
            }
        }
    }

    private func projectRow(_ project: RegisteredProject, host: PairedNodeConfig) -> some View {
        let active = host == session.pairing && project.id == session.projectID
        let color = tint(project.id)
        return Button { choose(host, project.id) } label: {
            HStack(spacing: 12) {
                Image(systemName: "folder.fill").font(.body).foregroundStyle(color)
                    .frame(width: 36, height: 36)
                    .background(color.opacity(0.13), in: RoundedRectangle(cornerRadius: 10))
                Text(project.name).font(.body.weight(.medium)).foregroundStyle(NestraTheme.ink)
                    .multilineTextAlignment(.leading)
                Spacer(minLength: 4)
                Image(systemName: active ? "checkmark.circle.fill" : "chevron.right")
                    .font(active ? .body : .caption.weight(.semibold))
                    .foregroundStyle(active ? NestraTheme.neon : NestraTheme.muted)
            }
            .padding(.horizontal, 14).padding(.vertical, 12).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(project.name)
        .accessibilityHint(host.displayName)
        .accessibilityAddTraits(active ? .isSelected : [])
    }

    private func matches(_ item: ChatThread) -> Bool {
        if projectOnly, let project = session.bound {
            guard item.projectId == project.id, item.projectUid == nil || item.projectUid == project.projectUid else {
                return false
            }
        }
        return query.isEmpty || [item.title, item.lastMessagePreview, name(item)].contains {
            $0.localizedStandardContains(query)
        }
    }

    private var taskMatches: [FederatedRunItem] {
        guard !query.isEmpty, !projectOnly, session.status?.online == true,
              session.status?.unauthorized == false, session.pairing.hasScope("read") else { return [] }
        return session.coordinator.runs.filter {
            $0.node == session.pairing && $0.missionTitle.localizedStandardContains(query)
        }
    }

    @ViewBuilder private var conversationList: some View {
        HStack {
            hostHeading(session.node)
            Spacer(minLength: 6)
            if let project = session.bound {
                Menu {
                    Picker(pl ? "Zakres" : "Filter", selection: $projectOnly) {
                        Text(pl ? "Wszystkie rozmowy" : "All chats").tag(false)
                        Text(project.name).tag(true)
                    }
                } label: {
                    Label(projectOnly ? project.name : (pl ? "Wszystkie" : "All"),
                          systemImage: projectOnly ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
                        .lineLimit(1).font(.subheadline.weight(.medium))
                }.frame(minHeight: 44)
            }
        }.frame(minHeight: 32)
        if let failure {
            MessageFailureBanner(message: failure)
            Button { Task { await load() } } label: {
                Text(pl ? "Spróbuj ponownie" : "Retry").frame(minHeight: 44)
            }.padding(.top, 6)
        } else if let threads {
            let results = threads.filter { matches($0) }
            let tasks = taskMatches
            if !tasks.isEmpty && !results.isEmpty {
                Text(pl ? "Rozmowy" : "Chats").font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted).padding(.top, 8)
            } else if threads.isEmpty && query.isEmpty {
                ContentUnavailableView(pl ? "Brak rozmów" : "No chats yet", systemImage: "bubble.left.and.bubble.right",
                    description: Text(pl ? "Zacznij nową rozmowę przyciskiem u góry." : "Start a conversation using the compose button above."))
            } else if results.isEmpty && tasks.isEmpty {
                ContentUnavailableView {
                    Label(pl ? "Brak wyników" : "No matches", systemImage: "magnifyingglass")
                } actions: {
                    Button(pl ? "Wyczyść filtry" : "Clear filters") { search = ""; projectOnly = false }
                }
            }
            ForEach(results) { item in
                if item.id != results.first?.id { Divider().padding(.horizontal, 3) }
                threadRow(item)
            }
            if !tasks.isEmpty {
                Text(pl ? "Zadania" : "Tasks").font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted).padding(.vertical, 10)
                ForEach(tasks) { item in
                    Button { openTask(item) } label: { StudioTaskRow(item: item, pl: pl) }
                        .buttonStyle(.plain).accessibilityIdentifier("search-task")
                    Divider()
                }
            }
        } else {
            ProgressView().frame(maxWidth: .infinity).padding()
        }
    }

    private func threadRow(_ item: ChatThread) -> some View {
        let active = item.id == session.thread?.id
        let title = item.title.isEmpty ? (pl ? "Rozmowa" : "Conversation") : item.title
        let previewText = item.lastMessagePreview.split(whereSeparator: { $0.isNewline }).joined(separator: " ")
        let summary = String(NestraMarkdownCache.shared.attributedString(for: previewText).characters)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let date = (try? Date(item.updatedAt, strategy: .iso8601.time(includingFractionalSeconds: true))) ??
            (try? Date(item.updatedAt, strategy: .iso8601))
        return Button { select(item) } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Image(systemName: item.projectId == nil ? "bubble.left" : "folder.fill")
                        .foregroundStyle(tint(item.projectId))
                    Text(name(item)).lineLimit(1)
                    if active { Image(systemName: "checkmark.circle.fill").foregroundStyle(NestraTheme.neon) }
                    Spacer(minLength: 6)
                    if let date {
                        if Calendar.current.isDateInToday(date) {
                            Text(date, style: .time)
                        } else {
                            Text(date, format: .dateTime.day().month(.abbreviated))
                        }
                    }
                }.font(.caption.weight(.medium)).foregroundStyle(NestraTheme.muted)
                    .environment(\.locale, pl ? Locale(identifier: "pl_PL") : .current)
                Text(title).font(.body.weight(.semibold)).foregroundStyle(NestraTheme.ink)
                    .lineLimit(typeSize.isAccessibilitySize ? nil : 2)
                if !summary.isEmpty && summary != title {
                    Text(summary).font(.subheadline).foregroundStyle(NestraTheme.muted)
                        .lineLimit(typeSize.isAccessibilitySize ? 3 : 1)
                }
            }.multilineTextAlignment(.leading).padding(.vertical, 13).padding(.horizontal, 12)
                .background(active ? NestraTheme.neon.opacity(0.10) : .clear, in: RoundedRectangle(cornerRadius: 15))
                .overlay(alignment: .leading) {
                    if active { Capsule().fill(NestraTheme.neon).frame(width: 3, height: 28) }
                }
                .contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityAddTraits(active ? .isSelected : [])
    }

    private func load() async {
        threads = nil
        failure = nil
        if let preview {
            threads = preview.browserThreads.isEmpty ? [session.thread].compactMap { $0 } : preview.browserThreads
            return
        }
        do {
            let result = try await session.coordinator.listChatThreads(on: session.pairing)
            guard session.canChat, !Task.isCancelled else { return }
            threads = result
        } catch {
            if !Task.isCancelled { failure = mobileMessage(error) }
        }
    }
}

private struct NegotiateSummaryCard: View {
    let summary: NegotiateSummary
    let polish: Bool
    @State private var showDiagnostics = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var tint: Color {
        switch NegotiatePresentation.tone(for: summary) {
        case .approved: NestraTheme.emerald
        case .attention: NestraTheme.amber
        case .neutral: NestraTheme.muted
        }
    }

    private var symbol: String {
        if summary.consensus.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "approved" {
            return "checkmark.seal.fill"
        }
        if summary.isResumable {
            return "arrow.clockwise.circle.fill"
        }
        return "bubble.left.and.bubble.right.fill"
    }

    var body: some View {
        let neonVerdict = NegotiatePresentation.verdictLabel(summary.neonVerdict, polish: polish)
        let astraVerdict = NegotiatePresentation.verdictLabel(summary.astraVerdict, polish: polish)
        let vetoes = summary.vetoes.compactMap { NegotiatePresentation.humanizeVeto($0, polish: polish) }
        let diagnostics = summary.diagnosticEntries
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)

        VStack(alignment: .leading, spacing: 6) {
            Label(NegotiatePresentation.headerTitle(for: summary, polish: polish), systemImage: symbol)
                .font(.footnote.bold())
                .foregroundStyle(tint)
            if neonVerdict != nil || astraVerdict != nil {
                HStack(spacing: 10) {
                    if let neonVerdict { Text("Neon · \(neonVerdict)") }
                    if let astraVerdict { Text("Astra · \(astraVerdict)") }
                }
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
            }
            ForEach(Array(vetoes.enumerated()), id: \.offset) { _, reason in
                Text(reason)
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.ink)
                    .lineLimit(3)
            }
            if let toggleTitle = NegotiatePresentation.diagnosticsToggleTitle(for: summary, polish: polish) {
                Button {
                    if reduceMotion {
                        showDiagnostics.toggle()
                    } else {
                        withAnimation(.snappy(duration: 0.2)) { showDiagnostics.toggle() }
                    }
                } label: {
                    HStack(spacing: 6) {
                        Text(toggleTitle)
                        Spacer(minLength: 0)
                        Image(systemName: showDiagnostics ? "chevron.up" : "chevron.down")
                            .font(.caption2.bold())
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                    .frame(minHeight: 32, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("negotiate-diagnostics-toggle")

                if showDiagnostics {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(diagnostics.enumerated()), id: \.offset) { _, item in
                            Text(NegotiatePresentation.diagnosticLine(item, polish: polish))
                                .font(.caption)
                                .foregroundStyle(NestraTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.top, 2)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(tint.opacity(0.10), in: shape)
        .overlay { shape.strokeBorder(tint.opacity(0.22), lineWidth: 0.5) }
    }
}

private struct TurnProgress: View {
    let live: LiveTurn
    let polish: Bool
    @State private var expanded = false

    var body: some View {
        let steps = live.progress.steps
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                ProgressView().tint(NestraTheme.cyan).controlSize(.small)
                Text(steps.last?.title ?? (polish ? "Zaczynam pracę" : "Getting started"))
                    .font(.subheadline.weight(.semibold))
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                Text(live.started, style: .timer)
                    .monospacedDigit().font(.footnote).fixedSize().foregroundStyle(NestraTheme.muted)
            }
            if let step = steps.last {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 16) { participants(step) }.fixedSize()
                    VStack(alignment: .leading, spacing: 6) { participants(step) }
                }
                .font(.footnote)
            }
            if steps.count > 1 {
                Button { expanded.toggle() } label: {
                    HStack {
                        Text(polish ? "Wcześniejsze etapy" : "Earlier steps").font(.footnote.weight(.medium))
                        Spacer()
                        Image(systemName: expanded ? "chevron.up" : "chevron.down").font(.caption.bold())
                    }.frame(minHeight: 44).contentShape(Rectangle())
                }
                .buttonStyle(.plain).foregroundStyle(NestraTheme.cyan)
                .accessibilityValue(expanded ? (polish ? "Rozwinięte" : "Expanded") : (polish ? "Zwinięte" : "Collapsed"))
                if expanded {
                    VStack(alignment: .leading, spacing: 9) {
                        ForEach(steps.dropLast()) { step in
                            Text(step.title).font(.footnote).foregroundStyle(NestraTheme.muted)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .padding(16).background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 18))
        .accessibilityElement(children: .contain).accessibilityIdentifier("turn-progress")
    }

    @ViewBuilder private func participants(_ step: TurnTimeline.Step) -> some View {
        ForEach(step.responded, id: \.self) { name in
            Label(name + (polish ? " · gotowe" : " · replied"), systemImage: "checkmark.circle.fill")
                .foregroundStyle(NestraTheme.emerald)
        }
        ForEach(step.waiting, id: \.self) { name in
            Label(name + (polish ? " · w toku" : " · working"), systemImage: "clock")
                .foregroundStyle(NestraTheme.muted)
        }
    }
}

// The pending message belongs to the send, never to the saved transcript.
enum ConversationActivity: Equatable {
    case loading, sending(String)
}

struct ConversationProgress: View {
    let activity: ConversationActivity

    var body: some View {
        switch activity {
        case .sending(let pendingMessage):
            ChatBubble(content: pendingMessage, user: true)
            HStack(spacing: 10) {
                NestraBrandMark().frame(width: 26, height: 26).accessibilityHidden(true)
                Text("Nestra is thinking…").font(.subheadline.weight(.medium))
                    .foregroundStyle(NestraTheme.ink)
                ProgressView().controlSize(.small).tint(NestraTheme.cyan).accessibilityHidden(true)
            }
            .nestraCard(padding: 14, radius: 18)
            .frame(maxWidth: .infinity, alignment: .leading)
        case .loading:
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Loading chat…")
                    .font(.subheadline).foregroundStyle(NestraTheme.muted)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct MessageFailureBanner: View {
    let message: String

    var body: some View {
        Label(message, systemImage: "exclamationmark.triangle.fill")
            .font(.footnote.weight(.medium))
            .foregroundStyle(NestraTheme.amber)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .background(NestraTheme.amber.opacity(0.1), in: RoundedRectangle(cornerRadius: 12))
            .padding(.vertical, 4)
    }
}

private struct CopyCodeButton: View {
    let code: String
    let pl: Bool
    @State private var copied = false

    var body: some View {
        let title = copied ? (pl ? "Skopiowano" : "Copied") : (pl ? "Kopiuj" : "Copy")
        Button {
            UIPasteboard.general.string = code
            copied = true
        } label: {
            Label(title, systemImage: copied ? "checkmark" : "doc.on.doc")
                .foregroundStyle(copied ? NestraTheme.emerald : NestraTheme.ink)
                .frame(minHeight: 44)
        }
        .accessibilityLabel(title).accessibilityIdentifier("copy-code")
        .onChange(of: code) { copied = false }
        .task(id: copied) {
            guard copied else { return }
            try? await Task.sleep(for: .seconds(1.5))
            if !Task.isCancelled { copied = false }
        }
    }
}

private struct StudioReply: View {
    let content: String
    let pl: Bool

    var body: some View {
        let blocks = ReplyBlock.parse(content)
        VStack(alignment: .leading, spacing: 12) {
            ForEach(blocks.indices, id: \.self) { index in
                switch blocks[index] {
                case .prose(let text):
                    NestraMarkdownText(text).equatable()
                case .heading(let text):
                    NestraMarkdownText(text).font(.headline).accessibilityAddTraits(.isHeader)
                case .code(let language, let code):
                    VStack(spacing: 0) {
                        HStack {
                            Label(language.isEmpty ? (pl ? "Kod" : "Code") : language, systemImage: "chevron.left.forwardslash.chevron.right")
                                .lineLimit(1).foregroundStyle(NestraTheme.neon)
                            Spacer()
                            CopyCodeButton(code: code, pl: pl).layoutPriority(1)
                        }.font(.caption.weight(.medium)).padding(.horizontal, 12)
                        Divider()
                        ScrollView(.horizontal) {
                            Text(SourceInk.render(code, language: language))
                                .font(NestraTheme.Typography.code).fixedSize().padding(12)
                        }
                    }
                    .background(Color.studio(0xFFFFFF, 0x09090B), in: RoundedRectangle(cornerRadius: 14))
                    .overlay { RoundedRectangle(cornerRadius: 14).strokeBorder(NestraTheme.hairline, lineWidth: 0.7) }
                }
            }
        }
    }
}

struct ChatBubble: View, Equatable {
    let content: String
    let user: Bool
    var tag: String? = nil
    var polish = Locale.preferredLanguages.first?.hasPrefix("pl") == true

    var body: some View {
        let shape = UnevenRoundedRectangle(topLeadingRadius: 19, bottomLeadingRadius: user ? 19 : 5,
                                           bottomTrailingRadius: user ? 5 : 19, topTrailingRadius: 19)
        VStack(alignment: .leading, spacing: 7) {
            if !user {
                HStack(spacing: 6) {
                    NestraBrandMark().frame(width: 22, height: 22).accessibilityHidden(true)
                    Text("Nestra").font(.subheadline.bold()).foregroundStyle(NestraTheme.cyan)
                }
            }
            if let tag {
                Label(tag, systemImage: "paperclip").font(.caption).lineLimit(1).foregroundStyle(NestraTheme.muted)
            }
            if user {
                NestraMarkdownText(content).equatable()
                    .lineSpacing(3).textSelection(.enabled)
                    .font(.callout).foregroundStyle(NestraTheme.ink)
                    .padding(.horizontal, 15).padding(.vertical, 12)
                    .background(NestraTheme.secondarySurface, in: shape)
            } else {
                StudioReply(content: content, pl: polish)
                    .font(.callout).lineSpacing(4).textSelection(.enabled)
                    .foregroundStyle(NestraTheme.ink).padding(.top, 3)
            }
        }
        .padding(user ? .leading : .trailing, user ? 42 : 4)
        .frame(maxWidth: .infinity, alignment: user ? .trailing : .leading)
        .accessibilityElement(children: user ? .combine : .contain)
        .accessibilityHint(user ? "Your message" : "Nestra’s reply")
    }
}

private extension ConversationMode {
    var symbol: String {
        switch self {
        case .auto: "sparkles"
        case .plan: "list.bullet.indent"
        case .challenge: "text.magnifyingglass"
        case .negotiate: "arrow.triangle.branch"
        case .solo: "bubble.left"
        case .climb: "chart.line.uptrend.xyaxis"
        case .architect: "square.3.layers.3d"
        }
    }

    func shortTitle(_ pl: Bool) -> String {
        switch self {
        case .auto: "Auto"
        case .plan: "Plan"
        case .challenge: pl ? "Recenzja" : "Review"
        case .negotiate: pl ? "Porównaj" : "Compare"
        case .solo: "Astra"
        case .climb: pl ? "Optymalizacja" : "Optimize"
        case .architect: pl ? "Architekt" : "Architect"
        }
    }
}

private struct StudioWelcome: View {
    let chat: AgentThread
    let compact: Bool
    let preview: Bool
    let browse: () -> Void
    private var pl: Bool { chat.polish }
    private var methods: some View {
        ForEach([ConversationMode.plan, .negotiate, .challenge], id: \.self) { method in
            let selected = chat.mode == method
            Button {
                chat.intent = nil
                chat.mode = selected ? .auto : method
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: selected ? "checkmark" : method.symbol).foregroundStyle(NestraTheme.neon)
                    Text(method.shortTitle(pl)).foregroundStyle(selected ? NestraTheme.neon : NestraTheme.ink)
                }
                .font(.subheadline.weight(.medium)).fixedSize()
                .padding(.horizontal, 10).frame(minHeight: 34)
                .background(selected ? NestraTheme.neon.opacity(0.13) : Color.clear, in: Capsule())
                .frame(minHeight: 44).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(selected ? .isSelected : [])
            .accessibilityIdentifier("starter-" + method.rawValue)
        }
    }

    var body: some View {
        VStack(spacing: 10) {
            StudioRibbon()
                .overlay { NestraBrandMark().frame(width: 50, height: 50) }
                .accessibilityHidden(true)
            Text(pl ? "Co dziś tworzymy?" : "What are we building?")
                .font(.title.weight(.semibold)).tracking(-0.7)
                .foregroundStyle(NestraTheme.ink).multilineTextAlignment(.center)
            if let project = chat.bound {
                Text(project.name).font(.subheadline).foregroundStyle(NestraTheme.muted)
                    .multilineTextAlignment(.center).lineLimit(2)
                if chat.workspaceAccess && chat.supportsWorkspace && !preview && chat.intent == nil && chat.context == nil {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 0) { methods }.fixedSize()
                        VStack(spacing: 0) { methods }
                    }.padding(.top, 4)
                }
            } else {
                Text(pl ? "Wybierz projekt powyżej albo zacznij od pytania." : "Choose a project above or start with a question.")
                    .font(.subheadline).foregroundStyle(NestraTheme.muted).multilineTextAlignment(.center)
                    .padding(.horizontal, 24)
                Button(action: browse) {
                    Label(pl ? "Otwórz rozmowy" : "Browse conversations", systemImage: "magnifyingglass")
                        .font(.subheadline.weight(.medium)).frame(minHeight: 44)
                }
            }
        }
        .padding(.top, compact ? 4 : 106)
    }
}

/// Isolated composer subview so keystrokes (`chat.text`) never invalidate `ChatView.transcript`.
private struct ChatComposerBar: View {
    private func title(_ mode: ConversationMode) -> String {
        let pl = chat.polish
        switch mode {
        case .auto: return pl ? "Dobierz automatycznie" : "Automatic"
        case .solo: return pl ? "Zapytaj Astrę" : "Ask Astra"
        case .challenge: return pl ? "Poproś o recenzję" : "Request a review"
        case .negotiate: return pl ? "Porównaj podejścia" : "Compare approaches"
        case .architect: return pl ? "Zaplanuj cały projekt" : "Plan a project"
        case .plan: return pl ? "Przygotuj plan" : "Draft a plan"
        case .climb: return pl ? "Popraw wynik" : "Optimize a metric"
        }
    }

    @Bindable var chat: AgentThread
    var editing: FocusState<Bool>.Binding
    let isPreview: Bool
    let onSubmit: () -> Void
    let onAttachIdea: () -> Void
    let onDraftPlan: () -> Void
    let onNewChat: () -> Void

    var body: some View {
        VStack(spacing: 6) {
            if chat.restored || chat.newReplies > 0 {
                HStack {
                    Label(chat.newReplies > 0
                          ? (chat.polish ? "Nowe odpowiedzi · \(chat.newReplies)" : "New replies · \(chat.newReplies)")
                          : (chat.polish ? "Przywrócono szkic" : "Draft restored"),
                          systemImage: chat.newReplies > 0 ? "bubble.left.fill" : "pencil")
                    Spacer()
                    Button(chat.polish ? "Ukryj" : "Dismiss") { chat.restored = false; chat.newReplies = 0 }
                }.font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            if let failure = chat.failure { MessageFailureBanner(message: failure) }
            if chat.input.unicodeScalars.count > 4000 {
                Text("Shorten your message to 4,000 characters.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if let title = chat.context?.title {
                HStack {
                    Button { chat.context = nil; chat.intent = nil } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "paperclip")
                            Text(title).lineLimit(1)
                            Image(systemName: "xmark")
                        }
                        .font(.footnote.weight(.medium)).padding(.horizontal, 12).padding(.vertical, 9)
                        .background(NestraTheme.secondarySurface, in: Capsule())
                    }.accessibilityLabel("Remove attachment, \(title)")
                    Spacer(minLength: 0)
                }
            }
            VStack(spacing: 3) {
                TextField(chat.polish ? "Napisz wiadomość" : "Message Nestra", text: $chat.text,
                          prompt: Text(chat.polish ? "Napisz wiadomość" : "Message Nestra").foregroundColor(NestraTheme.muted),
                          axis: .vertical)
                    .lineLimit(1...5).focused(editing).padding(.horizontal, 11)
                    .frame(minHeight: 40).font(.callout)
                    .accessibilityIdentifier("agent-composer")
                    .disabled(!chat.canChat || chat.loadingThread || isPreview)
                HStack(spacing: 4) {
                    Menu {
                        Button(chat.polish ? "Dołącz pomysł" : "Attach Idea", systemImage: "paperclip", action: onAttachIdea)
                        Button(chat.polish ? "Przygotuj plan" : "Draft Plan", systemImage: "doc.badge.plus", action: onDraftPlan)
                        Button(chat.polish ? "Nowa rozmowa" : "New chat", systemImage: "square.and.pencil", action: onNewChat)
                    } label: {
                        Image(systemName: "paperclip").frame(width: 44, height: 44).foregroundStyle(NestraTheme.muted)
                    }
                    .accessibilityLabel(chat.polish ? "Załączniki i opcje" : "Attachments and actions")
                    .accessibilityIdentifier("Attachments and actions").disabled(chat.busy || !chat.canChat || isPreview)
                    Spacer(minLength: 0)
                    Menu {
                        ForEach(ConversationMode.allCases, id: \.self) { mode in
                            Button {
                                chat.intent = nil
                                chat.mode = mode
                            } label: {
                                Label(title(mode), systemImage: chat.mode == mode ? "checkmark" : mode.symbol)
                            }
                            .disabled(!chat.supportsWorkspace && [.architect, .challenge, .solo].contains(mode))
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: chat.mode.symbol)
                            Text(chat.mode.shortTitle(chat.polish))
                            Image(systemName: "chevron.down").font(.caption2.weight(.bold))
                        }
                        .font(.footnote.weight(.semibold))
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(NestraTheme.secondarySurface, in: Capsule())
                        .frame(minHeight: 44)
                    }
                    .accessibilityLabel(title(chat.mode)).accessibilityIdentifier("composer-method")
                    .disabled(chat.busy || !chat.canChat || isPreview)
                    if let live = chat.live {
                        Button { chat.stop() } label: {
                            Image(systemName: "stop.fill").frame(width: 36, height: 36)
                                .foregroundStyle(NestraTheme.onAction).background(NestraTheme.actionFill, in: Circle())
                                .frame(width: 44, height: 44).contentShape(Rectangle())
                        }.accessibilityLabel("Stop").disabled(live.stopping)
                    } else {
                        Button(action: onSubmit) {
                            Image(systemName: "arrow.up").font(.headline.bold()).frame(width: 36, height: 36)
                                .foregroundStyle(chat.canSend ? NestraTheme.onAction : NestraTheme.muted)
                                .background(chat.canSend ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Circle())
                                .frame(width: 44, height: 44).contentShape(Rectangle())
                        }.accessibilityLabel(chat.polish ? "Wyślij" : "Send message").accessibilityIdentifier("Send message").disabled(!chat.canSend || isPreview)
                    }
                }
            }
            .padding(6)
            .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 22))
            .overlay {
                RoundedRectangle(cornerRadius: 22)
                    .strokeBorder(editing.wrappedValue ? NestraTheme.neon.opacity(0.66) : NestraTheme.hairline, lineWidth: 1)
            }
            .shadow(color: NestraTheme.neon.opacity(editing.wrappedValue ? 0.11 : 0.04), radius: 14, y: 3)
        }
        .padding(.horizontal, 14).padding(.bottom, 8).padding(.top, 6)
        .background(NestraTheme.canvas)
    }
}

/// Read-only handoff. No result action starts a job, deploys or publishes files.
private struct ConversationDelivery: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let pl: Bool
    @State private var showing = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(pl ? "Praca zakończona" : "Work complete", systemImage: "checkmark.circle.fill")
                .font(.subheadline.weight(.semibold)).foregroundStyle(NestraTheme.emerald)
            Text(item.missionTitle).font(.headline).lineLimit(3)
            Button { showing = true } label: {
                Label(pl ? "Zobacz wynik" : "View result", systemImage: "doc.text.magnifyingglass")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraSecondaryButtonStyle())
            .accessibilityIdentifier("conversation-result")
            .disabled(coordinator.nodeStatuses[item.node.id]?.online != true)
        }
        .nestraCard()
        .sheet(isPresented: $showing) {
            NavigationStack {
                DeliverySheet(coordinator: coordinator, item: item, pl: pl)
                    .navigationDestination(for: FederatedRunItem.self) { target in
                        ProjectDetailView(coordinator: coordinator, item: target)
                    }
            }
        }
    }
}

private struct DeliverySheet: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let pl: Bool
    @Environment(\.dismiss) private var dismiss
    @State private var detail: RunDetail?
    @State private var changes: RunChanges?
    @State private var failed = false
    @State private var retry = UUID()
    private var allowed: Bool {
        coordinator.currentNode(for: item.node) == item.node &&
        coordinator.nodeStatuses[item.node.id]?.online == true &&
        coordinator.nodeStatuses[item.node.id]?.unauthorized != true &&
        item.node.hasScope("read") && item.node.hasScope("chat")
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if !allowed {
                    Text(pl ? "Połącz się z właściwym Makiem, żeby zobaczyć wynik." : "Reconnect to the project Mac to view the result.")
                } else if let detail {
                    content(detail)
                } else if failed {
                    Text(pl ? "Nie udało się potwierdzić wyniku na Macu." : "Couldn’t confirm the result on your Mac.")
                    Button(pl ? "Spróbuj ponownie" : "Try again") { retry = UUID() }
                } else { ProgressView().frame(maxWidth: .infinity) }
            }.frame(maxWidth: .infinity, alignment: .leading).padding()
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle(pl ? "Wynik" : "Result").navigationBarTitleDisplayMode(.inline)
        .toolbar { ToolbarItem(placement: .confirmationAction) {
            Button(pl ? "Gotowe" : "Done") { dismiss() }.accessibilityIdentifier("result-done")
        } }
        .onChange(of: allowed) { _, ok in if !ok { dismiss() } }
        .task(id: retry) {
            guard allowed else { return }
            failed = false
            do {
                let api = try coordinator.client(for: item.node)
                let key = item.run.runKey
                let value = try await api.fetchRunDetail(runKey: key)
                guard value.runId == item.run.runId, value.status == "COMPLETED", !value.isRunning else {
                    failed = true
                    return
                }
                if item.node.hasScope("code_read"), allowed {
                    changes = try? await api.fetchRunChanges(runKey: key)
                }
                guard allowed, !Task.isCancelled else { return }
                detail = value
            } catch { failed = true }
        }
    }

    @ViewBuilder private func content(_ detail: RunDetail) -> some View {
        let canRead = item.node.hasScope("code_read")
        let result = ConversationResult(images: detail.evidence.images, changes: changes, canReadCode: canRead)
        Text(detail.goal).font(.title2.bold()).fixedSize(horizontal: false, vertical: true)
        Label(item.node.displayName, systemImage: "desktopcomputer").font(.subheadline).foregroundStyle(NestraTheme.muted)
        if result.kind == .preview {
            Text(pl ? "Podgląd z weryfikacji" : "Verification preview").font(.headline)
            LazyVGrid(columns: [result.images.count == 1 ? GridItem(.flexible()) : GridItem(.adaptive(minimum: 150))]) {
                ForEach(result.images, id: \.self) { name in
                    EvidenceTile(coordinator: coordinator, item: item, name: name, fitImage: result.images.count == 1)
                }
            }.accessibilityIdentifier("result-images")
        } else if result.kind == .report {
            Text(pl ? "Brak zrzutów i zmian w plikach. Szczegóły zawierają przebieg zadania." :
                      "No snapshots or file changes. Open task details to review the recorded work.")
        } else if result.kind == .changes && !result.dirty {
            Text(pl ? "Wynikiem są zmiany w kodzie. Brak podglądu aplikacji." :
                      "Code changes are available. No app preview was recorded.")
        } else {
            Text(pl ? "Host nie udostępnił podglądu." : "No preview is available.")
        }
        if let changes, canRead, changes.available, !changes.files.isEmpty || !changes.diffPreview.isEmpty {
            DisclosureGroup {
                MissionDiff(coordinator: coordinator, item: item, lastEvent: detail.journal.last,
                            refreshID: retry, supplied: changes)
            } label: {
                Text((pl ? "Zmienione pliki" : "Changed files") + " · " + String(changes.files.count)).font(.headline)
            }.nestraCard()
        } else if result.kind == .preview, result.fileCount == 0, !result.dirty {
            Text(pl ? "Brak zarejestrowanych zmian w plikach." : "No file changes were recorded.")
                .font(.footnote).foregroundStyle(NestraTheme.muted)
        } else if !canRead || result.fileCount == nil {
            Text(!canRead ? (pl ? "Do plików potrzebny jest odczyt kodu." : "Viewing files requires code access.") :
                 (pl ? "Nie udało się pobrać zmian w plikach." : "File changes are unavailable."))
                .font(.footnote).foregroundStyle(NestraTheme.muted)
        }
        if result.dirty {
            Label(pl ? "Na Macu są zmiany poza ostatnim commitem." : "Uncommitted changes remain on the host.",
                  systemImage: "exclamationmark.triangle").foregroundStyle(NestraTheme.amber)
        }
        ForEach(Array((detail.validMorningDigest?.blockers ?? []).prefix(3).enumerated()), id: \.offset) { _, issue in
            Label(humanizeRunReason(issue), systemImage: "exclamationmark.circle").foregroundStyle(NestraTheme.amber)
        }
        RunResultSections(RunCardValues(detail), polish: pl)
            .tint(NestraTheme.cyan)
        NavigationLink(value: item) {
            Label(pl ? "Szczegóły zadania" : "Task details", systemImage: "list.bullet.rectangle")
                .frame(maxWidth: .infinity, minHeight: 44)
        }.accessibilityIdentifier("result-task")
    }
}
