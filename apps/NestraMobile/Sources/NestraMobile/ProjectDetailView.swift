import NestraCore
import SwiftUI

struct ProjectDetailView: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    var initialTrial: Int? = nil
    var initialAuthor: String? = nil

    var body: some View {
        if let node = coordinator.currentNode(for: item.node), coordinator.nodeStatuses[node.id]?.unauthorized != true {
            // Recreate detail, evidence, and consult state together when access changes.
            MissionDetail(
                coordinator: coordinator,
                item: FederatedRunItem(node: node, run: item.run),
                initialTrial: initialTrial,
                initialAuthor: initialAuthor
            )
            .id(node)
            .id(item.id)
        } else {
            ContentUnavailableView("Mission unavailable", systemImage: "lock")
        }
    }
}

private struct MissionDetail: View {
    private enum Studio: String, CaseIterable {
        case climb = "Climb", activity = "Activity", diff = "Diff", eyes = "Eyes", digest = "Digest"
    }

    @Environment(\.demoPreview) private var preview
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let initialTrial: Int?
    let initialAuthor: String?
    @State private var studio: Studio = .activity
    @State private var didSelectInitialStudio = false
    @State private var detail: RunDetail?
    @State private var card = RunCardVisit()
    @State private var pulse: LiveActivityUpdate?
    @State private var consulting = false
    @State private var resolvingDecision = false
    @State private var exportingPerf = false
    @State private var expanded = false
    @ScaledMetric(relativeTo: .title2) private var headingLimit: CGFloat = 125
    @State private var connected = false
    @State private var loadError: String?
    @State private var accessDenied = false
    @State private var actionError: String?
    @State private var isMutating = false
    @State private var refreshID = UUID()
    @State private var requestID = UUID()
    @State private var wasBackgrounded = false

    private var online: Bool { coordinator.nodeStatuses[item.node.id]?.online == true }

    private var summary: RunSummary? {
        coordinator.federatedRun(nodeId: item.node.id, runKey: item.run.runKey)?.run
    }

    private var climbSnapshot: ClimbSnapshot? {
        guard !accessDenied else { return nil }
        if preview != nil { return detail?.climb }
        return coordinator.climbSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
    }

    private var climbUpdatedAt: Date? {
        coordinator.climbUpdatedAt(nodeId: item.node.id, runKey: item.run.runKey)
    }

    private var pipelineSnapshot: PipelineSnapshot? {
        guard !accessDenied else { return nil }
        if preview != nil { return detail?.pipeline }
        return coordinator.pipelineSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
    }

    private var pipelineUpdatedAt: Date? {
        coordinator.pipelineUpdatedAt(nodeId: item.node.id, runKey: item.run.runKey)
    }

    private var availableStudios: [Studio] {
        climbSnapshot != nil
            ? [.climb, .activity, .diff, .eyes, .digest]
            : [.activity, .diff, .eyes, .digest]
    }

    private var climbPolish: Bool {
        let sample = [
            detail?.goal ?? item.run.goal,
            pipelineSnapshot?.goal ?? "",
            pipelineSnapshot?.nextAction ?? "",
            pipelineSnapshot?.criteria.map(\.name).joined(separator: " ") ?? "",
            climbSnapshot?.objective.guards.joined(separator: " ") ?? "",
        ].joined(separator: " ")
        return PipelinePresentation.preferPolish(text: sample)
    }

    private var matchingInboxItem: FederatedInboxItem? {
        guard let qid = detail?.openQuestion?.questionId else { return nil }
        return coordinator.inboxItems.first {
            $0.node.id == item.node.id
                && $0.item.runKey == item.run.runKey
                && $0.item.openQuestion.questionId == qid
        }
    }

