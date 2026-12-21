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
                    Text("In this conversation").font(.headline)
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
                            Text("A task follows a plan you approve. Start it separately and track its progress here.")
                                .foregroundStyle(.secondary)
                            Button("Draft a project plan", systemImage: "doc.badge.plus") {
                                var draft = app.draft(for: chat.thread)
                                draft.mode = .architect
                                app.updateDraft(draft, for: chat.thread)
                            }.buttonStyle(.link)
                        }
                    }
                    ForEach(linked, id: \.self) { key in
                        let run = app.runs.first { $0.runKey == key }
                        Button {
                            app.sheet = .run(key)
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(run?.goal ?? chat.workspace?.runs.first { $0.runKey == key }?.title ?? "Open task")
                                    .font(.headline).lineLimit(4)
                                if let run {
                                    Text(run.openQuestion == nil ? run.progressText : "Question for you").foregroundStyle(.secondary)
                                    if run.milestonesTotal > 0 { ProgressView(value: run.progressFraction).controlSize(.small) }
                                    if let reason = run.reason?.nonempty { Text(reason).lineLimit(3) }
                                }
                                Label("Open task", systemImage: "arrow.up.right.square").foregroundStyle(Color.signal)
                            }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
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
                                            try await app.authorize("Link \(run.title) to this conversation", on: api)
                                            let id = chat.receipts.requestID(["link", run.runKey])
                                            _ = try await api.workspaceAction(threadId: chat.thread.id, action: "link", requestId: id, runKey: run.runKey)
                                            chat.receipts.received(id)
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

struct AllRuns: View {
    let app: Desktop
    var body: some View {
        VStack(alignment: .leading) {
            Text("All tasks").font(.title2.bold())
            if app.runs.isEmpty { Text("No tasks on \(app.name) yet.") }
            List(app.runs) { run in
                Button { app.sheet = .run(run.runKey) } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(run.goal).font(.headline)
                        Text(run.openQuestion?.prompt ?? run.progressText).foregroundStyle(.secondary)
                    }.padding(6).frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                }.buttonStyle(.plain)
            }
        }.padding().frame(width: 620, height: 460)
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
        VStack(alignment: .leading, spacing: 12) {
            Text(original.stageTitle).font(.title2.bold())
            Text(app.project?.label ?? "No project").font(.headline)
            if !fresh { Notice("This proposal changed or disconnected. Return to the conversation to inspect its latest revision.") }
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(original.goal).font(.headline)
                    Text(original.summary)
                    TaskReadinessView(job: original) { decide("assess") }
                        .disabled(!fresh || original.sha256.isEmpty)
                    Text("Commands, permissions and costs").font(.headline)
                    ArchitectTermsView(job: original, polish: false)
                    Text("Revision  " + original.sha256).font(.caption.monospaced())
                }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
            }
            if original.macOnly && !app.local { Notice("Review this decision on the executing Mac.") }
            if original.stage == "draft" { Text("Review can use up to 4 model calls and run the experiments shown above.") }
            if original.stage == "reviewed" { Text("Approval records this plan. Execution requires a separate Start decision.") }
            HStack {
                Group {
                    if original.stage == "draft" { Button("Authorize review & experiments") { decide("review") }.buttonStyle(InkButton()) }
                    if original.stage == "reviewed" { Button("Approve this revision") { decide("approve") }.buttonStyle(InkButton()) }
                }.disabled(original.details.isEmpty || (original.macOnly && !app.local))
                if ["draft", "reviewed"].contains(original.stage) {
                    Button("Decline", role: .destructive) { decide("decline") }
                }
            }.disabled(!fresh || original.sha256.isEmpty)
        }.padding(22).frame(width: 720, height: 560)
    }

    func decide(_ action: String) {
        app.perform {
            guard let api = chat.api else { throw DesktopError("Reconnect to review this plan.") }
            try await app.authorize("\(action.capitalized) the displayed plan revision", on: api)
            let current = try await api.fetchWorkspace(threadId: chat.thread.id)
            defer { chat.revision += 1 }
            guard fresh, current.matches(chat.thread, project: app.project), current.jobs.contains(where: original.matchesDecision)
            else { throw DesktopError("Revision changed. Reopen the current plan in the conversation.") }
            let id = chat.receipts.requestID([action, original.id, original.sha256])
            _ = try await api.workspaceAction(threadId: chat.thread.id, action: action, requestId: id, job: original)
            chat.receipts.received(id)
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
            Text(card.goal).font(.title2)
            if let draft {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        Label(draft.projectId ?? "Project unavailable", systemImage: "folder")
                        GroupBox("Allowed files") {
                            Text(draft.permissions?.allowedScope?.joined(separator: "\n").nonempty ?? "Scope unavailable")
                                .font(.body.monospaced()).frame(maxWidth: .infinity, alignment: .leading)
                        }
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
                    Button("Approve plan without starting") {
                        app.perform {
                            guard let api = app.api else { throw DesktopError("Reconnect to continue.") }
                            try await app.authorize("Approve this plan", on: api)
                            let result = try await api.approveDraft(draft, runId: draft.suggestedRunId?.nonempty ?? "desktop-" + UUID().uuidString.lowercased())
                            app.sheet = .run(result.runKey)
                        }
                    }.buttonStyle(InkButton())
                } else { Notice("This revision is no longer available for approval.") }
            } else if app.issue == nil { ProgressView() }
        }.padding(22).frame(width: 680, height: 530)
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
