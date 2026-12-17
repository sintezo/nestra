import NestraCore
import SwiftUI

struct CommandView: View {
    let coordinator: NestraCoordinator
    let onCreate: () -> Void
    @State private var refreshID = UUID()
    @State private var deckAboveViewport = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        NavigationStack {
            ScrollViewReader { reader in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 16) {
                        if !coordinator.inboxItems.isEmpty {
                            DecisionDeck(coordinator: coordinator)
                                .id("decisions")
                                .onGeometryChange(for: Bool.self) { proxy in
                                    proxy.frame(in: .scrollView).maxY < 0
                                } action: { deckAboveViewport = $0 }
                        }
                        if coordinator.pendingDecisionCount > 0,
                           !coordinator.inboxItems.contains(where: { $0.deliveryState == .queued }) {
                            Label("Waiting for your Mac to confirm delivery.", systemImage: "clock")
                                .font(.subheadline)
                                .foregroundStyle(NestraTheme.amber)
                        }
                        OfflineNotice(coordinator: coordinator)
                        missions
                        DecisionHistory(coordinator: coordinator)
                    }
                    .padding(.horizontal, 18)
                    .padding(.bottom, 24)
                }
                .background(NestraTheme.canvas.ignoresSafeArea())
                .navigationTitle("Command")
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        if deckAboveViewport && !coordinator.inboxItems.isEmpty {
                            Button {
                                withAnimation(reduceMotion ? nil : .snappy) {
                                    reader.scrollTo("decisions", anchor: .top)
                                }
                            } label: {
                                Label("Decisions", systemImage: "hand.raised.fill")
                                    .labelStyle(.titleAndIcon)
                                    .foregroundStyle(NestraTheme.amber)
                            }
                        } else {
                            NestraBrandMark().frame(width: 30, height: 30)
                        }
                    }
                    ToolbarItem(placement: .topBarTrailing) {
                        Button(action: onCreate) { Label("New Plan", systemImage: "plus") }
                    }
                    ToolbarItem(placement: .topBarTrailing) { ClusterButton(coordinator: coordinator) }
                }
                .scrollDismissesKeyboard(.interactively)
                .refreshable {
                    await coordinator.refreshAndNotify()
                    refreshID = UUID()
                }
            }
        }
    }

    @ViewBuilder private var missions: some View {
        let online = coordinator.runs.filter { coordinator.nodeStatuses[$0.node.id]?.online == true }
        let offline = coordinator.runs.filter { coordinator.nodeStatuses[$0.node.id]?.online != true }
        let active = online.filter { $0.run.hasLiveActivity }
        let inactive = online.filter { !$0.run.hasLiveActivity }
            .sorted { ($0.run.approvedAt ?? "") > ($1.run.approvedAt ?? "") }
        let waiting = inactive.filter { $0.run.status != "COMPLETED" && $0.run.status != "READY" }
        let ready = inactive.filter { $0.run.status == "READY" }
        let wins = inactive.filter { $0.run.status == "COMPLETED" }

        if coordinator.runs.isEmpty && coordinator.inboxItems.isEmpty &&
            coordinator.nodeStatuses.values.contains(where: { $0.online }) {
            VStack(alignment: .leading, spacing: 14) {
                Image(systemName: "sparkles").font(.title).foregroundStyle(NestraTheme.cyan)
                Text("Your first mission").font(NestraTheme.Typography.title)
                Text("Describe a goal and review each milestone before work begins.")
                    .foregroundStyle(NestraTheme.muted)
                Button(action: onCreate) {
                    Label("New Plan", systemImage: "plus").frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle())
            }
            .nestraCard()
        }
        if !active.isEmpty {
            MissionHeading(title: "Active Missions", count: active.count)
            ForEach(active) { item in
                MissionLink(coordinator: coordinator, item: item)
            }
        }
        if !ready.isEmpty {
            MissionHeading(title: "Ready to launch", count: ready.count)
            ForEach(ready) { item in
                MissionLink(coordinator: coordinator, item: item)
            }
        }
        if !waiting.isEmpty {
            MissionHeading(title: "Morning Digests", count: waiting.count)
            ForEach(waiting) { item in
                DigestLink(coordinator: coordinator, item: item, refreshID: refreshID)
            }
        }
        if !offline.isEmpty {
            MissionHeading(title: "Saved missions · Offline", count: offline.count)
            ForEach(offline) { item in
                MissionLink(coordinator: coordinator, item: item)
            }
        }
        if !wins.isEmpty {
            MissionHeading(title: "Recent Wins", count: min(3, wins.count))
            ForEach(wins.prefix(3)) { item in
                DigestLink(coordinator: coordinator, item: item, refreshID: refreshID)
            }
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
        let run = item.run
        let online = coordinator.nodeStatuses[item.node.id]?.online == true
        NavigationLink {
            ProjectDetailView(coordinator: coordinator, item: item)
        } label: {
            VStack(alignment: .leading, spacing: 14) {
                MissionHeader(item: item, online: online)
                MilestoneProgressBar(completed: run.milestonesDone, total: run.milestonesTotal)
                HStack {
                    if run.milestonesTotal == 1 {
                        Text("\(run.milestonesDone) of 1 milestone")
                    } else {
                        Text("\(run.milestonesDone) of \(run.milestonesTotal) milestones")
                    }
                    Spacer()
                    if let seconds = run.wallUsedS, seconds.isFinite, seconds >= 0, seconds < 1e10 {
                        Label(Duration.seconds(seconds).formatted(.units(allowed: [.hours, .minutes, .seconds],
                                                                        width: .abbreviated, maximumUnitCount: 2)),
                              systemImage: "timer")
                            .monospacedDigit()
                            .accessibilityLabel("Elapsed time")
                            .accessibilityValue(Duration.seconds(seconds).formatted(.units(width: .wide)))
                    }
                }
                .font(.footnote)
                .foregroundStyle(NestraTheme.muted)
            }
            .nestraCard()
        }
        .buttonStyle(.plain)
        .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
    }
}

