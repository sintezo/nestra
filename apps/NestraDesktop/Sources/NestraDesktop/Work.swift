import SwiftUI
import NestraCore

struct WorkInspector: View {
    let app: Desktop
    let chat: Conversation
    var body: some View {
        let linked = chat.linkedKeys(in: app)
        let available = chat.workspace?.runs.filter { !$0.linked && !linked.contains($0.runKey) } ?? []
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Tasks & tools").font(.system(size: 15, weight: .semibold))
                Spacer()
                Button("Hide tasks and tools", systemImage: "xmark") { app.showWork = false }.labelStyle(.iconOnly)
            }.padding(.horizontal, 18).frame(height: 34).padding(.bottom, 14)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 17) {
                    HStack(spacing: 9) {
                        Image(systemName: "bubble.left.and.text.bubble.right").foregroundStyle(Color.signal)
                        Text("In this conversation").font(.system(size: 13, weight: .medium))
                        Spacer()
                        if !linked.isEmpty { Text(linked.count.formatted()).foregroundStyle(.secondary) }
                    }
                    if let error = chat.workError { Notice(error) }
                    else if chat.thread.projectId == nil {
                        Text("Open a conversation in a project to plan a task or link an existing one.").foregroundStyle(.secondary)
                    } else if !app.supportsWork {
                        Text("Update Nestra on this Mac to plan and link tasks.").foregroundStyle(.secondary)
                    } else if !app.canSetup {
                        Text("Planning requires permission to read the project, chat and make decisions.").foregroundStyle(.secondary)
                    } else if let workspace = chat.workspace, linked.isEmpty {
                        if let job = workspace.jobs.first(where: { $0.isBusy || ["draft", "reviewed"].contains($0.stage) }) {
                            Button(job.stageTitle) { app.sheet = .proposal(job) }.buttonStyle(.link)
                            Text(job.goal).lineLimit(3).foregroundStyle(.secondary)
                        } else {
                            VStack(alignment: .leading, spacing: 12) {
                                Image(systemName: "square.3.layers.3d").font(.title2).foregroundStyle(Color.signal)
                                Text("No linked tasks").fontWeight(.semibold)
                                Text("Draft a plan, then review it here. You choose when to start.")
                                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                Button("Draft a project plan", systemImage: "plus") {
                                    var draft = app.draft(for: chat.thread)
                                    draft.mode = .architect
                                    app.updateDraft(draft, for: chat.thread)
                                }.buttonStyle(DialogButton())
                            }.padding(14).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color.signal.opacity(0.065), in: RoundedRectangle(cornerRadius: 14))
                        }
                    } else if linked.isEmpty {
                        Text(app.online && chat.historyError == nil ? "Loading tasks…" : "Task details unavailable").foregroundStyle(.secondary)
                    }
                    ForEach(linked, id: \.self) { key in
                        let run = app.runs.first { $0.runKey == key }
                        Button {
                            app.sheet = .run(key)
                        } label: {
                            LinkedTaskRow(title: run?.goal.nonempty ?? chat.workspace?.runs.first { $0.runKey == key }?.title ?? "Open task", run: run)
                        }
                    }
                    if !available.isEmpty {
                        Divider()
                        DisclosureGroup("Other project tasks (\(available.count))") {
                            ForEach(available) { run in
                                VStack(alignment: .leading, spacing: 6) {
                                    Button(run.title) { app.sheet = .run(run.runKey) }.lineLimit(3)
                                    Button("Link to conversation", systemImage: "link") {
                                        app.perform {
                                            guard let api = chat.api else { throw DesktopError("Reconnect to link tasks.") }
                                            try await app.authorize(.workspace("link"), "Link \(run.title) to this conversation", on: api)
                                            _ = try await chat.receipts.submit(["link", run.runKey]) { id in
                                                try await api.workspaceAction(threadId: chat.thread.id, action: "link", requestId: id, runKey: run.runKey)
                                            }
                                            chat.revision += 1
                                        }
                                    }.foregroundStyle(Color.signal)
                                }
                            }
                        }
                    }
                    if app.local && app.project != nil {
                        #if !NESTRA_SANDBOX
                        Divider()
                        Text("Project tools").font(.headline)
                        ForEach(Tool.allCases, id: \.self) { tool in
                            Button(tool.rawValue, systemImage: tool.symbol) { app.sheet = .tools(tool) }
                        }
                        #endif
                        if let workspace = chat.workspace, workspace.library != nil {
                            GitLibraryPanel(app: app, chat: chat, workspace: workspace).id(workspace.threadId)
                        }
                    } else if !app.local && !linked.isEmpty {
                        Text("Open a task to inspect changes on the other Mac.").foregroundStyle(.secondary)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(18)
            }
            .disabled(app.busy || !app.online)
        }.buttonStyle(.plain)
    }
}

