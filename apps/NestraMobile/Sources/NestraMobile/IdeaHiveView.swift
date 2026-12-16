import NestraCore
import SwiftUI

struct IdeaHiveView: View {
    let coordinator: NestraCoordinator
    let onHandoffToVision: (IdeaVisionHandoff) -> Void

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

    // 3-second capture sheet state (preserved on network error so typed text is never lost!)
    @State private var showQuickCapture = false
    @State private var draftIdeaText = ""
    @State private var draftIdeaKind = "idea"
    @State private var draftIdeaWhy = ""
    @State private var captureError: String?
    @State private var isCapturing = false

    // Explore / Project Consult state
    @State private var exploreQuestion = ""
    @State private var activeExploreResult: (ideas: [ProjectIdea], exchange: ProjectConsultExchange)?
    @State private var isExploring = false

    // Candidate sheet state
    @State private var candidateTarget: ProjectIdea?
    @State private var candidateVersion = ""
    @State private var candidateNote = ""

    @State private var isLoading = false
    @State private var statusMessage: String?

    var body: some View {
        NavigationStack {
            List {
                selectorSection
                filterSection
                ideasSection
                if let statusMessage {
                    Section {
                        Text(statusMessage)
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.slate)
                    }
                }
            }
            .navigationTitle("Idea Hive")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        captureError = nil
                        showQuickCapture = true
                    } label: {
                        Label("Add Idea", systemImage: "plus.circle.fill")
                    }
                    .disabled(selectedNode == nil || activeProjectId == nil)
                    .tint(NestraTheme.teal)
                }
            }
            .refreshable {
                await reloadIdeas()
            }
            .task(id: "\(selectedNode?.nodeId ?? "")::\(activeProjectId ?? "")::\(activeFilter.rawValue)::\(includeStale)") {
                await reloadIdeas()
            }
            .sheet(isPresented: $showQuickCapture) {
                quickCaptureSheet
            }
            .sheet(isPresented: Binding(
                get: { activeExploreResult != nil },
                set: { if !$0 { activeExploreResult = nil } }
            )) {
                if let result = activeExploreResult {
                    exploreResultSheet(ideas: result.ideas, exchange: result.exchange)
                }
            }
            .sheet(item: $candidateTarget) { idea in
                candidateSheet(for: idea)
            }
        }
    }

    private var selectedNode: PairedNodeConfig? {
        if let nid = selectedNodeId, let match = coordinator.nodes.first(where: { $0.nodeId == nid }) {
            return match
        }
        return coordinator.nodes.first
    }

    private var activeProjectId: String? {
        guard let node = selectedNode else { return nil }
        let projs = coordinator.projectsByNode[node.nodeId] ?? []
        if let pid = selectedProjectId, projs.contains(where: { $0.projectId == pid }) {
            return pid
        }
        return projs.first?.projectId
    }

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

    private var selectorSection: some View {
        Section("Project") {
            Picker("Node", selection: Binding(
                get: { selectedNode?.nodeId ?? "" },
                set: { newId in
                    selectionEpoch += 1
                    selectedNodeId = newId
                    selectedProjectId = nil
                    selectedIdeaIds.removeAll()
                    statusMessage = nil
                }
            )) {
                ForEach(coordinator.nodes) { n in
                    Text(n.displayName).tag(n.nodeId)
                }
            }

            if let node = selectedNode {
                let projs = coordinator.projectsByNode[node.nodeId] ?? []
                if projs.isEmpty {
                    Text("Register a project on \(node.displayName) via `nestra projects add --id <slug> --repo <path>` to use Idea Hive before your first run.")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)
                } else {
                    Picker("Project", selection: Binding(
                        get: { activeProjectId ?? "" },
                        set: { newPid in
                            selectionEpoch += 1
                            selectedProjectId = newPid
                            selectedIdeaIds.removeAll()
                            statusMessage = nil
                        }
                    )) {
                        ForEach(projs) { p in
                            Text(p.name).tag(p.projectId)
                        }
                    }

                    if let pid = activeProjectId {
                        let muted = coordinator.isIdeaCaptureMuted(nodeId: node.nodeId, projectId: pid)
                        Toggle(isOn: Binding(
                            get: { !muted },
                            set: { enabled in
                                Task { await toggleAgentCapture(enabled: enabled, node: node, projectId: pid) }
                            }
                        )) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Agent observations")
                                    .font(.subheadline)
                                Text(muted ? "Muted for this project" : "On by default (max 1/step, 3/run, zero noise)")
                                    .font(.caption2)
                                    .foregroundStyle(NestraTheme.muted)
                            }
                        }
                        .disabled(!node.hasScope("decide"))
                        .tint(NestraTheme.teal)
                    }
                }
            }
        }
    }

    private var filterSection: some View {
        Section {
            Picker("Filter", selection: $activeFilter) {
                ForEach(FilterTab.allCases) { tab in
                    Text(tab.rawValue).tag(tab)
                }
            }
            .pickerStyle(.segmented)

            Toggle("Include stale agent notes (>30d)", isOn: $includeStale)
                .font(.caption)
                .tint(NestraTheme.teal)

            if !selectedIdeaIds.isEmpty {
                HStack {
                    Text("\(selectedIdeaIds.count) selected (max 5)")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    Spacer()
                    Button("Clear") {
                        selectedIdeaIds.removeAll()
                    }
                    .font(.caption)
                    Button {
                        let chosen = currentIdeas.filter { selectedIdeaIds.contains($0.id) }
                        Task { await explore(ideas: chosen) }
                    } label: {
                        Label("Explore Together", systemImage: "sparkles")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NestraTheme.teal)
                    .disabled(isExploring || selectedIdeaIds.count > 5)
                }
            }
        }
    }

    private var ideasSection: some View {
        Section("Pre-Decision Notes") {
            if isLoading && currentIdeas.isEmpty {
                ProgressView("Loading Idea Hive…")
            } else if currentIdeas.isEmpty {
                ContentUnavailableView(
                    "No Ideas Yet",
                    systemImage: "lightbulb",
                    description: Text("Drop a loose thought with + without interrupting work or creating a task.")
                )
            } else {
                ForEach(currentIdeas) { idea in
                    ideaRow(idea)
                }
            }
        }
    }

    private func ideaRow(_ idea: ProjectIdea) -> some View {
        let isSelected = selectedIdeaIds.contains(idea.id)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 10) {
                Button {
                    if isSelected {
                        selectedIdeaIds.remove(idea.id)
                    } else if selectedIdeaIds.count < 5 {
                        selectedIdeaIds.insert(idea.id)
                    }
                } label: {
                    Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(isSelected ? NestraTheme.teal : NestraTheme.muted)
                        .font(.title3)
                }
                .buttonStyle(.plain)

                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        StatusPill(status: idea.state.uppercased())
                        Text(idea.kind.capitalized)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(NestraTheme.muted)
                        if idea.occurrences > 1 {
                            Text("×\(idea.occurrences)")
                                .font(.caption2.weight(.bold))
                                .foregroundStyle(NestraTheme.teal)
                        }
                        if let ver = idea.candidateVersion, !ver.isEmpty {
                            Text(ver)
                                .font(.caption2.monospaced().weight(.semibold))
                                .foregroundStyle(NestraTheme.amber)
                        }
                        Spacer()
                        Text(idea.source.role)
                            .font(.caption2)
                            .foregroundStyle(NestraTheme.muted)
                    }

                    Text(idea.text)
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.slate)

                    if !idea.why.isEmpty {
                        Text(idea.why)
                            .font(.caption)
                            .foregroundStyle(NestraTheme.muted)
                    }

                    if let runId = idea.source.runId, !runId.isEmpty {
                        Text("From run \(runId)\(idea.source.milestone.map { " · \($0)" } ?? "")")
                            .font(.caption2.monospaced())
                            .foregroundStyle(NestraTheme.muted)
                    }

                    if !idea.linkedDraftIds.isEmpty {
                        Text("Linked drafts: \(idea.linkedDraftIds.joined(separator: ", "))")
                            .font(.caption2.monospaced())
                            .foregroundStyle(NestraTheme.teal)
                    }
                }
            }

            HStack(spacing: 8) {
                Button("Explore") {
                    Task { await explore(ideas: [idea]) }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .tint(NestraTheme.teal)
                .disabled(isExploring)

                Button("Candidate") {
                    candidateVersion = idea.candidateVersion ?? ""
                    candidateNote = idea.candidateNote
                    candidateTarget = idea
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .tint(NestraTheme.amber)
                .disabled(selectedNode?.hasScope("decide") != true)

                Button("Vision") {
                    handoffToVision(ideas: [idea])
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Spacer()

                if idea.state != "archived" {
                    Button(role: .destructive) {
                        Task { await updateState(idea: idea, state: "archived", version: nil, note: nil) }
                    } label: {
                        Image(systemName: "archivebox")
                    }
                    .buttonStyle(.borderless)
                    .disabled(selectedNode?.hasScope("decide") != true)
                }
            }
        }
        .padding(.vertical, 4)
    }

    private var quickCaptureSheet: some View {
        NavigationStack {
            Form {
                Section("What came to mind?") {
                    TextEditor(text: $draftIdeaText)
                        .frame(minHeight: 110)
                    Picker("Type (optional)", selection: $draftIdeaKind) {
                        Text("Idea").tag("idea")
                        Text("Hypothesis").tag("hypothesis")
                        Text("Observation").tag("observation")
                    }
                    .pickerStyle(.segmented)
                    TextField("Why / context (optional)", text: $draftIdeaWhy)
                }
                if let captureError {
                    Section {
                        Text(captureError)
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.crimson)
                    }
                }
                Section {
                    Text("Saved strictly as a loose pre-decision note — never creates a task, never interrupts active runs, and never injects into prompts.")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)
                }
            }
            .navigationTitle("New Idea")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { showQuickCapture = false }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        Task { await saveQuickCapture() }
                    }
                    .disabled(draftIdeaText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isCapturing)
                }
            }
        }
    }

    private func exploreResultSheet(ideas: [ProjectIdea], exchange: ProjectConsultExchange) -> some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if exchange.modelStatus == "model_unavailable" {
                        Text("Host LLM unavailable — grounded read-only exploration snapshot.")
                            .font(.caption)
                            .foregroundStyle(NestraTheme.amber)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Selected Notes (\(ideas.count))")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(NestraTheme.muted)
                        ForEach(ideas) { item in
                            Text("• \(item.text)")
                                .font(.footnote)
                                .foregroundStyle(NestraTheme.slate)
                        }
                    }
                    .padding()
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12))

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Read-Only Analysis")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(NestraTheme.muted)
                        Text(exchange.reply)
                            .font(.subheadline)
                            .foregroundStyle(NestraTheme.slate)
                    }
                    .padding()
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12))

                    Button {
                        activeExploreResult = nil
                        handoffToVision(ideas: ideas)
                    } label: {
                        Label("Turn into Editable Vision → Plan", systemImage: "wand.and.stars")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NestraTheme.teal)
                }
                .padding()
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Explore")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { activeExploreResult = nil }
                }
            }
        }
    }

    private func candidateSheet(for idea: ProjectIdea) -> some View {
        NavigationStack {
            Form {
                Section("Soft Candidate Label (Not a Task)") {
                    Text(idea.text)
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.slate)
                    TextField("Target version (optional, e.g. v0.12)", text: $candidateVersion)
                        .textInputAutocapitalization(.never)
                    TextField("Rationale (optional)", text: $candidateNote)
                }
            }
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
                }
            }
        }
    }

    private func reloadIdeas() async {
        guard let node = selectedNode, let pid = activeProjectId else { return }
        let epoch = selectionEpoch
        isLoading = true
        defer { isLoading = false }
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
            if selectionEpoch == epoch {
                statusMessage = nil
            }
        } catch {
            if selectionEpoch == epoch {
                statusMessage = error.localizedDescription
            }
        }
    }

    private func saveQuickCapture() async {
        guard let node = selectedNode, let pid = activeProjectId else { return }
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
                kind: draftIdeaKind,
                why: submittedRawWhy
            )
            NestraHaptics.success()
            // Clear ONLY if user has not already started typing a follow-up note while save was in flight!
            if draftIdeaText == submittedRawText { draftIdeaText = "" }
            if draftIdeaWhy == submittedRawWhy { draftIdeaWhy = "" }
            draftIdeaKind = "idea"
            showQuickCapture = false
            statusMessage = res.created ? "Saved to Idea Hive." : "Merged with existing idea (×\(res.idea.occurrences))."
        } catch {
            NestraHaptics.warning()
            captureError = error.localizedDescription
        }
    }

    private func explore(ideas: [ProjectIdea]) async {
        guard let node = selectedNode, let pid = activeProjectId, !ideas.isEmpty else { return }
        let epoch = selectionEpoch
        isExploring = true
        statusMessage = nil
        defer { isExploring = false }
        do {
            let exchange = try await coordinator.exploreIdeas(
                on: node,
                projectId: pid,
                ideaIds: Array(ideas.prefix(5)).map(\.id),
                question: exploreQuestion
            )
            guard selectionEpoch == epoch, selectedNode?.nodeId == node.nodeId, activeProjectId == pid else {
                return
            }
            activeExploreResult = (ideas: Array(ideas.prefix(5)), exchange: exchange)
        } catch {
            if selectionEpoch == epoch {
                statusMessage = error.localizedDescription
            }
        }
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
            statusMessage = error.localizedDescription
        }
    }

    private func toggleAgentCapture(enabled: Bool, node: PairedNodeConfig, projectId: String) async {
        do {
            _ = try await coordinator.setIdeaCaptureMuted(on: node, projectId: projectId, muted: !enabled)
            NestraHaptics.success()
        } catch {
            NestraHaptics.warning()
            statusMessage = error.localizedDescription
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