private struct MissionHeader: View {
    let item: FederatedRunItem
    let online: Bool

    var body: some View {
        HStack {
            if online {
                StatusPill(status: item.run.status == "RUNNING" && !item.run.isRunning ? "PAUSED" : item.run.status)
            } else {
                Label("Offline", systemImage: "wifi.slash").font(.caption).foregroundStyle(NestraTheme.amber)
            }
            Spacer()
            Text(item.node.displayName).lineLimit(1)
            Image(systemName: "chevron.right").imageScale(.small)
        }
        .font(NestraTheme.Typography.label)
        .foregroundStyle(NestraTheme.muted)
        Text(item.missionTitle)
            .font(NestraTheme.Typography.heading)
            .foregroundStyle(NestraTheme.ink)
            .lineLimit(2)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct DigestLink: View {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let refreshID: UUID
    @State private var digest: MorningDigest?
    @State private var loadFailed = false

    var body: some View {
        let online = coordinator.nodeStatuses[item.node.id]?.online == true
        NavigationLink {
            ProjectDetailView(coordinator: coordinator, item: item)
        } label: {
            VStack(alignment: .leading, spacing: 12) {
                MissionHeader(item: item, online: online)
                if online, let digest {
                    Label("Morning Digest", systemImage: "sun.horizon.fill")
                        .foregroundStyle(NestraTheme.muted)
                        .font(NestraTheme.Typography.label)
                    if let blocker = digest.blockers.first, !blocker.isEmpty {
                        Label(humanizeRunReason(blocker),
                              systemImage: "exclamationmark.circle.fill")
                            .foregroundStyle(NestraTheme.amber)
                            .lineLimit(3)
                    }
                    if let next = digest.nextDecision {
                        Label(humanizeRunReason(next),
                              systemImage: "arrow.forward.circle.fill")
                            .foregroundStyle(NestraTheme.cyan)
                            .lineLimit(3)
                    }
                } else if online, loadFailed {
                    Label("Couldn’t load the summary. Pull to retry.", systemImage: "arrow.clockwise")
                        .foregroundStyle(NestraTheme.amber)
                } else if online, let reason = item.run.reason, !reason.isEmpty {
                    Text(humanizeRunReason(reason)).foregroundStyle(NestraTheme.muted).lineLimit(3)
                } else {
                    Text(item.run.status == "COMPLETED" ? "Review the finished work" : "Review mission details")
                        .foregroundStyle(NestraTheme.muted)
                }
            }
            .font(.subheadline)
            .nestraCard()
        }
        .buttonStyle(.plain)
        .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
        .task(id: Snapshot(item: item, online: online, refresh: refreshID)) {
            if let preview {
                digest = preview.details[item.run.runKey]?.validMorningDigest
                return
            }
            digest = nil
            loadFailed = false
            guard online else { return }
            do {
                let api = try coordinator.client(for: item.node)
                let detail = try await api.fetchRunDetail(runKey: item.run.runKey)
                guard !Task.isCancelled, detail.runId == item.run.runId, detail.status == item.run.status else { return }
                digest = detail.validMorningDigest
            } catch {
                if !Task.isCancelled { loadFailed = true }
            }
        }
    }

    private struct Snapshot: Equatable {
        let item: FederatedRunItem
        let online: Bool
        let refresh: UUID
    }
}
