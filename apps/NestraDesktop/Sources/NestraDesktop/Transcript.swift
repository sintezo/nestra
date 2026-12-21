import SwiftUI
import NestraCore

struct Transcript: View {
    @Bindable var app: Desktop
    let chat: Conversation
    @FocusState var composing: Bool
    var draftBinding: Binding<Composition> {
        let thread = chat.thread
        return Binding(get: { app.draft(for: thread) }, set: { app.updateDraft($0, for: thread) })
    }

    func marker(_ job: WorkspaceJob) -> String { "workspace_\(job.id)_\(job.stage)" }
    var unplacedJobs: [WorkspaceJob] {
        let messages = Set(chat.messages.map(\.id))
        return (chat.workspace?.jobs ?? []).reversed().filter { !messages.contains(marker($0)) }
    }

    func proposal(_ job: WorkspaceJob) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text(job.stageTitle).font(.headline).foregroundStyle(Color.accentColor)
            Text(job.goal).font(.system(size: 17, weight: .semibold)).lineLimit(4)
            if !job.summary.isEmpty { Text(job.summary).lineLimit(5).textSelection(.enabled) }
            if !job.error.isEmpty { Notice(job.error) }
            HStack {
                if job.isBusy { ProgressView().controlSize(.small) }
                Button("Plan & permissions") {
                    app.sheet = .proposal(job)
                }.buttonStyle(.link)
                if !job.runKey.isEmpty {
                    Button("Open task") { app.sheet = .run(job.runKey) }.buttonStyle(.link)
                } else {
                    Button("Revise in chat") {
                        var draft = app.draft(for: chat.thread)
                        if draft.text.isEmpty { draft.text = job.goal }
                        draft.mode = .architect
                        app.updateDraft(draft, for: chat.thread)
                        composing = true
                    }.buttonStyle(.link)
                }
            }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text(app.active?.title.nonempty ?? "New conversation").font(.system(size: 16, weight: .semibold)).lineLimit(1)
                    Text("\(app.project?.label ?? chat.thread.projectId ?? "General")  ·  \(app.name)").lineLimit(1).foregroundStyle(.secondary)
                }
                Spacer()
                Toggle("Tasks & tools", systemImage: "sidebar.right", isOn: $app.showWork)
                    .toggleStyle(.button).fixedSize()
                    .buttonStyle(.borderless).keyboardShortcut("i", modifiers: [.command, .option])
                    .disabled(!app.online)
            }.padding(.horizontal, 22).frame(height: 64)
            Divider()
            if let error = chat.historyError { Notice(error).padding() }
            if let change = chat.visitChange {
                SinceLastVisitBanner(app: app, chat: chat, change: change)
            }
            if let pending = chat.unconfirmed {
                UnconfirmedSendBanner(app: app, chat: chat, pending: pending, draft: draftBinding.wrappedValue)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 24) {
                        if chat.loading && chat.messages.isEmpty { ProgressView().controlSize(.small) }
                        else if chat.messages.isEmpty && chat.workspace?.jobs.isEmpty != false && chat.historyError == nil {
                            Text(app.online ? "What would you like to work on?" : "No saved replies for this conversation yet.")
                                .font(.title2.weight(.semibold))
                        }
                        ForEach(chat.messages) { message in
                            if message.id == chat.visitChange?.firstNewMessageId {
                                NewSinceDivider()
                            }
                            if let job = chat.workspace?.jobs.first(where: { marker($0) == message.id }) {
                                proposal(job)
                            } else {
                                MessageRow(app: app, chat: chat, message: message)
                            }
                        }
                        if let turn = chat.activeTurn {
                            if app.online, let api = chat.api {
                                HStack {
                                    ProgressView().controlSize(.small)
                                    Text(chat.live.answer.isEmpty ? chat.live.activity : "Writing reply…").lineLimit(2).foregroundStyle(.secondary)
                                    Spacer()
                                    Button("Stop", systemImage: "stop.circle", role: .destructive) {
                                        app.perform {
                                            _ = try await api.cancelTurn(threadId: chat.thread.id, turnId: turn)
                                            chat.revision += 1
                                        }
                                    }
                                }
                                if !chat.live.answer.isEmpty { Text(chat.live.answer).textSelection(.enabled) }
                            } else {
                                Label("Reply in progress on \(app.name). Reconnect to resume.", systemImage: "clock.arrow.circlepath")
                                    .font(.callout).foregroundStyle(.secondary)
                            }
                        }
                        if let library = chat.workspace?.library, !library.summary.isEmpty || library.conflicts > 0 {
                            VStack(alignment: .leading, spacing: 7) {
                                Label("Suggested improvement", systemImage: "wrench.and.screwdriver").font(.headline)
                                if !library.summary.isEmpty { Text(library.summary) }
                                if library.conflicts > 0 { Text("Review divergent versions before activation · \(library.conflicts)") }
                                if app.local { Button("Show project tools") { app.showWork = true } }
                                else { Text("Choose storage in Tasks & tools on the Mac running this project.") }
                            }
                        }
                        ForEach(unplacedJobs) { job in proposal(job) }
                        let completedKeys = chat.completedLinkedKeys(in: app)
                        if !completedKeys.isEmpty {
                            VStack(alignment: .leading, spacing: 12) {
                                ForEach(Array(completedKeys.enumerated()), id: \.element) { index, runKey in
                                    if let loaded = chat.completedOutcomes[runKey] {
                                        let outcome = CompletedOutcome.build(
                                            detail: loaded.detail,
                                            changes: loaded.changes,
                                            canReadCode: app.canReadCode,
                                            isLocalHost: app.local
                                        )
                                        if index == 0 {
                                            CompletedWorkCard(
                                                app: app,
                                                chat: chat,
                                                outcome: outcome,
                                                previewImage: loaded.previewImage,
                                                previewError: loaded.previewError,
                                                focusComposer: { composing = true }
                                            )
                                        } else {
                                            DisclosureGroup {
                                                CompletedWorkCard(
                                                    app: app,
                                                    chat: chat,
                                                    outcome: outcome,
                                                    previewImage: loaded.previewImage,
                                                    previewError: loaded.previewError,
                                                    focusComposer: { composing = true }
                                                )
                                                .padding(.top, 6)
                                            } label: {
                                                HStack(spacing: 8) {
                                                    Image(systemName: outcome.kind.symbol).foregroundStyle(Color.accentColor)
                                                    Text(outcome.goal).font(.subheadline.weight(.semibold)).lineLimit(1)
                                                    Spacer()
                                                    Text(outcome.statusLabel).font(.caption).foregroundStyle(.secondary)
                                                }
                                            }
                                        }
                                    } else if let summary = app.runs.first(where: { $0.runKey == runKey }) {
                                        HStack(spacing: 10) {
                                            ProgressView().controlSize(.small)
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(summary.goal).font(.subheadline.weight(.semibold)).lineLimit(1)
                                                Text("Loading completed result…").font(.caption).foregroundStyle(.secondary)
                                            }
                                            Spacer()
                                            Button("Open task") { app.sheet = .run(runKey) }.buttonStyle(.link)
                                        }
                                        .padding(12)
                                        .background(Color.rail, in: RoundedRectangle(cornerRadius: 12))
                                    }
                                }
                            }
                        }
                        Color.clear.frame(height: 1).id("tail")
                    }.font(.system(size: 15)).lineSpacing(3).padding(24)
                }
                .onChange(of: chat.messages.last?.id, initial: true) { _, _ in proxy.scrollTo("tail") }
                .onChange(of: chat.workspace?.jobs.first?.id) { _, _ in proxy.scrollTo("tail") }
                .onChange(of: chat.completedOutcomes.count) { _, _ in proxy.scrollTo("tail") }
                .onChange(of: chat.live.answer) { _, _ in proxy.scrollTo("tail") }
            }
            if let step = chat.nextStep(in: app) {
                NextStepBar(app: app, step: step)
            }
            Composer(app: app, chat: chat, draft: draftBinding, focus: $composing)
        }
        .task(id: chat.revision) {
            guard chat.api != nil else { chat.loading = false; return }
            while !Task.isCancelled {
                await chat.reload(app)
                let busy = chat.activeTurn != nil || chat.workspace?.jobs.contains(where: \.isBusy) == true
                try? await Task.sleep(for: .seconds(busy ? 1 : 5))
            }
        }
        .task(id: chat.activeTurn) {
            guard let id = chat.activeTurn, let api = chat.api else { return }
            do {
                for try await event in api.streamTurnEvents(threadId: chat.thread.id, turnId: id, afterSeq: chat.live.seq) {
                    guard !Task.isCancelled, chat.activeTurn == id else { return }
                    chat.live.receive(event)
                }
            } catch { /* The status poll reconciles disconnects and terminal events. */ }
        }
        .onChange(of: app.sheet == nil) { _, closed in if closed { composing = true } }
    }
}

