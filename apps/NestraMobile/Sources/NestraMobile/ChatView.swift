import NestraCore
import SwiftUI

enum Workspace: Hashable {
    case work
    case ideas(node: PairedNodeConfig? = nil, projectID: String? = nil, attaching: Bool = false)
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
    var projectID: String?
    var thread: ChatThread?
    var messages: [ChatMessage] = []
    var text = ""
    var context: TurnContext?
    var intent: String?
    var failure: String?
    var loading = false
    var live: LiveTurn?
    var incomingProjectSetup: IncomingProjectSetup?
    var incomingSharedFolders: IncomingSharedFolders?
    var folderReceipts: [String: String] = [:]

    // If the 202 response was lost, retrying this exact request must reuse the
    // host turn. A changed message, thread, intent or attachment is a new send.
    private struct Submission: Equatable {
        let threadID: String
        let projectID: String?
        let content: String
        let context: TurnContext?
        let intent: String?
        let actionID: String?
    }
    private var pending: (request: Submission, id: String)?

    init(_ coordinator: NestraCoordinator, node: PairedNodeConfig, projectID: String? = nil) {
        self.coordinator = coordinator
        self.pairing = node
        self.projectID = projectID
    }

    var busy: Bool { loading || live != nil }
    var input: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    var canSend: Bool { !busy && canChat && !input.isEmpty && input.unicodeScalars.count <= 4000 }

    func invalidate() {
        invalidated = true
        clearThread()
    }

