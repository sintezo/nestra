import NestraCore
import SwiftUI

struct RootTabView: View {
    let coordinator: NestraCoordinator
    @Binding var pendingDeepLinkPayload: PairingPayload?
    @State private var showPairSheet = false
    @State private var selectedTab = 0
    @State private var pendingVisionHandoff: IdeaVisionHandoff?

    var body: some View {
        Group {
            if coordinator.nodes.isEmpty {
                onboardingView
            } else {
                TabView(selection: $selectedTab) {
                    TodayView(coordinator: coordinator, onOpenInbox: { selectedTab = 1 })
                        .tabItem { Label("Today", systemImage: "square.grid.2x2") }
                        .tag(0)

                    InboxView(coordinator: coordinator)
                        .tabItem { Label("Inbox", systemImage: "tray.full") }
                        .badge(coordinator.inboxItems.count)
                        .tag(1)

                    ChatAndPlanView(coordinator: coordinator, pendingVisionHandoff: $pendingVisionHandoff)
                        .tabItem { Label("Chat", systemImage: "bubble.left.and.text.bubble.right") }
                        .tag(2)

                    IdeaHiveView(coordinator: coordinator) { handoff in
                        pendingVisionHandoff = handoff
                        selectedTab = 2
                    }
                    .tabItem { Label("Ideas", systemImage: "lightbulb") }
                    .tag(3)

                    NodesSettingsView(coordinator: coordinator, onPairTap: { showPairSheet = true })
                        .tabItem { Label("Nodes", systemImage: "server.rack") }
                        .tag(4)
                }
                .tint(NestraTheme.teal)
            }
        }
        .sheet(isPresented: $showPairSheet) {
            PairingFlowSheet(coordinator: coordinator)
        }
        .sheet(isPresented: Binding(
            get: { pendingDeepLinkPayload != nil },
            set: { if !$0 { pendingDeepLinkPayload = nil } }
        )) {
            if let payload = pendingDeepLinkPayload {
                PairingFlowSheet(coordinator: coordinator, initialPayload: payload)
            }
        }
    }

    private var onboardingView: some View {
        VStack(spacing: 20) {
            Spacer()
            Image(systemName: "waveform.path.ecg.rectangle")
                .font(.system(size: 58))
                .foregroundStyle(NestraTheme.teal)
            Text("Nestra Mobile")
                .font(.largeTitle.bold())
                .foregroundStyle(NestraTheme.slate)
            Text("Pair with your Nestra hosts over Tailscale HTTPS to observe projects, chat with Nestra, and approve decisions with Face ID.")
                .font(.body)
                .multilineTextAlignment(.center)
                .foregroundStyle(NestraTheme.muted)
                .padding(.horizontal, 28)
            Button {
                showPairSheet = true
            } label: {
                Label("Pair First Node", systemImage: "qrcode.viewfinder")
                    .font(.headline)
                    .frame(maxWidth: 260)
            }
            .buttonStyle(.borderedProminent)
            .tint(NestraTheme.teal)
            .controlSize(.large)
            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(NestraTheme.canvas.ignoresSafeArea())
    }
}

struct TodayView: View {
    let coordinator: NestraCoordinator
    let onOpenInbox: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    offlineBanners
                    if !coordinator.inboxItems.isEmpty {
                        Button(action: onOpenInbox) {
                            HStack {
                                Image(systemName: "exclamationmark.bubble.fill")
                                    .foregroundStyle(NestraTheme.amber)
                                VStack(alignment: .leading) {
                                    Text("\(coordinator.inboxItems.count) decision(s) waiting")
                                        .font(.headline)
                                        .foregroundStyle(NestraTheme.slate)
                                    Text("Tap to review and authorize with Face ID.")
                                        .font(.caption)
                                        .foregroundStyle(NestraTheme.muted)
                                }
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .foregroundStyle(NestraTheme.muted)
                            }
                            .padding()
                            .background(NestraTheme.amberSoft, in: RoundedRectangle(cornerRadius: 16))
                        }
                    }