private struct LinkedTaskRow: View {
    let title: String
    let run: RunSummary?

    var body: some View {
        let attention = (run?.ownerPriority ?? 2) < 2
        let color = attention ? Color.studio(0x994805, 0xFFBD74) : Color.signal
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                if let run {
                    Label(run.openQuestion != nil ? "Question for you" : taskProgress(status: run.status, done: 0, total: 0),
                          systemImage: attention ? "exclamationmark.circle" : run.isRunning ? "waveform.path.ecg" : "checklist")
                        .font(.system(size: 12, weight: .medium)).foregroundStyle(color)
                }
                Spacer(minLength: 0)
                if let run, run.milestonesTotal > 0 {
                    Text("\(run.milestonesDone)/\(run.milestonesTotal)").font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary).fixedSize()
                        .accessibilityLabel("\(run.milestonesDone) of \(run.milestonesTotal) milestones")
                }
                Image(systemName: "arrow.up.right").font(.caption).foregroundStyle(.secondary)
            }
            Text(title).font(.system(size: 14, weight: .semibold)).lineLimit(4)
                .fixedSize(horizontal: false, vertical: true)
            if let run, run.milestonesTotal > 0 {
                ProgressView(value: run.progressFraction).controlSize(.small).tint(color)
            }
            if let detail = run?.openQuestion?.prompt ?? run?.reason?.nonempty {
                Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(3)
            }
        }.padding(14).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.raised, in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(color.opacity(0.18)))
            .modifier(DialogRow()).accessibilityHint("Open task details")
    }
}

struct AllRuns: View {
    let app: Desktop
    @State private var query = ""
    @State private var selected: String?
    @State private var filter = TaskFilter.all

    var body: some View {
        if let key = selected, let api = app.api {
            VStack(alignment: .leading, spacing: 12) {
                Button("Back to tasks", systemImage: "chevron.left") { selected = nil }
                    .buttonStyle(.plain).foregroundStyle(Color.signal).padding(.leading, 26)
                RunView(app: app, api: api, key: key).id(key)
            }
        } else {
            let tasks = filter.results(app.runs, matching: query)
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 9) {
                    Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                    TextField("Search tasks", text: $query).textFieldStyle(.plain)
                    if !query.isEmpty {
                        Button("Clear", systemImage: "xmark.circle.fill") { query = "" }
                            .buttonStyle(.plain).labelStyle(.iconOnly).foregroundStyle(.secondary)
                    }
                }.padding(.horizontal, 12).frame(height: 37).insetSurface()
                HStack(spacing: 3) {
                    ForEach(TaskFilter.allCases, id: \.self) { item in
                        DialogTab(title: item.rawValue, icon: item.icon, selected: filter == item) { filter = item }
                    }
                    Spacer()
                    Text(tasks.count.formatted()).monospacedDigit().foregroundStyle(.secondary).padding(.trailing, 8)
                }
                if tasks.isEmpty {
                    VStack(spacing: 12) {
                        Image(systemName: app.runs.isEmpty ? "tray" : "magnifyingglass")
                            .font(.system(size: 26)).foregroundStyle(Color.signal)
                        Text(app.runs.isEmpty ? "No tasks on this Mac yet" : "No matching tasks").font(.headline)
                        if app.runs.isEmpty {
                            Text("Once you approve a plan, its task will appear here.").foregroundStyle(.secondary)
                        } else { Button("Show all tasks") { query = ""; filter = .all } }
                    }.frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(tasks) { run in
                                Button { selected = run.runKey } label: { TaskRow(run: run) }
                                    .buttonStyle(.plain).disabled(!app.online)
                                if run.id != tasks.last?.id { Divider().padding(.leading, 47).opacity(0.55) }
                            }
                        }
                    }.id([query, filter.rawValue])
                }
            }.dialogInsets()
        }
    }
}

enum TaskFilter: String, CaseIterable {
    case all = "All", attention = "Needs attention", active = "Active", completed = "Completed"
    var icon: String {
        switch self {
        case .all: "square.grid.2x2"
        case .attention: "bell"
        case .active: "waveform.path.ecg"
        case .completed: "checkmark.circle"
        }
    }