extension String { var nonempty: String? { isEmpty ? nil : self } }

struct MessageRow: View {
    let app: Desktop
    let chat: Conversation
    let message: ChatMessage
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if message.role == .user {
                Text(message.content).padding(.horizontal, 16).padding(.vertical, 11)
                    .background(Color.rail, in: RoundedRectangle(cornerRadius: 16))
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 32)
            } else {
                Text("Nestra").font(.headline).foregroundStyle(Color.accentColor)
                if NegotiatePresentation.shouldShowAssistantBubble(content: message.content,
                    summary: message.negotiateSummary, draftFailed: message.draftFailed) {
                    Text(message.content)
                }
            }
            if let card = message.planCard {
                Button(card.goal, systemImage: "doc.text") { app.sheet = .draft(card) }.buttonStyle(.link)
            }
            if let key = message.context?.runKey {
                Button(message.context?.title ?? "Open linked task", systemImage: "paperclip") { app.sheet = .run(key) }.buttonStyle(.link)
            }
            if message.projectSetup != nil {
                Button("Set up project…") { app.sheet = .setup }.disabled(!app.canSetup)
            }
            let polish = chat.thread.language == "pl"
            if let summary = message.negotiateSummary, NegotiatePresentation.isRevisionPause(summary) {
                Label(NegotiatePresentation.headerTitle(for: summary, polish: polish), systemImage: "pause.circle")
                    .font(.callout).foregroundStyle(.secondary)
            } else if let summary = message.negotiateSummary {
                DisclosureGroup(NegotiatePresentation.headerTitle(for: summary, polish: polish)) {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(["Astra", "Neon"], id: \.self) { name in
                            let verdict = name == "Astra" ? summary.astraVerdict : summary.neonVerdict
                            if let text = NegotiatePresentation.verdictLabel(verdict, polish: polish) {
                                Text("\(name) · \(text)")
                            }
                        }
                        let recent = (summary.diagnostics ?? []).suffix(3)
                        ForEach(recent.indices, id: \.self) { i in
                            Text(NegotiatePresentation.diagnosticLine(recent[i], polish: polish))
                        }
                        Text(polish ? "Liczba wywołań modeli · \(summary.callsUsed)" : "Model calls · \(summary.callsUsed)")
                    }.foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            if let failure = message.draftFailed, message.negotiateSummary == nil {
                Notice(NegotiatePresentation.safeDraftFailureMessage(failure, polish: polish))
            }
            if chat.messages.last?.id == message.id, chat.thread.projectUid != nil, chat.activeTurn == nil {
                ForEach(message.availableActions) { action in
                    if let title = NegotiatePresentation.safeActionLabel(for: action, polish: polish) {
                        Button(title, systemImage: action.kind == "resume_negotiate" ? "arrow.clockwise" :
                            action.kind == "draft_plan" ? "doc.badge.plus" : "bubble.left.and.bubble.right") {
                            app.perform { try await chat.choose(action, from: message.id, app: app) }
                        }.disabled(!app.online || chat.sending || chat.loading || app.busy || chat.historyError != nil)
                    }
                }
            }
        }.textSelection(.enabled)
    }
}