    private var observing: Bool {
        (detail?.status ?? item.run.status) == "OBSERVING"
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if observing, !accessDenied, let pipeline = pipelineSnapshot {
                    ObserverCard(activity: pipeline.activity, observerName: pipeline.pipelineId, host: item.node.displayName,
                                 online: connected && online && loadError == nil, polish: climbPolish)
                }
                if !observing { hero }
                if !observing, let pipeline = pipelineSnapshot {
                    let card = PipelineMissionCard(
                        pipeline: pipeline,
                        openQuestion: detail?.openQuestion,
                        canResolveOpenQuestion: matchingInboxItem != nil && item.node.hasScope("decide"),
                        updatedAt: pipelineUpdatedAt,
                        online: online,
                        connected: connected && online && loadError == nil,
                        polish: climbPolish,
                        hasCharts: climbSnapshot != nil,
                        onOpenCharts: climbSnapshot != nil ? { studio = .climb } : nil,
                        onOpenActivity: { studio = .activity },
                        onOpenDiff: { studio = .diff },
                        onResolveDecision: matchingInboxItem != nil ? { resolvingDecision = true } : nil,
                        onOpenPerfExport: { exportingPerf = true }
                    )
                    if !pipeline.managed && pipeline.activity == nil && ["build", "optimize", "verified"].contains(pipeline.phase) {
                        DisclosureGroup(climbPolish ? "Wynik i koszt misji" : "Outcome and usage") { card }
                            .font(.subheadline.weight(.medium))
                    } else {
                        card
                    }
                }
                if !observing {
                    Picker("Mission studio", selection: $studio) {
                        ForEach(availableStudios, id: \.self) { segment in
                            Text(segment == .climb && climbPolish ? "Wykres" : segment.rawValue).tag(segment)
                        }
                    }
                    .pickerStyle(.segmented)
                }
                if let loadError {
                    Label(loadError, systemImage: "exclamationmark.circle")
                        .foregroundStyle(NestraTheme.amber).font(.footnote)
                }
                if let detail {
                    if detail.status != "OBSERVING" { panel(detail) }
                } else if loadError == nil {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .padding(.horizontal, 18)
            .padding(.bottom, 24)
            .frame(maxWidth: 760)
            .frame(maxWidth: .infinity)
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        .navigationTitle(observing ? (climbPolish ? "Aktywność T3" : "T3 activity") : "Mission")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if preview == nil, online, let current = coordinator.federatedRun(nodeId: item.node.id, runKey: item.run.runKey),
                   current.node == item.node, current.run.runId == item.run.runId, current.canArchive,
                   detail?.isRunning == false, loadError == nil {
                    Button("Archive", systemImage: "archivebox") {
                        Task { await runAction("archive") }
                    }
                    .disabled(isMutating)
                }
            }
        }
        .task(id: item.id) {
            await reload()
            if preview == nil, !accessDenied { await listenSSE() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { wasBackgrounded = true }
            if phase == .active, wasBackgrounded {
                wasBackgrounded = false
                if preview == nil, !accessDenied {
                    Task { await reload() }
                }
            }
        }
        // The last journal event can precede release of the runner lock. Reconcile
        // with foreground polling even when the stream has gone quiet.
        .task(id: coordinator.nodeStatuses[item.node.id]?.lastUpdated) {
            guard preview == nil, online, !accessDenied, let summary else { return }
            if let detail {
                guard detail.status != summary.status || detail.isRunning != summary.isRunning || loadError != nil else { return }
            } else if loadError == nil {
                return // Initial load is already in progress.
            }
            await reload()
        }
        .refreshable {
            await reload()
            refreshID = UUID()
        }
        .sheet(isPresented: $consulting) {
            NavigationStack {
                VStack(spacing: 0) {
                    ConsultThread(coordinator: coordinator, item: item)
                }
                .background(NestraTheme.canvas)
                .navigationTitle("Consult")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Done") { consulting = false } }
            }
        }
        .sheet(isPresented: $resolvingDecision) {
            if let inboxItem = matchingInboxItem {
                NavigationStack {
                    SeamResolveView(coordinator: coordinator, item: inboxItem)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button(climbPolish ? "Zamknij" : "Done") { resolvingDecision = false }
                            }
                        }
                }
            }
        }
        .sheet(isPresented: $exportingPerf) {
            NavigationStack {
                PerformanceExportView(polish: climbPolish)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) {
                            Button(climbPolish ? "Zamknij" : "Done") { exportingPerf = false }
                                .accessibilityIdentifier("pipeline-close-perf-export")
                        }
                    }
            }
        }
    }

    private var hero: some View {
        let run = summary ?? item.run
        let status = pipelineSnapshot?.managed == true ? (pipelineSnapshot?.normalizedStatus ?? run.status) : (detail?.status ?? run.status)
        let goal = detail?.goal ?? item.missionTitle
        let done = detail?.milestonesDone ?? run.milestonesDone
        let total = detail?.milestonesTotal ?? run.milestonesTotal
        let running = pipelineSnapshot?.managed == true ? status == "RUNNING" : (detail?.hasLiveActivity ?? run.hasLiveActivity)
        let resume = (detail?.sessionsUsed ?? 0) > 0 || ["BLOCKED", "INTERRUPTED", "STALLED"].contains(status)
        let canControl = running || resume || detail?.isExplicitlyReadyForInitialStart == true
        return VStack(alignment: .leading, spacing: 16) {
            HStack {
                if !online || loadError != nil {
                    Label(online ? "Status unavailable" : "Offline", systemImage: "exclamationmark.circle")
                        .font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
                } else {
                    StatusPill(status: status == "RUNNING" && !running ? "PAUSED" : status)
                }
                Spacer()
                Label(item.node.displayName, systemImage: "desktopcomputer")
                    .font(NestraTheme.Typography.label).lineLimit(1).foregroundStyle(NestraTheme.muted)
            }
            let heading = Text(goal.isEmpty ? item.missionTitle : goal)
                .font(NestraTheme.Typography.title)
                .tracking(-0.4)
            if expanded {
                heading.fixedSize(horizontal: false, vertical: true)
                Button("Show less") { expanded = false }.font(.subheadline.bold()).foregroundStyle(NestraTheme.cyan)
            } else {
                ViewThatFits(in: .vertical) {
                    heading.fixedSize(horizontal: false, vertical: true)
                    VStack(alignment: .leading) {
                        heading.lineLimit(3)
                        Button("Full goal") { expanded = true }.font(.subheadline.bold()).foregroundStyle(NestraTheme.cyan)
                    }
                }
                .frame(maxHeight: headingLimit, alignment: .topLeading)
            }
            if let climbSnapshot {
                Text(HillClimbPresentation.statusLabel(climbSnapshot.normalizedStatus, polish: climbPolish))
                    .font(.footnote.weight(.medium)).foregroundStyle(NestraTheme.muted)
            }
            if climbSnapshot == nil, let detail, !card.sections.isEmpty {
                RunCardSections(card.sections, values: RunCardValues(detail), polish: climbPolish) {
                    if !detail.milestones.isEmpty {
                        MilestoneRail(steps: detail.milestones, done: done, showCount: !card.sections.contains(.progress))
                    }
                }
                .tint(NestraTheme.cyan)
            }
            if climbSnapshot == nil {
                if let steps = detail?.milestones, !steps.isEmpty {
                    if !card.sections.contains(.milestones) {
                        MilestoneRail(steps: steps, done: done, showCount: !card.sections.contains(.progress))
                    }
                } else if !card.sections.contains(.progress) {
                    MilestoneProgressBar(completed: done, total: total)
                }
            }
            if climbSnapshot == nil, !running, let reason = detail?.reason ?? run.reason, !reason.isEmpty {
                Text(humanizeRunReason(reason)).font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            let promoteLaunch = pipelineSnapshot?.managed != true && !running && status != "OBSERVING" && status != "COMPLETED" && item.node.hasScope("decide")
            HStack(spacing: 10) {
                if promoteLaunch && (climbSnapshot == nil || climbSnapshot?.normalizedStatus == "READY") {
                    Button {
                        Task { await runAction(resume ? "resume" : "start") }
                    } label: {
                        Label(resume ? "Resume" : "Start", systemImage: "play.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                    .disabled(!online || isMutating || detail == nil || loadError != nil || !canControl)

                    Button { consulting = true } label: {
                        Label(climbSnapshot != nil && climbPolish ? "Zapytaj" : "Consult", systemImage: "bubble.left.and.text.bubble.right")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraSecondaryButtonStyle())
                    .disabled(!item.node.hasScope("chat"))
                } else {
                    Button { consulting = true } label: {
                        Label(climbSnapshot != nil && climbPolish ? "Zapytaj" : "Consult", systemImage: "bubble.left.and.text.bubble.right")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                    .disabled(!item.node.hasScope("chat"))
                    if pipelineSnapshot?.managed != true && climbSnapshot == nil && status != "OBSERVING" && status != "COMPLETED" && item.node.hasScope("decide") {
                        Button {
                            Task { await runAction("stop") }
                        } label: {
                            Label("Stop", systemImage: "stop.fill")
                                .foregroundStyle(NestraTheme.rose)
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(NestraSecondaryButtonStyle())
                        .disabled(!online || isMutating || detail == nil || loadError != nil || !canControl)
                    }
                }
            }
            if !online {
                Text("Offline · Reconnect to your Mac to make changes.")
                    .font(.footnote).foregroundStyle(NestraTheme.amber)
            } else if !item.node.hasScope("decide") && !item.node.hasScope("admin") {
                Text("This device needs approval access to control the mission.")
                    .font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            if let actionError { Text(actionError).font(.footnote).foregroundStyle(NestraTheme.rose) }
        }
        .nestraCard(padding: 18, radius: 24)
    }

    @ViewBuilder private func panel(_ detail: RunDetail) -> some View {
        switch studio {
        case .climb:
            if let snapshot = climbSnapshot {
                let steps = pulse?.liveActivity ?? detail.liveActivity
                if detail.hasLiveActivity && pulse?.isRunning != false && !steps.isEmpty {
                    WorkerPulseCard(steps: steps, connected: connected && online && loadError == nil, polish: climbPolish)
                        .accessibilityIdentifier("climb-worker-activity")
                }
                HillClimbDetailView(
                    coordinator: coordinator,
                    item: item,
                    snapshot: snapshot,
                    updatedAt: climbUpdatedAt,
                    online: online,
                    connected: connected,
                    polish: climbPolish,
                    initialTrial: initialTrial,
                    initialAuthor: initialAuthor,
                    onRefresh: { await reload() },
                    managed: pipelineSnapshot?.managed == true
                )
            } else {
                ContentUnavailableView(
                    climbPolish ? "Brak danych wykresu" : "Chart data unavailable",
                    systemImage: "chart.xyaxis.line"
                )
            }
        case .activity:
            let active = online && loadError == nil && detail.hasLiveActivity &&
                summary?.hasLiveActivity == true && pulse?.isRunning != false
            let steps = pulse?.liveActivity ?? detail.liveActivity
            HStack {
                Text("Activity").font(NestraTheme.Typography.title)
                Spacer()
                if active && connected {
                    LivePulseDot(color: NestraTheme.emerald)
                    Text("Live").font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.emerald)
                } else {
                    Text(activityStatus(detail)).font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
                }
            }
            if active && !steps.isEmpty {
                WorkerPulseCard(steps: steps, connected: connected)
            }
            if detail.journal.isEmpty {
                if !active || steps.isEmpty {
                    Text("Updates will appear when work begins.").foregroundStyle(NestraTheme.muted)
                }
            } else {
                LazyVStack(alignment: .leading, spacing: 16) {
                    ForEach(Array(detail.journal.reversed())) { entry in
                        ActivityRow(entry: entry)
                    }
                }
                .nestraCard()
            }
        case .diff:
            MissionDiff(coordinator: coordinator, item: item, lastEvent: detail.journal.last, refreshID: refreshID)
        case .eyes:
            Text("Living Eyes").font(NestraTheme.Typography.title)
            if detail.evidence.images.isEmpty {
                ContentUnavailableView("No captures yet", systemImage: "photo.on.rectangle",
                                       description: Text("Screenshots will appear here after visual checks."))
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 142), spacing: 12)], spacing: 16) {
                    ForEach(detail.evidence.images, id: \.self) { name in
                        EvidenceTile(coordinator: coordinator, item: item, name: name)
                    }
                }
                .id(refreshID)
            }
        case .digest:
            if let digest = detail.validMorningDigest, online, loadError == nil {
                MorningReport(digest: digest)
            } else {
                ContentUnavailableView("Morning Digest", systemImage: "sun.horizon",
                    description: Text(online ? "A fresh summary appears when the mission pauses or finishes."
                                           : "Reconnect to check for a fresh summary."))
            }
        }
    }

    private func activityStatus(_ detail: RunDetail) -> String {
        if !online { return "Offline" }
        if loadError != nil { return "Updates unavailable" }
        switch detail.status {
        case "COMPLETED": return "Completed"
        case "READY": return "Ready"
        case "WAITING_FOR_OWNER": return "Awaiting your answer"
        case "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": return "Limit reached"
        case "BLOCKED", "STALLED": return "Blocked"
        case "INTERRUPTED", "STOPPED": return "Stopped"
        case "RUNNING" where detail.isRunning: return connected ? "Updating…" : "Reconnecting…"
        default: return "Paused"
        }
    }

    private func denyAccess(_ error: Error) {
        requestID = UUID()
        accessDenied = true
        connected = false
        detail = nil
        pulse = nil
        coordinator.clearClimbSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
        coordinator.clearPipelineSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
        loadError = mobileMessage(error)
    }

    private func reload() async {
        if let preview {
            detail = preview.details[item.run.runKey]
            if let detail { card.receive(detail) }
            connected = item.run.isRunning
            if detail == nil { loadError = "Mission details unavailable." }
            return
        }
        let request = UUID()
        requestID = request
        do {
            let api = try coordinator.client(for: item.node)
            let value = try await api.fetchRunDetail(runKey: item.run.runKey)
            guard !Task.isCancelled, requestID == request else { return }
            guard value.runKey == item.run.runKey, value.runId == item.run.runId else {
                detail = nil
                loadError = "This mission changed. Open it again from Work."
                return
            }
            card.receive(value)
            detail = value
            coordinator.recordClimbSnapshotFromDetail(value, nodeId: item.node.id)
            coordinator.recordPipelineSnapshotFromDetail(value, nodeId: item.node.id)
            if value.climb != nil || coordinator.climbSnapshot(nodeId: item.node.id, runKey: item.run.runKey) != nil {
                _ = try await coordinator.refreshClimbSnapshot(on: item.node, runKey: item.run.runKey)
                guard !Task.isCancelled, requestID == request else { return }
                if !didSelectInitialStudio {
                    didSelectInitialStudio = true
                    studio = .climb
                }
            }
            accessDenied = false
            loadError = nil
        } catch {
            guard !Task.isCancelled, requestID == request else { return }
            if HillClimbPresentation.lostAccess(error) {
                denyAccess(error)
                return
            }
            loadError = mobileMessage(error)
        }
    }

    private func listenSSE() async {
        let api: NestraAPIClient
        do { api = try coordinator.client(for: item.node) }
        catch {
            if HillClimbPresentation.lostAccess(error) { denyAccess(error) }
            else { loadError = mobileMessage(error) }
            return
        }
        var cursor: String?
        defer { connected = false; pulse = nil }
        while !Task.isCancelled && !accessDenied {
            do {
                for try await event in api.streamEvents(runKey: item.run.runKey, lastEventId: cursor) {
                    guard !Task.isCancelled, !accessDenied else { return }
                    connected = true
                    if let id = event.id { cursor = id }
                    if let pipeline = event.pipelineUpdate(nodeId: item.node.nodeId, runKey: item.run.runKey) {
                        coordinator.applyPipelineStreamSnapshot(pipeline, nodeId: item.node.id, runKey: item.run.runKey)
                    } else if let climb = event.climbUpdate(nodeId: item.node.nodeId, runKey: item.run.runKey) {
                        let merge = coordinator.applyClimbStreamSnapshot(climb, nodeId: item.node.id, runKey: item.run.runKey)
                        if !didSelectInitialStudio {
                            didSelectInitialStudio = true
                            studio = .climb
                        }
                        if merge == .appliedWithGap {
                            _ = try await coordinator.refreshClimbSnapshot(on: item.node, runKey: item.run.runKey)
                        }
                    } else if let update = event.liveActivityUpdate(nodeId: item.node.nodeId, runKey: item.run.runKey) {
                        pulse = update
                        if detail?.isRunning != update.isRunning { await reload() }
                    } else if event.shouldTriggerDetailRefresh {
                        await reload()
                    }
                }
            } catch {
                guard !Task.isCancelled else { return }
                if HillClimbPresentation.lostAccess(error) {
                    denyAccess(error)
                    return
                }
            }
            guard !Task.isCancelled, !accessDenied else { return }
            await reload()
            connected = false
            pulse = nil
            try? await Task.sleep(for: .seconds(2))
        }
    }

    private func runAction(_ action: String) async {
        guard !isMutating else { return }
        isMutating = true
        actionError = nil
        defer { isMutating = false }
        do {
            if action == "archive" {
                try await coordinator.archiveRun(node: item.node, runKey: item.run.runKey)
                dismiss()
                return
            }
            _ = try await coordinator.triggerRunAction(node: item.node, runKey: item.run.runKey, action: action)
            await reload()
        } catch { actionError = mobileMessage(error) }
    }
}

