import NestraCore
import SwiftUI

struct CreateView: View {
    private enum Mode { case plan, consult }

    let coordinator: NestraCoordinator
    @Environment(\.dismiss) private var dismiss
    let pendingVisionHandoff: IdeaVisionHandoff?
    @State private var mode = Mode.plan
    @State private var path = NavigationPath()
    @State private var macID: String?
    @State private var projectID: String?
    @State private var vision = ""
    @State private var ideaIDs: [String] = []
    @State private var generating = false
    @State private var selectionEpoch = 0
    @State private var failure: String?
    @FocusState private var editing: Bool

    private var mac: PairedNodeConfig? {
        if let macID { return coordinator.nodes.first { $0.id == macID } }
        return coordinator.nodes.first
    }

    private var projects: [RegisteredProject] {
        guard let mac else { return [] }
        return coordinator.projectsByNode[mac.id] ?? []
    }

    private var project: RegisteredProject? {
        if let projectID { return projects.first { $0.id == projectID } }
        return projects.first
    }

    var body: some View {
        NavigationStack(path: $path) {
            VStack(spacing: 14) {
                Picker("Create", selection: $mode) {
                    Text("Plan").tag(Mode.plan)
                    Text("Consult").tag(Mode.consult)
                }
                .pickerStyle(.segmented)
                .padding(.horizontal)
                .disabled(generating)
                if mode == .plan {
                    planPane
                } else {
                    ConsultView(coordinator: coordinator)
                }
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Create")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } }
            }
            .navigationDestination(for: PlanDraft.self) { draft in
                PlanPreview(coordinator: coordinator, draft: draft)
            }
            .navigationDestination(for: FederatedRunItem.self) { item in
                ProjectDetailView(coordinator: coordinator, item: item)
            }
        }
        .onChange(of: mac?.hasScope("chat")) { _, allowed in
            if allowed != true {
                selectionEpoch += 1
                vision = ""
                ideaIDs = []
            }
        }
        .onChange(of: coordinator.nodes.map(\.id)) { _, ids in
            if let macID, !ids.contains(macID), let next = ids.first {
                path = NavigationPath()
                select(mac: next, project: nil)
            }
        }
        .onChange(of: pendingVisionHandoff, initial: true) { _, handoff in
            guard let handoff else { return }
            path = NavigationPath()
            mode = .plan
            select(mac: handoff.nodeId, project: handoff.projectId)
            vision = handoff.suggestedVision
            ideaIDs = handoff.ideaIds
        }
    }

