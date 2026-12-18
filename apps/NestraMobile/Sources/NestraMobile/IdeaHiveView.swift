import NestraCore
import SwiftUI

struct IdeaHiveView: View {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    let attaching: Bool
    let onSelect: (PairedNodeConfig, RegisteredProject, TurnContext) -> Void
    let onHandoffToVision: (IdeaVisionHandoff) -> Void

    init(coordinator: NestraCoordinator, node: PairedNodeConfig, projectId: String?, attaching: Bool,
         onSelect: @escaping (PairedNodeConfig, RegisteredProject, TurnContext) -> Void,
         onHandoffToVision: @escaping (IdeaVisionHandoff) -> Void) {
        self.coordinator = coordinator
        self.attaching = attaching
        self.onSelect = onSelect
        self.onHandoffToVision = onHandoffToVision
        _selectedNodeId = State(initialValue: node.id)
        _selectedProjectId = State(initialValue: projectId)
    }

    enum FilterTab: String, CaseIterable, Identifiable {
        case all = "All"
        case mine = "Mine"
        case agents = "Agents"
        case candidates = "Candidates"
        case recurring = "Recurring"

        var id: String { rawValue }
    }

    @State private var selectedNodeId: String?
    @State private var selectedProjectId: String?
    @State private var activeFilter: FilterTab = .all
    @State private var includeStale = false
    @State private var selectedIdeaIds: Set<String> = []
    @State private var selectionEpoch = 0

    private enum Field { case text, context }
    @FocusState private var focus: Field?
    @State private var detailsVisible = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var draftIdeaText = ""
    @State private var draftIdeaKind = "idea"
    @State private var draftIdeaWhy = ""
    @State private var captureError: String?
    @State private var isCapturing = false

    // Candidate sheet state
    @State private var candidateTarget: ProjectIdea?
    @State private var candidateVersion = ""
    @State private var candidateNote = ""

    @State private var loadingID: UUID?
    @State private var statusMessage: String?

    private struct Query: Equatable {
        let mac: String?
        let project: String?
        let uid: String?
        let filter: FilterTab
        let includeStale: Bool
    }