    func results(_ runs: [RunSummary], matching query: String) -> [RunSummary] {
        let term = query.trimmed
        return runs.filter { run in
            guard term.isEmpty || [run.goal, run.progressText, run.openQuestion?.prompt ?? ""]
                .contains(where: { $0.localizedStandardContains(term) }) else { return false }
            switch self {
            case .all: return true
            case .attention: return run.ownerPriority < 2
            case .active: return run.isRunning
            case .completed: return CompletedOutcome.isCompletedStatus(run.status) && !run.isRunning
            }
        }
    }
}

private struct TaskRow: View {
    let run: RunSummary
    var body: some View {
        let attention = run.ownerPriority < 2
        let complete = CompletedOutcome.isCompletedStatus(run.status) && !run.isRunning
        let accent = attention ? Color.studio(0xA04B10, 0xFFBB73) :
            complete ? Color.studio(0x08745F, 0x67D6B0) : .signal
        return HStack(spacing: 13) {
            Image(systemName: attention ? "exclamationmark.circle" : complete ? "checkmark.circle" :
                    run.isRunning ? "waveform.path.ecg" : "circle.dashed")
                .font(.system(size: 17, weight: .medium)).foregroundStyle(accent)
                .frame(width: 30, height: 30).background(accent.opacity(0.095), in: Circle())
            VStack(alignment: .leading, spacing: 5) {
                Text(run.goal).font(.system(size: 14, weight: .medium)).lineLimit(2)
                Text(run.openQuestion?.prompt ?? run.progressText).font(.system(size: 12))
                    .foregroundStyle(attention ? accent : .secondary).lineLimit(2)
            }
            Spacer(minLength: 10)
            if run.milestonesTotal > 0 && run.isRunning {
                ProgressView(value: run.progressFraction).controlSize(.small).frame(width: 64)
            }
            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.secondary)
        }.padding(.vertical, 14).padding(.horizontal, 9).modifier(DialogRow()).help(run.goal)
    }
}

struct ProposalView: View {
    let app: Desktop
    let chat: Conversation
    let original: WorkspaceJob
    var fresh: Bool {
        app.online && app.api === chat.api && app.activeID == chat.thread.id &&
        chat.workspace?.matches(chat.thread, project: app.project) == true &&
        chat.workspace?.jobs.contains(where: original.matchesDecision) == true
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if !fresh { Notice("This proposal changed or disconnected. Return to the conversation to inspect its latest revision.") }
                    Label(app.project?.label ?? "No project", systemImage: "folder").foregroundStyle(Color.signal)
                    Text(original.goal).font(.system(size: 17, weight: .semibold))
                    Text(original.summary).lineSpacing(3)
                    TaskReadinessView(job: original) { decide("assess") }
                        .disabled(!fresh || original.sha256.isEmpty)
                    VStack(alignment: .leading, spacing: 12) {
                        Label("Commands, permissions and costs", systemImage: "lock")
                            .fontWeight(.semibold)
                        ArchitectTermsView(job: original, polish: false)
                        Text("Revision  " + original.sha256).font(.caption.monospaced()).foregroundStyle(.secondary)
                    }.padding(16).insetSurface()
                }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
            }.dialogInsets()
            if original.macOnly && !app.local { Notice("Review this decision on the executing Mac.").padding(.horizontal, 26) }
            if ["draft", "reviewed"].contains(original.stage) {
                DialogFooter {
                    Button("Decline", role: .destructive) { decide("decline") }
                    Spacer()
                    Text(original.stage == "draft" ? "Up to 4 model calls and the experiments listed above." :
                        "Execution requires a separate Start decision.")
                        .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    let review = original.stage == "draft"
                    PlanConsentButton(target: "\(app.name) · \(original.goal.prefix(120)) · \(original.sha256.prefix(10))",
                                      polish: chat.thread.language == "pl", review: review,
                                      perform: { decide(review ? "review" : "approve") }) {
                        Text(review ? "Authorize review & experiments" : "Approve this revision")
                    }.buttonStyle(DialogButton(primary: true)).fixedSize()
                        .disabled(original.details.isEmpty || (original.macOnly && !app.local))
                }.disabled(!fresh || original.sha256.isEmpty)
            }
        }
    }

    func decide(_ action: String) {
        app.perform {
            guard let api = chat.api else { throw DesktopError("Reconnect to review this plan.") }
            try await app.authorize(.workspace(action, job: original), "\(action.capitalized) the displayed plan revision", on: api)
            let current = try await api.fetchWorkspace(threadId: chat.thread.id)
            defer { chat.revision += 1 }
            guard fresh, current.matches(chat.thread, project: app.project), current.jobs.contains(where: original.matchesDecision)
            else { throw DesktopError("Revision changed. Reopen the current plan in the conversation.") }
            _ = try await chat.receipts.submit([action, original.id, original.sha256]) { id in
                try await api.workspaceAction(threadId: chat.thread.id, action: action, requestId: id, job: original)
            }
            app.sheet = nil
        }
    }
}

