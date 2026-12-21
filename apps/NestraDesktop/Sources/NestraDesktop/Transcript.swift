import SwiftUI
import NestraCore

struct Transcript: View {
    @Bindable var app: Desktop
    let chat: Conversation
    @FocusState var composing: Bool
    var draftBinding: Binding<Composition> {
        let key = app.draftKey
        return Binding(get: { app.compositions[key] ?? Composition() }, set: { app.compositions[key] = $0 })
    }

    func marker(_ job: WorkspaceJob) -> String { "workspace_\(job.id)_\(job.stage)" }
    var unplacedJobs: [WorkspaceJob] {
        let messages = Set(chat.messages.map(\.id))
        return (chat.workspace?.jobs ?? []).reversed().filter { !messages.contains(marker($0)) }
    }

    var activeWork: [RunSummary] {
        let linked = Set((chat.workspace?.runs ?? []).filter(\.linked).map(\.runKey)
            + (app.active?.linkedRuns ?? []).filter { $0.nodeId == chat.api.nodeId }.map(\.runKey))
        return app.runs.filter { linked.contains($0.runKey) && ($0.isRunning || $0.openQuestion != nil) }
    }

    func proposal(_ job: WorkspaceJob) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("ARCHITECT  ·  \(job.stage.capitalized)").font(.headline).foregroundStyle(Color.accentColor)
            Text(job.goal).font(.system(size: 17, weight: .semibold)).lineLimit(4)
            if !job.summary.isEmpty { Text(job.summary).lineLimit(5).textSelection(.enabled) }
            if !job.error.isEmpty { Notice(job.error) }
            HStack {
                if job.isBusy { ProgressView().controlSize(.small) }
                Button(job.stage == "draft" ? "Review proposal" : "Plan & permissions") {
                    app.sheet = .proposal(job)
                }.buttonStyle(InkButton())
                if !job.runKey.isEmpty {
                    Button("View work") { app.sheet = .run(job.runKey) }.buttonStyle(.link)
                } else {
                    Button("Revise in chat") {
                        var draft = app.compositions[app.draftKey] ?? Composition()
                        if draft.text.isEmpty { draft.text = job.goal }
                        draft.mode = .architect
                        app.compositions[app.draftKey] = draft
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
                    Text("\(app.project?.label ?? chat.thread.projectId ?? "General")  ·  \(app.name)").foregroundStyle(.secondary)
                }
                Spacer()
                Button("Work", systemImage: "sidebar.right") { app.showWork.toggle() }
                    .buttonStyle(.borderless).keyboardShortcut("i", modifiers: [.command, .option])
            }.padding(.horizontal, 22).frame(height: 64)
            Divider()
            if let error = chat.historyError { Notice(error).padding() }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 24) {
                        if chat.loading && chat.messages.isEmpty { ProgressView().controlSize(.small) }
                        else if chat.messages.isEmpty && chat.workspace?.jobs.isEmpty != false && chat.historyError == nil {
                            Text("What would you like to work on?").font(.title2.weight(.semibold))
                        }
                        ForEach(chat.messages) { message in
                            if let job = chat.workspace?.jobs.first(where: { marker($0) == message.id }) {
                                proposal(job)
                            } else {
                                MessageRow(app: app, message: message)
                            }
                        }
                        if let turn = chat.activeTurn {
                            HStack {
                                ProgressView().controlSize(.small)
                                Text(chat.live.activity).foregroundStyle(.secondary)
                                Spacer()
                                Button("Stop", systemImage: "stop.circle", role: .destructive) {
                                    app.perform {
                                        _ = try await chat.api.cancelTurn(threadId: chat.thread.id, turnId: turn)
                                        chat.revision += 1
                                    }
                                }
                            }
                            if !chat.live.answer.isEmpty { Text(chat.live.answer).textSelection(.enabled) }
                        }
                        if let library = chat.workspace?.library, !library.summary.isEmpty || library.conflicts > 0 {
                            VStack(alignment: .leading, spacing: 7) {
                                Label("Suggested improvement", systemImage: "wrench.and.screwdriver").font(.headline)
                                if !library.summary.isEmpty { Text(library.summary) }
                                if library.conflicts > 0 { Text("Review divergent versions before activation · \(library.conflicts)") }
                                if app.local { Button("Open tool library") { app.showWork = true } }
                                else { Text("Use Work on the executing Mac to choose storage.") }
                            }
                        }
                        ForEach(unplacedJobs) { job in proposal(job) }
                        ForEach(activeWork) { work in
                            VStack(alignment: .leading, spacing: 9) {
                                if let question = work.openQuestion {
                                    Text(question.prompt).font(.system(size: 21, weight: .semibold)).textSelection(.enabled)
                                    Button("Review question") { app.sheet = .run(work.runKey) }.buttonStyle(InkButton())
                                } else {
                                    Text(work.goal).font(.headline).lineLimit(2)
                                    HStack {
                                        Button("Inspect progress", systemImage: "waveform.path.ecg") { app.sheet = .run(work.runKey) }
                                            .buttonStyle(.link)
                                        Spacer()
                                        Button("Stop work", systemImage: "stop.circle", role: .destructive) {
                                            app.perform {
                                                try await app.authorize("Stop \(work.goal.prefix(80))", on: chat.api)
                                                _ = try await chat.api.stopRun(runKey: work.runKey)
                                                await app.refresh()
                                            }
                                        }.disabled(!app.online || app.busy || (!app.local && !app.canSetup))
                                    }
                                }
                            }
                        }
                        Color.clear.frame(height: 1).id("tail")
                    }.font(.system(size: 15)).lineSpacing(3).padding(24)
                }
                .onChange(of: chat.messages.last?.id, initial: true) { _, _ in proxy.scrollTo("tail") }
                .onChange(of: chat.workspace?.jobs.first?.id) { _, _ in proxy.scrollTo("tail") }
                .onChange(of: chat.live.answer) { _, _ in proxy.scrollTo("tail") }
            }
            Composer(app: app, chat: chat, draft: draftBinding, focus: $composing)
        }
        .task(id: chat.revision) {
            while !Task.isCancelled {
                await chat.reload(app)
                let busy = chat.activeTurn != nil || chat.workspace?.jobs.contains(where: \.isBusy) == true
                try? await Task.sleep(for: .seconds(busy ? 1 : 5))
            }
        }
        .task(id: chat.activeTurn) {
            guard let id = chat.activeTurn else { return }
            do {
                for try await event in chat.api.streamTurnEvents(threadId: chat.thread.id, turnId: id, afterSeq: chat.live.seq) {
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
    let message: ChatMessage
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if message.role == .user {
                Text(message.content).padding(.horizontal, 16).padding(.vertical, 11)
                    .background(Color.rail, in: RoundedRectangle(cornerRadius: 16))
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 32)
            } else {
                Text("Nestra").font(.headline).foregroundStyle(Color.accentColor)
                Text(message.content)
            }
            if let card = message.planCard {
                Button(card.goal, systemImage: "doc.text") { app.sheet = .draft(card) }.buttonStyle(.link)
            }
            if let key = message.context?.runKey {
                Button(message.context?.title ?? "View linked work", systemImage: "paperclip") { app.sheet = .run(key) }.buttonStyle(.link)
            }
            if message.projectSetup != nil {
                Button("Set up project…") { app.sheet = .setup }.disabled(!app.canSetup)
            }
            if let negotiation = message.negotiateSummary {
                DisclosureGroup("Negotiation · \(negotiation.consensus) · \(negotiation.callsUsed) calls") {
                    Text(pretty(negotiation)).font(.body.monospaced())
                }
            }
            if let failure = message.draftFailed { Notice(failure.message) }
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
                Text("Auto suggests " + draft.method.rawValue.uppercased()).font(.caption).foregroundStyle(.secondary)
            }
            if draft.method == .architect {
                if chat.workspace == nil { Notice(chat.workError ?? "ARCHITECT needs a project and a host with conversation workspace access.") }
                DisclosureGroup("ARCHITECT · Up to 5 provider calls", isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Generate a proposal only. Review, approval and execution are separate decisions.")
                        TextField("Allowed paths, one per line", text: $draft.scope, axis: .vertical)
                            .textFieldStyle(.roundedBorder).lineLimit(2...4)
                        HStack { limit("Wall (s)", $draft.wall); limit("Sessions", $draft.sessions)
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
                Picker("Mode", selection: $draft.mode) {
                    ForEach(ConversationMode.allCases, id: \.self) { mode in Text(mode.rawValue.uppercased()).tag(mode) }
                }.labelsHidden().fixedSize().pickerStyle(.menu).controlSize(.small)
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
    var ready: Bool {
        draft.valid && app.online && !chat.sending && chat.activeTurn == nil && !chat.loading
            && chat.historyError == nil && (draft.method != .architect || chat.workspace != nil)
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