struct Composer: View {
    let app: Desktop
    let chat: Conversation
    @Binding var draft: Composition
    var focus: FocusState<Bool>.Binding

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            if draft.mode == .auto && ![.auto, .architect].contains(draft.method) {
                Text("Auto suggests " + draft.method.menuTitle).font(.caption).foregroundStyle(.secondary)
            }
            if draft.method == .architect {
                if chat.workspace == nil { Notice(chat.workError ?? "Select a project on a Mac with planning access.") }
                DisclosureGroup("Project plan · Up to 5 model calls", isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Generate a proposal only. Review, approval and execution are separate decisions.")
                        TextField("Allowed paths, one per line", text: $draft.scope, axis: .vertical)
                            .textFieldStyle(.roundedBorder).lineLimit(2...4)
                        HStack { limit("Total (s)", $draft.wall); limit("Sessions", $draft.sessions)
                            limit("Each (s)", $draft.seconds); limit("Retries", $draft.retries) }
                        if !draft.valid {
                            Text("Enter a goal and relative paths without wildcards. Limits are 1–86,400 s, 1–100 sessions, 1–3,600 s each and 1–10 retries.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }.padding(.vertical, 6)
                }
            }
            if !draft.attachments.isEmpty {
                ForEach(draft.attachments) { file in
                    HStack {
                        Button(file.name, systemImage: "doc.text") { app.sheet = .attachment(file) }.buttonStyle(.link)
                        Spacer()
                        Button("Remove") { draft.attachments.removeAll { $0.id == file.id } }.buttonStyle(.borderless)
                    }
                }
                Text("File contents will be sent in this message. Check for private data.").font(.caption)
            }
            let count = draft.message.unicodeScalars.count
            if count > 3200 || !draft.attachments.isEmpty {
                Text("\(count) / 4,000 characters").foregroundStyle(count > 4000 ? Color.red : Color.secondary)
            }
            if !draft.isEmpty && app.draftScope(for: chat.thread) != nil {
                Label(
                    app.online
                        ? "Draft saved locally for this conversation"
                        : "Draft saved offline — send unlocks when reconnected",
                    systemImage: app.online ? "doc.badge.clock" : "icloud.slash"
                )
                .font(.caption)
                .foregroundStyle(.secondary)
            }
            HStack(alignment: .center, spacing: 12) {
                Button("Attach text", systemImage: "plus") {
                    let panel = NSOpenPanel()
                    panel.allowsMultipleSelection = true
                    if panel.runModal() == .OK {
                        do { draft.attachments += try panel.urls.map { try Attachment(url: $0) } }
                        catch { app.issue = error.localizedDescription }
                    }
                }.labelStyle(.iconOnly).buttonStyle(.plain).help("Attach UTF-8 text files")
                TextField("Message \(app.name)…", text: $draft.text, axis: .vertical)
                    .focused(focus).lineLimit(1...7).font(.system(size: 15)).textFieldStyle(.plain)
                    .onSubmit { if ready { submit() } }
                Menu(draft.mode.menuTitle) {
                    Picker("Mode", selection: $draft.mode) {
                        ForEach(ConversationMode.allCases, id: \.self) { mode in Text(mode.menuTitle).tag(mode) }
                    }.pickerStyle(.inline)
                }.fixedSize().menuStyle(.borderlessButton).help("Choose how Nestra handles this message")
                Button(action: submit) {
                    if draft.method == .architect { Text("Plan") }
                    else { Image(systemName: "arrow.up.circle.fill").font(.system(size: 31)) }
                }.buttonStyle(.plain).disabled(!ready).keyboardShortcut(.return, modifiers: .command)
                    .help(draft.method == .architect ? "Authorize planning" : "Send message").accessibilityLabel("Send")
            }.padding(.leading, 15).padding(.trailing, 9).padding(.vertical, 9)
                .background(.background, in: RoundedRectangle(cornerRadius: 25))
                .overlay(RoundedRectangle(cornerRadius: 25).stroke(.quaternary))
        }.padding(17).disabled(chat.sending || app.busy)
    }