private struct WorkerPulseCard: View {
    let steps: [LiveActivityStep]
    let connected: Bool
    var polish = false
    @State private var expanded = false

    private func localized(_ text: String) -> String {
        guard polish else { return text }
        let labels = ["Proposal": "Propozycja", "Trial review": "Ocena próby", "Final review": "Ocena końcowa",
                      "Waiting for model": "Oczekiwanie na model", "Connected": "Połączono", "Planning": "Planowanie",
                      "Tool activity": "Praca z narzędziem", "Working": "Praca w toku", "Receiving response": "Odbieranie odpowiedzi",
                      "Received result": "Odebrano wynik", "Call finished": "Zakończono", "Call stopped": "Przerwano"]
        return text.components(separatedBy: " · ").map { item in
            if let label = labels[item] { return label }
            let parts = item.split(separator: " ", maxSplits: 1)
            if parts.count == 2, let count = Int(parts[0]),
               let label = ["updates": "Zdarzenia", "tool events": "Zdarzenia narzędzi", "tokens": "Tokeny"][String(parts[1])] {
                return "\(label): \(count)"
            }
            return item
        }.joined(separator: " · ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                if connected { LivePulseDot(color: NestraTheme.cyan) }
                Text(connected ? (polish ? "Teraz" : "Happening Now") : (polish ? "Ostatnia aktywność" : "Recent activity"))
                    .font(NestraTheme.Typography.heading)
                Spacer()
                if let ts = steps.last?.ts,
                   let date = (try? Date(ts, strategy: .iso8601.time(includingFractionalSeconds: true))) ??
                    (try? Date(ts, strategy: .iso8601)) {
                    Text(date, style: .relative)
                        .environment(\.locale, Locale(identifier: polish ? "pl_PL" : "en_US"))
                        .font(.caption.monospacedDigit()).foregroundStyle(NestraTheme.muted)
                }
            }
            ForEach(steps.suffix(expanded ? 12 : 3).reversed()) { step in
                let tint = step.actor == "Neon" ? NestraTheme.amber : NestraTheme.cyan
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(step.actor)
                        .font(NestraTheme.Typography.label)
                        .foregroundStyle(tint)
                        .padding(.horizontal, 8).padding(.vertical, 4)
                        .background(tint.opacity(0.10), in: Capsule())
                        .fixedSize()
                    Text(localized(step.summary))
                        .font(.subheadline)
                        .foregroundStyle(step.id == steps.last?.id ? NestraTheme.ink : NestraTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
            if steps.count > 3 {
                Button(expanded ? (polish ? "Pokaż mniej" : "Show fewer steps") : (polish ? "Pokaż wszystkie kroki" : "Show all \(steps.count) steps")) {
                    expanded.toggle()
                }
                .font(.footnote.weight(.semibold))
                .foregroundStyle(NestraTheme.cyan)
            }
        }
        .nestraCard()
    }
}

private struct MilestoneRail: View {
    let steps: [MilestoneView]
    let done: Int
    let showCount: Bool
    @State private var inspected: String?