                    if coordinator.runs.isEmpty {
                        ContentUnavailableView(
                            "No Active Runs",
                            systemImage: "sparkles",
                            description: Text("Use the Chat tab to turn a vision into an approved plan.")
                        )
                        .padding(.top, 40)
                    } else {
                        ForEach(coordinator.runs) { item in
                            NavigationLink(destination: ProjectDetailView(coordinator: coordinator, item: item)) {
                                RunSummaryCard(item: item)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .padding()
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Today")
            .refreshable {
                let notes = await coordinator.refreshAll()
                await LocalNotificationBridge.postZeroContent(notes)
            }
            .task {
                await LocalNotificationBridge.requestPermissionIfNeeded()
                await coordinator.runIndependentForegroundPolling(intervalSeconds: 3.0) { notes in
                    await LocalNotificationBridge.postZeroContent(notes)
                }
            }
        }
    }

    @ViewBuilder
    private var offlineBanners: some View {
        ForEach(coordinator.nodes) { node in
            if let st = coordinator.nodeStatuses[node.nodeId], !st.online {
                HStack(spacing: 10) {
                    Image(systemName: "wifi.slash")
                        .foregroundStyle(NestraTheme.amber)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(node.displayName) offline")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(NestraTheme.slate)
                        if st.usingOfflineCache, let updated = st.lastUpdated {
                            Text("Showing read-only cache from \(updated.formatted(date: .abbreviated, time: .shortened))")
                                .font(.caption)
                                .foregroundStyle(NestraTheme.muted)
                        } else if let err = st.errorMessage {
                            Text(err)
                                .font(.caption)
                                .foregroundStyle(NestraTheme.muted)
                                .lineLimit(2)
                        }
                    }
                    Spacer()
                }
                .padding(12)
                .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12))
            }
        }
    }
}

private struct RunSummaryCard: View {
    let item: FederatedRunItem

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(item.run.runId)
                    .font(.headline)
                    .foregroundStyle(NestraTheme.slate)
                Spacer()
                StatusPill(status: item.run.status)
            }
            Text(item.run.goal)
                .font(.subheadline)
                .foregroundStyle(NestraTheme.muted)
                .lineLimit(2)
            ProgressView(value: item.run.progressFraction)
                .tint(NestraTheme.teal)
            HStack {
                Text("\(item.run.milestonesDone)/\(item.run.milestonesTotal) steps")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Text(item.node.displayName)
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(NestraTheme.teal)
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }
}

struct InboxView: View {
    let coordinator: NestraCoordinator
    @State private var answersById: [String: String] = [:]
    @State private var errorMessage: String?
    @State private var submittingId: String?