    @State private var expanded = true
    var blockedByUnconfirmed: Bool {
        guard let pending = chat.unconfirmed, let digest = pending.draftDigest else { return false }
        return digest != draft.digest
    }
    var ready: Bool {
        draft.valid && app.online && !chat.sending && chat.activeTurn == nil && !chat.loading
            && chat.historyError == nil && !blockedByUnconfirmed
            && (draft.method != .architect || chat.workspace != nil)
    }

    func submit() {
        let snapshot = draft
        app.perform { try await chat.send(snapshot, app: app) }
    }

    func limit(_ title: String, _ value: Binding<Int>) -> some View {
        VStack(alignment: .leading) {
            Text(title).font(.caption)
            TextField(title, text: Binding(get: { value.wrappedValue == 0 ? "" : String(value.wrappedValue) },
                                           set: { value.wrappedValue = Int($0) ?? 0 })).textFieldStyle(.roundedBorder)
        }
    }
}

private struct NextStepBar: View {
    let app: Desktop
    let step: NextStep

    var body: some View {
        Group {
            switch step {
            case .question(let task):
                shortcut("Question about \(task.goal)", task.openQuestion?.prompt ?? "", "Review question", .run(task.runKey))
            case .proposal(let job):
                let title = job.macOnly && !app.local ? "Review on the Mac running this project" : job.stageTitle
                shortcut(title, job.goal, "Review plan", .proposal(job))
            case .start(let task):
                shortcut("Ready to start", task.goal, "Review task", .run(task.runKey))
            case .inspect(let task):
                shortcut(task.progressText, task.goal, "View task", .run(task.runKey))
            }
        }.padding(.horizontal, 17).disabled(!app.online || app.busy)
    }

