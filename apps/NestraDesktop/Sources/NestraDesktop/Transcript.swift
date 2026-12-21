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

    var unplacedJobs: [WorkspaceJob] {
        let messages = Set(chat.messages.map(\.id))
        return (chat.workspace?.jobs ?? []).reversed().filter { !messages.contains($0.transcriptMarker) }
    }

    func proposal(_ job: WorkspaceJob) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text(job.stageTitle).font(.headline).foregroundStyle(Color.signal)
            Text(job.goal).font(.system(size: 16, weight: .semibold)).lineLimit(4)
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
            HStack(spacing: 12) {
                SidebarToggle(app: app)
                HStack(spacing: 9) {
                    Image(systemName: app.project == nil ? "bubble.left" : "folder")
                    Text(app.project?.label ?? chat.thread.projectId ?? "General").lineLimit(1).truncationMode(.middle)
                    Text("/").foregroundStyle(.tertiary)
                }.foregroundStyle(.secondary)
                Text(app.active?.title.nonempty ?? "New conversation").fontWeight(.medium)
                    .lineLimit(1).layoutPriority(1)
                Spacer(minLength: 0)
                Toggle("Tasks & tools", systemImage: "sidebar.right", isOn: $app.showWork)
                    .labelStyle(.iconOnly).font(.system(size: 16)).toggleStyle(.button).buttonStyle(.borderless)
                    .help("Tasks & tools").keyboardShortcut("i", modifiers: [.command, .option])
                    .disabled(!app.online)
            }.font(.system(size: 13)).padding(.horizontal, 22).padding(.leading, app.showSidebar ? 0 : 76).frame(height: 34).padding(.bottom, 14)
            if let error = chat.historyError { Notice(error).padding() }
            if let change = chat.visitChange {
                SinceLastVisitBanner(app: app, chat: chat, change: change)
            }
            if let pending = chat.unconfirmed {
                UnconfirmedSendBanner(app: app, chat: chat, pending: pending, draft: draftBinding.wrappedValue)
            }
            if isNewChat {
                Spacer(minLength: 0)
                WelcomeArt().frame(minHeight: 0).clipped()
                Text("What are we building?")
                    .font(.system(size: 27, weight: .semibold)).tracking(-0.9).padding(.bottom, 18)
            } else {
                history
            }
            if let step = chat.nextStep(in: app) {
                NextStepBar(app: app, step: step).frame(maxWidth: 768)
            }
            Composer(app: app, chat: chat, draft: draftBinding, focus: $composing)
                .frame(maxWidth: 768).padding(.horizontal, 26).padding(.bottom, isNewChat ? 14 : 24)
            if isNewChat {
                if app.supportsWork, app.canSetup, let project = app.project,
                   let uid = project.projectUid, uid == chat.thread.projectUid {
                    StartOptions(mode: draftBinding.mode) { composing = true }
                        .disabled(app.busy || chat.sending)
                }
                Spacer(minLength: 0)
            }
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
        #if NESTRA_DIRECT && !NESTRA_SANDBOX
        .task(id: chat.loading) {
            guard !chat.loading else { return }
            do { try await Task.sleep(for: .milliseconds(150)) } catch { return }
            app.updates.restorePosition()
        }
        #endif
        .onAppear { composing = app.sheet == nil }
        .onDisappear {
            chat.computer = nil
            chat.mac.clear()
        }
        .onChange(of: chat.canControl(app)) { _, available in
            if !available { chat.mac.clear() }
        }
        .task(id: chat.mac.grant?.id) {
            guard let grant = chat.mac.grant else { return }
            while !Task.isCancelled, chat.mac.grant?.id == grant.id {
                if !chat.mac.valid(chat, app) {
                    let turn = chat.mac.turn
                    chat.mac.invalidate()
                    if let turn {
                        Task {
                            do { try await chat.stop(turn, app: app) }
                            catch { app.issue = error.localizedDescription }
                        }
                    }
                    return
                }
                try? await Task.sleep(for: .seconds(1))
            }
        }
        .onChange(of: app.sheet == nil) { _, closed in composing = closed }
    }

    private var isNewChat: Bool {
        app.online && !chat.loading && chat.historyError == nil && chat.activeTurn == nil
            && chat.messages.isEmpty && chat.workspace?.jobs.isEmpty != false
            && chat.completedLinkedKeys(in: app).isEmpty && (chat.workspace?.library?.summary.isEmpty != false && (chat.workspace?.library?.conflicts ?? 0) == 0)
            && chat.unconfirmed == nil && chat.method(for: draftBinding.wrappedValue, app: app) != .architect
    }

    private var history: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 28) {
                    if chat.loading && chat.messages.isEmpty { ProgressView().controlSize(.small) }
                    if !app.online && chat.messages.isEmpty {
                        Text("No saved replies for this conversation yet.").foregroundStyle(.secondary)
                    }
                    ForEach(chat.messages) { message in
                        if message.id == chat.visitChange?.firstNewMessageId {
                            NewSinceDivider()
                        }
                        if let job = chat.workspace?.jobs.first(where: { $0.transcriptMarker == message.id }) {
                            proposal(job)
                        } else {
                            MessageRow(app: app, chat: chat, message: message)
                        }
                    }
                    if let turn = chat.activeTurn {
                        if app.online, chat.api != nil {
                            HStack {
                                ProgressView().controlSize(.small)
                                if chat.live.answer.isEmpty, let activity = chat.live.activity {
                                    Text(activity).lineLimit(2).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if chat.mac.turn != turn {
                                    Button("Stop", systemImage: "stop.circle", role: .destructive) {
                                        app.perform { try await chat.stop(turn, app: app) }
                                    }
                                }
                            }
                            if !chat.live.answer.isEmpty { ReplyText(source: chat.live.answer).textSelection(.enabled) }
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
                                                Image(systemName: outcome.kind.symbol).foregroundStyle(Color.signal)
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
                }.font(.system(size: 14)).lineSpacing(4)
                    .frame(maxWidth: 752, alignment: .leading).padding(.horizontal, 34)
                    .frame(maxWidth: .infinity).padding(.vertical, 24)
                    #if NESTRA_DIRECT && !NESTRA_SANDBOX
                    .background(RestartProbe { [weak updates = app.updates] view in updates?.history = view })
                    #endif
            }
            .onChange(of: chat.messages.last?.id, initial: true) { _, _ in proxy.scrollTo("tail") }
            .onChange(of: chat.workspace?.jobs.first?.id) { _, _ in proxy.scrollTo("tail") }
            .onChange(of: chat.completedOutcomes.count) { _, _ in proxy.scrollTo("tail") }
            .onChange(of: chat.live.answer) { _, _ in proxy.scrollTo("tail") }
        }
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
                    .background(Color.bubble, in: RoundedRectangle(cornerRadius: 17, style: .continuous))
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 58)
            } else {
                if NegotiatePresentation.shouldShowAssistantBubble(content: message.content,
                    summary: message.negotiateSummary, draftFailed: message.draftFailed) {
                    if message.role == .assistant {
                        HStack(spacing: 7) {
                            StudioMark().frame(width: 17, height: 17)
                            Text("Nestra").font(.system(size: 13, weight: .semibold)).tracking(-0.2)
                        }.foregroundStyle(Color.studio(0x48267E, 0xDACEFF))
                    }
                    ReplyText(source: message.content).equatable()
                    CopyControl(text: message.content, title: "Copy response", compact: true)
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

private extension ConversationMode {
    var glyph: String {
        switch self {
        case .auto: "sparkles"
        case .plan: "list.bullet.indent"
        case .solo: "bubble.left"
        case .architect: "square.3.layers.3d"
        case .challenge: "checkmark.bubble"
        case .negotiate: "arrow.triangle.branch"
        case .climb: "chart.line.uptrend.xyaxis"
        }
    }

    var composerPrompt: String {
        switch self {
        case .auto, .solo: "Ask Nestra anything…"
        case .plan, .architect: "Describe the goal and constraints…"
        case .challenge: "Which changes should I review?"
        case .negotiate: "What should we compare?"
        case .climb: "What should improve, and by how much?"
        }
    }
}

private struct StartOptions: View {
    @Binding var mode: ConversationMode
    let focus: () -> Void
    var body: some View {
        ViewThatFits(in: .horizontal) {
            options(compact: false)
            options(compact: true)
        }.padding(.bottom, 8)
    }

    private func options(compact: Bool) -> some View {
        HStack(spacing: 6) {
            ForEach([ConversationMode.plan, .negotiate, .challenge], id: \.self) { item in
                let selected = item == mode
                Button {
                    mode = selected ? .auto : item
                    focus()
                } label: {
                    HStack(spacing: 7) {
                        Image(systemName: selected ? "checkmark" : item.glyph).foregroundStyle(Color.signal)
                        Text(compact ? (item == .plan ? "Plan" : item == .challenge ? "Review" : "Compare") : item.menuTitle)
                    }.font(.system(size: 12, weight: .medium)).fixedSize()
                        .foregroundStyle(selected ? Color.signal : Color.primary.opacity(0.76))
                        .padding(.horizontal, 10).frame(height: 31)
                        .background(Color.signal.opacity(selected ? 0.13 : 0), in: RoundedRectangle(cornerRadius: 9))
                        .modifier(DialogRow())
                }.buttonStyle(.plain).help(selected ? "Switch back to Auto" : item.menuTitle)
                    .accessibilityLabel(item.menuTitle).accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
    }
}

struct Composer: View {
    let app: Desktop
    let chat: Conversation
    @Binding var draft: Composition
    var focus: FocusState<Bool>.Binding

    private var method: ConversationMode { chat.method(for: draft, app: app) }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            if chat.canControl(app) { MacControls(chat: chat, app: app) }
            if let folder = chat.computer {
                FolderAccessRow(chat: chat, folder: folder)
                if !chat.canUseComputer(app) {
                    Notice("Reconnect to this Mac or remove the folder to send a regular message.")
                }
            } else if chat.mac.selection == nil && draft.mode == .auto && ![.auto, .architect].contains(method) {
                Text("Auto suggests " + method.menuTitle).font(.caption).foregroundStyle(.secondary)
            }
            if method == .architect {
                if chat.workspace == nil { Notice(chat.workError ?? "Select a project on a Mac with planning access.") }
                DisclosureGroup("Project plan · Up to 5 model calls", isExpanded: $expanded) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Generate a proposal only. Review, approval and execution are separate decisions.")
                        TextField("Allowed paths, one per line", text: $draft.scope, axis: .vertical)
                            .textFieldStyle(.plain).lineLimit(2...4).padding(10).insetSurface()
                        HStack { limit("Total (s)", $draft.wall); limit("Sessions", $draft.sessions)
                            limit("Each (s)", $draft.seconds); limit("Retries", $draft.retries) }
                        if !draft.valid(for: method) {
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
            VStack(alignment: .leading, spacing: 15) {
                TextField("Message", text: $draft.text, prompt: Text(draft.mode.composerPrompt).foregroundStyle(.secondary), axis: .vertical)
                    .focused(focus).lineLimit(1...7).font(.system(size: 14)).textFieldStyle(.plain)
                    .task(id: app.sheet == nil) {
                        // AppKit selects the entire restored draft on programmatic focus.
                        // Leave partial selections, marked text and any active user edit alone.
                        guard app.sheet == nil, !draft.text.isEmpty else { return }
                        let original = draft.text
                        try? await Task.sleep(for: .milliseconds(65))
                        guard !Task.isCancelled, focus.wrappedValue, app.sheet == nil, draft.text == original,
                              let editor = NSApp.keyWindow?.firstResponder as? NSTextView,
                              !editor.hasMarkedText(), editor.string == original,
                              editor.selectedRange() == NSRange(location: 0, length: original.utf16.count) else { return }
                        editor.setSelectedRange(NSRange(location: original.utf16.count, length: 0))
                    }
                    .onSubmit { if ready { submit() } }
                    .padding(.horizontal, 6).padding(.top, 6)
                HStack(spacing: 12) {
                    Button("Attach text", systemImage: "paperclip") {
                        let panel = NSOpenPanel()
                        panel.allowsMultipleSelection = true
                        if panel.runModal() == .OK {
                            do { draft.attachments += try panel.urls.map { try Attachment(url: $0) } }
                            catch { app.issue = error.localizedDescription }
                        }
                    }.labelStyle(.iconOnly).buttonStyle(.plain).help("Attach UTF-8 text files")
                        .font(.system(size: 16)).frame(width: 26, height: 28)
                    if chat.canUseComputer(app), chat.computer == nil, chat.mac.selection == nil {
                        if chat.canControl(app) {
                            Button("Mac Session", systemImage: "desktopcomputer") { chat.mac.selection = MacSelection() }
                                .buttonStyle(.plain).fixedSize().foregroundStyle(Color.signal)
                                .disabled(chat.activeTurn != nil || (chat.unconfirmed != nil && chat.unconfirmed?.kind != "control"))
                                .help("Work with a folder or running app in this chat for 10 minutes")
                        }
                        Button("Folder…", systemImage: "folder", action: selectFolder)
                            .labelStyle(CompactFolderLabel(compact: chat.canControl(app)))
                            .buttonStyle(.plain).fixedSize().foregroundStyle(Color.signal)
                            .help("Choose a folder on this Mac for one Agent request")
                    }
                    if !draft.isEmpty && app.draftScope(for: chat.thread) != nil {
                        let title = app.online ? "Draft saved" : "Offline draft"
                        let icon = app.online ? "checkmark" : "icloud.slash"
                        ViewThatFits(in: .horizontal) {
                            Label(title, systemImage: icon).fixedSize()
                            Image(systemName: icon).accessibilityLabel(title).help(title)
                        }.font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)

                    Group {
                        if chat.computer != nil || chat.mac.selection != nil {
                            Label(ConversationMode.solo.menuTitle, systemImage: ConversationMode.solo.glyph)
                                .foregroundStyle(Color.signal).help("End computer access to change mode")
                        } else {
                            Menu {
                                Picker("Mode", selection: $draft.mode) {
                                    ForEach(ConversationMode.allCases, id: \.self) { mode in Text(mode.menuTitle).tag(mode) }
                                }.pickerStyle(.inline)
                            } label: {
                                Label(draft.mode.menuTitle, systemImage: draft.mode.glyph).lineLimit(1)
                            }.menuStyle(.borderlessButton)
                                .help("Choose how Nestra handles this message")
                        }
                    }.fixedSize().padding(.horizontal, 9).frame(height: 27)
                        .background(Color.signal.opacity(0.085), in: Capsule())
                    Button(action: submit) {
                        Group {
                            if method == .architect { Text("Plan").padding(.horizontal, 12) }
                            else { Image(systemName: "arrow.up").font(.system(size: 15, weight: .semibold)) }
                        }.frame(minWidth: 30, minHeight: 30)
                            .foregroundStyle(Color.paper)
                            .background(ready ? Color.signal : Color.signal.opacity(0.48), in: Capsule())
                    }.buttonStyle(.plain).disabled(!ready).keyboardShortcut(.return, modifiers: .command)
                        .help(method == .architect ? "Authorize planning" : "Send message")
                        .accessibilityLabel(method == .architect ? "Authorize planning" : "Send")
                }
            }.padding(12)
                .background(Color.raised, in: RoundedRectangle(cornerRadius: 19, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 19, style: .continuous).strokeBorder(
                        LinearGradient(colors: focus.wrappedValue
                                       ? [Color.signal.opacity(0.72), Color.signal.opacity(0.22), Color.signal.opacity(0.52)]
                                       : [Color.primary.opacity(0.14), Color.primary.opacity(0.09)],
                                       startPoint: .topLeading, endPoint: .bottomTrailing))
                        .allowsHitTesting(false)
                }
                .shadow(color: Color.signal.opacity(focus.wrappedValue ? 0.095 : 0), radius: 20, y: 4)
                .shadow(color: .black.opacity(0.06), radius: 8, y: 3)
        }.padding(.top, 12).disabled(chat.sending || app.busy)
    }

    @State private var expanded = true
    var blockedByUnconfirmed: Bool {
        chat.unconfirmed?.matches(draft, folder: chat.computer, selection: chat.mac.selection) == false
    }
    var ready: Bool {
        draft.valid(for: method) && app.online && (chat.computer == nil || chat.canUseComputer(app))
            && (chat.mac.selection == nil || (chat.canControl(app) && chat.mac.grant != nil))
            && !chat.sending && chat.activeTurn == nil && !chat.loading
            && chat.historyError == nil && !blockedByUnconfirmed
            && (method != .architect || chat.workspace != nil)
    }

    private func selectFolder() {
        guard chat.canUseComputer(app) else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose folder"
        panel.message = "Agent can read this folder for one request. You can allow edits before sending."
        guard panel.runModal() == .OK, let url = panel.url, chat.canUseComputer(app) else { return }
        do {
            chat.computer = try ComputerFolder(directory: url)
            focus.wrappedValue = true
        } catch {
            app.issue = "Choose a regular folder on this Mac. Hidden, Library and system folders are unavailable."
        }
    }

    func submit() {
        let snapshot = draft
        let folder = chat.computer
        let grant = chat.mac.grant?.id
        app.perform { try await chat.send(snapshot, app: app, folder: folder, grantID: grant) }
    }

    func limit(_ title: String, _ value: Binding<Int>) -> some View {
        VStack(alignment: .leading) {
            Text(title).font(.caption)
            TextField(title, text: Binding(get: { value.wrappedValue == 0 ? "" : String(value.wrappedValue) },
                                           set: { value.wrappedValue = Int($0) ?? 0 })).textFieldStyle(.roundedBorder)
        }
    }
}

private struct CompactFolderLabel: LabelStyle {
    let compact: Bool
    func makeBody(configuration: Configuration) -> some View {
        HStack { configuration.icon; if !compact { configuration.title } }
    }
}

private struct FolderAccessRow: View {
    let chat: Conversation
    let folder: ComputerFolder

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: "folder").foregroundStyle(Color.signal)
                Text(verbatim: folder.path).lineLimit(2).truncationMode(.middle)
                    .help(folder.path).textSelection(.enabled)
                Spacer(minLength: 0)
                Picker("Folder access", selection: Binding(
                    get: { folder.access }, set: { chat.computer?.access = $0 }
                )) {
                    Text("Read only").tag(ComputerFolder.Access.read)
                    Text("Edit").tag(ComputerFolder.Access.edit)
                }.labelsHidden().pickerStyle(.segmented).fixedSize()
                Button("Remove folder", systemImage: "xmark.circle.fill") { chat.computer = nil }
                    .buttonStyle(.plain).labelStyle(.iconOnly).foregroundStyle(.secondary)
                    .help("Remove folder")
            }
            Text(folder.access == .read
                 ? "One request • Agent can read files in this folder. No changes or deletions."
                 : "One request • Agent can read, edit and create UTF-8 text files in this folder. No deletions.")
            Text("Paired devices with code access can see replies in this conversation.")
                .foregroundStyle(.secondary).help("Requires the code_read permission")
        }.font(.callout).fixedSize(horizontal: false, vertical: true)
            .padding(10).background(Color.signal.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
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
                .foregroundStyle(Color.signal)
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
                .foregroundStyle(Color.signal)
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
            && pending.matches(draft, folder: chat.computer, selection: chat.mac.selection) && draft.valid(for: chat.method(for: draft, app: app))
            && (chat.computer == nil || chat.canUseComputer(app))
            && (chat.mac.selection == nil || (chat.canControl(app) && chat.mac.grant != nil))
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.triangle.2.circlepath.circle")
                .foregroundStyle(.orange)
            VStack(alignment: .leading, spacing: 2) {
                Text("Previous send not confirmed").font(.subheadline.weight(.semibold))
                Text(pending.kind == "control"
                     ? "Check status. To retry, start a Mac Session with the same selection and access."
                     : pending.folderDigest != nil
                     ? "Check status. To retry, choose the same folder and access level, then authorize again."
                     : "Connection dropped before a reply arrived. Check status or retry safely with the same request ID so it won’t send twice.")
                    .font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 0)
            if app.online {
                Button("Check status") { chat.revision += 1 }.disabled(chat.sending || app.busy)
                if canRetrySafely {
                    Button("Retry safely") {
                        let snapshot = draft
                        let folder = chat.computer
                        let grant = chat.mac.grant?.id
                        app.perform { try await chat.send(snapshot, app: app, folder: folder, grantID: grant) }
                    }
                }
            }
            Button("Dismiss", systemImage: "xmark") { chat.dismissUnconfirmed() }
                .disabled(app.busy || chat.sending)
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
                    .foregroundStyle(Color.signal)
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

            RunResultSections(outcome.cardValues)
                .id(outcome.runKey)
                .tint(Color.signal)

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

private struct CopyControl: View {
    let text: String
    let title: String
    var compact = false
    @State private var copied = false

    var body: some View {
        Button {
            NSPasteboard.general.clearContents()
            copied = NSPasteboard.general.setString(text, forType: .string)
        } label: {
            HStack(spacing: 5) {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                if !compact { Text(copied ? "Copied" : title) }
            }
            .font(.system(size: 12)).foregroundStyle(.secondary).frame(minWidth: 18, minHeight: 18)
        }.buttonStyle(.plain).help(title).accessibilityLabel(copied ? "Copied" : title)
            .task(id: copied) {
                guard copied else { return }
                try? await Task.sleep(for: .seconds(1.5))
                if !Task.isCancelled { copied = false }
            }
    }
}

private struct ReplyText: View, Equatable {
    let source: String
    var body: some View {
        let blocks = ReplyBlock.parse(source)
        VStack(alignment: .leading, spacing: 13) {
            ForEach(blocks.indices, id: \.self) { i in
                switch blocks[i] {
                case .prose(let text):
                    inline(text)
                case .heading(let text):
                    inline(text).font(.system(size: 16, weight: .semibold)).padding(.top, i == 0 ? 0 : 4)
                case .code(let language, let code):
                    VStack(alignment: .leading, spacing: 0) {
                        HStack {
                            Image(systemName: "chevron.left.forwardslash.chevron.right").foregroundStyle(Color.signal)
                            Text(language.nonempty ?? "Code").font(.system(size: 12, weight: .medium))
                                .foregroundStyle(Color.signal).lineLimit(1)
                            Spacer()
                            CopyControl(text: code, title: "Copy")
                        }.padding(.horizontal, 15).padding(.vertical, 9).background(Color.primary.opacity(0.028))
                        Divider().opacity(0.55)
                        ScrollView(.horizontal) {
                            Text(SourceInk.render(code, language: language)).font(.system(size: 12.5, design: .monospaced))
                                .fixedSize().padding(15)
                        }
                    }.background(Color.rail, in: RoundedRectangle(cornerRadius: 13))
                        .overlay(RoundedRectangle(cornerRadius: 13).strokeBorder(.primary.opacity(0.09)))
                }
            }
        }.fixedSize(horizontal: false, vertical: true)
    }

    private func inline(_ text: String) -> Text {
        // Keep destinations and raw markup visible without opening model-authored links.
        if text.contains("](") || text.contains("<") { return Text(verbatim: text) }
        return Text(NestraMarkdownCache.shared.attributedString(for: text))
    }
}
