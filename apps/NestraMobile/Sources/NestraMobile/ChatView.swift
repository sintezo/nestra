import NestraCore
import SwiftUI

enum SteerSegment: String, CaseIterable {
    case chat = "Chat", ideas = "Ideas"
}

struct ChatView: View {
    let coordinator: NestraCoordinator
    let pinnedMission: FederatedRunItem?
    let onPlan: (IdeaVisionHandoff?) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var segment: SteerSegment
    @State private var hostID: String?
    @State private var openedIdeas: Bool
    @State private var referring = true

    init(coordinator: NestraCoordinator, pinnedMission: FederatedRunItem? = nil,
         initialSegment: SteerSegment = .chat, onPlan: @escaping (IdeaVisionHandoff?) -> Void) {
        self.coordinator = coordinator
        self.pinnedMission = pinnedMission
        self.onPlan = onPlan
        _hostID = State(initialValue: pinnedMission?.node.id)
        _segment = State(initialValue: initialSegment)
        _openedIdeas = State(initialValue: initialSegment == .ideas)
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 16) {
                Text("Steer").font(.headline)
                Picker("Steer", selection: $segment) {
                    ForEach(SteerSegment.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                Button { dismiss() } label: {
                    Image(systemName: "xmark").frame(width: 44, height: 44)
                }
                .accessibilityLabel("Close Steer")
            }
            .padding(.leading, 20).padding(.trailing, 8).padding(.top, 12)
            if let pinnedMission, referring, hostID == pinnedMission.node.id, segment == .chat {
                Label("Referring to: \(pinnedMission.missionTitle)", systemImage: "pin.fill")
                    .font(.footnote.weight(.medium)).foregroundStyle(NestraTheme.muted)
                    .lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20).padding(.vertical, 8)
            }
            // Keep each composer and thread alive while switching sections.
            ZStack {
                if let node = coordinator.nodes.first(where: { $0.id == hostID }) ?? coordinator.nodes.first {
                    ConversationView(coordinator: coordinator, node: node, hostID: $hostID, onPlan: onPlan,
                                     pinnedMission: pinnedMission?.node == node ? pinnedMission : nil,
                                     referring: $referring)
                        .id(node)
                        .opacity(segment == .chat ? 1 : 0)
                        .accessibilityHidden(segment != .chat)
                        .allowsHitTesting(segment == .chat)
                }
                if openedIdeas {
                    IdeaHiveView(coordinator: coordinator, onHandoffToVision: onPlan)
                        .opacity(segment == .ideas ? 1 : 0)
                        .accessibilityHidden(segment != .ideas)
                        .allowsHitTesting(segment == .ideas)
                }
            }
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .onChange(of: segment) { _, value in
            UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
            if value == .ideas { openedIdeas = true }
        }
    }
}

private struct ConversationView: View {
    let coordinator: NestraCoordinator
    let node: PairedNodeConfig
    @Binding var hostID: String?
    let onPlan: (IdeaVisionHandoff?) -> Void
    let pinnedMission: FederatedRunItem?
    @Binding var referring: Bool
    @Environment(\.demoPreview) private var preview
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var thread: ChatThread?
    @State private var threads: [ChatThread] = []
    @State private var messages: [ChatMessage] = []
    @State private var projectID: String?
    @State private var text = ""
    @State private var threadFailure: String?
    @State private var showingThreads = false
    @State private var choosingTarget = false
    @State private var draft: PlanDraft?
    @State private var loaded = false
    @State private var busy: ConversationActivity?
    @State private var failure: String?
    @FocusState private var editing: Bool

