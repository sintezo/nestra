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
        return VStack(alignment: .leading, spacing: 14) {
            Text("What should we build?").font(NestraTheme.Typography.title)
            if !ideaIDs.isEmpty {
                Label("From Idea Hive · \(ideaIDs.count) selected", systemImage: "lightbulb")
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
                      vision.trimmingCharacters(in: .whitespacesAndNewlines).count < 8)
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
                        StatusPill(status: phase.badgeStatus)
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
            ConsultThread(coordinator: coordinator, item: current).id(current.id)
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
    @State private var busy = true
    @State private var failure: String?

    var body: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if messages.isEmpty {
                        Text("Ask about the work. Consulting won’t change your project.")
                            .foregroundStyle(NestraTheme.muted)
                    }
                    ForEach(messages) { message in
                        VStack(alignment: .leading, spacing: 10) {
                            Text(message.question).font(.headline)
                            Text(message.reply).textSelection(.enabled)
                            if message.modelStatus == "model_unavailable" {
                                Text("Showing the latest project snapshot.")
                                    .font(.footnote).foregroundStyle(NestraTheme.amber)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .nestraCard()
                    }
                    if busy { ProgressView() }
                }
                .padding(.horizontal)
            }
            .onChange(of: messages.last?.id) { _, id in
                if let id { reader.scrollTo(id, anchor: .bottom) }
            }
        }
        .task {
            defer { busy = false }
            do {
                let api = try coordinator.client(for: item.node)
                messages = try await api.fetchChatHistory(runKey: item.run.runKey)
            } catch { failure = mobileMessage(error) }
        }
        if let failure { Text(failure).font(.footnote).foregroundStyle(NestraTheme.rose).padding(.horizontal) }
        HStack {
            TextField("Ask Nestra…", text: $question, axis: .vertical)
                .lineLimit(1...5)
                .padding(.horizontal, 12).padding(.vertical, 14)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14))
                .disabled(busy)
            Button { Task { await send() } } label: {
                Image(systemName: "arrow.up").accessibilityLabel("Send")
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(busy || question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                      coordinator.nodeStatuses[item.node.id]?.online != true)
        }
        .padding()
    }

    private func send() async {
        let text = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !busy, !text.isEmpty else { return }
        busy = true
        failure = nil
        defer { busy = false }
        do {
            let api = try coordinator.client(for: item.node)
            messages.append(try await api.sendConsult(runKey: item.run.runKey, message: text))
            question = ""
        } catch { failure = mobileMessage(error) }
    }
}