    private var current: MilestoneView? {
        steps.first { $0.status == "IN_PROGRESS" || $0.status == "RUNNING" }
            ?? steps.first { $0.status != "DONE" } ?? steps.last
    }

    var body: some View {
        let selected = steps.first { $0.id == inspected } ?? current
        VStack(alignment: .leading, spacing: 8) {
            ScrollViewReader { reader in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 0) {
                        ForEach(steps) { step in
                            let done = step.status == "DONE"
                            let focused = selected?.id == step.id
                            let tint = done ? NestraTheme.emerald : step.id == current?.id ? NestraTheme.cyan : NestraTheme.muted
                            Button { inspected = step.id } label: {
                                HStack(spacing: 0) {
                                    Rectangle().fill(step.id == steps.first?.id ? .clear : NestraTheme.hairline)
                                        .frame(height: 2)
                                    HStack(spacing: 3) {
                                        if done { Image(systemName: "checkmark").imageScale(.small) }
                                        Text(step.id).lineLimit(1).minimumScaleFactor(0.75)
                                    }
                                    .font(NestraTheme.Typography.label)
                                    .foregroundStyle(tint)
                                    .padding(.horizontal, 9).padding(.vertical, 7)
                                    .background(tint.opacity(focused ? 0.18 : 0.08), in: Capsule())
                                    .overlay { Capsule().stroke(focused ? tint : .clear, lineWidth: 1.5) }
                                    .layoutPriority(1)
                                    Rectangle().fill(step.id == steps.last?.id ? .clear : NestraTheme.hairline)
                                        .frame(height: 2)
                                }
                                .containerRelativeFrame(.horizontal, count: min(steps.count, 5), spacing: 0)
                                .frame(minWidth: 58, minHeight: 44)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("\(step.id), \(step.title)")
                            .accessibilityValue(done ? "Complete" : step.id == current?.id ? "Current" : "Upcoming")
                            .accessibilityAddTraits(focused ? .isSelected : [])
                            .id(step.id)
                        }
                    }
                }
                .onChange(of: current?.id, initial: true) { _, id in
                    inspected = nil
                    if let id { reader.scrollTo(id, anchor: .center) }
                }
            }
            if let selected {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: selected.status == "DONE" ? "checkmark.circle.fill" : "scope")
                        .foregroundStyle(selected.status == "DONE" ? NestraTheme.emerald : NestraTheme.cyan)
                    Text(selected.title).font(.subheadline.weight(.medium))
                    Spacer(minLength: 0)
                    if showCount {
                        Text("\(done)/\(steps.count)").font(NestraTheme.Typography.label)
                            .foregroundStyle(NestraTheme.muted).accessibilityLabel("\(done) milestones complete")
                    }
                }
                if selected.status != "DONE", !selected.lastError.isEmpty {
                    Text(humanizeRunReason(selected.lastError)).font(.footnote).foregroundStyle(NestraTheme.rose)
                }
            }
        }
    }
}

