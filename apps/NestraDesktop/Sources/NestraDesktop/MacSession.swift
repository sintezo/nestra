import AppKit
import NestraCore
import SwiftUI

struct RunningTarget: Equatable, Identifiable {
    let identity: ComputerApp
    let launched: Date
    var id: Int32 { identity.pid }

    // The host independently restricts Accessibility targets and fields.
    static func eligible(_ app: ComputerApp) -> Bool {
        guard app.pid > 0, app.pid != ProcessInfo.processInfo.processIdentifier,
              !app.name.isEmpty, !app.bundle.isEmpty, app.bundle != Bundle.main.bundleIdentifier else { return false }
        let excluded = [
            "nestra", "password", "keychain", "agilebits", "bitwarden", "keepass", "strongbox",
            "dashlane", "keepersecurity", "lastpass", "enpass", "protonpass", "nordpass",
            "vault", "authenticator", "authy", "yubico", "wallet", "securityagent", "loginwindow",
            "systempreferences", "systemsettings", "systemevents", "securityprivacy", "authorization",
            "terminal", "iterm", "warpterminal", "devwarp", "ghostty", "alacritty", "wezterm",
            "kitty", "hyperterm", "cozeithyper", "tabby", "scripteditor", "automator",
            "shortcuts", "console", "termius", "powershell", "prompt3", "securecrt",
            "safeincloud", "warpstable"
        ]
        for label in [app.bundle, app.name] {
            let key = label.precomposedStringWithCompatibilityMapping.lowercased()
                .filter { $0.isASCII && ($0.isLetter || $0.isNumber) }
            if ["warp", "keeper", "hyper", "pass"].contains(key) || excluded.contains(where: key.contains) {
                return false
            }
        }
        return true
    }

    static func target(_ app: NSRunningApplication) -> Self? {
        guard app.activationPolicy == .regular, app.isFinishedLaunching, !app.isTerminated,
              let name = app.localizedName, let bundle = app.bundleIdentifier,
              let launched = app.launchDate else { return nil }
        let identity = ComputerApp(pid: app.processIdentifier, bundle: bundle, name: name)
        return eligible(identity) ? Self(identity: identity, launched: launched) : nil
    }

    static func lookup(_ pid: Int32) -> Self? {
        NSRunningApplication(processIdentifier: pid).flatMap(target)
    }
}

struct MacSelection: Equatable {
    var folder: ComputerFolder?
    var target: RunningTarget?
    var empty: Bool { folder == nil && target == nil }

    var fingerprint: String {
        let app = target?.identity
        return ["control", folder?.fingerprint ?? "", app?.bundle ?? "", app?.name ?? "",
                String(app?.pid ?? 0), String(target?.launched.timeIntervalSinceReferenceDate ?? 0)]
            .map(\.digest).joined().digest
    }

    var summary: String {
        var items: [String] = []
        if let folder { items.append("\(folder.path) (\(folder.access == .edit ? "read and edit" : "read only"))") }
        if let app = target?.identity { items.append("\(app.name) (\(app.bundle), PID \(app.pid))") }
        return items.joined(separator: " · ")
    }

    func valid(lookup: (Int32) -> RunningTarget?) -> Bool {
        guard !empty, folder?.stillMatches != false else { return false }
        guard let target else { return true }
        return RunningTarget.eligible(target.identity) && lookup(target.id) == target
    }
}

struct MacGrant {
    let id = UUID()
    let selection: MacSelection
    let scope: DraftScope
    let generation: Int
    let deadline: ContinuousClock.Instant
}

struct MacApproval {
    let turn: String
    let request: ComputerStatus.Pending
    let deadline: ContinuousClock.Instant
}

