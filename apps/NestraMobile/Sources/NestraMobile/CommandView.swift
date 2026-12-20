import NestraCore
import SwiftUI

extension FederatedInboxItem {
    func matches(_ mission: FederatedRunItem) -> Bool {
        node == mission.node && item.runKey == mission.run.runKey && item.runId == mission.run.runId
    }
}

private struct Studio: Hashable {
    let node: PairedNodeConfig
    let project: RegisteredProject

    var handoff: IdeaVisionHandoff {
        IdeaVisionHandoff(nodeId: node.id, projectId: project.id, ideaIds: [], suggestedVision: "")
    }
}

struct CommandView: View {
    let coordinator: NestraCoordinator
    let onCreate: (IdeaVisionHandoff?) -> Void
    @Environment(\.demoPreview) private var preview
    @State private var filter: Studio?
    @State private var projectIDs: [String: String] = [:]
    @State private var filtering = false
    @State private var filterFailed = false
    @State private var refreshID = UUID()

    private var studios: [Studio] {
        coordinator.nodes.flatMap { node in
            (coordinator.projectsByNode[node.id] ?? []).map { Studio(node: node, project: $0) }
        }
    }

    private var visibleRuns: [FederatedRunItem] {
        guard let filter else { return coordinator.runs }
        return coordinator.runs.filter { $0.node == filter.node && projectIDs[$0.id] == filter.project.id }
    }