    private var query: Query {
        Query(mac: selectedNode?.id, project: activeProjectId, uid: project?.projectUid,
              filter: activeFilter, includeStale: includeStale)
    }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 14) {
                if project != nil {
                    if preview == nil, let node = selectedNode, let project, node.hasScope("read") {
                        FrictionInsights(coordinator: coordinator, node: node, project: project, refresh: reloadIdeas)
                            .id([node.id, project.id, project.projectUid ?? ""])
                    }
                    filters
                    if let statusMessage {
                        Text(statusMessage).font(.footnote).foregroundStyle(NestraTheme.muted)
                    }
                    if loadingID != nil && currentIdeas.isEmpty {
                        ProgressView().frame(maxWidth: .infinity)
                    } else if currentIdeas.isEmpty {
                        ContentUnavailableView(activeFilter == .all ? "A place for loose thoughts" : "No matching ideas",
                            systemImage: "lightbulb",
                            description: Text(activeFilter == .all ? "Save a thought above. Your mission keeps running."
                                                                    : "Try a different filter."))
                    } else {
                        ForEach(currentIdeas) { idea in ideaRow(idea) }
                    }
                } else {
                    ContentUnavailableView("Choose a project", systemImage: "folder",
                                           description: Text("Add a project on your Mac to start collecting ideas."))
                }
            }
            .padding(.horizontal, 18)
            .padding(.bottom)
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            if project != nil { composer }
        }
        .safeAreaInset(edge: .bottom) {
            if !selectedIdeaIds.isEmpty && focus == nil { selectionBar }
        }
        .scrollDismissesKeyboard(.interactively)
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle(attaching ? "Attach Idea" : "Saved Ideas")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if focus != nil {
                    Button("Done") { focus = nil }
                } else {
                    options
                }
            }
        }
        .refreshable { await reloadIdeas() }
        .onChange(of: query, initial: true) { old, new in
            if let mac = new.mac, let project = new.project {
                selectedNodeId = mac
                selectedProjectId = project
            }
            guard old != new else { return }
            selectionEpoch += 1
            selectedIdeaIds.removeAll()
            statusMessage = nil
            if old.mac != new.mac || old.project != new.project || old.uid != new.uid {
                candidateTarget = nil
                captureError = nil
            }
        }
        .onChange(of: currentIdeas.map(\.id)) { _, ids in
            selectedIdeaIds.formIntersection(ids)
        }
        .task(id: query) { await reloadIdeas() }
        .sheet(item: $candidateTarget) { idea in
            candidateSheet(for: idea)
        }
    }

    private var selectedNode: PairedNodeConfig? {
        let available = coordinator.nodes.filter { coordinator.projectsByNode[$0.id]?.isEmpty == false }
        return available.first { $0.id == selectedNodeId } ?? available.first
    }

    private var project: RegisteredProject? {
        guard let node = selectedNode else { return nil }
        let projects = coordinator.projectsByNode[node.id] ?? []
        // Project IDs are local to a Mac. Don't carry one over after unpairing.
        if node.id == selectedNodeId, let match = projects.first(where: { $0.id == selectedProjectId }) {
            return match
        }
        return projects.first
    }

    private var activeProjectId: String? { project?.id }
    private var canConsult: Bool { selectedNode?.hasScope("chat") == true }

    private var currentIdeas: [ProjectIdea] {
        guard let node = selectedNode, let pid = activeProjectId else { return [] }
        let raw = coordinator.ideas(for: node.nodeId, projectId: pid)
        switch activeFilter {
        case .all:
            return raw.filter { $0.state != "archived" }
        case .mine:
            return raw.filter { $0.state != "archived" && !$0.isFromAgent }
        case .agents:
            return raw.filter { $0.state != "archived" && $0.isFromAgent }
        case .candidates:
            return raw.filter { $0.state == "candidate" }
        case .recurring:
            return raw.filter { $0.state != "archived" && $0.occurrences >= 2 }
        }
    }

    private var options: some View {
        Menu {
            Button {
                activeFilter = activeFilter == .recurring ? .all : .recurring
            } label: {
                Label("Recurring ideas", systemImage: activeFilter == .recurring ? "checkmark" : "repeat")
            }
            Toggle("Include observations older than 30 days", isOn: $includeStale)
            if let node = selectedNode, let pid = activeProjectId {
                let muted = coordinator.isIdeaCaptureMuted(nodeId: node.id, projectId: pid)
                Section("Up to one per milestone and three per mission") {
                    Toggle("Agent observations", isOn: Binding(
                        get: { !muted },
                        set: { enabled in
                            Task { await toggleAgentCapture(enabled: enabled, node: node, projectId: pid) }
                        }
                    ))
                    .disabled(!node.hasScope("decide"))
                }
            }
            if project == nil { projectOptions }
        } label: {
            Label("Idea settings", systemImage: "slider.horizontal.3")
        }
    }

    @ViewBuilder private var projectOptions: some View {
        ForEach(coordinator.nodes) { node in
            Section(node.displayName) {
                ForEach(coordinator.projectsByNode[node.id] ?? []) { target in
                    Button {
                        selectedNodeId = node.id
                        selectedProjectId = target.id
                    } label: {
                        if node.id == selectedNode?.id && target.id == project?.id {
                            Label(target.name, systemImage: "checkmark")
                        } else {
                            Text(target.name)
                        }
                    }
                }
            }
        }
    }

    // Match the Mac’s limits before it truncates the text on save.
    private var captureTooLong: Bool {
        [draftIdeaText, draftIdeaWhy].contains {
            $0.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > 1024
        }
    }

    private var composer: some View {
        let canSave = canConsult && !captureTooLong && !draftIdeaText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "lightbulb.fill").foregroundStyle(NestraTheme.amber).font(.title3)
                TextField("Capture an idea…", text: $draftIdeaText,
                          prompt: Text("Capture an idea…").foregroundColor(NestraTheme.muted), axis: .vertical)
                    .focused($focus, equals: .text).lineLimit(1...4).frame(minHeight: 44)
                    .accessibilityLabel("New idea")
                Button { Task { await saveQuickCapture() } } label: {
                    ZStack {
                        Circle().fill(!canSave ? NestraTheme.secondarySurface : NestraTheme.actionFill)
                        if isCapturing {
                            ProgressView().tint(!canSave ? NestraTheme.muted : NestraTheme.onAction)
                        } else {
                            Image(systemName: "arrow.up").font(.headline.bold())
                                .foregroundStyle(!canSave ? NestraTheme.muted : NestraTheme.onAction)
                        }
                    }
                    .frame(width: 44, height: 44)
                }
                .disabled(!canSave || isCapturing)
                .accessibilityLabel("Save idea")
            }
            if detailsVisible {
                Picker("Type", selection: $draftIdeaKind) {
                    Text("Idea").tag("idea")
                    Text("Hypothesis").tag("hypothesis")
                    Text("Observation").tag("observation")
                }
                .pickerStyle(.segmented)
                TextField("Why it matters (optional)", text: $draftIdeaWhy)
                    .focused($focus, equals: .context)
                    .font(.subheadline).frame(minHeight: 40)
            }
            HStack(spacing: 8) {
                Menu { projectOptions } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "folder")
                        Text(project?.name ?? "Project").lineLimit(1)
                        Image(systemName: "chevron.down").imageScale(.small)
                    }
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(NestraTheme.cyan.opacity(0.10), in: Capsule())
                }
                .disabled(isCapturing)
                if coordinator.nodes.count > 1 {
                    Text(selectedNode?.displayName ?? "").lineLimit(1).foregroundStyle(NestraTheme.muted)
                }
                Spacer(minLength: 0)
                Button {
                    detailsVisible.toggle()
                } label: {
                    Label(detailsVisible ? "Less" : "Details", systemImage: detailsVisible ? "minus" : "plus")
                        .foregroundStyle(NestraTheme.muted).frame(minHeight: 40)
                }
            }
            .font(NestraTheme.Typography.label)
            if !canConsult {
                Text("Ask for Consult access to save and explore ideas.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if captureTooLong {
                Text("Keep the idea and its context to 1,024 characters each.")
                    .font(.footnote).foregroundStyle(NestraTheme.amber)
            } else if let captureError { Text(captureError).font(.footnote).foregroundStyle(NestraTheme.rose) }
        }
        .padding(.horizontal, 14).padding(.top, 12).padding(.bottom, 8)
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 22))
        .overlay {
            RoundedRectangle(cornerRadius: 22)
                .stroke(focus != nil ? NestraTheme.cyan : NestraTheme.hairline, lineWidth: focus != nil ? 1.5 : 0.6)
        }
        .padding(.horizontal, 18).padding(.vertical, 10)
        .background(NestraTheme.canvas, ignoresSafeAreaEdges: [])
    }

    private var filters: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 7) {
                ForEach(FilterTab.allCases.filter { $0 != .recurring || activeFilter == .recurring }) { tab in
                    let selected = activeFilter == tab
                    Button {
                        withAnimation(reduceMotion ? nil : .snappy(duration: 0.2)) { activeFilter = tab }
                    } label: {
                        Text(tab.rawValue).font(.subheadline.weight(.semibold))
                            .foregroundStyle(selected ? NestraTheme.onSignal : NestraTheme.muted)
                            .padding(.horizontal, 14).padding(.vertical, 9)
                            .background(selected ? NestraTheme.ink : NestraTheme.secondarySurface, in: Capsule())
                            .frame(minHeight: 44)
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                }
            }
        }
        .sensoryFeedback(.selection, trigger: activeFilter)
    }

    private var selectionBar: some View {
        HStack(spacing: 12) {
            Button { selectedIdeaIds.removeAll() } label: {
                Image(systemName: "xmark.circle.fill").font(.title2).frame(width: 44, height: 44)
            }
            .accessibilityLabel("Clear selection")
            Text("\(selectedIdeaIds.count)/5").font(NestraTheme.Typography.label).monospacedDigit()
            Button {
                let chosen = currentIdeas.filter { selectedIdeaIds.contains($0.id) }
                select(chosen)
            } label: {
                Label(attaching ? "Attach ideas" : "Explore together", systemImage: "sparkles")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(!canConsult || selectedIdeaIds.count > 5)
        }
        .padding(.horizontal).padding(.vertical, 10)
        .background(.regularMaterial)
        .sensoryFeedback(.selection, trigger: selectedIdeaIds)
    }

    private func provenance(_ idea: ProjectIdea) -> String {
        guard idea.isFromAgent else { return "You" }
        if let milestone = idea.source.milestone, !milestone.isEmpty {
            return "Observed in \(milestone)"
        }
        if let runID = idea.source.runId, let mission = coordinator.runs.first(where: {
            $0.node.id == selectedNode?.id && $0.run.runId == runID
        }) { return "Observed during \(mission.missionTitle)" }
        return "Agent observation"
    }

    private func ideaRow(_ idea: ProjectIdea) -> some View {
        let selected = selectedIdeaIds.contains(idea.id)
        let agent = idea.isFromAgent
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Label(provenance(idea), systemImage: agent ? "sparkles" : "person.fill")
                    .foregroundStyle(agent ? NestraTheme.cyan : NestraTheme.muted)
                    .lineLimit(2)
                if idea.occurrences > 1 { Text("×\(idea.occurrences)").foregroundStyle(NestraTheme.cyan) }
                Spacer(minLength: 0)
                if idea.state == "candidate" { StatusPill(status: "CANDIDATE") }
                Menu {
                    Button {
                        candidateVersion = idea.candidateVersion ?? ""
                        candidateNote = idea.candidateNote
                        candidateTarget = idea
                    } label: {
                        Label(idea.state == "candidate" ? "Edit candidate" : "Mark candidate", systemImage: "star")
                    }
                    Button(role: .destructive) {
                        Task { await updateState(idea: idea, state: "archived", version: nil, note: nil) }
                    } label: {
                        Label("Archive", systemImage: "archivebox")
                    }
                } label: {
                    Image(systemName: "ellipsis").font(.headline).frame(width: 44, height: 44)
                }
                .disabled(selectedNode?.hasScope("decide") != true)
                .accessibilityLabel("Idea actions")
            }
            .font(NestraTheme.Typography.label)
            Text(idea.text).font(.headline).foregroundStyle(NestraTheme.ink).fixedSize(horizontal: false, vertical: true)
            if !idea.why.isEmpty { Text(idea.why).font(.subheadline).foregroundStyle(NestraTheme.muted) }
            if idea.kind != "idea" || !idea.linkedDraftIds.isEmpty || idea.candidateVersion != nil {
                HStack {
                    if idea.kind != "idea" { Text(idea.kind.capitalized) }
                    if let version = idea.candidateVersion { Text(version).foregroundStyle(NestraTheme.amber) }
                    if !idea.linkedDraftIds.isEmpty { Text("Linked plans · \(idea.linkedDraftIds.count)") }
                }
                .font(NestraTheme.Typography.label).foregroundStyle(NestraTheme.muted)
            }
            Divider()
            HStack(spacing: 12) {
                Button {
                    focus = nil
                    if selected { selectedIdeaIds.remove(idea.id) }
                    else if selectedIdeaIds.count < 5 { selectedIdeaIds.insert(idea.id) }
                } label: {
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                        .font(.title3).frame(width: 44, height: 44)
                }
                .disabled(!canConsult || (!selected && selectedIdeaIds.count == 5))
                .accessibilityLabel(selected ? "Deselect idea" : "Select idea")
                .accessibilityValue(idea.text)
                Button { select([idea]) } label: {
                    Label(attaching ? "Attach" : "Explore", systemImage: attaching ? "paperclip" : "sparkles").frame(minHeight: 44)
                }
                .disabled(!canConsult)
                .accessibilityValue(idea.text)
                Spacer(minLength: 0)
                Button { handoffToVision(ideas: [idea]) } label: {
                    Label("Vision → Plan", systemImage: "wand.and.stars").frame(minHeight: 44)
                }
                .disabled(!canConsult)
            }
            .font(.subheadline.weight(.semibold))
        }
        .padding(.horizontal, 16).padding(.vertical, 6)
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 20))
        .overlay {
            RoundedRectangle(cornerRadius: 20)
                .stroke(selected ? NestraTheme.cyan : NestraTheme.hairline, lineWidth: selected ? 1.5 : 0.5)
        }
    }

    private func candidateSheet(for idea: ProjectIdea) -> some View {
        let tooLong = candidateVersion.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > 32
            || candidateNote.trimmingCharacters(in: .whitespacesAndNewlines).unicodeScalars.count > 512
        return NavigationStack {
            Form {
                Section("Flag for a future plan") {
                    Text(idea.text)
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.ink)
                    TextField("Target version (optional, e.g. v0.12)", text: $candidateVersion)
                        .textInputAutocapitalization(.never)
                    TextField("Rationale (optional)", text: $candidateNote, axis: .vertical)
                    if tooLong {
                        Text("Use up to 32 characters for the version and 512 for the rationale.")
                            .font(.footnote).foregroundStyle(NestraTheme.amber)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Mark Candidate")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { candidateTarget = nil }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save with Face ID") {
                        let target = idea
                        let ver = candidateVersion.trimmingCharacters(in: .whitespacesAndNewlines)
                        let note = candidateNote.trimmingCharacters(in: .whitespacesAndNewlines)
                        candidateTarget = nil
                        Task {
                            await updateState(
                                idea: target,
                                state: "candidate",
                                version: ver.isEmpty ? nil : ver,
                                note: note
                            )
                        }
                    }
                    .disabled(tooLong)
                }
            }
        }
    }

    private func reloadIdeas() async {
        guard preview == nil else { return }
        guard let node = selectedNode, let pid = activeProjectId else { return }
        let epoch = selectionEpoch
        let request = UUID()
        loadingID = request
        defer { if loadingID == request { loadingID = nil } }
        let sourceParam: String
        let stateParam: String
        let recurringParam: Bool
        switch activeFilter {
        case .all:
            sourceParam = "all"; stateParam = "active"; recurringParam = false
        case .mine:
            sourceParam = "owner"; stateParam = "active"; recurringParam = false
        case .agents:
            sourceParam = "agent"; stateParam = "active"; recurringParam = false
        case .candidates:
            sourceParam = "all"; stateParam = "candidate"; recurringParam = false
        case .recurring:
            sourceParam = "all"; stateParam = "active"; recurringParam = true
        }
        do {
            _ = try await coordinator.refreshIdeas(
                for: node,
                projectId: pid,
                source: sourceParam,
                state: stateParam,
                recurringOnly: recurringParam,
                includeStale: includeStale
            )
            if !Task.isCancelled, loadingID == request, selectionEpoch == epoch {
                statusMessage = nil
            }
        } catch {
            if !Task.isCancelled, loadingID == request, selectionEpoch == epoch {
                statusMessage = mobileMessage(error)
            }
        }
    }

    private func saveQuickCapture() async {
        guard let node = selectedNode, let pid = activeProjectId else { return }
        guard !isCapturing, canConsult, !captureTooLong else { return }
        let projectUID = project?.projectUid
        let submittedKind = draftIdeaKind
        let submittedRawText = draftIdeaText
        let submittedRawWhy = draftIdeaWhy
        let cleanText = submittedRawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanText.isEmpty else { return }
        isCapturing = true
        captureError = nil
        defer { isCapturing = false }
        do {
            let res = try await coordinator.captureIdea(
                on: node,
                projectId: pid,
                text: cleanText,
                kind: submittedKind,
                why: submittedRawWhy
            )
            guard selectedNode?.id == node.id, activeProjectId == pid, projectUID == project?.projectUid else { return }
            NestraHaptics.success()
            // Clear ONLY if user has not already started typing a follow-up note while save was in flight!
            if draftIdeaText == submittedRawText { draftIdeaText = "" }
            if draftIdeaWhy == submittedRawWhy { draftIdeaWhy = "" }
            if draftIdeaText.isEmpty && draftIdeaWhy.isEmpty && draftIdeaKind == submittedKind {
                draftIdeaKind = "idea"
                detailsVisible = false
                focus = nil
            }
            statusMessage = res.created ? "Idea saved." : "Merged with existing idea (×\(res.idea.occurrences))."
        } catch {
            guard selectedNode?.id == node.id, activeProjectId == pid, projectUID == project?.projectUid else { return }
            NestraHaptics.warning()
            captureError = mobileMessage(error)
        }
    }

    private func select(_ ideas: [ProjectIdea]) {
        guard let node = selectedNode, let project, canConsult, !ideas.isEmpty else { return }
        let title = ideas.map(\.text).joined(separator: " · ")
        onSelect(node, project, TurnContext(title: String(title.prefix(120)), ideaIds: ideas.map(\.id)))
    }

    private func updateState(idea: ProjectIdea, state: String, version: String?, note: String?) async {
        guard let node = selectedNode, let pid = activeProjectId else { return }
        do {
            _ = try await coordinator.setIdeaState(
                on: node,
                projectId: pid,
                ideaId: idea.id,
                state: state,
                candidateVersion: version,
                candidateNote: note
            )
            NestraHaptics.success()
            selectedIdeaIds.remove(idea.id)
            await reloadIdeas()
        } catch {
            NestraHaptics.warning()
            statusMessage = mobileMessage(error)
        }
    }

    private func toggleAgentCapture(enabled: Bool, node: PairedNodeConfig, projectId: String) async {
        do {
            _ = try await coordinator.setIdeaCaptureMuted(on: node, projectId: projectId, muted: !enabled)
            NestraHaptics.success()
        } catch {
            NestraHaptics.warning()
            statusMessage = mobileMessage(error)
        }
    }

    private func handoffToVision(ideas: [ProjectIdea]) {
        guard let node = selectedNode, let pid = activeProjectId, !ideas.isEmpty else { return }
        let lines = ideas.map { item -> String in
            if !item.why.isEmpty {
                return "- \(item.text) (\(item.why))"
            }
            return "- \(item.text)"
        }
        let suggested = lines.count == 1 ? ideas[0].text : lines.joined(separator: "\n")
        selectedIdeaIds.removeAll()
        focus = nil
        onHandoffToVision(
            IdeaVisionHandoff(
                nodeId: node.nodeId,
                projectId: pid,
                ideaIds: ideas.map(\.id),
                suggestedVision: suggested
            )
        )
    }
}