private struct ActivityRow: View {
    let entry: JournalEntryView

    // The journal provides event types, not agent identities.
    private var role: (name: String, icon: String, tint: Color) {
        switch entry.event {
        case "CHALLENGE_PASS", "CHALLENGE_FAIL": ("Reviewer", "eye", NestraTheme.amber)
        case "VERIFY_FAIL", "BASE_RED_FAIL": ("Checks", "exclamationmark.circle", NestraTheme.rose)
        case "VERIFY_PASS", "FINAL_VERIFY_PASS", "LIVING_EYES_PASS":
            ("Checks", "checkmark.seal", NestraTheme.emerald)
        case "ANSWER", "QUESTION_ANSWERED", "DECISION_COMMITTED": ("Owner", "person.fill", NestraTheme.amber)
        case "START", "DONE", "WORKER_QUOTA", "QUESTION_OPENED": ("Agent", "sparkles", NestraTheme.cyan)
        default: ("Nestra", "circle.hexagongrid", NestraTheme.muted)
        }
    }

    private var title: String {
        switch entry.event {
        case "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": "Mission limit reached"
        case "BASE_RED_VERIFIED": "Original issue confirmed"
        case "BASE_RED_FAIL": "Initial check needs attention"
        case "WORKER_FAIL": "Agent stopped"
        case "TIMEOUT": "Attempt timed out"
        case "PUSH_NOTIFIED": "Notification requested"
        case "CHALLENGE_IDLE_TIMEOUT": "Review paused after inactivity"
        case "CHALLENGE_RETRY_REQUEST": "Reviewer requested more time"
        case "CHALLENGE_RETRY_APPROVED": "Review extended"
        case "CHALLENGE_RETRY_REJECTED": "Review extension declined"
        case "STALE_WORKER_KILLED": "Previous attempt stopped"
        case "JOURNAL_TAIL_RECOVERED": "Activity history recovered"
        case "REPLAN", "REPLAN_APPLIED": "Plan updated"
        case "REPLAN_REJECTED": "Plan update declined"
        case "WORKER_DONE", "WORKER_PASS", "WORKER_EXIT": "Agent finished"
        case "QUOTA_BACKOFF": "Waiting for capacity"
        case "RECONCILED_DONE": "Milestone recovered"
        case "QUESTION_ANSWERED", "DECISION_CONSUMED": "Answer received"
        case "START": "Work started"
        case "DONE": "Milestone complete"
        case "VERIFY_PASS": "Checks passed"
        case "VERIFY_FAIL": "Checks need attention"
        case "FINAL_VERIFY_PASS": "Final checks passed"
        case "CHALLENGE_PASS": "Review approved"
        case "CHALLENGE_FAIL": "Changes requested"
        case "LIVING_EYES_PASS": "Visual checks passed"
        case "QUESTION_OPENED": "Your input is needed"
        case "WORKER_QUOTA": "Waiting for capacity"
        default: (entry.event ?? "Update").replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Label(role.name, systemImage: role.icon)
                    .foregroundStyle(role.tint)
                    .padding(.horizontal, 9).padding(.vertical, 5)
                    .background(role.tint.opacity(0.10), in: Capsule())
                if let milestone = entry.milestone { Text(milestone) }
                Spacer()
                if let ts = entry.ts,
                   let date = (try? Date(ts, strategy: .iso8601)) ??
                    (try? Date(ts, strategy: .iso8601.time(includingFractionalSeconds: true))) {
                    Text(date.formatted(date: Calendar.current.isDateInToday(date) ? .omitted : .abbreviated,
                                        time: .shortened)).monospacedDigit()
                }
            }
            .font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
            Text(title).font(.headline)
            if let note = entry.note, !note.isEmpty, note != title {
                Text(entry.event == "QUESTION_OPENED" ? note : humanizeRunReason(note)).font(.subheadline).foregroundStyle(NestraTheme.muted)
            }
        }
    }
}