    private var drafts: [PlanDraft] {
        studios.filter { filter == nil || $0 == filter }.flatMap { studio in
            coordinator.drafts(for: studio.node.id, projectId: studio.project.id)
        }
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                OfflineNotice(coordinator: coordinator)
                NavigationLink(value: Workspace.ideas(node: filter?.node, projectID: filter?.project.id)) {
                    HStack {
                        Label("Saved Ideas", systemImage: "lightbulb").font(.headline)
                        Spacer()
                        Image(systemName: "chevron.right").font(.footnote.bold())
                    }.nestraCard()
                }
                if filtering { ProgressView("Finding missions…") }
                if filterFailed {
                    Text("Some missions couldn’t be matched. Pull to retry or choose All Projects.")
                        .font(.footnote).foregroundStyle(NestraTheme.amber)
                }
                runGroups
                MissionHeading(title: "Plan Drafts", count: drafts.count)
                if !coordinator.unavailableDraftNodes.isEmpty {
                    Text("Some plans couldn’t be refreshed.").font(.footnote).foregroundStyle(NestraTheme.amber)
                }
                ForEach(drafts) { draft in
                    NavigationLink(value: draft) {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(draft.goal).font(.headline).multilineTextAlignment(.leading)
                            HStack {
                                StatusPill(status: coordinator.lifecyclePhase(for: draft)
                                    .badgeStatus(online: coordinator.nodeStatuses[draft.nodeId]?.online == true))
                                Text("\(draft.milestones.count) milestones").font(.footnote)
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading).nestraCard()
                    }.buttonStyle(.plain)
                }
                Button { onCreate(filter?.handoff) } label: {
                    Label("New Plan", systemImage: "plus").frame(maxWidth: .infinity)
                }.buttonStyle(NestraSecondaryButtonStyle())
                if filter == nil { DecisionHistory(coordinator: coordinator) }
            }
            .padding(.horizontal, 20).padding(.bottom, 24)
            .frame(maxWidth: 720).frame(maxWidth: .infinity)
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        .navigationTitle("Work")
        .navigationBarTitleDisplayMode(.large)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button("All Projects") { filter = nil }
                    ForEach(studios, id: \.self) { studio in
                        Button("\(studio.project.name) · \(studio.node.displayName)") { filter = studio }
                    }
                } label: {
                    Label(filter?.project.name ?? "All Projects", systemImage: "line.3.horizontal.decrease")
                }
                .accessibilityValue(filter?.project.name ?? "All Projects")
            }
        }
        .refreshable {
            if preview == nil { await coordinator.refreshAndNotify() }
            refreshID = UUID()
        }
        .onChange(of: studios) { _, choices in
            if let filter, !choices.contains(filter) { self.filter = nil }
        }
        .task(id: FilterQuery(filter: filter, runs: coordinator.runs.map(\.id), refresh: refreshID)) {
            await resolveProjects()
        }
    }

    private struct FilterQuery: Equatable {
        let filter: Studio?
        let runs: [String]
        let refresh: UUID
    }

    // Only the detail API knows the registered project. Never guess from a goal or run key.
    private func resolveProjects() async {
        filterFailed = false
        filtering = filter != nil
        guard let filter else { return }
        var result: [String: String] = [:]
        for mission in coordinator.runs where mission.node == filter.node {
            let detail = await mission.snapshot(coordinator, preview)
            guard !Task.isCancelled else { return }
            if detail == nil { filterFailed = true }
            result[mission.id] = detail?.projectId
        }
        projectIDs = result
        filtering = false
    }

    @ViewBuilder private var runGroups: some View {
        let runs = visibleRuns
        let questions = coordinator.inboxItems.filter { entry in
            filter == nil || runs.contains(where: entry.matches)
        }
        let attention = runs.filter { run in
            run.run.ownerPriority <= 1 && !questions.contains(where: { $0.matches(run) })
        }
        let other = runs.filter { $0.run.ownerPriority > 1 && $0.run.status != "COMPLETED" }
        MissionHeading(title: "Runs", count: runs.count)
        if !questions.isEmpty || !attention.isEmpty {
            Text("Needs Attention").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(questions) { entry in
                NavigationLink(value: entry) {
                    Label(entry.item.openQuestion.prompt,
                          systemImage: entry.deliveryState == .queued ? "clock" : "hand.raised")
                        .multilineTextAlignment(.leading).frame(minHeight: 44)
                }
            }
            ForEach(attention) { MissionLink(coordinator: coordinator, item: $0) }
        }
        if coordinator.pendingDecisionCount > 0 {
            Label("Waiting for your Mac to confirm delivery.", systemImage: "clock")
                .font(.subheadline).foregroundStyle(NestraTheme.amber)
        }
        rows("Active", other.filter { $0.run.hasLiveActivity || $0.run.status == "READY" })
        rows("T3 · Read only", other.filter { $0.run.status == "OBSERVING" })
        rows("Morning Digests", other.filter { !$0.run.hasLiveActivity && !["READY","OBSERVING"].contains($0.run.status) })
        rows("Recent Wins", runs.filter { $0.run.status == "COMPLETED" }
            .sorted { ($0.run.approvedAt ?? "") > ($1.run.approvedAt ?? "") })
        if runs.isEmpty && !filtering {
            if filterFailed || coordinator.nodes.contains(where: {
                (filter == nil || filter?.node == $0) && coordinator.nodeStatuses[$0.id]?.online != true
            }) {
                Text("Pull to refresh work when the Mac is available.").foregroundStyle(NestraTheme.muted)
            } else if filter != nil {
                Button("No matching missions · Show all projects") { filter = nil }
            } else {
                Text("No missions yet.").foregroundStyle(NestraTheme.muted)
            }
        }
    }

    @ViewBuilder private func rows(_ title: String, _ runs: [FederatedRunItem]) -> some View {
        if !runs.isEmpty {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(runs) { MissionLink(coordinator: coordinator, item: $0) }
        }
    }
}

private extension FederatedRunItem {
    @MainActor func snapshot(_ coordinator: NestraCoordinator, _ preview: DemoPreviewState?) async -> RunDetail? {
        if let preview { return preview.details[run.runKey] }
        guard coordinator.nodeStatuses[node.id]?.online == true,
              let detail = try? await coordinator.client(for: node).fetchRunDetail(runKey: run.runKey),
              detail.runId == run.runId else { return nil }
        return detail
    }
}

private struct ConsensusCaption: View {
    let status: ConsensusStatus
    var body: some View {
        switch status {
        case .verifiedDual:
            Label("Verified · Neon × Astra", systemImage: "checkmark.seal").foregroundStyle(NestraTheme.emerald)
        case .divergent:
            Label("1 divergence", systemImage: "arrow.triangle.branch").foregroundStyle(NestraTheme.astra)
        case .singleModel: Text("Single model").foregroundStyle(NestraTheme.muted)
        case .unverified: EmptyView()
        }
    }
}

struct StudioEvidence<Fallback: View>: View {
    let coordinator: NestraCoordinator
    let node: PairedNodeConfig
    let runKey: String
    let filename: String?
    @ViewBuilder var fallback: () -> Fallback
    @Environment(\.demoPreview) private var preview
    @State private var image: UIImage?

