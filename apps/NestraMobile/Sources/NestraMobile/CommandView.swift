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

private let polishTasks = Locale.preferredLanguages.first?.hasPrefix("pl") == true

private struct ProjectFilterSheet: View {
    let studios: [Studio]
    @Binding var selection: Studio?
    @Environment(\.dismiss) private var dismiss
    @State private var search = ""

    var body: some View {
        let term = search.trimmingCharacters(in: .whitespacesAndNewlines)
        let matches = studios.filter { studio in
            term.isEmpty || [studio.project.name, studio.project.label, studio.project.id, studio.node.displayName]
                .contains { $0.localizedStandardContains(term) }
        }.sorted { $0.project.name.localizedStandardCompare($1.project.name) == .orderedAscending }

        NavigationStack {
            List {
                choice(nil)
                Section {
                    ForEach(matches, id: \.self) { choice($0) }
                    if matches.isEmpty {
                        Text(polishTasks ? "Nie znaleziono projektów" : "No matching projects")
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .scrollContentBackground(.hidden).background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle(polishTasks ? "Projekty" : "Projects")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .always),
                        prompt: polishTasks ? "Projekt lub Mac" : "Project or Mac")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(polishTasks ? "Anuluj" : "Cancel") { dismiss() }
                }
            }
        }
    }

    private func choice(_ studio: Studio?) -> some View {
        Button {
            selection = studio
            dismiss()
        } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(studio?.project.name ?? (polishTasks ? "Wszystkie projekty" : "All Projects"))
                        .foregroundStyle(.primary)
                    if let studio {
                        Text(studio.node.displayName).font(.footnote).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                if selection == studio { Image(systemName: "checkmark").foregroundStyle(NestraTheme.neon) }
            }
            .frame(minHeight: 44).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selection == studio ? .isSelected : [])
    }
}

struct CommandView: View {
    let coordinator: NestraCoordinator
    let onCreate: (IdeaVisionHandoff?) -> Void
    @Environment(\.demoPreview) private var preview
    @State private var filter: Studio?
    @State private var choosingProject = false
    @State private var projectIDs: [RunIdentity: String] = [:]
    @State private var filtering = false
    @State private var filterFailed = false
    @State private var refreshID = UUID()
    private let pl = polishTasks

    private var studios: [Studio] {
        coordinator.nodes.flatMap { node in
            (coordinator.projectsByNode[node.id] ?? []).map { Studio(node: node, project: $0) }
        }
    }

    private var visibleRuns: [FederatedRunItem] {
        guard let filter else { return coordinator.runs }
        return coordinator.runs.filter {
            $0.node == filter.node && projectIDs[RunIdentity($0)] == filter.project.id
        }
    }

    private var drafts: [PlanDraft] {
        studios.filter { filter == nil || $0 == filter }.flatMap { studio in
            coordinator.drafts(for: studio.node.id, projectId: studio.project.id)
        }
    }

