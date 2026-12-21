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
        .windowStyle(.hiddenTitleBar)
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
    static func studio(_ light: Int, _ dark: Int) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let hex = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light
            return NSColor(srgbRed: CGFloat(hex >> 16) / 255, green: CGFloat(hex >> 8 & 255) / 255,
                           blue: CGFloat(hex & 255) / 255, alpha: 1)
        })
    }

    static let paper = studio(0xFFFFFF, 0x0F0E12)
    static let rail = studio(0xF7F6FA, 0x09090B)
    static let raised = studio(0xFFFFFF, 0x1C1B21)
    static let bubble = studio(0xF2F0FA, 0x26232E)
    static let signal = studio(0x6736CF, 0xB69BFF)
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

/// A fine ribbon of contours echoing the fold of the app mark.
struct WelcomeArt: View {
    var body: some View {
        ZStack {
            Canvas { context, size in
                let w = size.width, h = size.height
                for index in 0..<32 {
                    let t = CGFloat(index) / 31
                    var path = Path()
                    path.move(to: CGPoint(x: 0, y: h * (0.48 + 0.26 * t)))
                    path.addCurve(to: CGPoint(x: w * 0.5, y: h * (0.66 - t * 0.32)),
                        control1: CGPoint(x: w * 0.27, y: h * (1.5 - t * 0.96)),
                        control2: CGPoint(x: w * 0.28, y: h * (-0.62 + t * 1.72)))
                    path.addCurve(to: CGPoint(x: w, y: h * (0.28 + t * 0.26)),
                        control1: CGPoint(x: w * 0.75, y: h * (1.49 - 1.58 * t)),
                        control2: CGPoint(x: w * 0.68, y: h * (-0.46 + t * 1.2)))
                    context.stroke(path, with: .linearGradient(Gradient(stops: [
                        .init(color: .clear, location: 0), .init(color: Color.studio(0x6E34DF, 0x935AFF).opacity(0.60), location: 0.28),
                        .init(color: .clear, location: 0.45), .init(color: .clear, location: 0.55),
                        .init(color: .signal.opacity(0.56), location: 0.73), .init(color: .clear, location: 1)
                    ]), startPoint: .zero, endPoint: CGPoint(x: w, y: 0)), lineWidth: 0.65)
                }
            }
            StudioMark().frame(width: 44, height: 44)
        }.frame(maxWidth: 740).frame(height: 106).accessibilityHidden(true)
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
        .sheet(item: $app.sheet, onDismiss: { app.issue = nil }) { panel in
            VStack(spacing: 0) {
                HStack {
                    Label(app.name, systemImage: "desktopcomputer").font(.headline)
                    if let origin = app.api?.approvedOrigin { Text(origin).foregroundStyle(.secondary) }
                    Spacer()
                    if app.busy { ProgressView().controlSize(.small) }
                    if panel.showsDoneButton {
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
                    #if !NESTRA_SANDBOX
                    case .tools(let tool): LocalTools(app: app, initial: tool)
                    #endif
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

    private var emptyConversation: some View {
        let title: String = app.online ? "Start a conversation" : app.name
        let hint = app.online ? "Choose a project or begin without one." : "Connect to a Nestra host to continue."
        return VStack(spacing: 16) {
            WelcomeArt()
            Text(title).font(.system(size: 28, weight: .semibold)).tracking(-0.7)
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