private struct MorningReport: View {
    let digest: MorningDigest

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("Morning Digest", systemImage: "sun.horizon.fill")
                .font(NestraTheme.Typography.title).foregroundStyle(NestraTheme.amber)
            HStack {
                if let status = digest.status { StatusPill(status: status) }
                if let step = digest.milestone { Text(step).font(NestraTheme.Typography.label) }
            }
            if let next = digest.nextDecision {
                Text("Next decision").font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.cyan)
                Text(humanizeRunReason(next)).font(.headline)
            }
            if !digest.blockers.isEmpty {
                Divider()
                ForEach(Array(digest.blockers.enumerated()), id: \.offset) { _, blocker in
                    Label(humanizeRunReason(blocker), systemImage: "exclamationmark.circle")
                        .font(.subheadline).foregroundStyle(NestraTheme.amber)
                }
            }
            Divider()
            Label("Saved Ideas · Observations · \(digest.observationsCaptured)", systemImage: "lightbulb")
                .font(.footnote).foregroundStyle(NestraTheme.muted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .nestraCard()
    }
}

struct MissionDiff: View {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let lastEvent: JournalEntryView?
    let refreshID: UUID
    var supplied: RunChanges? = nil
    @State private var changes: RunChanges?
    @State private var file: String?
    @State private var errorText: String?

    private struct Revision: Equatable {
        let event: JournalEntryView?
        let refresh: UUID
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let errorText {
                Text(errorText).font(.footnote).foregroundStyle(NestraTheme.rose)
            } else if let changes {
                if changes.available && (!changes.files.isEmpty || !changes.diffPreview.isEmpty) {
                    let stat = changes.files.first { $0.path == file }
                    HStack {
                        Text("Changes").font(NestraTheme.Typography.title)
                        Spacer()
                        Text("+\(stat?.insertions ?? changes.totalInsertions)").foregroundStyle(NestraTheme.emerald)
                        Text("−\(stat?.deletions ?? changes.totalDeletions)").foregroundStyle(NestraTheme.rose)
                    }
                    .font(NestraTheme.Typography.code.bold())
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            chip("All files", path: nil)
                            ForEach(changes.files) { stat in
                                chip(stat.path, path: stat.path)
                            }
                        }
                    }
                    let patch = patchPreview(changes)
                    if !patch.isEmpty {
                        ScrollView(.horizontal) {
                            Text(tinted(patch))
                                .font(.system(.caption, design: .monospaced))
                                .lineSpacing(5)
                                .fixedSize(horizontal: true, vertical: true)
                                .textSelection(.enabled)
                                .padding(14)
                        }
                        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
                        .clipShape(RoundedRectangle(cornerRadius: 16))
                    } else {
                        Text("No preview for this file.").foregroundStyle(NestraTheme.muted)
                    }
                    if changes.diffTruncated {
                        Label("Partial preview · Open on your Mac to see all changes.", systemImage: "info.circle")
                            .font(.footnote).foregroundStyle(NestraTheme.amber)
                    }
                } else {
                    ContentUnavailableView(changes.available ? "No changes yet" : "Changes unavailable",
                                           systemImage: "plus.forwardslash.minus")
                }
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .task(id: Revision(event: lastEvent, refresh: refreshID)) {
            if let supplied { changes = supplied; return }
            if let preview {
                changes = preview.changes[item.run.runKey]
                if changes == nil { errorText = "Changes unavailable." }
                return
            }
            do {
                let api = try coordinator.client(for: item.node)
                let updated = try await api.fetchRunChanges(runKey: item.run.runKey)
                guard !Task.isCancelled else { return }
                if !updated.files.contains(where: { $0.path == file }) { file = nil }
                changes = updated
                errorText = nil
            } catch {
                if !Task.isCancelled { errorText = mobileMessage(error) }
            }
        }
    }

    private func chip(_ title: String, path: String?) -> some View {
        Button { file = path } label: {
            Text(title).font(NestraTheme.Typography.label)
                .foregroundStyle(file == path ? NestraTheme.onAction : NestraTheme.muted)
                .padding(.horizontal, 13).padding(.vertical, 9)
                .background(file == path ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Capsule())
                .frame(minHeight: 44)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(file == path ? .isSelected : [])
    }

    private func patchPreview(_ changes: RunChanges) -> String {
        guard let file, let index = changes.files.firstIndex(where: { $0.path == file }) else {
            return changes.diffPreview
        }
        // Both numstat and patch use the same pinned revision, file order and
        // --no-renames. Match boundaries, including quoted paths and deletions.
        let lines = changes.diffPreview.components(separatedBy: "\n")
        let starts = lines.indices.filter { lines[$0].hasPrefix("diff --git ") }
        guard starts.indices.contains(index) else { return changes.files.count == 1 ? changes.diffPreview : "" }
        let end = index + 1 < starts.count ? starts[index + 1] : lines.count
        return lines[starts[index]..<end].joined(separator: "\n")
    }

    private func tinted(_ patch: String) -> AttributedString {
        var result = AttributedString()
        var inHunk = false
        for line in patch.components(separatedBy: "\n") {
            if line.hasPrefix("diff --git ") { inHunk = false }
            if line.hasPrefix("@@") { inHunk = true }
            var part = AttributedString(line + "\n")
            if line.hasPrefix("@@") {
                part.foregroundColor = NestraTheme.cyan
            } else if line.hasPrefix("+") && (inHunk || !line.hasPrefix("+++")) {
                part.foregroundColor = NestraTheme.emerald
            } else if line.hasPrefix("-") && (inHunk || !line.hasPrefix("---")) {
                part.foregroundColor = NestraTheme.rose
            } else {
                part.foregroundColor = inHunk ? NestraTheme.ink : NestraTheme.muted
            }
            result.append(part)
        }
        return result
    }
}