    private func shortcut(_ title: String, _ detail: String, _ action: String, _ panel: Panel) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.headline).lineLimit(1)
                Text(detail).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
            Button(action) { app.sheet = panel }.fixedSize()
        }.padding(12).background(Color.rail, in: RoundedRectangle(cornerRadius: 12))
    }
}

private struct SinceLastVisitBanner: View {
    let app: Desktop
    let chat: Conversation
    let change: VisitChange

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "sparkles")
                .foregroundStyle(Color.accentColor)
            VStack(alignment: .leading, spacing: 2) {
                Text("Since your last visit").font(.subheadline.weight(.semibold))
                Text(change.summaryItems.joined(separator: "  ·  "))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
            if let run = change.attentionRuns.first ?? change.completedRuns.first, app.online {
                Button("Open task") { app.sheet = .run(run.runKey) }
                    .buttonStyle(.link).fixedSize()
            }
            Button("Mark seen", systemImage: "xmark") {
                chat.acknowledgeVisit(app)
            }
            .labelStyle(.iconOnly)
            .buttonStyle(.borderless)
            .foregroundStyle(.secondary)
            .help("Dismiss new-results summary")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(Color.rail, in: RoundedRectangle(cornerRadius: 10))
        .padding(.horizontal, 22)
        .padding(.top, 10)
    }
}

private struct NewSinceDivider: View {
    var body: some View {
        HStack(spacing: 10) {
            VStack { Divider() }
            Text("New since your last visit")
                .font(.caption.weight(.medium))
                .foregroundStyle(Color.accentColor)
                .fixedSize()
            VStack { Divider() }
        }
    }
}

private struct UnconfirmedSendBanner: View {
    let app: Desktop
    let chat: Conversation
    let pending: UnconfirmedSubmission
    let draft: Composition