@MainActor @Observable
final class MacSession {
    var selection: MacSelection? {
        didSet { invalidate() }
    }
    private(set) var grant: MacGrant?
    private(set) var turn: String?
    private(set) var approval: MacApproval?
    private(set) var undoTurn: String?
    private(set) var feedback: String?
    private(set) var endNotice: String?
    private var checkedTurn: String?
    private var decided = Set<String>()
    private var epoch = UUID()
    private var writing = false
    let lookup: (Int32) -> RunningTarget?
    let now: () -> ContinuousClock.Instant

    init(lookup: @escaping (Int32) -> RunningTarget? = RunningTarget.lookup,
         now: @escaping () -> ContinuousClock.Instant = { .now }) {
        self.lookup = lookup
        self.now = now
    }

    func invalidate() {
        endNotice = nil
        grant = nil
        resetTurn()
    }

    func resetTurn() {
        epoch = UUID()
        turn = nil
        approval = nil
        feedback = nil
        decided.removeAll()
    }

    func clear() {
        selection = nil
        checkedTurn = nil
        undoTurn = nil
    }

    func start(_ chat: Conversation, _ app: Desktop) async throws {
        let stamp = epoch
        guard let api = chat.api, let scope = chat.scope, let selection else {
            throw DesktopError("Choose a folder or running app.")
        }
        let generation = api.hostGeneration
        func check() throws {
            guard epoch == stamp, generation == api.hostGeneration, grant == nil, !chat.sending,
                  chat.canControl(app), selection.target == nil || app.canUseAccessibility, chat.activeTurn == nil, chat.receipts.active == nil,
                  chat.computer == nil, !chat.loading, chat.historyError == nil, selection.valid(lookup: lookup),
                  chat.unconfirmed == chat.receipts.unconfirmed,
                  chat.unconfirmed.map({ $0.kind == "control" && $0.folderDigest == selection.fingerprint }) != false
            else { throw DesktopError("Check the selected folder, running app and conversation before starting.") }
        }
        try check()
        try await app.authorize(.sensitive, "Start a 10-minute Mac Session in this chat with \(selection.summary)", on: api)
        try check()
        endNotice = nil
        grant = MacGrant(selection: selection, scope: scope, generation: generation, deadline: now() + .seconds(600))
    }

    func valid(_ chat: Conversation, _ app: Desktop) -> Bool {
        guard let grant else { return false }
        guard grant.scope == chat.scope, chat.canControl(app), chat.historyError == nil,
              chat.api?.hostGeneration == grant.generation else {
            clear()
            return false
        }
        return now() < grant.deadline && grant.selection == selection
            && (grant.selection.target == nil || app.canUseAccessibility) && grant.selection.valid(lookup: lookup)
    }

    func endIfNeeded(_ chat: Conversation, _ app: Desktop) -> Bool {
        guard let current = grant, !valid(chat, app) else { return false }
        let active = turn
        invalidate()
        guard selection != nil else { return true }
        endNotice = now() >= current.deadline ? "Your 10-minute session expired." : "Check the selected app or folder."
        if let active {
            endNotice = (endNotice ?? "") + " Check the last reply before retrying."
            Task {
                do { try await chat.stop(active, app: app) }
                catch { app.issue = error.localizedDescription }
            }
        }
        return true
    }

    func bind(_ id: String, to grantID: UUID) {
        guard grant?.id == grantID else { return }
        resetTurn()
        turn = id
        undoTurn = nil
    }