    var body: some View {
        NestraTheme.surface.overlay {
            if let image {
                Image(uiImage: image).resizable().scaledToFit()
            } else {
                fallback()
            }
        }
        .task(id: filename) {
            image = nil
            guard let filename else { return }
            if let preview { image = preview.image; return }
            guard let data = try? await coordinator.client(for: node).fetchEvidencePNG(runKey: runKey, filename: filename),
                  !Task.isCancelled else { return }
            image = UIImage(data: data)
        }
    }
}

struct MissionHeading: View {
    let title: String
    let count: Int

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(NestraTheme.Typography.title)
            Spacer()
            Text(count, format: .number).font(.subheadline.monospacedDigit()).foregroundStyle(NestraTheme.muted)
        }
        .padding(.top, 6)
        .accessibilityAddTraits(.isHeader)
    }
}

struct OfflineNotice: View {
    let coordinator: NestraCoordinator

    var body: some View {
        ForEach(coordinator.nodes) { node in
            if let state = coordinator.nodeStatuses[node.id], !state.online || state.errorMessage != nil {
                HStack(spacing: 12) {
                    if state.unauthorized {
                        Label("\(node.displayName) locked. Pair this device again.", systemImage: "lock")
                    } else if state.online, let message = state.errorMessage {
                        Label(message, systemImage: "lock")
                    } else if state.errorMessage == nil {
                        ProgressView()
                        Text("Connecting to \(node.displayName)…")
                    } else {
                        Image(systemName: "wifi.slash").foregroundStyle(NestraTheme.amber)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("\(node.displayName) offline").bold()
                            if state.usingOfflineCache, let updated = state.lastUpdated {
                                Text("Last seen \(updated.formatted(date: .abbreviated, time: .shortened)) · View only")
                                    .foregroundStyle(NestraTheme.muted)
                            }
                        }
                    }
                }
                .font(.footnote)
                .frame(maxWidth: .infinity, alignment: .leading)
                .nestraCard(padding: 12)
            }
        }
    }
}

extension FederatedRunItem {
    var canArchive: Bool {
        !run.isRunning && (node.hasScope("decide") || node.hasScope("admin"))
    }

    var missionTitle: String {
        let goal = run.goal.trimmingCharacters(in: .whitespacesAndNewlines)
        return goal.isEmpty ? "Untitled mission" : goal
    }
}

private struct RunArchiveMenu: ViewModifier {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    @State private var archiving = false
    @State private var failure: String?

    func body(content: Content) -> some View {
        content
            .contextMenu {
                if preview == nil, item.canArchive, coordinator.nodeStatuses[item.node.id]?.online == true {
                    Button("Archive", systemImage: "archivebox") {
                        guard !archiving else { return }
                        archiving = true
                        Task {
                            defer { archiving = false }
                            do {
                                try await coordinator.archiveRun(node: item.node, runKey: item.run.runKey)
                            } catch { failure = mobileMessage(error) }
                        }
                    }
                    .disabled(archiving)
                }
            }
            .alert("Couldn’t archive mission", isPresented: Binding(
                get: { failure != nil }, set: { if !$0 { failure = nil } }
            )) {
                Button("OK") { failure = nil }
            } message: { Text(failure ?? "") }
    }
}

struct MissionLink: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem

    var body: some View {
        NavigationLink(value: item) { MissionRow(item: item) }
        .buttonStyle(.plain)
        .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
    }
}

private struct MissionRow: View {
    let item: FederatedRunItem

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                Text(item.missionTitle).font(.headline).lineLimit(2)
                HStack {
                    if item.run.consensusStatus == .unverified {
                        Text(item.run.status.capitalized.replacingOccurrences(of: "_", with: " "))
                    } else { ConsensusCaption(status: item.run.consensusStatus) }
                    Text(item.node.displayName)
                }
                .font(.footnote).foregroundStyle(NestraTheme.muted)
                if let reason = item.run.reason, !reason.isEmpty {
                    Text(humanizeRunReason(reason)).font(.footnote).foregroundStyle(NestraTheme.muted).lineLimit(2)
                }
            }
            Spacer()
            Image(systemName: "chevron.right").font(.footnote).foregroundStyle(NestraTheme.muted)
        }
        .padding(.vertical, 10).contentShape(Rectangle())
        .overlay(alignment: .bottom) { NestraTheme.hairline.frame(height: 0.6) }
    }
}
