import SwiftUI
import NestraCore

@main
struct NestraDesktopApp: App {
    @State private var app = Desktop()
    var body: some Scene {
        Window("Nestra", id: "desktop") {
            DesktopView(app: app)
                .task {
                    NSApplication.shared.setActivationPolicy(.regular)
                    NSApplication.shared.activate(ignoringOtherApps: true)
                    while !Task.isCancelled {
                        await app.refresh()
                        try? await Task.sleep(for: .seconds(7))
                    }
                }
        }
        .defaultSize(width: 1190, height: 790)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Conversation") { app.perform { try await app.newThread(app.project?.id) } }
                    .keyboardShortcut("n").disabled(!app.online || app.busy || app.sheet != nil)
                Button("New Project…") { app.sheet = .setup }
                    .keyboardShortcut("n", modifiers: [.command, .shift])
                    .disabled(!app.online || !app.canSetup || app.sheet != nil)
            }
        }
    }
}

extension Color {
    static var paper: Color { Color(nsColor: NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            ? NSColor(srgbRed: 0.095, green: 0.108, blue: 0.132, alpha: 1)
            : NSColor(srgbRed: 0.973, green: 0.965, blue: 0.948, alpha: 1)
    }) }
    static var rail: Color { Color(nsColor: NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
            ? NSColor(srgbRed: 0.128, green: 0.142, blue: 0.169, alpha: 1)
            : NSColor(srgbRed: 0.934, green: 0.923, blue: 0.901, alpha: 1)
    }) }
}

struct InkButton: ButtonStyle {
    @Environment(\.isEnabled) var enabled
    @Environment(\.colorScheme) var scheme
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.headline).padding(.horizontal, 15).padding(.vertical, 9)
            .foregroundStyle(scheme == .dark ? Color.black : Color.white)
            .background(Color.primary, in: RoundedRectangle(cornerRadius: 9))
            .opacity(enabled ? (configuration.isPressed ? 0.65 : 1) : 0.38)
    }
}

struct Notice: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Label(text, systemImage: "exclamationmark.triangle")
            .font(.callout).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            .padding(10).background(.orange.opacity(0.13), in: RoundedRectangle(cornerRadius: 8))
    }
}

struct DesktopView: View {
    @Bindable var app: Desktop
    @State private var chat: Conversation?

    var body: some View {
        HSplitView {
            NavigationRail(app: app)
                .frame(minWidth: 205, idealWidth: 240, maxWidth: 350).background(Color.rail)
            VStack(spacing: 0) {
                if let issue = app.issue, app.sheet == nil {
                    HStack { Notice(issue); Button("Dismiss") { app.issue = nil } }.padding(10)
                }
                if let error = app.offline {
                    if let sync = app.lastSync {
                        Text("Showing saved results from " + sync.formatted()).font(.caption).padding(.top, 8)
                    }
                    HStack { Notice("Disconnected · \(error)"); Button("Hosts") { app.sheet = .hosts }
                        Button("Reconnect") { Task { await app.refresh() } }.disabled(app.refreshing) }.padding()
                }
                if let chat, chat.thread.id == app.activeID, chat.api === app.api {
                    Transcript(app: app, chat: chat).id(app.draftKey)
                } else {
                    ContentUnavailableView {
                        Label(app.online ? "Start a conversation" : app.name, systemImage: "bubble.left.and.bubble.right")
                    } description: {
                        Text(app.chatError ?? (app.online ? "Choose a project or begin without one." : "Connect to a Nestra host to continue."))
                    } actions: {
                        if app.online {
                            Button("Add project…") { app.sheet = .setup }.disabled(!app.canSetup)
                            Button("New conversation") { app.perform { try await app.newThread(nil) } }.disabled(app.chatError != nil)
                        } else { Button("Manage hosts…") { app.sheet = .hosts }.buttonStyle(InkButton()) }
                    }
                }
            }.frame(minWidth: 435, maxWidth: .infinity, maxHeight: .infinity).background(Color.paper)
            if app.showWork, let chat, chat.thread.id == app.activeID, app.api === chat.api {
                WorkInspector(app: app, chat: chat)
                    .frame(minWidth: 242, idealWidth: 295, maxWidth: 430).background(Color.rail)
            }
        }
        .frame(minWidth: 925, minHeight: 610)
        .onChange(of: app.api.map { String(describing: ObjectIdentifier($0)) + app.draftKey }, initial: true) { _, _ in
            if let api = app.api, let thread = app.active { chat = Conversation(api: api, thread: thread, defaults: app.defaults) }
            else { chat = nil }
        }
        .sheet(item: $app.sheet, onDismiss: { app.issue = nil }) { panel in
            VStack(spacing: 0) {
                HStack {
                    Label(app.name, systemImage: "desktopcomputer").font(.headline)
                    if let origin = app.api?.approvedOrigin { Text(origin).foregroundStyle(.secondary) }
                    Spacer()
                    if app.busy { ProgressView().controlSize(.small) }
                    if case .tools = panel { EmptyView() } else {
                        Button("Done") { app.sheet = nil }.keyboardShortcut(.cancelAction).disabled(app.busy)
                    }
                }.padding()
                Divider()
                if let error = app.issue { Notice(error).padding() }
                Group {
                    switch panel {
                    case .hosts: HostsView(app: app)
                    case .setup: SetupView(app: app)
                    case .work: AllRuns(app: app)
                    case .tools(let tool): LocalTools(app: app, initial: tool)
                    case .run(let key):
                        if let api = app.api { RunView(app: app, api: api, key: key) }
                    case .proposal(let job):
                        if let chat { ProposalView(app: app, chat: chat, original: job) }
                    case .draft(let card): DraftView(app: app, card: card)
                    case .attachment(let file):
                        ScrollView { Text(file.content).font(.body.monospaced()).textSelection(.enabled) }.padding()
                    }
                }.disabled(app.busy)
            }.frame(minWidth: 600, minHeight: 460).interactiveDismissDisabled(app.busy)
        }
    }
}