private struct FrictionInsights: View {
    let coordinator: NestraCoordinator
    let node: PairedNodeConfig
    let project: RegisteredProject
    let refresh: () async -> Void
    @State private var showHistory = false
    @State private var saving: String?
    @State private var saved: Set<String> = []
    @State private var saveMessage: String?
    @State private var expanded = false
    @State private var report: InterventionPatternSummary?
    @State private var errorMessage: String?

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            VStack(alignment: .leading, spacing: 12) {
                if let report {
                    if let recent = report.recent, !recent.isEmpty {
                        Button { showHistory = true } label: {
                            Label("Recent interventions (\(recent.count))", systemImage: "clock.arrow.circlepath")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(NestraTheme.cyan)
                                .frame(minHeight: 44)
                        }
                    } else if report.delegatableFriction.isEmpty && report.ownerDecisions.isEmpty {
                        Text("No intervention patterns yet for this project.")
                    }
                    section("Could be automated", patterns: report.delegatableFriction, suggestions: true)
                    if let saveMessage {
                        Text(saveMessage).foregroundStyle(NestraTheme.ink)
                    }
                    section("Needs your judgment", patterns: report.ownerDecisions, suggestions: false)
                } else if let errorMessage {
                    Text(errorMessage)
                } else {
                    ProgressView()
                }
            }
            .font(.footnote)
            .foregroundStyle(NestraTheme.muted)
            .padding(.top, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
        } label: {
            Label("Friction Insights", systemImage: "chart.bar")
                .font(NestraTheme.Typography.heading)
        }
        .tint(NestraTheme.cyan)
        .nestraCard()
        .sheet(isPresented: $showHistory) {
            NavigationStack {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        ForEach(report?.recent ?? []) { item in
                            incidentRow(item).nestraCard()
                        }
                    }
                    .padding(18)
                }
                .background(NestraTheme.canvas)
                .navigationTitle("Recent interventions")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Done") { showHistory = false }
                    }
                }
            }
        }
        .transaction { $0.animation = nil }
        .task(id: expanded) {
            saveMessage = nil
            report = nil
            errorMessage = nil
            guard expanded else { return }
            do {
                let api = try coordinator.client(for: node)
                let result = try await api.fetchInterventionPatterns(projectId: project.id, projectUid: project.projectUid)
                if !Task.isCancelled { report = result }
            } catch NestraError.httpError(404, _) {
                if !Task.isCancelled { errorMessage = "Update Nestra on your Mac to see intervention patterns." }
            } catch {
                if !Task.isCancelled { errorMessage = mobileMessage(error) }
            }
        }
    }

    private func incidentRow(_ item: InterventionPatternSummary.Incident) -> some View {
        let session = item.session?.trimmingCharacters(in: .whitespacesAndNewlines)
        let sessionLabel = session.flatMap { $0.isEmpty || $0 == "0" ? nil : "Session \($0)" }
        let context = [item.runId, item.milestone, sessionLabel]
            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }.joined(separator: " · ")
        let state: (String, String) = switch item.status {
        case "waiting": ("Waiting for you", "clock")
        case "blocked": ("Blocked", "pause.circle")
        case "confirmed": ("Confirmed", "checkmark.circle")
        case "answered": ("Answered", "bubble.left")
        case "declined": ("Couldn’t complete", "minus.circle")
        case "retried": ("Retried", "arrow.clockwise")
        case "completed": ("Run completed", "checkmark.circle")
        default: ("Recorded", "clock.arrow.circlepath")
        }
        return VStack(alignment: .leading, spacing: 8) {
            Label(state.0, systemImage: state.1).font(.subheadline.weight(.semibold))
                .foregroundStyle(NestraTheme.cyan)
            if let date = try? Date(item.ts, strategy: .iso8601) {
                Text(date.formatted(date: .abbreviated, time: .shortened)).font(.caption)
            }
            if !context.isEmpty { Text(context).font(.caption.bold()) }
            if let task = item.taskSummary, !task.isEmpty, task != item.whatUserDid {
                Text(task).foregroundStyle(NestraTheme.ink).fontWeight(.semibold)
            }
            Text(item.whyNeeded)
            Text(item.whatUserDid).foregroundStyle(NestraTheme.ink).fontWeight(.medium)
            if let time = item.updatedAt, let date = try? Date(time, strategy: .iso8601) {
                Text("Updated \(date.formatted(date: .abbreviated, time: .shortened))").font(.caption)
            }
        }
        .font(.subheadline)
        .foregroundStyle(NestraTheme.muted)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }

    private func save(_ pattern: InterventionPatternSummary.Pattern, uid: String) async {
        guard saving == nil else { return }
        saveMessage = nil
        saving = pattern.id
        defer { saving = nil }
        do {
            let client = try coordinator.client(for: node)
            let created = try await client.proposeInterventionIdea(
                projectId: project.id, projectUid: uid, fingerprint: pattern.fingerprint)
            saved.insert(pattern.id)
            saveMessage = created ? "Saved to Candidates. No mission started." : "No new candidate to add."
            await refresh()
        } catch {
            saveMessage = mobileMessage(error) ?? "Couldn’t save this idea. Try again."
        }
    }

    @ViewBuilder private func section(
        _ title: String, patterns: [InterventionPatternSummary.Pattern], suggestions: Bool
    ) -> some View {
        if !patterns.isEmpty {
            Text(title).font(.subheadline.bold()).foregroundStyle(NestraTheme.ink)
            ForEach(patterns) { pattern in
                VStack(alignment: .leading, spacing: 4) {
                    Text("\(pattern.count)×  \(pattern.whyNeeded)").foregroundStyle(NestraTheme.ink)
                    if suggestions, pattern.automatable, let suggestion = pattern.suggestedAutomation {
                        Text(suggestion)
                        if pattern.count >= 2, node.hasScope("chat"), let uid = project.projectUid,
                           report?.projectUid == uid, !saved.contains(pattern.id) {
                            Button(saving == pattern.id ? "Saving…" : "Save as candidate") {
                                Task { await save(pattern, uid: uid) }
                            }
                            .buttonStyle(NestraSecondaryButtonStyle())
                            .accessibilityValue(pattern.whyNeeded)
                            .disabled(saving != nil)
                        }
                    }
                }
            }
        }
    }
}