    var body: some View {
        let plans = drafts
        let runs = visibleRuns
        List {
            OfflineNotice(coordinator: coordinator, nodeID: filter?.node.id)
                .listRowInsets(EdgeInsets()).listRowBackground(Color.clear)
            if filtering {
                ProgressView(pl ? "Wyszukiwanie zadań…" : "Finding tasks…")
            }
            if filterFailed {
                Text(pl ? "Nie udało się przypisać części zadań. Przeciągnij w dół, aby ponowić."
                        : "Some tasks couldn’t be matched. Pull down to retry.")
                    .font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            taskSections(runs, hasPlans: !plans.isEmpty)
            if coordinator.unavailableDraftNodes.contains(where: { filter == nil || filter?.node.id == $0 }) {
                Text(pl ? "Nie udało się odświeżyć części planów." : "Some plans couldn’t be refreshed.")
                    .font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if !plans.isEmpty || (filter == nil && !coordinator.recentlyCommittedDecisions.isEmpty) {
                Section {
                    if !plans.isEmpty {
                        DisclosureGroup {
                            ForEach(plans, id: \.self) { planRow($0) }
                        } label: {
                            summary(pl ? "Plany" : "Plan Drafts", icon: "doc.text", count: plans.count)
                        }
                    }
                    if filter == nil, !coordinator.recentlyCommittedDecisions.isEmpty {
                        decisionHistory
                    }
                }
                .listRowBackground(NestraTheme.surface)
            }
        }
        .id(filter)
        .listStyle(.insetGrouped)
        .listSectionSpacing(.compact)
        .scrollContentBackground(.hidden)
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        // Preserve the Work navigation item for existing journeys. The title
        // button shows the current project and opens the searchable picker.
        .navigationTitle(pl ? "Zadania" : "Work")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) { projectButton }
            ToolbarItemGroup(placement: .topBarTrailing) {
                NavigationLink(value: Workspace.ideas(node: filter?.node, projectID: filter?.project.id)) {
                    Label(pl ? "Zapisane pomysły" : "Saved Ideas", systemImage: "lightbulb")
                }
                .accessibilityIdentifier("Saved Ideas")
                Button { onCreate(filter?.handoff) } label: {
                    Label(pl ? "Nowy plan" : "New Plan", systemImage: "plus")
                }
                .accessibilityIdentifier("New Plan")
            }
        }
        .sheet(isPresented: $choosingProject) {
            ProjectFilterSheet(studios: studios, selection: $filter)
        }
        .refreshable {
            if preview == nil { await coordinator.refreshAndNotify() }
            projectIDs.removeAll()
            refreshID = UUID()
        }
        .onChange(of: studios) { previous, choices in
            // A project slug may be rebound to a different repository.
            if previous.contains(where: { old in
                !choices.contains { old.node == $0.node && old.project.id == $0.project.id &&
                    old.project.projectUid == $0.project.projectUid }
            }) {
                projectIDs.removeAll()
                refreshID = UUID()
            }
            guard let filter else { return }
            self.filter = choices.first {
                $0.node == filter.node && $0.project.id == filter.project.id &&
                    $0.project.projectUid == filter.project.projectUid
            }
        }
        .task(id: FilterQuery(filter: filter, runs: coordinator.runs.map(RunIdentity.init),
                              online: filter.map { coordinator.nodeStatuses[$0.node.id]?.online == true },
                              refresh: refreshID)) {
            await resolveProjects()
        }
    }

    private var projectButton: some View {
        let all = pl ? "Wszystkie projekty" : "All Projects"
        return Button { choosingProject = true } label: {
            VStack(spacing: 1) {
                Text(pl ? "Zadania" : "Tasks").font(.headline).foregroundStyle(NestraTheme.ink)
                if !studios.isEmpty {
                    HStack(spacing: 4) {
                        Text(filter?.project.name ?? all).lineLimit(1)
                        Image(systemName: "chevron.down").font(.caption2.bold())
                    }.font(.caption.weight(.medium))
                }
            }
            .frame(minHeight: 44)
        }
        .disabled(studios.isEmpty)
        .accessibilityLabel(pl ? "Zadania, filtruj według projektu" : "Tasks, filter by project")
        .accessibilityValue(filter.map { "\($0.project.name) · \($0.node.displayName)" } ?? all)
        .accessibilityIdentifier("work-project-filter")
    }

    private struct RunIdentity: Hashable {
        let node: PairedNodeConfig
        let key: String
        let id: String

        init(_ mission: FederatedRunItem) {
            node = mission.node
            key = mission.run.runKey
            id = mission.run.runId
        }
    }

    private struct FilterQuery: Equatable {
        let filter: Studio?
        let runs: [RunIdentity]
        let online: Bool?
        let refresh: UUID
    }

    // Only the detail API knows the registered project. Reuse matches when switching
    // projects on the same Mac, but never across pairings, run replacements or refreshes.
    private func resolveProjects() async {
        filterFailed = false
        filtering = filter != nil
        guard let filter else { return }
        for mission in coordinator.runs where mission.node == filter.node {
            let identity = RunIdentity(mission)
            guard projectIDs[identity] == nil else { continue }
            let detail = await mission.snapshot(coordinator, preview)
            guard !Task.isCancelled else { return }
            if let project = detail?.projectId {
                projectIDs[identity] = project
            } else if detail == nil {
                filterFailed = true
            }
        }
        filtering = false
    }

    private enum Grouping { case attention, running, ready, observing, completed, history }

    private func grouping(_ item: FederatedRunItem) -> Grouping {
        if item.run.ownerPriority <= 1 { return .attention }
        if item.run.hasLiveActivity && online(item) { return .running }
        switch item.run.status {
        case "READY" where online(item): return .ready
        case "OBSERVING": return .observing
        case "COMPLETED": return .completed
        default: return .history
        }
    }