struct NavigationRail: View {
    @Bindable var app: Desktop
    @State var search = ""
    var filtered: [ChatThread] {
        app.threads.filter {
            search.isEmpty || $0.title.localizedCaseInsensitiveContains(search)
                || $0.lastMessagePreview.localizedCaseInsensitiveContains(search)
                || $0.projectId?.localizedCaseInsensitiveContains(search) == true
        }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("Projects").font(.headline).foregroundStyle(.secondary)
                Spacer()
                Button("Add project", systemImage: "folder.badge.plus") { app.sheet = .setup }
                    .labelStyle(.iconOnly).help("Create or register a project").disabled(!app.online || !app.canSetup)
            }
            TextField("Filter conversations", text: $search).textFieldStyle(.roundedBorder)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if let error = app.chatError { Notice(error) }
                    if !search.isEmpty && filtered.isEmpty { Text("No matching conversations").foregroundStyle(.secondary) }
                    ForEach(app.projects) { project in
                        group(project.label, id: project.id)
                    }
                    group("General", id: nil)
                    ForEach(filtered.filter { t in t.projectId != nil && !app.projects.contains { $0.id == t.projectId } }) { t in
                        row(t)
                    }
                }
            }.scrollIndicators(.automatic)
            Divider()
            Button("All work", systemImage: "tray") { app.sheet = .work }.disabled(!app.online)
            HStack {
                Button(app.name, systemImage: "desktopcomputer") { app.sheet = .hosts }
                Spacer()
                if app.refreshing { ProgressView().controlSize(.small) }
                else { Text(app.online ? "Online" : "Offline").font(.caption).foregroundStyle(.secondary) }
            }
        }.buttonStyle(.plain).padding(15).disabled(app.busy && app.sheet == nil)
    }

    @ViewBuilder func group(_ name: String, id: String?) -> some View {
        let list = filtered.filter { $0.projectId == id }
        if !list.isEmpty || search.isEmpty {
            HStack {
                Label(name, systemImage: "folder").font(.system(size: 14, weight: .semibold)).lineLimit(1)
                Spacer()
                Button("New conversation in \(name)", systemImage: "square.and.pencil") {
                    app.perform { try await app.newThread(id) }
                }.labelStyle(.iconOnly).foregroundStyle(Color.accentColor)
                    .help("New conversation in \(name)").disabled(!app.online || app.chatError != nil)
            }.padding(.top, 6)
            ForEach(list) { row($0) }
        }
    }

    func row(_ thread: ChatThread) -> some View {
        Button { app.choose(thread.id) } label: {
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                Image(systemName: "bubble.left").foregroundStyle(.secondary)
                VStack(alignment: .leading, spacing: 3) {
                    Text(thread.title.isEmpty ? "New conversation" : thread.title).fontWeight(.semibold).lineLimit(1)
                    if !thread.lastMessagePreview.isEmpty {
                        Text(thread.lastMessagePreview).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
            }.padding(9).background(app.activeID == thread.id ? Color.accentColor.opacity(0.16) : .clear,
                                    in: RoundedRectangle(cornerRadius: 8)).contentShape(Rectangle())
        }
    }
}