    private var planPane: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if let mac {
                    targetPicker(mac)
                    if let project {
                        composer(mac, project)
                        if coordinator.unavailableDraftNodes.contains(mac.id) {
                            Label("Recent plans may be out of date. Pull to refresh.", systemImage: "arrow.clockwise")
                                .font(.footnote).foregroundStyle(NestraTheme.amber)
                        }
                        let recent = coordinator.drafts(for: mac.id, projectId: project.id)
                        if !recent.isEmpty {
                            MissionHeading(title: "Recent Plans", count: recent.count)
                            ForEach(recent) { draft in
                                recentPlan(draft)
                            }
                        }
                    } else {
                        ContentUnavailableView("Choose a project", systemImage: "folder",
                                               description: Text("Add a project on \(mac.displayName) or select another Mac."))
                    }
                }
            }
            .padding(.horizontal)
            .padding(.bottom)
        }
        .scrollDismissesKeyboard(.interactively)
        .refreshable { await coordinator.refreshAndNotify() }
        .task(id: mac?.id) {
            if let mac { await coordinator.refreshDrafts(for: mac) }
        }
    }

    private func targetPicker(_ node: PairedNodeConfig) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack { selectors(node) }
            VStack(alignment: .leading) { selectors(node) }
        }
        .font(.subheadline.bold())
        .disabled(generating)
    }

    @ViewBuilder private func selectors(_ node: PairedNodeConfig) -> some View {
        Menu {
            ForEach(coordinator.nodes) { option in
                Button(option.displayName) {
                    if node.id != option.id { select(mac: option.id, project: nil) }
                }
            }
        } label: {
            HStack(spacing: 6) {
                Label(node.displayName, systemImage: "desktopcomputer")
                Image(systemName: "chevron.down").font(.caption2.bold())
            }
            .padding(.horizontal, 12).frame(minHeight: 44)
            .background(NestraTheme.secondarySurface, in: Capsule())
        }
        if !projects.isEmpty {
            Menu {
                ForEach(projects) { option in
                    Button(option.name) {
                        if project?.id != option.id { select(mac: node.id, project: option.id) }
                    }
                }
            } label: {
                HStack(spacing: 6) {
                    Label(project?.name ?? "Choose project", systemImage: "folder")
                    Image(systemName: "chevron.down").font(.caption2.bold())
                }
                .padding(.horizontal, 12).frame(minHeight: 44)
                .background(NestraTheme.secondarySurface, in: Capsule())
            }
        }
    }

    private func select(mac: String, project: String?) {
        selectionEpoch += 1
        macID = mac
        projectID = project
        vision = ""
        ideaIDs = []
        failure = nil
    }

    private func composer(_ node: PairedNodeConfig, _ project: RegisteredProject) -> some View {
        let online = coordinator.nodeStatuses[node.id]?.online == true
        let length = vision.split(whereSeparator: \.isWhitespace).joined(separator: " ").unicodeScalars.count
        return VStack(alignment: .leading, spacing: 14) {
            Text("What should we build?").font(NestraTheme.Typography.title)
            if !ideaIDs.isEmpty {
                Label("From Saved Ideas · \(ideaIDs.count) selected", systemImage: "lightbulb")
                    .font(.footnote).foregroundStyle(NestraTheme.cyan)
            }
            TextField("Describe the result you want…", text: $vision, axis: .vertical)
                .lineLimit(4...10)
                .focused($editing)
                .onChange(of: editing) { _, focused in
                    if focused {
                        macID = node.id
                        projectID = project.id
                    }
                }
                .padding(14)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 16))
                .disabled(generating)
            if length > 2000 || (length > 0 && length < 8) {
                Text("Describe your goal in 8 to 2,000 characters.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if !online || !node.hasScope("chat") {
                Text(online ? "Ask the Mac owner for planning access." : "Reconnect to your Mac to create a plan.")
                    .foregroundStyle(NestraTheme.amber).font(.footnote)
            }
            if let failure { Text(failure).foregroundStyle(NestraTheme.rose).font(.footnote) }
            Button {
                editing = false
                Task { await generateDraft(node, project) }
            } label: {
                if generating {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Label("Build Plan", systemImage: "wand.and.stars").frame(maxWidth: .infinity)
                }
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(generating || !online || !node.hasScope("chat") ||
                      !(8...2000).contains(length))
            Text("Review the milestones before approving any work.")
                .font(.footnote).foregroundStyle(NestraTheme.muted)
        }
        .nestraCard()
    }

    private func recentPlan(_ draft: PlanDraft) -> some View {
        let phase = coordinator.lifecyclePhase(for: draft)
        return VStack(alignment: .leading, spacing: 12) {
            NavigationLink(value: draft) {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        StatusPill(status: phase.badgeStatus(online: coordinator.nodeStatuses[draft.nodeId]?.online == true))
                        Spacer()
                        Text("\(draft.milestones.count) milestones").font(.caption).foregroundStyle(NestraTheme.muted)
                        Image(systemName: "chevron.right").imageScale(.small)
                    }
                    Text(draft.goal).font(.headline).multilineTextAlignment(.leading).lineLimit(3)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if let key = phase.runKey, let run = coordinator.federatedRun(nodeId: draft.nodeId, runKey: key) {
                NavigationLink(value: run) {
                    Label("Open Run", systemImage: "arrow.up.right.square").frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
            }
        }
        .disabled(generating)
        .nestraCard()
    }

    private func generateDraft(_ node: PairedNodeConfig, _ target: RegisteredProject) async {
        guard !generating, node.id == mac?.id, target.id == project?.id else { return }
        let epoch = selectionEpoch
        generating = true
        failure = nil
        defer { generating = false }
        do {
            let api = try coordinator.client(for: node)
            let draft = try await api.createPlanDraft(projectId: target.id, vision: vision, sourceIdeaIds: ideaIDs)
            await coordinator.refreshDrafts(for: node)
            guard epoch == selectionEpoch, mac?.id == node.id, project?.id == target.id,
                  project?.projectUid == target.projectUid else { return }
            guard draft.nodeId == node.id, draft.projectId == target.id else {
                failure = "The plan doesn’t match this project. Refresh before continuing."
                return
            }
            ideaIDs = []
            path.append(draft)
        } catch {
            if epoch == selectionEpoch { failure = mobileMessage(error) }
        }
    }
}

private struct ConsultView: View {
    let coordinator: NestraCoordinator
    @State private var selection: String?