    @ViewBuilder private func taskSections(_ runs: [FederatedRunItem], hasPlans: Bool) -> some View {
        let questions = coordinator.inboxItems.filter { entry in
            filter == nil || runs.contains(where: entry.matches)
        }
        let open = questions.filter { $0.deliveryState == .open }
        let queued = questions.filter { $0.deliveryState == .queued }
        let remaining = runs.filter { run in !questions.contains(where: { $0.matches(run) }) }
        let groups = Dictionary(grouping: remaining, by: grouping)
        let attention = groups[.attention] ?? []
        let completed = (groups[.completed] ?? []).sorted { ($0.run.approvedAt ?? "") > ($1.run.approvedAt ?? "") }
        let recent = completed.prefix(3)
        let past = (groups[.history] ?? []) + completed.dropFirst(recent.count)

        if !open.isEmpty || !attention.isEmpty {
            Section {
                ForEach(open) { entry in
                    questionRow(entry)
                        .listRowBackground(entry.id == open.first?.id ? NestraTheme.amber.opacity(0.10) : NestraTheme.surface)
                }
                ForEach(attention) { item in
                    let focus = open.isEmpty && item.id == attention.first?.id
                    runRow(item)
                        .listRowBackground(focus ? NestraTheme.amber.opacity(0.10) : NestraTheme.surface)
                }
            } header: {
                heading(pl ? "Wymaga Twojej uwagi" : "Needs you", count: open.count + attention.count)
                    .foregroundStyle(NestraTheme.amber)
            }
        }
        if !queued.isEmpty || (filter == nil && coordinator.pendingDecisionCount > 0) {
            Section {
                ForEach(queued) { questionRow($0) }
                if queued.isEmpty {
                    Label(pl ? "Czekam na potwierdzenie z Maca" : "Waiting for Mac confirmation", systemImage: "clock")
                        .font(.subheadline)
                }
            }
            .listRowBackground(NestraTheme.surface)
        }
        group(pl ? "W toku" : "Running", runs: groups[.running] ?? [])
        group(pl ? "Gotowe do uruchomienia" : "Ready to start", runs: groups[.ready] ?? [])
        group(pl ? "T3 · Tylko podgląd" : "T3 · Read only", runs: groups[.observing] ?? [])
        if !recent.isEmpty {
            Section {
                ForEach(recent) { item in
                    NavigationLink(value: item) {
                        Label {
                            Text(item.missionTitle).font(.subheadline).lineLimit(1)
                            if let name = host(item.node) {
                                Text(name).font(.caption).foregroundStyle(NestraTheme.muted)
                            }
                        } icon: {
                            Image(systemName: "checkmark.circle.fill").foregroundStyle(NestraTheme.emerald)
                        }
                    }
                    .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
                }
            } header: {
                Text(pl ? "Ostatnio ukończone" : "Recently completed").textCase(nil).font(.headline)
            }
            .listRowBackground(NestraTheme.surface)
        }
        if !past.isEmpty {
            Section {
                DisclosureGroup {
                    ForEach(past) { runRow($0) }
                } label: {
                    summary(pl ? "Historia zadań" : "Task history", icon: "clock.arrow.circlepath", count: past.count)
                }
            }
            .listRowBackground(NestraTheme.surface)
        }
        let nodes = filter.map { [$0.node] } ?? coordinator.nodes
        if runs.isEmpty && questions.isEmpty && !hasPlans && !filtering && !filterFailed &&
            nodes.allSatisfy({ coordinator.nodeStatuses[$0.id]?.online == true }) {
            Section {
                ContentUnavailableView {
                    Label(pl ? "Brak zadań" : "No tasks yet", systemImage: "checklist")
                } actions: {
                    if filter != nil {
                        Button(pl ? "Pokaż wszystkie projekty" : "Show all projects") { filter = nil }
                    } else {
                        Button(pl ? "Utwórz plan" : "Create a plan") { onCreate(nil) }
                    }
                }
            }.listRowBackground(Color.clear)
        }
    }

    private func online(_ item: FederatedRunItem) -> Bool {
        coordinator.nodeStatuses[item.node.id]?.online == true
    }