    func poll(_ chat: Conversation, _ app: Desktop) async {
        guard !writing, !chat.sending, chat.canControl(app), let api = chat.api else { return }
        let active = chat.activeTurn
        if active == nil, turn != nil { resetTurn() }
        guard let id = active ?? chat.latestReplyTurn, active != nil || id != checkedTurn else { return }
        let stamp = epoch
        let sent = now()
        do {
            let status = try await api.computerControl(threadId: chat.thread.id, turnId: id, action: .status)
            guard stamp == epoch, !Task.isCancelled, !chat.sending, chat.canControl(app),
                  chat.activeTurn == active, (active ?? chat.latestReplyTurn) == id else { return }
            if active == nil {
                checkedTurn = id
                undoTurn = status.undo ? id : nil
            } else if let pending = status.pending, turn == id, valid(chat, app),
                      !pending.id.isEmpty, !decided.contains(pending.id), pending.expiresIn > 0 {
                var deadline = sent + .seconds(min(600, pending.expiresIn))
                if let previous = approval, previous.request.id == pending.id {
                    deadline = min(previous.deadline, deadline)
                }
                approval = MacApproval(turn: id, request: pending, deadline: deadline)
                feedback = nil
            } else {
                approval = nil
            }
        } catch {
            guard stamp == epoch, !Task.isCancelled else { return }
            clear()
            if active == nil { checkedTurn = id }
            if active != nil { app.issue = "Mac Session disconnected. Check the reply or stop the request." }
        }
    }

    func decide(_ action: MacApproval, allow: Bool, chat: Conversation, app: Desktop) async throws {
        guard !writing, !Task.isCancelled, let api = chat.api, valid(chat, app),
              turn == action.turn, turn == chat.activeTurn, turn == chat.receipts.active,
              let current = approval, current.request.id.utf8.elementsEqual(action.request.id.utf8),
              current.request.title.utf8.elementsEqual(action.request.title.utf8),
              current.request.detail.utf8.elementsEqual(action.request.detail.utf8),
              now() < min(action.deadline, current.deadline), decided.insert(action.request.id).inserted
        else { throw DesktopError("This request changed or expired. Check the latest action.") }
        epoch = UUID()
        let stamp = epoch
        approval = nil
        writing = true
        defer { writing = false }
        do {
            _ = try await api.computerControl(threadId: chat.thread.id, turnId: action.turn,
                                             action: .decide(id: action.request.id, allow: allow))
            guard stamp == epoch, chat.activeTurn == action.turn, valid(chat, app) else { return }
            feedback = allow ? "Allowed once" : "Denied"
        } catch {
            if epoch == stamp {
                if case NestraError.httpError(409, _) = error { feedback = "Action expired" }
                else { clear() }
            }
            throw error
        }
    }

    func undo(_ id: String, chat: Conversation, app: Desktop) async throws {
        guard !writing, !Task.isCancelled, let api = chat.api, chat.canControl(app), !chat.sending,
              chat.activeTurn == nil, chat.receipts.active == nil, chat.unconfirmed == nil,
              chat.historyError == nil, chat.latestReplyTurn == id, undoTurn == id
        else { throw DesktopError("Check the latest reply before undoing changes.") }
        epoch = UUID()
        let stamp = epoch
        undoTurn = nil
        writing = true
        defer { writing = false }
        do {
            _ = try await api.computerControl(threadId: chat.thread.id, turnId: id, action: .undo)
            guard stamp == epoch, chat.latestReplyTurn == id, chat.canControl(app) else { return }
            feedback = "File changes undone"
        } catch {
            if stamp == epoch { checkedTurn = nil }
            if case NestraError.httpError(409, _) = error {
                throw DesktopError("Undo is unavailable. Check whether the files have changed since this reply.")
            }
            throw error
        }
    }
}

extension Desktop {
    var canUseAccessibility: Bool {
        supportsComputer && info?.capabilities?.contains("computer_accessibility") == true
    }
}

extension Conversation {
    var latestReplyTurn: String? { messages.last(where: { $0.role == .assistant })?.turnId }

    func canControl(_ app: Desktop) -> Bool {
        canUseComputer(app) && api?.isLocalOwner == true && app.info?.capabilities?.contains("computer_control") == true
    }

    func stop(_ id: String, app: Desktop) async throws {
        guard let api, api === app.api, app.online, activeTurn == id else { return }
        mac.resetTurn()
        defer { revision += 1 }
        _ = try await api.cancelTurn(threadId: thread.id, turnId: id)
    }
}

struct MacControls: View {
    let chat: Conversation
    let app: Desktop
    private var mac: MacSession { chat.mac }