    var body: some View {
        if let current = coordinator.runs.first(where: { $0.id == selection }) ?? coordinator.runs.first {
            Menu {
                ForEach(coordinator.runs) { run in
                    Button("\(run.missionTitle) · \(run.node.displayName)") { selection = run.id }
                }
            } label: {
                Label("\(current.missionTitle) · \(current.node.displayName)", systemImage: "chevron.down.circle")
                    .font(.subheadline.bold()).lineLimit(2).frame(minHeight: 44)
            }
            .padding(.horizontal)
            ConsultThread(coordinator: coordinator, item: current).id(current.node).id(current.id)
                .onAppear { selection = current.id } // Keep the thread stable as polling reorders runs.
        } else {
            ContentUnavailableView("No missions yet", systemImage: "bubble.left",
                                   description: Text("Start a plan to ask about its progress."))
        }
    }
}

struct ConsultThread: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    @State private var question = ""
    @State private var messages: [ConsultMessage] = []
    @State private var busy: ConversationActivity?
    @State private var failure: String?
    @FocusState private var editing: Bool
    private var input: String { question.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var online: Bool { coordinator.nodeStatuses[item.node.id]?.online == true }
    private var canConsult: Bool {
        coordinator.currentNode(for: item.node)?.hasScope("chat") == true &&
            coordinator.nodeStatuses[item.node.id]?.unauthorized != true
    }
    private var canSend: Bool { canConsult && online && busy == nil && (1...4000).contains(input.unicodeScalars.count) }

    var body: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if messages.isEmpty && busy == nil && failure == nil {
                        Text("Ask about the work. Consulting won’t change your project.")
                            .foregroundStyle(NestraTheme.muted)
                    }
                    // The host timestamps Consult replies to the second. Repeated
                    // questions within that second must still have distinct rows.
                    ForEach(Array(messages.enumerated()), id: \.offset) { _, message in
                        VStack(alignment: .leading, spacing: 10) {
                            ChatBubble(content: message.question, user: true)
                            ChatBubble(content: replyText(message), user: false)
                            if message.modelStatus == "model_unavailable" {
                                Text("Showing the latest project snapshot.")
                                    .font(.footnote).foregroundStyle(NestraTheme.amber)
                            }
                        }
                    }
                    if let busy { ConversationProgress(activity: busy) }
                    Color.clear.frame(height: 1).id("end")
                }
                .padding(.horizontal)
            }
            .scrollDismissesKeyboard(.interactively)
            .refreshable { await loadHistory() }
            .onChange(of: editing) { _, focused in
                if focused { reader.scrollTo("end", anchor: .bottom) }
            }
            .onChange(of: busy) { _, _ in reader.scrollTo("end", anchor: .bottom) }
        }
        .task { await loadHistory() }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 6) {
                if !canConsult {
                    Text("Ask the Mac owner for chat access to consult.")
                } else if !online {
                    Text("Reconnect to your Mac to consult.")
                } else if input.unicodeScalars.count > 4000 {
                    Text("Shorten your question to 4,000 characters.")
                }
                if let failure { MessageFailureBanner(message: failure) }
                composer.font(.body).foregroundStyle(NestraTheme.ink)
            }
            .font(.footnote).foregroundStyle(NestraTheme.amber)
            .padding().background(NestraTheme.canvas)
        }
    }

    private var composer: some View {
        HStack {
            TextField("Ask Nestra…", text: $question, axis: .vertical)
                .lineLimit(1...5)
                .padding(.horizontal, 12).padding(.vertical, 14)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14))
                .focused($editing)
                .disabled(!canConsult)
            Button(action: send) {
                Image(systemName: "arrow.up").accessibilityLabel("Send")
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(!canSend)
        }
    }

    private func replyText(_ message: ConsultMessage) -> String {
        guard message.modelStatus == "model_unavailable" else { return message.reply }
        // Only translate generated status lines, never the owner's question or code.
        return message.reply.components(separatedBy: "\n").map { line in
            if line == "Open the Decision Inbox to answer." { return "Open Nestra to answer." }
            for prefix in ["Last update: ", "Next step: "] where line.hasPrefix(prefix) {
                return prefix + humanizeRunReason(String(line.dropFirst(prefix.count)))
            }
            return line
        }.joined(separator: "\n")
    }

    private func loadHistory() async {
        guard busy == nil, canConsult else { return }
        busy = .loading
        defer { busy = nil }
        do {
            let api = try coordinator.client(for: item.node)
            messages = try await api.fetchChatHistory(runKey: item.run.runKey)
            failure = nil
        } catch { if !Task.isCancelled { failure = mobileMessage(error) } }
    }

    private func send() {
        guard canSend else { return }
        let originalDraft = question
        let text = input
        editing = false
        busy = .sending(text)
        question = ""
        failure = nil
        Task {
            defer { busy = nil }
            do {
                let api = try coordinator.client(for: item.node)
                let reply = try await api.sendConsult(runKey: item.run.runKey, message: text)
                messages.append(reply)
            } catch {
                if question.isEmpty { question = originalDraft }
                failure = mobileMessage(error)
            }
        }
    }
}