struct DraftView: View {
    let app: Desktop
    let card: ChatPlanCard
    @State var draft: PlanDraft?
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let draft {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(card.goal).font(.system(size: 17, weight: .semibold))
                        Label(draft.projectId ?? "Project unavailable", systemImage: "folder")
                        VStack(alignment: .leading, spacing: 9) {
                            Label("Allowed files", systemImage: "folder.badge.gearshape").fontWeight(.medium)
                            Text(draft.permissions?.allowedScope?.joined(separator: "\n").nonempty ?? "Scope unavailable")
                                .font(.body.monospaced()).frame(maxWidth: .infinity, alignment: .leading)
                        }.padding(14).insetSurface()
                        if let limits = draft.limits {
                            HStack {
                                if let seconds = limits.wallS { Text("\(seconds.formatted()) s total") }
                                if let count = limits.sessions { Text("\(count) sessions") }
                                if let count = limits.retries { Text("\(count) retries") }
                            }.foregroundStyle(.secondary)
                        }
                        if let reason = draft.executionGateReason?.nonempty { Notice(reason) }
                        if !draft.secrets.isEmpty {
                            Label("Required secrets · " + draft.secrets.joined(separator: ", "), systemImage: "key")
                        }
                        ForEach(draft.milestones) { item in
                            DisclosureGroup(item.title.nonempty ?? item.id) {
                                VStack(alignment: .leading, spacing: 6) {
                                    Text(item.task)
                                    ForEach(item.risk, id: \.self) { risk in Label(risk, systemImage: "exclamationmark.triangle") }
                                    if let check = item.check { Text(pretty(check)).font(.caption.monospaced()) }
                                }.frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                        if !draft.criteria.isEmpty {
                            DisclosureGroup("Acceptance checks (\(draft.criteria.count))") {
                                ForEach(draft.criteria) { item in
                                    Text(item.text).frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                        }
                        DisclosureGroup("Full plan and exact checks") {
                            Text(pretty(draft)).font(.body.monospaced()).frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                }
                if let key = draft.approvedRunKey { Button("Open task") { app.sheet = .run(key) } }
                else if !draft.approved && draft.planSha256 == card.planSha256 && draft.projectId == app.project?.id {
                    PlanConsentButton(target: "\(app.name) · \(draft.goal.prefix(120)) · \(draft.planSha256.prefix(10))",
                                      polish: app.active?.language == "pl", perform: {
                        app.perform {
                            guard let api = app.api else { throw DesktopError("Reconnect to continue.") }
                            try await app.authorize(.approval(draft), "Approve this plan", on: api)
                            guard draft.nodeId == api.nodeId, draft.projectId == app.project?.id,
                                  draft.planSha256 == card.planSha256 else {
                                throw DesktopError("Project changed. Open the plan again.")
                            }
                            let result = try await api.approveDraft(draft, runId: draft.suggestedRunId?.nonempty ?? "desktop-" + UUID().uuidString.lowercased())
                            app.sheet = .run(result.runKey)
                        }
                    }) { Text("Approve plan without starting") }.buttonStyle(DialogButton(primary: true))
                } else { Notice("This revision is no longer available for approval.") }
            } else if app.issue == nil { ProgressView() }
        }.dialogInsets()
            .task {
                do {
                    draft = try await app.api?.listDrafts().first { $0.id == card.draftId && $0.nodeId == app.api?.nodeId }
                    if draft == nil { app.issue = "This plan is unavailable." }
                } catch { app.issue = error.localizedDescription }
            }
    }
}

func pretty(_ value: some Encodable) -> String {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
    return (try? String(decoding: encoder.encode(value), as: UTF8.self)) ?? "Details unavailable."
}