    var body: some View {
        NavigationStack {
            List {
                if let errorMessage {
                    Text(errorMessage)
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.crimson)
                }
                if coordinator.inboxItems.isEmpty && coordinator.recentlyCommittedDecisions.isEmpty {
                    ContentUnavailableView(
                        "All Caught Up",
                        systemImage: "checkmark.seal",
                        description: Text("No projects are waiting for your decision right now.")
                    )
                } else {
                    if !coordinator.inboxItems.isEmpty {
                        Section("Pending Decisions") {
                            ForEach(coordinator.inboxItems) { fed in
                                VStack(alignment: .leading, spacing: 10) {
                                    HStack {
                                        Text(fed.item.runId)
                                            .font(.headline)
                                        Spacer()
                                        StatusPill(status: fed.deliveryState == .queued ? "QUEUED" : "WAITING_FOR_OWNER")
                                    }
                                    Text(fed.item.openQuestion.prompt)
                                        .font(.body)
                                        .foregroundStyle(NestraTheme.slate)
                                    if fed.deliveryState == .queued {
                                        Label("Queued (HTTP 202) — waiting for runner to commit into journal.", systemImage: "clock.arrow.circlepath")
                                            .font(.caption)
                                            .foregroundStyle(NestraTheme.amber)
                                    } else {
                                        TextField(
                                            "Your decision...",
                                            text: Binding(
                                                get: { answersById[fed.id] ?? "" },
                                                set: { answersById[fed.id] = $0 }
                                            )
                                        )
                                        .textFieldStyle(.roundedBorder)
                                        Button {
                                            Task { await sendDecision(fed) }
                                        } label: {
                                            if submittingId == fed.id {
                                                ProgressView()
                                            } else {
                                                Label("Approve with Face ID & Resume", systemImage: "faceid")
                                                    .frame(maxWidth: .infinity)
                                            }
                                        }
                                        .buttonStyle(.borderedProminent)
                                        .tint(NestraTheme.teal)
                                        .disabled((answersById[fed.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || submittingId != nil)
                                    }
                                }
                                .padding(.vertical, 6)
                            }
                        }
                    }

                    if !coordinator.recentlyCommittedDecisions.isEmpty {
                        Section("Committed by Runner") {
                            ForEach(coordinator.recentlyCommittedDecisions) { rec in
                                VStack(alignment: .leading, spacing: 6) {
                                    HStack {
                                        Text(rec.runId)
                                            .font(.subheadline.weight(.semibold))
                                        Spacer()
                                        StatusPill(status: rec.wasSuperseded ? "SUPERSEDED" : "COMMITTED")
                                    }
                                    Text(
                                        rec.wasSuperseded
                                            ? "Question \(rec.questionId) · Runner committed competing answer: \(rec.answer)"
                                            : "Question \(rec.questionId) · Answer: \(rec.answer)"
                                    )
                                    .font(.caption)
                                    .foregroundStyle(rec.wasSuperseded ? NestraTheme.amber : NestraTheme.slate)
                                    Text("Confirmed by \(rec.nodeName) at \(rec.committedAt.formatted(date: .omitted, time: .standard))")
                                        .font(.caption2)
                                        .foregroundStyle(NestraTheme.muted)
                                }
                                .padding(.vertical, 4)
                            }
                        }
                    }
                }
            }
            .navigationTitle("Decision Inbox")
            .refreshable { _ = await coordinator.refreshAll() }
            .task {
                await coordinator.runIndependentForegroundPolling(intervalSeconds: 3.0)
            }
        }
    }

    private func sendDecision(_ fed: FederatedInboxItem) async {
        let text = (answersById[fed.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        submittingId = fed.id
        errorMessage = nil
        defer { submittingId = nil }
        do {
            _ = try await coordinator.submitDecision(item: fed, answer: text, resume: true)
            NestraHaptics.success()
            answersById.removeValue(forKey: fed.id)
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}

struct ChatAndPlanView: View {
    let coordinator: NestraCoordinator
    @Binding var pendingVisionHandoff: IdeaVisionHandoff?
    @State private var mode = 0 // 0 = Consult, 1 = Vision -> Plan
    @State private var selectedRunId: String?
    @State private var selectedNodeId: String?
    @State private var selectedProjectId: String?
    @State private var question = ""
    @State private var vision = ""
    @State private var sourceIdeaIds: [String] = []
    @State private var messages: [ConsultMessage] = []
    @State private var selectedDraftId: String?
    @State private var fallbackDraft: PlanDraft?
    @State private var draftRunId = ""
    @State private var statusBanner: String?
    @State private var openedRun: FederatedRunItem?
    @State private var selectionEpoch = 0
    @State private var isBusy = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                Picker("Mode", selection: $mode) {
                    Text("Consult").tag(0)
                    Text("Vision → Plan").tag(1)
                }
                .pickerStyle(.segmented)
                .padding(.horizontal)

                if mode == 0 {
                    consultPane
                } else {
                    visionPlanPane
                }
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Chat")
            .navigationDestination(item: $openedRun) { runItem in
                ProjectDetailView(coordinator: coordinator, item: runItem)
            }
            .onAppear {
                applyPendingVisionHandoffIfNeeded()
            }
            .onChange(of: pendingVisionHandoff) { _, _ in
                applyPendingVisionHandoffIfNeeded()
            }
        }
    }

    private func applyPendingVisionHandoffIfNeeded() {
        guard let handoff = pendingVisionHandoff else { return }
        selectionEpoch += 1
        mode = 1
        selectedNodeId = handoff.nodeId
        selectedProjectId = handoff.projectId
        vision = handoff.suggestedVision
        sourceIdeaIds = handoff.ideaIds
        selectedDraftId = nil
        fallbackDraft = nil
        statusBanner = "Pre-filled editable vision from \(handoff.ideaIds.count) Idea Hive note\(handoff.ideaIds.count == 1 ? "" : "s"). Edit freely before generating a draft."
        pendingVisionHandoff = nil
    }

    private var consultPane: some View {
        VStack(spacing: 10) {
            if let current = selectedFederatedRun {
                Picker("Project", selection: Binding(
                    get: { current.id },
                    set: { newId in
                        selectedRunId = newId
                        Task { await loadChatHistory() }
                    }
                )) {
                    ForEach(coordinator.runs) { r in
                        Text("\(r.run.runId) (\(r.node.displayName))").tag(r.id)
                    }
                }
                .pickerStyle(.menu)
                .padding(.horizontal)

                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(messages) { msg in
                            VStack(alignment: .leading, spacing: 6) {
                                Text(msg.question)
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(NestraTheme.slate)
                                Text(msg.reply)
                                    .font(.subheadline)
                                    .foregroundStyle(NestraTheme.muted)
                                if msg.modelStatus == "model_unavailable" {
                                    Text("Model unavailable — grounded read-only snapshot")
                                        .font(.caption2)
                                        .foregroundStyle(NestraTheme.amber)
                                }
                            }
                            .padding()
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 14))
                        }
                    }
                    .padding(.horizontal)
                }

                HStack {
                    TextField("Ask Nestra (read-only)...", text: $question)
                        .textFieldStyle(.roundedBorder)
                    Button("Send") {
                        Task { await sendConsult(current) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NestraTheme.teal)
                    .disabled(question.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || isBusy)
                }
                .padding()
            } else {
                ContentUnavailableView("No Runs to Consult", systemImage: "bubble.left", description: Text("Create a plan draft first."))
            }
        }
        .task { await loadChatHistory() }
    }