    @ViewBuilder private func group(_ title: String, runs: [FederatedRunItem]) -> some View {
        if !runs.isEmpty {
            Section {
                ForEach(runs) { runRow($0) }
            } header: { heading(title, count: runs.count) }
            .listRowBackground(NestraTheme.surface)
        }
    }

    private func heading(_ title: String, count: Int) -> some View {
        HStack {
            Text(title)
            if count > 1 { Text(count, format: .number).foregroundStyle(NestraTheme.muted) }
        }
        .textCase(nil).font(.headline).accessibilityAddTraits(.isHeader)
    }

    private func summary(_ title: String, icon: String, count: Int) -> some View {
        HStack {
            Label(title, systemImage: icon)
            Spacer()
            Text(count, format: .number).font(.subheadline.monospacedDigit()).foregroundStyle(NestraTheme.muted)
        }.frame(minHeight: 36)
    }

    private func questionRow(_ entry: FederatedInboxItem) -> some View {
        let queued = entry.deliveryState == .queued
        let task = coordinator.runs.first(where: entry.matches)
        return NavigationLink(value: entry) {
            TaskLabel(title: entry.item.openQuestion.prompt,
                      subtitle: queued ? (pl ? "Czeka na potwierdzenie z Maca" : "Waiting for Mac confirmation")
                                       : task?.missionTitle,
                      host: host(entry.node), icon: queued ? "clock" : "questionmark.bubble.fill",
                      color: queued ? NestraTheme.muted : NestraTheme.amber)
        }
    }

    private func host(_ node: PairedNodeConfig) -> String? {
        filter == nil && coordinator.nodes.count > 1 ? node.displayName : nil
    }

    private func runRow(_ item: FederatedRunItem) -> some View {
        let run = item.run
        let live = online(item) && run.hasLiveActivity
        let status = online(item) ? (run.status == "RUNNING" && !live ? "PAUSED" : run.status) : "OFFLINE"
        let state = presentation(status)
        let subtitle: String?
        if live && run.milestonesTotal > 0 {
            subtitle = (pl ? "Etapy" : "Milestones") + " · \(run.milestonesDone)/\(run.milestonesTotal)"
        } else {
            // Section headers already identify these states.
            subtitle = live || status == "READY" ? nil : state.title
        }
        return NavigationLink(value: item) {
            TaskLabel(title: item.missionTitle, subtitle: subtitle, host: host(item.node),
                      icon: state.icon, color: state.color,
                      progress: live && run.milestonesTotal > 0 ? Double(run.milestonesDone) / Double(run.milestonesTotal) : nil)
        }
        .modifier(RunArchiveMenu(coordinator: coordinator, item: item))
    }

    private func planRow(_ draft: PlanDraft) -> some View {
        let phase = coordinator.lifecyclePhase(for: draft)
        let state = presentation(phase.badgeStatus(online: coordinator.nodeStatuses[draft.nodeId]?.online == true))
        let name = coordinator.projectsByNode[draft.nodeId]?.first { $0.id == draft.projectId }?.name
        return NavigationLink(value: draft) {
            TaskLabel(title: draft.goal, subtitle: state.title, host: filter == nil ? name : nil,
                      icon: "doc.text", color: state.color)
        }
    }

    private var decisionHistory: some View {
        let records = coordinator.recentlyCommittedDecisions
        return DisclosureGroup {
            ForEach(records) { record in
                VStack(alignment: .leading, spacing: 4) {
                    let task = coordinator.federatedRun(nodeId: record.nodeId, runKey: record.runKey)
                    if let task, task.run.runId == record.runId {
                        Text(task.missionTitle).font(.subheadline.bold()).lineLimit(2)
                    }
                    if record.wasSuperseded {
                        Text(pl ? "Mac zapisał inną odpowiedź." : "Your Mac saved another answer.")
                            .foregroundStyle(NestraTheme.amber)
                    }
                    Text(record.answer)
                    Text("\(record.nodeName) · \(record.committedAt.formatted(date: .abbreviated, time: .shortened))")
                        .foregroundStyle(NestraTheme.muted)
                }.font(.footnote)
            }
        } label: {
            summary(pl ? "Ostatnie decyzje" : "Recent decisions", icon: "checkmark.bubble", count: records.count)
        }
    }