struct EvidenceTile: View {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let name: String
    var fitImage = false
    @State private var image: UIImage?
    @State private var failed = false
    @State private var presented = false

    private var aspect: CGFloat {
        guard let image, image.size.height > 0 else { return 1.5 }
        return max(0.9, min(2, image.size.width / image.size.height))
    }

    var body: some View {
        Button { presented = true } label: {
            VStack(alignment: .leading, spacing: 8) {
                RoundedRectangle(cornerRadius: 14)
                    .fill(NestraTheme.secondarySurface)
                    .aspectRatio(fitImage ? aspect : 0.85, contentMode: .fit)
                    .overlay {
                        if let image {
                            Image(uiImage: image).resizable().scaledToFit()
                        } else if failed {
                            Label("Unavailable", systemImage: "photo").font(.caption)
                        } else {
                            ProgressView()
                        }
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                HStack {
                    Text(humanizeEvidenceName(name)).lineLimit(1).truncationMode(.tail)
                    Spacer()
                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                }
                .font(NestraTheme.Typography.label)
            }
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("evidence-tile-\(name)")
        .disabled(image == nil)
        .task(id: name) {
            guard image == nil else { return }
            if let preview {
                image = preview.image
                return
            }
            do {
                let api = try coordinator.client(for: item.node)
                let data = try await api.fetchEvidencePNG(runKey: item.run.runKey, filename: name)
                guard !Task.isCancelled else { return }
                image = UIImage(data: data)
                failed = image == nil
            } catch { failed = !Task.isCancelled }
        }
        .fullScreenCover(isPresented: $presented) {
            if let image { EvidenceLightbox(image: image, title: humanizeEvidenceName(name)) }
        }
    }
}

private func humanizeEvidenceName(_ filename: String) -> String {
    var stem = (filename as NSString).deletingPathExtension
    for prefix in ["living_eyes_live_", "living_eyes_", "storyboard_"] {
        if stem.hasPrefix(prefix) {
            stem = String(stem.dropFirst(prefix.count))
            break
        }
    }
    stem = stem.replacingOccurrences(of: #"^\d+_"#, with: "", options: .regularExpression)
    let words = stem.split(whereSeparator: { $0 == "_" || $0 == "-" }).map { word -> String in
        let s = String(word)
        return s.prefix(1).uppercased() + s.dropFirst()
    }
    return words.isEmpty ? "Visual check" : words.joined(separator: " ")
}

private struct EvidenceLightbox: View {
    @Environment(\.dismiss) private var dismiss
    let image: UIImage
    let title: String
    @State private var scale: CGFloat = 1
    @GestureState private var pinch: CGFloat = 1
    @State private var offset: CGSize = .zero
    @GestureState private var drag: CGSize = .zero

    private func bounded(_ amount: CGFloat) -> CGFloat { min(max(amount, 1), 8) }

    private func clamped(_ translation: CGSize, in size: CGSize, zoom: CGFloat) -> CGSize {
        let fit = min(size.width / image.size.width, size.height / image.size.height)
        let x = max(0, (image.size.width * fit * zoom - size.width) / 2)
        let y = max(0, (image.size.height * fit * zoom - size.height) / 2)
        return CGSize(width: min(x, max(-x, translation.width)), height: min(y, max(-y, translation.height)))
    }

    var body: some View {
        NavigationStack {
            GeometryReader { proxy in
                let zoom = bounded(scale * pinch)
                let position = CGSize(width: offset.width + drag.width, height: offset.height + drag.height)
                Image(uiImage: image)
                    .resizable().scaledToFit()
                    .frame(width: proxy.size.width, height: proxy.size.height)
                    .scaleEffect(zoom)
                    .offset(clamped(position, in: proxy.size, zoom: zoom))
                    .contentShape(Rectangle())
                    .gesture(MagnifyGesture()
                        .updating($pinch) { value, state, _ in state = value.magnification }
                        .onEnded { value in
                            scale = bounded(scale * value.magnification)
                            offset = clamped(offset, in: proxy.size, zoom: scale)
                        })
                    .simultaneousGesture(DragGesture()
                        .updating($drag) { value, state, _ in state = value.translation }
                        .onEnded { value in
                            let end = CGSize(width: offset.width + value.translation.width,
                                             height: offset.height + value.translation.height)
                            offset = clamped(end, in: proxy.size, zoom: scale)
                        })
                    .onTapGesture(count: 2) {
                        scale = scale > 1 ? 1 : 2.5
                        offset = .zero
                    }
                    .accessibilityLabel(title)
                    .accessibilityAdjustableAction { direction in
                        scale = bounded(scale + (direction == .increment ? 1 : -1))
                        offset = .zero
                    }
            }
            .clipped()
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("\(Int(scale * 100))%") { scale = 1; offset = .zero }
                        .accessibilityLabel("Reset zoom")
                }
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
    }
}

private struct ObserverCard: View {
    let activity: PipelineActivity?
    let observerName: String
    let host: String
    let online: Bool
    let polish: Bool

    private var live: Bool { online && activity?.connected == true }
    private var waiting: Bool { live && activity?.phase == "waiting" }
    private var working: Bool { live && activity?.phase == "running" }

    private var headline: String {
        if !live { return polish ? "Utracono połączenie" : "Connection lost" }
        if waiting { return polish ? "Potrzebna odpowiedź w T3" : "Reply needed in T3" }
        if working && activity?.waitingOnWork == true {
            return polish ? "Czeka na inne zadanie" : "Waiting on another task"
        }
        if working { return polish ? "W trakcie" : "In progress" }
        if activity?.phase == "idle" { return polish ? "Wątek nieaktywny" : "Thread idle" }
        return polish ? "Brak danych o pracy" : "Activity unknown"
    }

    var body: some View {
        let brief = activity?.brief
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label(headline, systemImage: !live ? "wifi.slash" : waiting ? "questionmark.bubble" : working ? "waveform" : "pause.circle")
                    .font(.subheadline.bold())
                    .foregroundStyle(!live || waiting ? NestraTheme.amber : NestraTheme.cyan)
                Spacer()
                Text(activity?.actor ?? "T3").font(.subheadline.bold())
            }

            if let brief {
                Text(verbatim: brief.goal)
                    .font(.title2.bold()).fixedSize(horizontal: false, vertical: true)
                info(working ? (polish ? "Teraz" : "Now") : (polish ? "Ostatni etap" : "Last stage"),
                     brief.current, symbol: "arrow.right.circle")
                if let progress = brief.progress, let done = brief.done, let total = brief.total {
                    HStack {
                        ProgressView(value: progress).tint(NestraTheme.cyan)
                        Text(polish ? "\(done) z \(total)" : "\(done) of \(total)").monospacedDigit().font(.subheadline)
                    }
                }
                if let result = brief.result {
                    info(polish ? "Ostatni wynik" : "Last result", result, symbol: "list.bullet.clipboard")
                }
                if let next = brief.next {
                    info(polish ? "Planowany krok" : "Planned next step", next, symbol: "arrow.turn.down.right")
                }
                if let date = try? Date(brief.recordedAt, strategy: .iso8601) {
                    Label {
                        Text(date, style: .relative) + Text(polish ? " od raportu" : " since report")
                    } icon: { Image(systemName: "clock") }
                    .font(.caption).foregroundStyle(NestraTheme.muted)
                }
            } else {
                Text(verbatim: observerName).font(.title2.bold())
                Text(polish ? "Mac udostępnia tylko stan wątku. Opis zadania i wyniki pojawią się po przesłaniu raportu." : "The Mac is sharing thread status only. Task details and results will appear when a report is shared.")
                    .foregroundStyle(NestraTheme.muted)
            }

            if let activity {
                if let count = activity.backgroundCount, count > 0 {
                    Label(polish ? "Zadania w tle · \(count)" : "Background tasks · \(count)", systemImage: "square.stack.3d.up")
                }
                if let count = activity.openPRCount, count > 0 {
                    Label(polish ? "Otwarte PR · \(count)" : "Open PRs · \(count)", systemImage: "arrow.triangle.branch")
                }
            }
            if waiting || !live {
                Text(!live
                    ? (polish ? "To ostatni znany stan. Praca na Macu może nadal trwać." : "Last known state. Work may still be running on the Mac.")
                    : (polish ? "Otwórz T3 na Macu, żeby odpowiedzieć." : "Open T3 on the Mac to reply."))
                    .foregroundStyle(NestraTheme.amber)
            }
            Divider()
            Label(host, systemImage: "desktopcomputer")
            if let date = activity?.updatedAtDate {
                HStack {
                    Text(polish ? "Ostatnia zmiana w T3" : "Last change in T3")
                    Spacer()
                    if !Calendar.current.isDateInToday(date) {
                        Text(date, style: .date)
                    }
                    Text(date, style: .time)
                }
                .font(.caption)
            }
            Text(polish ? "Sterowanie w T3 na Macu" : "Control this thread in T3 on the Mac")
                .font(.caption).foregroundStyle(NestraTheme.muted)
        }
        .environment(\.locale, Locale(identifier: polish ? "pl_PL" : "en_US"))
        .frame(maxWidth: .infinity, alignment: .leading)
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("t3-observer-card")
    }

    private func info(_ label: String, _ detail: String, symbol: String) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Label(label, systemImage: symbol).font(.caption.bold()).foregroundStyle(NestraTheme.muted)
            Text(verbatim: detail).fixedSize(horizontal: false, vertical: true)
        }
    }
}