    private var visionPlanPane: some View {
        Form {
            Section("Target Node & Registered Project") {
                Picker("Node", selection: Binding(
                    get: { selectedNode?.nodeId ?? "" },
                    set: { newId in
                        selectionEpoch += 1
                        selectedNodeId = newId
                        selectedProjectId = nil
                        selectedDraftId = nil
                        fallbackDraft = nil
                        sourceIdeaIds = []
                        statusBanner = nil
                        if let node = coordinator.nodes.first(where: { $0.nodeId == newId }) {
                            Task { await coordinator.refreshDrafts(for: node) }
                        }
                    }
                )) {
                    ForEach(coordinator.nodes) { n in
                        Text(n.displayName).tag(n.nodeId)
                    }
                }
                if let node = selectedNode {
                    let projs = coordinator.projectsByNode[node.nodeId] ?? []
                    if projs.isEmpty {
                        Text("Register a project on \(node.displayName) via `nestra projects add --id <slug> --repo <path>`.")
                            .font(.caption)
                            .foregroundStyle(NestraTheme.muted)
                    } else {
                        Picker("Project", selection: Binding(
                            get: { activeProjectId ?? "" },
                            set: { newPid in
                                selectionEpoch += 1
                                selectedProjectId = newPid
                                selectedDraftId = nil
                                fallbackDraft = nil
                                sourceIdeaIds = []
                                statusBanner = nil
                            }
                        )) {
                            ForEach(projs) { p in
                                Text(p.name).tag(p.projectId)
                            }
                        }
                    }
                }
            }

            Section("Describe Your Goal") {
                TextEditor(text: $vision)
                    .frame(minHeight: 90)
                Button("Generate Immutable Draft") {
                    Task { await generateDraft() }
                }
                .disabled(vision.trimmingCharacters(in: .whitespacesAndNewlines).count < 8 || isBusy)
                .tint(NestraTheme.teal)
            }

            if let node = selectedNode {
                let recent = coordinator.drafts(for: node.nodeId, projectId: activeProjectId)
                if !recent.isEmpty {
                    Section("Recent Plans") {
                        ForEach(recent) { item in
                            let phase = coordinator.lifecyclePhase(for: item)
                            VStack(alignment: .leading, spacing: 6) {
                                Button {
                                    selectionEpoch += 1
                                    selectedDraftId = item.draftId
                                    fallbackDraft = item
                                    draftRunId = item.suggestedRunId ?? "mobile-\(Int(Date().timeIntervalSince1970))"
                                    statusBanner = nil
                                } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack {
                                            Text(item.draftId)
                                                .font(.caption.monospaced().weight(.semibold))
                                                .foregroundStyle(NestraTheme.muted)
                                            Spacer()
                                            StatusPill(status: phaseBadgeStatus(phase))
                                        }
                                        Text(item.goal)
                                            .font(.subheadline)
                                            .foregroundStyle(NestraTheme.slate)
                                            .lineLimit(2)
                                    }
                                }
                                .buttonStyle(.plain)

                                if let rk = phase.runKey, let fedRun = coordinator.federatedRun(nodeId: node.nodeId, runKey: rk) {
                                    Button {
                                        openedRun = fedRun
                                    } label: {
                                        Label("Open Run (\(fedRun.run.runId))", systemImage: "arrow.up.right.square")
                                            .font(.caption.weight(.semibold))
                                    }
                                    .tint(NestraTheme.teal)
                                }
                            }
                            .padding(.vertical, 4)
                        }
                    }
                }
            }