    var canRetrySafely: Bool {
        app.online && !chat.sending && !app.busy && chat.activeTurn == nil
            && pending.draftDigest == draft.digest && draft.valid
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.triangle.2.circlepath.circle")
                .foregroundStyle(.orange)
            VStack(alignment: .leading, spacing: 2) {
                Text("Previous send not confirmed").font(.subheadline.weight(.semibold))
                Text("Connection dropped before a reply arrived. Check status or retry safely with the same request ID so it won’t send twice.")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
            if app.online {
                Button("Check status") { chat.revision += 1 }.disabled(chat.sending || app.busy)
                if canRetrySafely {
                    Button("Retry safely") {
                        let snapshot = draft
                        app.perform { try await chat.send(snapshot, app: app) }
                    }
                }
            }
            Button("Dismiss", systemImage: "xmark") { chat.dismissUnconfirmed() }
                .labelStyle(.iconOnly)
                .buttonStyle(.borderless)
                .foregroundStyle(.secondary)
                .help("Clear unconfirmed send guard")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(.orange.opacity(0.13), in: RoundedRectangle(cornerRadius: 10))
        .padding(.horizontal, 22)
        .padding(.top, 10)
    }
}

struct CompletedWorkCard: View {
    let app: Desktop
    let chat: Conversation
    let outcome: CompletedOutcome
    let previewImage: NSImage?
    let previewError: String?
    let focusComposer: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Label(outcome.kind.badgeTitle, systemImage: outcome.kind.symbol)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.accentColor)
                Text("·").foregroundStyle(.secondary)
                Text(outcome.statusLabel)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                Spacer(minLength: 8)
                if case .draftFollowUp = outcome.nextStep.action {
                    Button("Open task") { app.sheet = .run(outcome.runKey) }
                        .buttonStyle(.link).font(.caption).disabled(!app.online || app.busy)
                }
            }

            VStack(alignment: .leading, spacing: 3) {
                Text(outcome.goal)
                    .font(.system(size: 16, weight: .semibold))
                    .lineLimit(2)
                Text(outcome.summary)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Preview
            VStack(alignment: .leading, spacing: 5) {
                Text("Preview").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                if outcome.kind == .app {
                    if let previewImage {
                        Button {
                            app.sheet = .run(outcome.runKey)
                        } label: {
                            Image(nsImage: previewImage)
                                .resizable()
                                .scaledToFit()
                                .clipShape(RoundedRectangle(cornerRadius: 8))
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(.quaternary))
                                .frame(maxWidth: 340, maxHeight: 120, alignment: .leading)
                        }
                        .buttonStyle(.plain)
                        .disabled(!app.online || app.busy)
                    } else if let previewError {
                        Text(previewError).font(.caption).foregroundStyle(.secondary)
                    }
                }
                Text(outcome.previewNote)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Files (code-access gated)
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Text(outcome.files.isEmpty ? "Files" : "Files (\(outcome.files.count))")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    if outcome.files.first?.isPlannedScopeOnly == true {
                        Text("Planned scope").font(.caption2).foregroundStyle(.secondary)
                    }
                }
                if outcome.filesAccessGated {
                    Label(outcome.filesEmptyMessage, systemImage: "lock.fill")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else if outcome.files.isEmpty {
                    Text(outcome.filesEmptyMessage)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(outcome.files.prefix(5)) { file in
                            HStack(spacing: 8) {
                                Text(file.path)
                                    .font(.caption.monospaced())
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer(minLength: 4)
                                if let ins = file.insertions, let del = file.deletions {
                                    Text("+\(ins) −\(del)")
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                } else if file.isDirty {
                                    Text("Modified").font(.caption2).foregroundStyle(.secondary)
                                }
                            }
                        }
                        if outcome.files.count > 5 {
                            Button("View all \(outcome.files.count) files in task") {
                                app.sheet = .run(outcome.runKey)
                            }
                            .buttonStyle(.link)
                            .font(.caption)
                            .disabled(!app.online || app.busy)
                        }
                    }
                }
            }

            // Limitations
            if !outcome.limitations.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Limitations").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(outcome.limitations.prefix(4), id: \.self) { note in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text("•").foregroundStyle(.secondary)
                            Text(note)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }

            if !outcome.deliveryLines.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Delivery").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(outcome.deliveryLines) { line in
                        HStack(spacing: 8) {
                            Text(line.title).font(.caption)
                            Text(line.status).font(.caption).foregroundStyle(.secondary)
                            if let url = line.safeURL {
                                Link(PipelinePresentation.safeURLDisplayHost(url), destination: url)
                                    .font(.caption)
                            }
                        }
                    }
                }
            }

            Divider()

            // Single sensible next step (never auto-deploys)
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Next step").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    Text(outcome.nextStep.detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
                Spacer(minLength: 8)
                Button(outcome.nextStep.title, systemImage: outcome.nextStep.symbol) {
                    performNextStep(outcome.nextStep.action)
                }
                .fixedSize()
                .disabled(!app.online || app.busy)
            }

            if let deploymentNote = outcome.deploymentNote {
                Label(deploymentNote, systemImage: "hand.raised")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .background(Color.rail, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(.quaternary))
    }

    private func performNextStep(_ action: OutcomeNextAction) {
        switch action {
        case .openTask(let key):
            app.sheet = .run(key)
        case .draftFollowUp(let prompt):
            var draft = app.draft(for: chat.thread)
            if draft.text.trimmed.isEmpty {
                draft.text = prompt
                app.updateDraft(draft, for: chat.thread)
            }
            focusComposer()
        }
    }
}
