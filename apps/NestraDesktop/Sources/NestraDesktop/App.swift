import SwiftUI
import NestraCore

@main
struct NestraDesktopApp: App {
    #if NESTRA_DIRECT && !NESTRA_SANDBOX
    @NSApplicationDelegateAdaptor(DirectAppDelegate.self) private var delegate
    #endif
    @State private var app = Desktop()
    var body: some Scene {
        Window("Nestra", id: "desktop") {
            DesktopView(app: app)
                .task {
                    #if NESTRA_DIRECT && !NESTRA_SANDBOX
                    delegate.app = app
                    app.updates.start(app)
                    #else
                    NSApplication.shared.setActivationPolicy(.regular)
                    NSApplication.shared.activate(ignoringOtherApps: true)
                    #endif
                    while !Task.isCancelled {
                        await app.refresh()
                        try? await Task.sleep(for: .seconds(7))
                    }
                }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1190, height: 790)
        .commands {
            #if NESTRA_DIRECT && !NESTRA_SANDBOX
            CommandGroup(after: .appInfo) {
                Button("Software Updates…") { app.sheet = .updates }
                    .disabled(app.busy || app.sheet != nil)
            }
            #endif
            CommandGroup(replacing: .newItem) {
                Button("Quick Search…") { app.sheet = .search }
                    .keyboardShortcut("k").disabled(app.busy || app.sheet != nil)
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
    static let paper = studio(0xFFFFFF, 0x0F0E12)
    static let rail = studio(0xF7F6FA, 0x09090B)
    static let raised = studio(0xFFFFFF, 0x1C1B21)
    static let bubble = studio(0xF2F0FA, 0x26232E)
    static let signal = studioAccent
}

struct StudioMark: View {
    @Environment(\.colorScheme) var scheme
    var body: some View {
        Canvas { canvas, size in
            let scale = min(size.width, size.height) / 660
            canvas.withCGContext { context in
                context.translateBy(x: size.width / 2, y: size.height / 2)
                context.scaleBy(x: scale, y: scale)
                NestraNexus.draw(in: context, light: scheme == .light)
            }
        }.aspectRatio(1, contentMode: .fit).accessibilityHidden(true)
    }
}

struct WelcomeArt: View {
    var body: some View {
        StudioRibbon().overlay { StudioMark().frame(width: 46, height: 46) }
    }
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
            if app.showSidebar {
                NavigationRail(app: app)
                    .id(app.selectionKey)
                    .frame(minWidth: 213, idealWidth: 246, maxWidth: 266).background(Color.rail).ignoresSafeArea(.container, edges: .top)
            }
            VStack(spacing: 0) {
                if let issue = app.issue, app.sheet == nil {
                    HStack { Notice(issue); Button("Dismiss") { app.issue = nil } }.padding(10)
                        .padding(.leading, app.showSidebar ? 0 : 78)
                }
                if let error = app.offline {
                    if let sync = app.lastSync {
                        Text("Showing saved results from " + sync.formatted()).font(.caption).padding(.top, 8)
                    }
                    HStack { Notice("Disconnected · \(error)"); Button("Hosts") { app.sheet = .hosts }
                        Button("Reconnect") { Task { await app.refresh() } }.disabled(app.refreshing) }.padding()
                        .padding(.leading, app.showSidebar ? 0 : 78)
                }
                if let chat, chat.thread.id == app.activeID, chat.api === app.api {
                    Transcript(app: app, chat: chat).id(app.draftKey + (app.online ? ".on" : ".off"))
                } else {
                    HStack { SidebarToggle(app: app); Spacer() }.padding(.horizontal, 22).padding(.leading, app.showSidebar ? 0 : 76).frame(height: 34).padding(.bottom, 14)
                    emptyConversation
                }
            }.frame(minWidth: 435, maxWidth: .infinity, maxHeight: .infinity).background(Color.paper).ignoresSafeArea(.container, edges: .top)
            if app.showWork, let chat, chat.thread.id == app.activeID, app.api === chat.api, app.api != nil {
                WorkInspector(app: app, chat: chat).id(app.draftKey)
                    .frame(minWidth: 242, idealWidth: 295, maxWidth: 430).background(Color.rail).ignoresSafeArea(.container, edges: .top)
            }
        }
        .frame(minWidth: 925, minHeight: 610)
        .ignoresSafeArea(.container, edges: .top)
        .tint(Color.signal)
        .onChange(of: (app.api.map { String(describing: ObjectIdentifier($0)) } ?? "offline") + "|" + app.draftKey + "|" + String(app.restoredOffline), initial: true) { _, _ in
            if let existing = chat, existing.api != nil, existing.visitChange == nil, !existing.loading,
               existing.scope == app.draftScope(for: existing.thread) {
                existing.saveCurrentVisitMarker(app: app)
            }
            if let thread = app.active, app.api != nil || app.restoredOffline {
                let scope = app.draftScope(for: thread)
                let hadDraft = app.preloadActiveDraft()
                chat = Conversation(
                    api: app.api,
                    thread: thread,
                    defaults: app.defaults,
                    scope: scope,
                    continuity: app.continuity,
                    cachedMessages: app.cachedMessages[thread.id] ?? [],
                    restoredDraft: hadDraft
                )
            } else {
                chat = nil
            }
        }
        #if NESTRA_DIRECT && !NESTRA_SANDBOX
        .background(RestartProbe { [weak updates = app.updates] view in updates?.attach(view.window) })
        .onChange(of: chat.map(ObjectIdentifier.init), initial: true) { _, _ in app.updates.chat = chat }
        #endif
        .disabled(app.sheet != nil)
        .allowsHitTesting(app.sheet == nil)
        .accessibilityHidden(app.sheet != nil)
        .blur(radius: app.sheet == nil ? 0 : 3)
        .overlay {
            if let panel = app.sheet, panel.showsDoneButton {
                StudioDialog(app: app, chat: chat, panel: panel)
                    .id(panel.id)
            }
        }
        #if !NESTRA_SANDBOX
        .modifier(LocalToolPresentation(app: app, chat: chat))
        #endif
        .onChange(of: app.sheet == nil) { _, closed in
            if closed { app.issue = nil }
        }
    }

    private var emptyConversation: some View {
        let title: String = app.online ? "Start a conversation" : app.name
        let hint = app.supportsComputer
            ? "Start a conversation to work in a folder on this Mac. No project needed."
            : app.online ? "Choose a project or begin without one." : "Connect to a Nestra host to continue."
        return VStack(spacing: 16) {
            WelcomeArt()
            Text(title).font(.system(size: 26, weight: .semibold)).tracking(-0.7)
            Text(app.chatError ?? hint).foregroundStyle(.secondary)
            HStack(spacing: 14) {
                if app.online {
                    Button("New conversation", systemImage: "square.and.pencil") {
                        app.perform { try await app.newThread(nil) }
                    }.buttonStyle(InkButton()).disabled(app.chatError != nil || app.busy)
                    Button("Add project…", systemImage: "folder.badge.plus") { app.sheet = .setup }
                        .buttonStyle(.plain).disabled(!app.canSetup || app.busy)
                } else {
                    Button("Manage hosts…") { app.sheet = .hosts }.buttonStyle(InkButton())
                }
            }.padding(.top, 8)
        }.padding(.bottom, 72).frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct SidebarToggle: View {
    let app: Desktop
    var body: some View {
        Button(app.showSidebar ? "Hide sidebar" : "Show sidebar", systemImage: "sidebar.left") {
            app.showSidebar.toggle()
        }.buttonStyle(.plain).labelStyle(.iconOnly).foregroundStyle(.secondary)
            .font(.system(size: 15)).keyboardShortcut("s", modifiers: [.control, .command])
            .help("Toggle sidebar")
    }
}