            if let draft = resolvedActiveDraft, let node = selectedNode {
                let phase = coordinator.lifecyclePhase(for: draft)
                Section("Draft Review (\(draft.draftId))") {
                    HStack {
                        Text("State").font(.caption.weight(.semibold)).foregroundStyle(NestraTheme.muted)
                        Spacer()
                        StatusPill(status: phaseBadgeStatus(phase))
                    }
                    if draft.plannerStatus == "model_unavailable" {
                        Text("Host planner LLM unavailable — deterministic behavioral draft generated. Inspect checks before approving.")
                            .font(.caption)
                            .foregroundStyle(NestraTheme.amber)
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Goal").font(.caption.weight(.semibold)).foregroundStyle(NestraTheme.muted)
                        Text(draft.goal).font(.subheadline).foregroundStyle(NestraTheme.slate)
                    }
                    LabeledContent("Base Commit", value: String(draft.baseCommit.prefix(12)))
                    LabeledContent("Plan SHA", value: String(draft.planSha256.prefix(12)))
                    if let scopes = draft.permissions?.allowedScope, !scopes.isEmpty {
                        LabeledContent("Allowed Scope", value: scopes.joined(separator: ", "))
                    }
                    if !draft.secrets.isEmpty {
                        LabeledContent("Secret Refs", value: draft.secrets.joined(separator: ", "))
                    }
                    if let lim = draft.limits {
                        let wallMin = Int((lim.wallS ?? 0) / 60)
                        LabeledContent(
                            "Budgets",
                            value: "\(wallMin)m wall · \(lim.sessions ?? 0) sessions · \(lim.retries ?? 0) retries"
                        )
                    }
                    if !draft.criteria.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("Acceptance Criteria & Checks")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(NestraTheme.muted)
                            ForEach(draft.criteria) { c in
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack {
                                        Text("\(c.id): \(c.text)")
                                            .font(.caption.weight(.semibold))
                                            .foregroundStyle(NestraTheme.slate)
                                        if c.behavioral == true {
                                            Text("RED→GREEN")
                                                .font(.caption2.weight(.bold))
                                                .foregroundStyle(NestraTheme.teal)
                                        }
                                    }
                                    if let check = c.check, !check.isEmpty {
                                        Text(check.joined(separator: " "))
                                            .font(.system(.caption2, design: .monospaced))
                                            .foregroundStyle(NestraTheme.muted)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                }
                            }
                        }
                    }
                    LabeledContent("Steps", value: "\(draft.milestones.count)")
                    ForEach(draft.milestones) { ms in
                        VStack(alignment: .leading, spacing: 2) {
                            Text("\(ms.id): \(ms.title)").font(.subheadline.weight(.semibold))
                            Text(ms.task).font(.caption).foregroundStyle(NestraTheme.muted)
                        }
                    }