    private func clearThread() {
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
            failure = mobileMessage(error)
            clearThread()
        default: failure = mobileMessage(error)
        }
    }

    func open(_ item: ChatThread) async {
        guard canChat, !busy else { return }
        loading = true
        failure = nil
        defer { loading = false }
        do {
            let fetchStart = ContinuousClock.now
            let (history, networkDecodeMs) = try await AppPerformanceMonitor.shared.measureAsync("ChatThreadOpenFetch") {
                try await coordinator.listChatMessages(on: node, threadId: item.id)
            }
            guard pairing == node, canChat else { return }
            let applyStart = ContinuousClock.now
            if thread?.id != item.id {
                text = ""
                context = nil
                intent = nil
                pending = nil
            }
            thread = item
            projectID = item.projectId
            messages = history
            let applyMs = AppPerformanceMonitor.milliseconds(from: applyStart.duration(to: ContinuousClock.now))
            let totalMs = AppPerformanceMonitor.milliseconds(from: fetchStart.duration(to: ContinuousClock.now))
            AppPerformanceMonitor.shared.record(
                PerformanceSample(totalMs: totalMs, phasesMs: ["network": networkDecodeMs, "render": applyMs]),
                for: .appChat
            )
            if let last = history.last, let id = last.turnId, last.role == .user || pending != nil {
                let snapshot = try await coordinator.fetchTurn(on: node, threadId: item.id, turnId: id)
                guard pairing == node, canChat else { return }
                if let pending, snapshot.turn.clientTurnId == pending.id {
                    self.pending = nil
                    if pending.request.actionID == nil, input == pending.request.content {
                        text = ""
                        intent = nil
                    }
                }
                guard last.role == .user else { return }
                // A prior app launch may have ended after the host saved the user half.
                let turn = LiveTurn()
                turn.id = id
                if try await reconcile(snapshot, turn, item.id) { return }
                live = turn
                turnTask = Task { await watch(turn, threadID: item.id, turnID: id) }
            }
        } catch { report(error) }
    }

    func send(action: SuggestedAction? = nil, label: String? = nil) {
        if let action {
            guard !busy, canChat, !action.isConsumed, let last = messages.last, last.role == .assistant,
                  last.planCard == nil, last.suggestedActions?.contains(action) == true else { return }
        } else if !canSend { return }
        let original = text
        let content = action != nil ? (label ?? action!.label) : input
        let request = ChatMessage(messageId: UUID().uuidString, role: .user, content: content,
                                  createdAt: "", context: context)
        let requestedIntent = action?.kind ?? intent
        let turn = LiveTurn()
        live = turn
        messages.append(request)
        if action == nil {
            text = ""
            intent = nil
        }
        failure = nil
        turnTask = Task {
            do {
                if thread == nil {
                    thread = try await coordinator.createChatThread(on: node, title: "", projectId: projectID)
                }
                guard !Task.isCancelled, let thread else { live = nil; return }
                let submission = Submission(threadID: thread.id, projectID: projectID, content: request.content,
                                            context: request.context, intent: requestedIntent, actionID: action?.id)
                let clientID = pending.flatMap { $0.request == submission ? $0.id : nil } ?? request.id
                pending = (submission, clientID)
                let response = try await coordinator.submitTurn(
                    on: node, threadId: thread.id, message: request.content, clientTurnId: clientID,
                    context: request.context, intent: requestedIntent, projectId: projectID, actionId: action?.id)
                try Task.checkCancellation()
                pending = nil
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
                if action == nil, text.isEmpty { text = original; intent = requestedIntent }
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
        guard canChat, !loading, let thread else { return }
        if let turn = live {
            guard let id = turn.id, !turn.stopping else { return }
            turnTask?.cancel()
            turnTask = Task { await watch(turn, threadID: thread.id, turnID: id, refreshFirst: true) }
        } else if messages.last?.role == .user || pending != nil {
            Task { await open(thread) }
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
            if let text = event.text, !text.isEmpty { turn.activities.append(text) }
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
    var activities: [String] = []
    var sequence = 0
    var answer = ""
    var summary: NegotiateSummary?
    var draftFailure: DraftFailureInfo?
}

struct ChatView: View {
    let coordinator: NestraCoordinator
    @Binding var path: NavigationPath
    let openFixtureThread: Bool
    let onPlan: (IdeaVisionHandoff?) -> Void
    @Environment(\.demoPreview) private var preview
    @State private var chat: AgentThread
    @State private var showingThreads = false
    @State private var threads: [ChatThread] = []
    @State private var threadFailure: String?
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
        projects.first { $0.id == id }?.name ?? id ?? "General"
    }

    var body: some View {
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
            if chat.canChat {
                ChatComposerBar(
                    chat: chat,
                    editing: $editing,
                    isPreview: preview != nil,
                    onAttachIdea: { path.append(Workspace.ideas(attaching: true)) },
                    onDraftPlan: {
                        if let id = chat.projectID { draftPlan(id) }
                        else { chooseProject(for: nil) }
                    },
                    onNewChat: { newChat(chat.node, chat.projectID) }
                )
            }
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle("Nestra").navigationBarTitleDisplayMode(.inline)
        .toolbar { navigation }
        .sheet(isPresented: $showingThreads, onDismiss: { threads = [] }) { threadPicker }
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
            if phase == .background { wasBackgrounded = true }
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
        .onChange(of: coordinator.nodes) { _, nodes in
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
        .onChange(of: chat.locked) { _, locked in
            if locked { newChat(chat.node, nil) }
        }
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
            }
        }
    }

    @ToolbarContentBuilder private var navigation: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarLeading) {
            Button { showingThreads = true } label: { Label("Threads", systemImage: "sidebar.left") }
                .disabled(chat.busy || !chat.canChat)
            Menu {
                ForEach(coordinator.nodes) { host in
                    Section(host.displayName) {
                        Button("General") { newChat(host, nil) }
                        ForEach(coordinator.projectsByNode[host.id] ?? []) { project in
                            Button(project.name) { newChat(host, project.id) }
                        }
                        Button {
                            openProjectSetup(on: host, instruction: nil, sourceMessageID: nil)
                        } label: {
                            Label("New Project…", systemImage: "folder.badge.plus")
                        }
                        .disabled(coordinator.nodeStatuses[host.id]?.unauthorized == true || preview != nil)
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    Text(name(chat.projectID)).font(.subheadline.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.82)
                    Image(systemName: "chevron.down").font(.caption2.bold())
                }.frame(maxWidth: 126)
            }
            .accessibilityLabel("Project, \(name(chat.projectID)), \(chat.node.displayName)")
            .disabled(chat.busy)
        }
        ToolbarItem(placement: .principal) { Color.clear.frame(width: 1, height: 1) }
        ToolbarItemGroup(placement: .topBarTrailing) {
            Button("Work") { editing = false; path.append(Workspace.work) }
            ClusterButton(coordinator: coordinator)
        }
    }

    @ViewBuilder private var attention: some View {
        if let decision = coordinator.inboxItems.first(where: { $0.deliveryState == .open }) {
            NavigationLink(value: decision) {
                strip("Resolve decision", decision.item.openQuestion.prompt, decision.node.displayName, decision: true)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Resolve decision")
            .accessibilityValue(decision.item.openQuestion.prompt)
        } else if let item = coordinator.runs.first(where: {
            coordinator.nodeStatuses[$0.node.id]?.online == true && ($0.run.hasLiveActivity || $0.run.status == "READY")
        }) {
            NavigationLink(value: item) {
                strip(item.run.hasLiveActivity ? "Active" : "Ready", item.missionTitle, item.node.displayName, decision: false)
            }.buttonStyle(.plain)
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

    private var transcript: some View {
        let window = ChatMessageWindow(totalCount: chat.messages.count, visibleLimit: visibleMessageLimit)
        let visibleMessages = window.slice(chat.messages)
        let polishThread = chat.thread?.language == "pl"

        return ScrollViewReader { reader in
            ScrollView {
                LazyVStack(spacing: 16) {
                    if chat.messages.isEmpty && !chat.busy {
                        VStack(spacing: 12) {
                            NestraBrandMark().frame(width: 96, height: 96).accessibilityHidden(true)
                            Text("Nestra").font(.system(.largeTitle, design: .serif, weight: .semibold))
                            Text("Explore an idea or plan your next change. You’ll review each plan before it runs.")
                                .foregroundStyle(NestraTheme.muted).multilineTextAlignment(.center)
                            Text(chat.node.displayName).font(.footnote).foregroundStyle(NestraTheme.muted)
                        }.padding(.horizontal, 24).padding(.top, 72)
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
                            ChatBubble(content: message.content, user: message.role == .user, tag: message.context?.title)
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
                            ChatBubble(content: live.answer, user: false)
                                .equatable()
                        }
                        turnDetails(live.summary, live.draftFailure)
                        TurnProgress(live: live)
                    }
                    if chat.loading { ProgressView() }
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
        if let summary {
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
                    Label("Retry Start with Face ID", systemImage: "faceid").frame(maxWidth: .infinity)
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
        NavigationStack {
            List {
                if let threadFailure { Text(threadFailure).foregroundStyle(NestraTheme.rose) }
                Button("New chat", systemImage: "square.and.pencil") {
                    showingThreads = false
                    newChat(chat.node, chat.projectID)
                }
                ForEach(threads) { item in
                    Button {
                        showingThreads = false
                        Task { await chat.open(item) }
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            NestraMarkdownText(item.title).font(.headline).lineLimit(1)
                            NestraMarkdownText(item.lastMessagePreview).lineLimit(2).foregroundStyle(NestraTheme.muted)
                            Text("\(name(item.projectId)) · \(item.messageCount) messages").font(.caption)
                        }
                    }
                }
            }
            .scrollContentBackground(.hidden).background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Threads")
            .toolbar { Button("Done") { showingThreads = false } }
            .task {
                guard preview == nil else { return }
                threadFailure = nil
                threads = []
                let session = chat
                do {
                    let result = try await coordinator.listChatThreads(on: session.node)
                    guard session === chat, session.canChat, !Task.isCancelled else { return }
                    threads = result
                } catch {
                    guard session === chat else { return }
                    if case NestraError.forbidden = error { newChat(session.node, nil) }
                    threadFailure = mobileMessage(error)
                }
            }
        }
    }

    private func newChat(_ node: PairedNodeConfig, _ projectID: String?) {
        chat.invalidate()
        visibleMessageLimit = ChatMessageWindow.defaultPageSize
        reviewing = nil
        threads = []
        showingThreads = false
        choosingTarget = false
        targetAction = nil
        projectSetupRequest = nil
        sharedFoldersRequest = nil
        chat = AgentThread(coordinator, node: node, projectID: projectID)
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
        newChat(currentHost, result.project.id)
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
    var body: some View {
        DisclosureGroup {
            ForEach(Array(live.activities.enumerated()), id: \.offset) { _, activity in
                Text(activity).font(.footnote).frame(maxWidth: .infinity, alignment: .leading)
            }
        } label: {
            HStack {
                TimelineView(.periodic(from: live.started, by: 1)) { tick in
                    let seconds = max(0, Int(tick.date.timeIntervalSince(live.started)))
                    Text("\(live.activities.last ?? "Thinking…") · \(seconds) s")
                        .font(.subheadline.weight(.medium)).foregroundStyle(NestraTheme.ink).lineLimit(2)
                }
                Spacer()
                Text("Details").font(.footnote)
            }
        }
        .padding(.horizontal, 8)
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

struct ChatBubble: View, Equatable {
    let content: String
    let user: Bool
    var tag: String? = nil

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
            NestraMarkdownText(content)
                .equatable()
                .lineSpacing(3).textSelection(.enabled)
                .foregroundStyle(user ? NestraTheme.onSignal : NestraTheme.ink)
                .padding(.horizontal, 15).padding(.vertical, 12)
                .background(user ? NestraTheme.cyan : NestraTheme.surface, in: shape)
                .overlay { shape.strokeBorder(user ? .clear : NestraTheme.hairline, lineWidth: 0.5) }
        }
        .padding(user ? .leading : .trailing, 42)
        .frame(maxWidth: .infinity, alignment: user ? .trailing : .leading)
        .accessibilityElement(children: .combine)
        .accessibilityHint(user ? "Your message" : "Nestra’s reply")
    }
}

/// Isolated composer subview so keystrokes (`chat.text`) never invalidate `ChatView.transcript`.
private struct ChatComposerBar: View {
    @Bindable var chat: AgentThread
    var editing: FocusState<Bool>.Binding
    let isPreview: Bool
    let onAttachIdea: () -> Void
    let onDraftPlan: () -> Void
    let onNewChat: () -> Void

    var body: some View {
        VStack(spacing: 6) {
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
            HStack(alignment: .bottom, spacing: 4) {
                Menu {
                    Button("Attach Idea", systemImage: "paperclip", action: onAttachIdea)
                    Button("Draft Plan", systemImage: "doc.badge.plus", action: onDraftPlan)
                        .disabled(!chat.canChat)
                    Button("New chat", systemImage: "square.and.pencil", action: onNewChat)
                } label: { Image(systemName: "plus").frame(width: 44, height: 44) }
                .accessibilityLabel("Attachments and actions").disabled(chat.busy || !chat.canChat || isPreview)
                TextField("What should Nestra do?", text: $chat.text, axis: .vertical)
                    .lineLimit(1...5).focused(editing).padding(.vertical, 11)
                    .accessibilityIdentifier("agent-composer")
                    .disabled(!chat.canChat || chat.loading || isPreview)
                if let live = chat.live {
                    Button { chat.stop() } label: {
                        Image(systemName: "stop.fill").frame(width: 44, height: 44)
                            .foregroundStyle(NestraTheme.onAction).background(NestraTheme.actionFill, in: Circle())
                    }.accessibilityLabel("Stop").disabled(live.stopping)
                } else {
                    Button { editing.wrappedValue = false; chat.send() } label: {
                        Image(systemName: "arrow.up").font(.title3.bold()).frame(width: 44, height: 44)
                            .foregroundStyle(chat.canSend ? NestraTheme.onAction : NestraTheme.muted)
                            .background(chat.canSend ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Circle())
                    }.accessibilityLabel("Send message").disabled(!chat.canSend || isPreview)
                }
            }.nestraCard(padding: 6, radius: 28)
        }
        .padding(.horizontal, 14).padding(.bottom, 8).padding(.top, 6)
        .background(NestraTheme.canvas)
    }
}