    private var projects: [RegisteredProject] { coordinator.projectsByNode[node.id] ?? [] }
    private var projectName: String {
        projects.first { $0.id == projectID }?.name ?? projectID ?? "Cluster"
    }
    private var input: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canWrite: Bool { preview == nil && node.hasScope("chat") }
    private var canSend: Bool { canWrite && busy == nil && !input.isEmpty && input.unicodeScalars.count <= 4000 }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                actions
                transcript
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                VStack(spacing: 0) {
                    if let failure {
                        MessageFailureBanner(message: failure).padding(.horizontal, 14)
                    }
                    composer
                }
                .background(NestraTheme.canvas)
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Chat")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { navigation }
            .sheet(isPresented: $showingThreads) { threadPicker }
            .confirmationDialog("Draft for which project?", isPresented: $choosingTarget, titleVisibility: .visible) {
                ForEach(projects) { project in
                    Button(project.name) { draftPlan(for: project.id) }
                }
            }
            .navigationDestination(item: $draft) { plan in
                PlanPreview(coordinator: coordinator, draft: plan)
            }
            .task {
                if let preview {
                    threads = [preview.chatThread]
                    thread = preview.chatThread
                    projectID = thread?.projectId
                    messages = preview.chatMessages
                } else if !loaded {
                    if let pinnedMission {
                        let detail = try? await coordinator.client(for: node).fetchRunDetail(runKey: pinnedMission.run.runKey)
                        if detail?.runId == pinnedMission.run.runId { projectID = detail?.projectId }
                    }
                    await reload()
                }
            }
        }
    }

    @ToolbarContentBuilder private var navigation: some ToolbarContent {
        ToolbarItem(placement: .topBarLeading) {
            Button { showingThreads = true } label: { Label("Threads", systemImage: "sidebar.left") }
                .disabled(busy != nil)
        }
        ToolbarItem(placement: .principal) {
            Menu {
                ForEach(coordinator.nodes) { host in
                    Button(host.displayName) { hostID = host.id }
                }
            } label: {
                VStack(spacing: 1) {
                    Text("Chat").font(.headline).foregroundStyle(NestraTheme.ink)
                    HStack(spacing: 4) {
                        Text(node.displayName).lineLimit(1)
                        if coordinator.nodes.count > 1 { Image(systemName: "chevron.down") }
                    }
                    .font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
                }
            }
            .disabled(busy != nil || coordinator.nodes.count == 1)
        }
        ToolbarItemGroup(placement: .topBarTrailing) {
            Button { newChat(projectID) } label: { Label("New chat", systemImage: "square.and.pencil") }
                .disabled(busy != nil)
            Button {
                onPlan((projectID ?? projects.first?.id).map {
                    IdeaVisionHandoff(nodeId: node.id, projectId: $0, ideaIds: [], suggestedVision: "")
                })
            } label: {
                Label("New Plan", systemImage: "plus")
            }
        }
    }

    private var actions: some View {
        HStack(spacing: 8) {
            Menu {
                Section("Start a new chat in") {
                    Button { newChat(nil) } label: { Label("Cluster", systemImage: "square.grid.2x2") }
                    ForEach(projects) { project in
                        Button { newChat(project.id) } label: { Label(project.name, systemImage: "folder") }
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: projectID == nil ? "square.grid.2x2" : "folder.fill")
                    Text(projectName).lineLimit(1)
                    Image(systemName: "chevron.down").font(.caption2.bold())
                }
                .foregroundStyle(NestraTheme.ink).padding(.horizontal, 12).padding(.vertical, 9)
                .background(NestraTheme.secondarySurface, in: Capsule())
            }
            .accessibilityLabel("Chat context, \(projectName)")
            Spacer(minLength: 0)
            Button {
                if let projectID { draftPlan(for: projectID) }
                else if projects.count == 1 { draftPlan(for: projects[0].id) }
                else if projects.isEmpty { failure = "Add a project on this Mac to draft a plan." }
                else { choosingTarget = true }
            } label: {
                Label("Draft Plan", systemImage: "doc.badge.plus")
                    .padding(.horizontal, 12).padding(.vertical, 9)
                    .background(NestraTheme.cyan.opacity(0.12), in: Capsule())
            }
            .fixedSize(horizontal: true, vertical: false)
            .disabled(messages.isEmpty || (!canWrite && preview == nil))
        }
        .font(.subheadline.weight(.semibold))
        .disabled(busy != nil)
        .padding(.horizontal, 16).padding(.vertical, 10)
    }

    private var transcript: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(spacing: 16) {
                    if messages.isEmpty && busy == nil {
                        VStack(spacing: 12) {
                            NestraBrandMark().frame(width: 84, height: 84)
                            Text("Ask Nestra").font(NestraTheme.Typography.title)
                            Text("Explore an idea or check progress. You’ll review any plan before it runs.")
                                .foregroundStyle(NestraTheme.muted).multilineTextAlignment(.center)
                        }
                        .padding(.horizontal, 24).padding(.top, 40)
                    }
                    ForEach(messages) { message in
                        ChatBubble(content: message.content, user: message.role == .user)
                    }
                    if let busy { ConversationProgress(activity: busy) }
                    Color.clear.frame(height: 1).id("end")
                }
                .padding(.horizontal, 16).padding(.top, 12)
            }
            .scrollDismissesKeyboard(.interactively)
            .refreshable { await reload() }
            .onChange(of: editing) { _, focused in
                if focused { reader.scrollTo("end", anchor: .bottom) }
            }
            .onChange(of: messages.last?.id) { _, _ in reader.scrollTo("end", anchor: .bottom) }
            .onChange(of: busy) { _, _ in
                withAnimation(reduceMotion ? nil : .snappy) { reader.scrollTo("end", anchor: .bottom) }
            }
        }
    }

    private var composer: some View {
        VStack(spacing: 6) {
            if !canWrite && preview == nil {
                Text("Pair with Chat access to send messages.").font(.footnote)
            } else if input.unicodeScalars.count > 4000 {
                Text("Shorten your message to 4,000 characters.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            HStack(alignment: .bottom, spacing: 10) {
                TextField("Message Nestra", text: $text,
                          prompt: Text("Message Nestra").foregroundColor(NestraTheme.muted), axis: .vertical)
                    .lineLimit(1...5).focused($editing)
                    .padding(.leading, 10).padding(.vertical, 11)
                    .disabled(!canWrite || busy == .loading || busy == .drafting)
                Button(action: send) {
                    Image(systemName: "arrow.up").font(.title3.bold())
                        .frame(width: 42, height: 42)
                        .foregroundStyle(canSend ? NestraTheme.onAction : NestraTheme.muted)
                        .background(canSend ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Circle())
                }
                .accessibilityLabel("Send message").disabled(!canSend)
            }
            .nestraCard(padding: 6, radius: 26)
        }
        .padding(.horizontal, 14).padding(.bottom, 8)
    }

    private var threadPicker: some View {
        NavigationStack {
            List {
                if let threadFailure {
                    Text(threadFailure).font(.footnote).foregroundStyle(NestraTheme.rose)
                }
                Button {
                    showingThreads = false
                    newChat(nil)
                } label: { Label("New general chat", systemImage: "square.and.pencil") }
                ForEach(threads) { item in
                    Button {
                        showingThreads = false
                        Task { await open(item) }
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack {
                                NestraMarkdownText(item.title).font(.headline).lineLimit(1)
                                if item.id == thread?.id { Image(systemName: "checkmark") }
                            }
                            NestraMarkdownText(item.lastMessagePreview).lineLimit(2).foregroundStyle(NestraTheme.muted)
                            Text("\(threadProjectLabel(item.projectId)) · \(item.messageCount) messages")
                                .font(NestraTheme.Typography.label)
                        }
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Threads")
            .toolbar { Button("Done") { showingThreads = false } }
            .task {
                guard preview == nil else { return }
                threadFailure = nil
                do { threads = try await coordinator.listChatThreads(on: node) }
                catch { if !Task.isCancelled { threadFailure = mobileMessage(error) } }
            }
        }
    }

    private func threadProjectLabel(_ id: String?) -> String {
        guard let id, !id.isEmpty else { return "General" }
        return projects.first { $0.id == id }?.name ?? id
    }

    private func newChat(_ project: String?) {
        guard busy == nil, preview == nil else { return }
        loaded = true
        referring = false
        projectID = project
        if thread != nil { text = "" }
        thread = nil
        messages = []
        failure = nil
        editing = true
    }

    private func reload() async {
        guard busy == nil, preview == nil else { return }
        busy = .loading
        defer { busy = nil }
        do {
            threads = try await coordinator.listChatThreads(on: node)
            let initial = pinnedMission == nil ? threads.first : threads.first { projectID != nil && $0.projectId == projectID }
            if let target = thread ?? (loaded || !text.isEmpty ? nil : initial) {
                try await loadMessages(target)
            }
            failure = nil
            loaded = true
        } catch { if !Task.isCancelled { failure = mobileMessage(error) } }
    }

    private func open(_ item: ChatThread) async {
        guard busy == nil, preview == nil else { return }
        busy = .loading
        defer { busy = nil }
        do {
            let previous = projectID
            try await loadMessages(item)
            if item.projectId != previous { referring = false }
            failure = nil
        } catch { failure = mobileMessage(error) }
    }

    private func loadMessages(_ item: ChatThread) async throws {
        let history = try await coordinator.listChatMessages(on: node, threadId: item.id)
        if item.id != thread?.id { text = "" }
        loaded = true
        thread = item
        projectID = item.projectId
        messages = history
    }

    private func send() {
        guard canSend else { return }
        let originalDraft = text
        let message: String
        if let pinnedMission, referring {
            message = "Referring to: \(pinnedMission.missionTitle) [\(pinnedMission.run.runId)]\n\n" + input
        } else {
            message = input
        }
        guard message.unicodeScalars.count <= 4000 else {
            failure = "Shorten your message to fit the mission context."
            return
        }
        editing = false
        busy = .sending(message)
        text = ""
        failure = nil
        Task {
            defer { busy = nil }
            do {
                if thread == nil {
                    thread = try await coordinator.createChatThread(on: node, title: String(message.unicodeScalars.prefix(80)),
                                                                   projectId: projectID)
                }
                guard let thread else { return }
                let turn = try await coordinator.sendChatMessage(on: node, threadId: thread.id, message: message)
                messages.append(contentsOf: turn)
            } catch {
                if text.isEmpty { text = originalDraft }
                failure = mobileMessage(error)
            }
        }
    }

    private func draftPlan(for target: String) {
        guard let thread, busy == nil, canWrite else { return }
        busy = .drafting
        editing = false
        failure = nil
        Task {
            defer { busy = nil }
            do {
                draft = try await coordinator.createPlanFromChatThread(on: node, threadId: thread.id, projectId: target)
            } catch { failure = mobileMessage(error) }
        }
    }
}

// The pending message belongs to the send, never to the saved transcript.
enum ConversationActivity: Equatable {
    case loading, sending(String), drafting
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
        case .loading, .drafting:
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text(activity == .loading ? "Loading chat…" : "Drafting plan…")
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

struct ChatBubble: View {
    let content: String
    let user: Bool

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
            NestraMarkdownText(content)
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