                    switch phase {
                    case .draft:
                        TextField("Run ID", text: $draftRunId)
                            .textInputAutocapitalization(.never)
                        Button {
                            Task { await approveActiveDraft(draft) }
                        } label: {
                            Label("Approve with Face ID & Start", systemImage: "faceid")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(NestraTheme.teal)
                        .disabled(isBusy || draftRunId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    case .approvedReady(let rk):
                        Button {
                            Task { await retryStartDraft(draft, on: node) }
                        } label: {
                            Label("Retry Start with Face ID", systemImage: "faceid")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(NestraTheme.amber)
                        .disabled(isBusy)

                        if let fedRun = coordinator.federatedRun(nodeId: node.nodeId, runKey: rk) {
                            Button {
                                openedRun = fedRun
                            } label: {
                                Label("Open Run", systemImage: "arrow.up.right.square")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .tint(NestraTheme.teal)
                        }

                    case .started(let rk, _):
                        if let fedRun = coordinator.federatedRun(nodeId: node.nodeId, runKey: rk) {
                            Button {
                                openedRun = fedRun
                            } label: {
                                Label("Open Run (\(fedRun.run.runId))", systemImage: "arrow.up.right.square")
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(NestraTheme.teal)
                        }

                    case .approvedUnlinked:
                        Button {
                            Task { _ = await coordinator.refreshNode(node) }
                        } label: {
                            Label("Refresh Host State", systemImage: "arrow.clockwise")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }

            if let statusBanner {
                Section {
                    Text(statusBanner)
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.slate)
                }
            }
        }
        .task(id: selectedNode?.nodeId) {
            if let node = selectedNode {
                await coordinator.refreshDrafts(for: node)
            }
        }
    }

    private var activeProjectId: String? {
        guard let node = selectedNode else { return nil }
        let projs = coordinator.projectsByNode[node.nodeId] ?? []
        if let pid = selectedProjectId, projs.contains(where: { $0.projectId == pid }) {
            return pid
        }
        return projs.first?.projectId
    }

    private var resolvedActiveDraft: PlanDraft? {
        guard let node = selectedNode, let pid = activeProjectId, let did = selectedDraftId else { return nil }
        if let live = coordinator.drafts(for: node.nodeId, projectId: pid).first(where: { $0.draftId == did }) {
            return live
        }
        if let fb = fallbackDraft, fb.draftId == did, fb.nodeId == node.nodeId, fb.projectId == pid {
            return fb
        }
        return nil
    }

    private func phaseBadgeStatus(_ phase: DraftLifecyclePhase) -> String {
        switch phase {
        case .draft: return "DRAFT"
        case .approvedReady, .approvedUnlinked: return "APPROVED_READY"
        case .started(_, let st): return st
        }
    }

    private var selectedFederatedRun: FederatedRunItem? {
        if let id = selectedRunId, let match = coordinator.runs.first(where: { $0.id == id }) {
            return match
        }
        return coordinator.runs.first
    }

    private var selectedNode: PairedNodeConfig? {
        if let nid = selectedNodeId, let match = coordinator.nodes.first(where: { $0.nodeId == nid }) {
            return match
        }
        return coordinator.nodes.first
    }

    private func loadChatHistory() async {
        guard let current = selectedFederatedRun, let api = try? coordinator.client(for: current.node) else { return }
        if let hist = try? await api.fetchChatHistory(runKey: current.run.runKey) {
            messages = hist
        }
    }

    private func sendConsult(_ current: FederatedRunItem) async {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        isBusy = true
        defer { isBusy = false }
        do {
            let api = try coordinator.client(for: current.node)
            let msg = try await api.sendConsult(runKey: current.run.runKey, message: q)
            messages.append(msg)
            question = ""
        } catch {
            statusBanner = error.localizedDescription
        }
    }

    private func generateDraft() async {
        guard let node = selectedNode, let pid = activeProjectId else { return }
        let epoch = selectionEpoch
        let targetNodeId = node.nodeId
        let targetPid = pid
        let submittedVision = vision
        let linkedIdeaIds = sourceIdeaIds
        isBusy = true
        statusBanner = nil
        defer { isBusy = false }
        do {
            let api = try coordinator.client(for: node)
            let draft = try await api.createPlanDraft(projectId: targetPid, vision: submittedVision, sourceIdeaIds: linkedIdeaIds)
            await coordinator.refreshDrafts(for: node)
            guard selectionEpoch == epoch,
                  selectedNode?.nodeId == targetNodeId,
                  activeProjectId == targetPid else {
                return
            }
            selectedDraftId = draft.draftId
            fallbackDraft = draft
            sourceIdeaIds = []
            draftRunId = draft.suggestedRunId ?? "mobile-\(Int(Date().timeIntervalSince1970))"
        } catch {
            if selectionEpoch == epoch && selectedNode?.nodeId == targetNodeId {
                statusBanner = error.localizedDescription
            }
        }
    }

    private func approveActiveDraft(_ draft: PlanDraft) async {
        guard let node = selectedNode, draft.nodeId == node.nodeId else { return }
        let epoch = selectionEpoch
        let targetNodeId = node.nodeId
        let targetPid = activeProjectId
        let capturedVision = vision
        isBusy = true
        statusBanner = nil
        defer { isBusy = false }
        do {
            let outcome = try await coordinator.approveAndStartDraft(
                node: node,
                draft: draft,
                runId: draftRunId,
                startImmediately: true
            )
            let updatedDraft = draft.markingApproved(runKey: outcome.approval.runKey)
            let stillOnSameSelection = (
                selectionEpoch == epoch &&
                selectedNode?.nodeId == targetNodeId &&
                activeProjectId == targetPid &&
                selectedDraftId == draft.draftId
            )
            if stillOnSameSelection {
                fallbackDraft = updatedDraft
            }
            if stillOnSameSelection && vision == capturedVision {
                vision = ""
            }
            if outcome.started {
                NestraHaptics.success()
                if stillOnSameSelection {
                    statusBanner = "Approved and started run \(outcome.approval.runId)."
                    if let fedRun = coordinator.federatedRun(nodeId: node.nodeId, runKey: outcome.approval.runKey) {
                        openedRun = fedRun
                    }
                }
            } else if outcome.needsManualRetryStart {
                NestraHaptics.warning()
                if stillOnSameSelection {
                    statusBanner = "Plan approved (\(outcome.approval.runId)), but start did not complete: \(outcome.startError ?? "unknown error"). Tap Retry Start with Face ID below."
                }
            } else {
                NestraHaptics.success()
                if stillOnSameSelection {
                    statusBanner = "Approved run \(outcome.approval.runId)."
                }
            }
        } catch {
            if selectionEpoch == epoch && selectedNode?.nodeId == targetNodeId {
                statusBanner = error.localizedDescription
            }
        }
    }

    private func retryStartDraft(_ draft: PlanDraft, on node: PairedNodeConfig) async {
        let epoch = selectionEpoch
        let targetNodeId = node.nodeId
        let targetPid = activeProjectId
        isBusy = true
        statusBanner = nil
        defer { isBusy = false }
        do {
            let res = try await coordinator.retryStartApprovedDraft(node: node, draft: draft)
            guard res.ok && res.noop != true && (res.started == true || res.status == "RUNNING") else {
                NestraHaptics.warning()
                if selectionEpoch == epoch && selectedNode?.nodeId == targetNodeId {
                    statusBanner = "Run did not start (\(res.status ?? "noop")). Host state refreshed."
                }
                return
            }
            NestraHaptics.success()
            guard selectionEpoch == epoch,
                  selectedNode?.nodeId == targetNodeId,
                  activeProjectId == targetPid,
                  selectedDraftId == draft.draftId else {
                return
            }
            if let rk = coordinator.lifecyclePhase(for: draft).runKey,
               let fedRun = coordinator.federatedRun(nodeId: node.nodeId, runKey: rk) {
                statusBanner = "Started run \(fedRun.run.runId)."
                openedRun = fedRun
            }
        } catch {
            NestraHaptics.warning()
            if selectionEpoch == epoch && selectedNode?.nodeId == targetNodeId {
                statusBanner = error.localizedDescription
            }
        }
    }
}

struct NodesSettingsView: View {
    let coordinator: NestraCoordinator
    let onPairTap: () -> Void

    var body: some View {
        NavigationStack {
            List {
                Section("Paired Nestra Nodes") {
                    ForEach(coordinator.nodes) { node in
                        let st = coordinator.nodeStatuses[node.nodeId]
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text(node.displayName)
                                    .font(.headline)
                                Spacer()
                                Circle()
                                    .fill(st?.online == true ? NestraTheme.teal : NestraTheme.amber)
                                    .frame(width: 10, height: 10)
                            }
                            Text(node.origin)
                                .font(.caption.monospaced())
                                .foregroundStyle(NestraTheme.muted)
                            Text("Scopes: \(node.scopes.joined(separator: ", "))")
                                .font(.caption)
                                .foregroundStyle(NestraTheme.teal)
                            if let ver = st?.version {
                                Text("Version: \(ver)")
                                    .font(.caption2)
                                    .foregroundStyle(NestraTheme.muted)
                            }
                        }
                        .swipeActions(edge: .trailing) {
                            Button("Unpair", role: .destructive) {
                                Task { await coordinator.removeNode(node) }
                            }
                        }
                    }

                    Button {
                        onPairTap()
                    } label: {
                        Label("Pair Another Node", systemImage: "plus.circle.fill")
                            .foregroundStyle(NestraTheme.teal)
                    }
                }

                Section("Security & Notifications") {
                    Label("Tokens stored in iOS Keychain (WhenUnlockedThisDeviceOnly)", systemImage: "lock.shield")
                        .font(.caption)
                    Label("Face ID / Touch ID required before decide & admin actions", systemImage: "faceid")
                        .font(.caption)
                    Label("Local notifications are best-effort & zero-content (APNs arrives in v0.10.1)", systemImage: "bell.badge")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)
                }
            }
            .navigationTitle("Nodes")
            .refreshable { _ = await coordinator.refreshAll() }
        }
    }
}