    private func presentation(_ status: String) -> (title: String?, icon: String, color: Color) {
        switch status {
        case "RUNNING": (pl ? "W toku" : "Running", "waveform", NestraTheme.neon)
        case "WAITING_FOR_OWNER": (pl ? "Czeka na decyzję" : "Awaiting decision", "hand.raised", NestraTheme.amber)
        case "BLOCKED", "STALLED": (pl ? "Zablokowane" : "Blocked", "exclamationmark.circle", NestraTheme.amber)
        case "APPROVED", "APPROVED_UNLINKED": (pl ? "Zatwierdzono" : "Approved", "checkmark", NestraTheme.neon)
        case "READY", "APPROVED_READY": (pl ? "Gotowe do uruchomienia" : "Ready to start", "play.circle", NestraTheme.neon)
        case "OBSERVING": (nil, "eye", NestraTheme.muted)
        case "COMPLETED": (pl ? "Ukończono" : "Completed", "checkmark.circle.fill", NestraTheme.emerald)
        case "CANCELLED", "CANCELED": (pl ? "Anulowano" : "Cancelled", "xmark.circle", NestraTheme.muted)
        case "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": (pl ? "Osiągnięto limit" : "Limit reached", "hourglass", NestraTheme.rose)
        case "INTERRUPTED", "IN_PROGRESS", "PAUSED": (pl ? "Wstrzymano" : "Paused", "pause.circle", NestraTheme.muted)
        case "STOPPED": (pl ? "Zatrzymano" : "Stopped", "stop.circle", NestraTheme.muted)
        case "FAILED", "ERROR", "CORRUPT": (pl ? "Błąd" : "Failed", "exclamationmark.triangle", NestraTheme.rose)
        case "DRAFT": (pl ? "Szkic" : "Draft", "doc.text", NestraTheme.muted)
        case "OFFLINE": ("Offline", "wifi.slash", NestraTheme.muted)
        default: (pl ? "Brak informacji o stanie" : "Status unavailable", "questionmark.circle", NestraTheme.muted)
        }
    }
}

private struct TaskLabel: View {
    let title: String
    let subtitle: String?
    let host: String?
    let icon: String
    let color: Color
    var progress: Double? = nil
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: icon).foregroundStyle(color).frame(width: 34, height: 34)
                .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 10)).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.callout.weight(.medium)).lineLimit(typeSize.isAccessibilitySize ? nil : 2)
                let detail = [subtitle, host].compactMap { $0 }.joined(separator: " · ")
                if !detail.isEmpty {
                    Text(detail).font(.footnote).foregroundStyle(NestraTheme.muted)
                        .lineLimit(typeSize.isAccessibilitySize ? nil : 1)
                }
                if let progress { ProgressView(value: progress).tint(color).accessibilityHidden(true) }
            }
        }
        .frame(minHeight: 44)
        .padding(.vertical, 2)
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
    var nodeID: String? = nil

    var body: some View {
        ForEach(coordinator.nodes) { node in
            if nodeID == nil || node.id == nodeID, let state = coordinator.nodeStatuses[node.id],
               !state.online || state.errorMessage != nil {
                HStack(spacing: 12) {
                    if state.unauthorized {
                        Label(polishTasks ? "\(node.displayName) zablokowany. Sparuj urządzenie ponownie."
                                          : "\(node.displayName) locked. Pair this device again.", systemImage: "lock")
                    } else if state.online, let message = state.errorMessage {
                        Label(message, systemImage: "lock")
                    } else if state.errorMessage == nil {
                        ProgressView()
                        Text(polishTasks ? "Łączenie z \(node.displayName)…" : "Connecting to \(node.displayName)…")
                    } else {
                        Image(systemName: "wifi.slash").foregroundStyle(NestraTheme.amber)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("\(node.displayName) offline").bold()
                            if state.usingOfflineCache, let updated = state.lastUpdated {
                                let date = updated.formatted(date: .abbreviated, time: .shortened)
                                Text(polishTasks ? "Ostatnio: \(date) · Tylko podgląd" : "Last seen \(date) · View only")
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
        if goal.isEmpty || goal == "Untitled mission" { return polishTasks ? "Zadanie bez nazwy" : "Untitled mission" }
        return goal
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
                    Button(polishTasks ? "Archiwizuj" : "Archive", systemImage: "archivebox") {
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
            .alert(polishTasks ? "Nie udało się zarchiwizować zadania" : "Couldn’t archive mission", isPresented: Binding(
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
