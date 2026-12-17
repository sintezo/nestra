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
    let onMission: (FederatedRunItem) -> Void
    let onSteer: (FederatedRunItem?) -> Void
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

    private var hero: FederatedRunItem? {
        let runs = visibleRuns
        return runs.first { mission in
            coordinator.nodeStatuses[mission.node.id]?.online == true &&
                coordinator.inboxItems.contains { $0.deliveryState == .open && $0.matches(mission) }
        } ?? runs.first { coordinator.nodeStatuses[$0.node.id]?.online == true } ?? runs.first
    }

    var body: some View {
        let featured = hero
        let question = featured.flatMap { mission in
            coordinator.inboxItems.first { $0.deliveryState == .open && $0.matches(mission) }
        }
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                OfflineNotice(coordinator: coordinator)
                if let featured {
                    DeliveryCanvas(coordinator: coordinator, item: featured, question: question,
                                   refreshID: refreshID, open: { onMission(featured) })
                        .id(featured.id)
                        .modifier(RunArchiveMenu(coordinator: coordinator, item: featured))
                } else if filtering {
                    ProgressView("Finding missions…").frame(maxWidth: .infinity)
                } else if !filterFailed && coordinator.nodeStatuses.values.contains(where: { $0.online }) {
                    Text("What would you like to build?").font(.title2.bold())
                    Button { onCreate(filter?.handoff) } label: { Label("New Plan", systemImage: "plus") }
                        .buttonStyle(NestraPrimaryButtonStyle())
                }
                if filterFailed {
                    Text("Some missions couldn’t be matched. Pull to retry or choose All Studios.")
                        .font(.footnote).foregroundStyle(NestraTheme.amber)
                }
                ForEach(coordinator.inboxItems.filter { entry in
                    entry.id != question?.id && (filter == nil || visibleRuns.contains(where: entry.matches))
                }) { entry in
                    NavigationLink(value: entry) {
                        Label(entry.item.openQuestion.prompt,
                              systemImage: entry.deliveryState == .queued ? "clock" : "hand.raised")
                            .multilineTextAlignment(.leading).frame(minHeight: 44)
                    }
                }
                if coordinator.pendingDecisionCount > 0 {
                    Label("Waiting for your Mac to confirm delivery.", systemImage: "clock")
                        .font(.subheadline).foregroundStyle(NestraTheme.amber)
                }
                remaining(visibleRuns.filter { $0.id != featured?.id })
                if filter == nil { DecisionHistory(coordinator: coordinator) }
            }
            .padding(.horizontal, 20).padding(.bottom, 24)
            .frame(maxWidth: 720).frame(maxWidth: .infinity)
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        .navigationTitle("Today")
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                Menu {
                    Button("All Studios") { filter = nil }
                    ForEach(studios, id: \.self) { studio in
                        Button("\(studio.project.name) · \(studio.node.displayName)") { filter = studio }
                    }
                } label: {
                    HStack(spacing: 5) {
                        Text(filter?.project.name ?? "All Studios").lineLimit(1)
                        Image(systemName: "chevron.down").font(.caption.bold())
                    }
                    .font(.subheadline.weight(.semibold))
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button { onCreate(filter?.handoff) } label: { Label("New Plan", systemImage: "plus") }
            }
            ToolbarItem(placement: .topBarTrailing) { ClusterButton(coordinator: coordinator) }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            Button { onSteer(featured) } label: {
                HStack(spacing: 12) {
                    Image(systemName: "bubble.left")
                    Text("What's next?").font(.headline)
                    Spacer()
                    Image(systemName: "arrow.up.right").font(.headline)
                }
                .foregroundStyle(NestraTheme.ink)
                .padding(.horizontal, 22).frame(maxWidth: 420, minHeight: 56)
                .studioThumbCapsule()
            }
            .buttonStyle(.plain)
            .accessibilityLabel("What's next?")
            .accessibilityIdentifier("steer-thumb-bar")
            .padding(.horizontal, 24).padding(.top, 14).padding(.bottom, 8)
            .frame(maxWidth: .infinity)
            .background {
                LinearGradient(
                    colors: [NestraTheme.canvas.opacity(0), NestraTheme.canvas.opacity(0.94), NestraTheme.canvas],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .ignoresSafeArea(edges: .bottom)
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

    @ViewBuilder private func remaining(_ runs: [FederatedRunItem]) -> some View {
        let wins = runs.filter { $0.run.status == "COMPLETED" }
        let pending = runs.filter { $0.run.status != "COMPLETED" }
        rows("Missions", pending.filter { $0.run.hasLiveActivity || $0.run.status == "READY" })
        rows("Morning Digests", pending.filter { !$0.run.hasLiveActivity && $0.run.status != "READY" })
        rows("Recent Wins", wins.sorted { ($0.run.approvedAt ?? "") > ($1.run.approvedAt ?? "") })
    }

    @ViewBuilder private func rows(_ title: String, _ runs: [FederatedRunItem]) -> some View {
        if !runs.isEmpty {
            MissionHeading(title: title, count: runs.count)
            ForEach(runs) { item in
                Button { onMission(item) } label: { MissionRow(item: item) }
                    .buttonStyle(.plain)
                    .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
            }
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

private struct DeliveryCanvas: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let question: FederatedInboxItem?
    let refreshID: UUID
    let open: () -> Void
    @Environment(\.demoPreview) private var preview
    @State private var detail: RunDetail?
    @State private var expanded = false

    var body: some View {
        let run = item.run
        let online = coordinator.nodeStatuses[item.node.id]?.online == true
        VStack(alignment: .leading, spacing: 14) {
            Button(action: open) {
                StudioEvidence(coordinator: coordinator, node: item.node, runKey: run.runKey,
                               filename: online ? run.primaryImage : nil) {
                    VStack(alignment: .leading, spacing: 14) {
                        StatusPill(status: online ? run.status : "OFFLINE")
                        Text(question?.item.openQuestion.prompt ?? detail?.validMorningDigest?.nextDecision
                             ?? detail?.milestones.first(where: { $0.status != "DONE" })?.title
                             ?? run.reason.map(humanizeRunReason) ?? item.missionTitle)
                            .font(.title3.weight(.medium)).lineLimit(4)
                        MilestoneProgressBar(completed: run.milestonesDone, total: run.milestonesTotal)
                    }.padding(24)
                }
                .id(refreshID)
                .aspectRatio(1.5, contentMode: .fit)
                .overlay(alignment: .top) { ConsensusLine(status: run.consensusStatus).frame(height: 3) }
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Open mission, \(item.missionTitle)")
            HStack {
                ConsensusCaption(status: run.consensusStatus)
                Spacer()
                Text(item.node.displayName).foregroundStyle(NestraTheme.muted)
            }
            .font(.footnote.weight(.semibold))
            Text(item.missionTitle)
                .font(.system(.title, design: .serif, weight: .semibold)).lineLimit(3)
            HStack {
                if let question {
                    NavigationLink(value: question) { action("Resolve decision") }
                        .accessibilityLabel("Resolve decision")
                } else {
                    Button(action: open) { action("Open mission") }
                }
                Spacer()
                Button { expanded.toggle() } label: {
                    HStack(spacing: 6) {
                        Text("Details")
                        Image(systemName: expanded ? "chevron.up" : "chevron.down").font(.caption)
                    }
                    .font(.subheadline.weight(.medium)).frame(minHeight: 44)
                }
                .accessibilityLabel("Details").accessibilityValue(expanded ? "Expanded" : "Collapsed")
            }
            .buttonStyle(.plain)
            if expanded {
                VStack(spacing: 8) {
                    LabeledContent("Branch", value: detail?.branch ?? "—")
                    LabeledContent("Sessions", value: String(run.sessionsUsed))
                    LabeledContent("Retries", value: detail.map {
                        String($0.milestones.reduce(0) { $0 + (max(1, $1.attempt) - 1) })
                    } ?? "—")
                    if let seconds = run.wallUsedS, seconds.isFinite, (0..<1e10).contains(seconds) {
                        LabeledContent("Wall time", value: Duration.seconds(seconds).formatted(.units(width: .abbreviated)))
                    }
                    LabeledContent("Milestones", value: "\(run.milestonesDone) of \(run.milestonesTotal)")
                }
                .font(.subheadline).nestraCard()
            }
        }
        .task(id: Snapshot(item: item, online: online, refresh: refreshID)) {
            let value = await item.snapshot(coordinator, preview)
            if !Task.isCancelled { detail = value }
        }
    }

    private struct Snapshot: Equatable {
        let item: FederatedRunItem
        let online: Bool
        let refresh: UUID
    }

    private func action(_ title: String) -> some View {
        HStack {
            Text(title)
            Image(systemName: "arrow.right")
        }
        .font(.subheadline.bold()).padding(.horizontal, 18).frame(minHeight: 46)
        .foregroundStyle(NestraTheme.onAction).background(NestraTheme.actionFill, in: Capsule())
    }
}

private struct ConsensusLine: View {
    let status: ConsensusStatus
    var body: some View {
        switch status {
        case .verifiedDual:
            LinearGradient(colors: [NestraTheme.neon, NestraTheme.emerald, NestraTheme.astra],
                           startPoint: .leading, endPoint: .trailing)
        case .divergent:
            HStack(spacing: 0) { NestraTheme.neon; NestraTheme.astra }
        case .singleModel: NestraTheme.muted
        case .unverified: NestraTheme.hairline
        }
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
            if let state = coordinator.nodeStatuses[node.id], !state.online {
                HStack(spacing: 12) {
                    if state.errorMessage == nil {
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
        NavigationLink {
            ProjectDetailView(coordinator: coordinator, item: item)
        } label: { MissionRow(item: item) }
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
