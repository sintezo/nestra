import SwiftUI
import NestraCore

struct WorkInspector: View {
    let app: Desktop
    let chat: Conversation
    var linked: [String] {
        var keys = (chat.workspace?.runs ?? []).filter(\.linked).map(\.runKey)
        for run in app.active?.linkedRuns ?? [] where run.nodeId == chat.api.nodeId && !keys.contains(run.runKey) {
            keys.append(run.runKey)
        }
        return keys
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Work details").font(.system(size: 15, weight: .semibold))
                Spacer()
                Button("Hide work", systemImage: "xmark") { app.showWork = false }.labelStyle(.iconOnly)
            }.padding(.horizontal, 18).frame(height: 64)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 17) {
                    if app.local, let workspace = chat.workspace, workspace.library != nil {
                        GitLibraryPanel(app: app, chat: chat, workspace: workspace).id(workspace.threadId)
                    }
                    Text("Linked work").font(.headline).foregroundStyle(.secondary)
                    if let error = chat.workError { Notice(error) }
                    else if !app.supportsWork { Text("Upgrade this host to link work or use ARCHITECT.").foregroundStyle(.secondary) }
                    else if !app.canSetup { Text("Workspace access requires read, code, chat and decision permissions.") }
                    if linked.isEmpty { Text("No work linked yet.").foregroundStyle(.secondary) }
                    ForEach(linked, id: \.self) { key in
                        let run = app.runs.first { $0.runKey == key }
                        Button {
                            app.sheet = .run(key)
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(run?.goal ?? chat.workspace?.runs.first { $0.runKey == key }?.title ?? "View result")
                                    .font(.headline).lineLimit(4)
                                if let run {
                                    Text("\(run.status)  ·  \(run.milestonesDone)/\(run.milestonesTotal) milestones").foregroundStyle(.secondary)
                                    if let reason = run.reason?.nonempty { Text(reason).lineLimit(3) }
                                }
                                Label("Inspect result", systemImage: "doc.text.magnifyingglass").foregroundStyle(Color.accentColor)
                            }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                        }
                    }
                    let available = chat.workspace?.runs.filter { !$0.linked } ?? []
                    if !available.isEmpty {
                        Divider()
                        Text("Available in this project").font(.headline).foregroundStyle(.secondary)
                        ForEach(available) { run in
                            VStack(alignment: .leading, spacing: 6) {
                                Button(run.title) { app.sheet = .run(run.runKey) }.lineLimit(3)
                                Button("Link to conversation", systemImage: "link") {
                                    app.perform {
                                        try await app.authorize("Link \(run.title) to this conversation", on: chat.api)
                                        let id = chat.receipts.requestID(["link", run.runKey])
                                        _ = try await chat.api.workspaceAction(threadId: chat.thread.id, action: "link", requestId: id, runKey: run.runKey)
                                        chat.receipts.received(id)
                                        chat.revision += 1
                                    }
                                }.foregroundStyle(Color.accentColor)
                            }
                        }
                    }
                    Divider()
                    Text("Workspace").font(.headline).foregroundStyle(.secondary)
                    if app.local && app.project != nil {
                        ForEach(Tool.allCases, id: \.self) { tool in
                            Button(tool.rawValue, systemImage: tool.symbol) { app.sheet = .tools(tool) }
                        }
                    } else { Text("Open a project on this Mac for local files and terminal. Remote changes are in each result.").foregroundStyle(.secondary) }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(18)
            }
        }.buttonStyle(.plain).disabled(app.busy || !app.online)
    }
}

struct AllRuns: View {
    let app: Desktop
    var body: some View {
        VStack(alignment: .leading) {
            Text("All work").font(.title2.bold())
            if app.runs.isEmpty { Text("No work on this host yet.") }
            List(app.runs) { run in
                Button { app.sheet = .run(run.runKey) } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(run.goal).font(.headline)
                        Text(run.openQuestion?.prompt ?? run.status).foregroundStyle(.secondary)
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
            Text("ARCHITECT  ·  \(original.stage.capitalized)").font(.title2.bold())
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
            if original.stage == "draft" { Text("Review can use up to 4 provider calls and run the experiments shown above.") }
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
            try await app.authorize("\(action.capitalized) the displayed ARCHITECT revision", on: chat.api)
            let current = try await chat.api.fetchWorkspace(threadId: chat.thread.id)
            defer { chat.revision += 1 }
            guard fresh, current.matches(chat.thread, project: app.project), current.jobs.contains(where: original.matchesDecision)
            else { throw DesktopError("Revision changed. Reopen the current plan in the conversation.") }
            let id = chat.receipts.requestID([action, original.id, original.sha256])
            _ = try await chat.api.workspaceAction(threadId: chat.thread.id, action: action, requestId: id, job: original)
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
                ScrollView { Text(pretty(draft)).font(.body.monospaced()).textSelection(.enabled) }
                if let key = draft.approvedRunKey { Button("Open work") { app.sheet = .run(key) } }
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