    var body: some View {
        if let id = mac.undoTurn, chat.latestReplyTurn == id, chat.activeTurn == nil, !chat.loading,
           chat.unconfirmed == nil, chat.historyError == nil {
            HStack {
                Label("File changes saved", systemImage: "checkmark.circle")
                Spacer()
                Button("Undo changes", systemImage: "arrow.uturn.backward") {
                    app.perform { try await mac.undo(id, chat: chat, app: app) }
                }.buttonStyle(.link).help("Restore files changed in the last reply if they are still unchanged")
            }.font(.callout).padding(.horizontal, 6)
        }
        if let selection = mac.selection {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Label("Mac Session", systemImage: "desktopcomputer")
                        .foregroundStyle(Color.signal).fontWeight(.semibold)
                    if let grant = mac.grant {
                        countdown(grant.deadline)
                    } else {
                        Text("10 min").foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    if let turn = mac.turn, turn == chat.activeTurn {
                        Button("Stop", systemImage: "stop.circle", role: .destructive) {
                            app.perform { try await chat.stop(turn, app: app) }
                        }.buttonStyle(.plain).foregroundStyle(.red)
                    }
                    Button(mac.grant == nil ? "Cancel" : "Off") {
                        let turn = mac.turn
                        mac.selection = nil
                        if let turn { app.perform { try await chat.stop(turn, app: app) } }
                    }.buttonStyle(.plain).fontWeight(.medium)
                        .padding(.horizontal, 10).frame(height: 24).background(Color.primary.opacity(0.07), in: Capsule())
                        .help("Clear this selection and stop any active Mac Session request")
                }
                if mac.grant != nil {
                    Text(verbatim: selection.summary).font(.callout).foregroundStyle(.secondary)
                        .lineLimit(2).truncationMode(.middle).help(selection.summary).textSelection(.enabled)
                    if let action = mac.approval, chat.activeTurn == action.turn {
                        review(action)
                    }
                } else {
                    if let notice = mac.endNotice {
                        Label(notice, systemImage: "clock.badge.exclamationmark").font(.callout)
                    }
                    setup(selection)
                }
            }
            .padding(13).background(Color.signal.opacity(0.055), in: RoundedRectangle(cornerRadius: 16))
            .overlay(RoundedRectangle(cornerRadius: 16).strokeBorder(Color.signal.opacity(0.14)).allowsHitTesting(false))
        }
        if let feedback = mac.feedback {
            Label(feedback, systemImage: "checkmark.circle").font(.callout)
                .foregroundStyle(Color.signal).padding(.horizontal, 6)
        }
    }

    private func countdown(_ deadline: ContinuousClock.Instant) -> some View {
        TimelineView(.periodic(from: .now, by: 1)) { _ in
            let seconds = max(0, mac.now().duration(to: deadline).components.seconds)
            Text(verbatim: String(format: "%lld:%02lld", seconds / 60, seconds % 60))
                .monospacedDigit().foregroundStyle(.secondary).font(.callout)
        }
    }

    @ViewBuilder private func setup(_ selection: MacSelection) -> some View {
        if let folder = selection.folder {
            HStack {
                Image(systemName: "folder").foregroundStyle(Color.signal)
                Text(verbatim: folder.path).font(.callout).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button("Remove folder", systemImage: "xmark.circle.fill") { mac.selection?.folder = nil }
                    .labelStyle(.iconOnly).buttonStyle(.plain).foregroundStyle(.secondary)
            }
            Picker("File access", selection: Binding(get: { folder.access }, set: { mac.selection?.folder?.access = $0 })) {
                Text("Read only").tag(ComputerFolder.Access.read)
                Text("Read & edit").tag(ComputerFolder.Access.edit)
            }.pickerStyle(.segmented).fixedSize()
        }
        if let target = selection.target {
            HStack {
                Image(systemName: "macwindow").foregroundStyle(Color.signal)
                Text(verbatim: "\(target.identity.name) · \(target.identity.bundle) · PID \(target.id)")
                    .font(.callout).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Button("Remove app", systemImage: "xmark.circle.fill") { mac.selection?.target = nil }
                    .labelStyle(.iconOnly).buttonStyle(.plain).foregroundStyle(.secondary)
            }
        }
        if selection.folder == nil || selection.target == nil {
            HStack(spacing: 16) {
                if selection.folder == nil {
                    Button("Choose folder…", systemImage: "folder.badge.plus", action: pickFolder).buttonStyle(.link)
                }
                if selection.target == nil {
                    Menu {
                        let apps = NSWorkspace.shared.runningApplications.compactMap(RunningTarget.target)
                            .sorted { $0.identity.name.localizedStandardCompare($1.identity.name) == .orderedAscending }
                        if apps.isEmpty { Text("No eligible apps running") }
                        ForEach(apps) { target in
                            Button("\(target.identity.name) · \(target.identity.bundle) · \(target.id)") {
                                mac.selection?.target = target
                            }
                        }
                    } label: { Label("Running app", systemImage: "macwindow.badge.plus") }
                        .menuStyle(.borderlessButton).fixedSize()
                }
            }.foregroundStyle(Color.signal)
        }
        VStack(alignment: .leading, spacing: 4) {
            if selection.empty {
                Text("Choose a folder, a running app or both.")
            } else if selection.target != nil && !app.canUseAccessibility {
                Label("The host needs Accessibility access.", systemImage: "hand.raised")
                    .foregroundStyle(.primary)
                Text("Check System Settings → Privacy & Security → Accessibility, or remove the app to work with files.")
            } else {
                if selection.target != nil {
                    Text("The model can read labels in the main window.")
                }
                if selection.folder?.access == .edit {
                    Text("Agent can create and edit text files without asking each time.")
                }
                Text("Agent asks before running commands, revealing files in Finder or acting in an app.")
                Text("Selected content goes to the model. Paired devices with code access can see replies.")
            }
        }.font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        HStack {
            Text("Auto-stop at 10 minutes").font(.callout).foregroundStyle(.secondary)
            Spacer()
            Button("Start session") { app.perform { try await mac.start(chat, app) } }
                .buttonStyle(InkButton()).disabled(selection.empty || chat.loading || chat.activeTurn != nil
                    || (selection.target != nil && !app.canUseAccessibility))
        }
    }

    private func pickFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = false
        panel.prompt = "Choose folder"
        guard panel.runModal() == .OK, let url = panel.url, chat.canControl(app), mac.grant == nil else { return }
        do { mac.selection?.folder = try ComputerFolder(directory: url) }
        catch { app.issue = "Choose a regular folder outside hidden, Library and system folders." }
    }

    // Consume the decision locally before awaiting the host. Keep Stop available throughout.
    private func decide(_ action: MacApproval, allow: Bool) {
        Task {
            do { try await mac.decide(action, allow: allow, chat: chat, app: app) }
            catch NestraError.httpError(409, _) { /* The inline decision already shows the expiry. */ }
            catch { app.issue = error.localizedDescription }
        }
    }

    private func review(_ action: MacApproval) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 6) {
                    Text(verbatim: action.request.title).font(.headline)
                    Text(verbatim: action.request.detail).font(.system(.callout, design: .monospaced))
                        .lineSpacing(3)
                }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }.frame(maxHeight: 140).fixedSize(horizontal: false, vertical: true)
                .scrollBounceBehavior(.basedOnSize).id(action.request.id)
            HStack(spacing: 14) {
                Image(systemName: "clock").foregroundStyle(.secondary)
                countdown(action.deadline)
                Spacer(minLength: 0)
                Button("Deny") { decide(action, allow: false) }
                    .buttonStyle(.plain)
                Button("Allow once") { decide(action, allow: true) }
                    .buttonStyle(InkButton())
            }
        }
    }
}
