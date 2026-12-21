import SwiftUI
import NestraCore

extension Panel {
    var presentation: (title: String, icon: String, width: CGFloat, height: CGFloat) {
        switch self {
        case .search: ("Quick search", "magnifyingglass", 610, 568)
        case .work: ("All tasks", "checklist", 680, 568)
        case .hosts: ("Manage Macs", "desktopcomputer", 590, 409)
        case .setup: ("Add project", "folder.badge.plus", 610, 540)
        case .library: ("Tool library", "books.vertical", 640, 545)
        case .draft: ("Review plan", "doc.text", 700, 595)
        case .proposal(let job): (job.stageTitle, "square.3.layers.3d", 720, 636)
        case .run: ("Task details", "square.stack.3d.up", 728, 646)
        case .attachment(let file): (file.name, "paperclip", 660, 510)
        #if !NESTRA_SANDBOX
        #if NESTRA_DIRECT
        case .updates: ("Software updates", "arrow.triangle.2.circlepath", 556, 555)
        #endif
        case .tools: ("Project tools", "hammer", 852, 644)
        #endif
        }
    }
}

struct StudioDialog: View {
    let app: Desktop
    let chat: Conversation?
    let panel: Panel
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let design = panel.presentation
        let shape = RoundedRectangle(cornerRadius: panel.showsDoneButton ? 22 : 0, style: .continuous)
        ZStack {
            Color.black.opacity(scheme == .dark ? 0.52 : 0.26)
                .ignoresSafeArea().contentShape(Rectangle()).onTapGesture { }
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 13) {
                    Image(systemName: design.icon)
                        .font(.system(size: 19, weight: .medium)).foregroundStyle(Color.signal)
                        .frame(width: 42, height: 42)
                        .background(Color.signal.opacity(0.13), in: RoundedRectangle(cornerRadius: 13))
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(design.title).font(.system(size: 20, weight: .semibold)).tracking(-0.5)
                            .lineLimit(1).truncationMode(.middle).help(design.title).accessibilityAddTraits(.isHeader)
                        HStack(spacing: 6) {
                            #if NESTRA_DIRECT && !NESTRA_SANDBOX
                            if case .updates = panel {
                                Text("This Mac only")
                            } else {
                                hostDetails
                            }
                            #else
                            hostDetails
                            #endif
                        }.font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    if app.busy { ProgressView().controlSize(.small) }
                    if panel.showsDoneButton {
                        DialogClose { app.sheet = nil }.disabled(app.busy)
                            #if NESTRA_DIRECT && !NESTRA_SANDBOX
                            .disabled(app.updates.restarting)
                            #endif
                    }
                }.padding(.horizontal, 26).frame(height: 86)
                if let error = app.issue {
                    ScrollView { Notice(error).frame(maxWidth: .infinity, alignment: .leading) }
                        .frame(maxHeight: 65).padding(.horizontal, 26).padding(.bottom, 8)
                }
                contents
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    .disabled(app.busy)
            }
            .font(.system(size: 13))
            .buttonStyle(DialogButton()).textFieldStyle(.plain)
            .tint(Color.signal)
            .frame(maxWidth: design.width, maxHeight: design.height)
            .background {
                Color.studio(0xFFFFFF, 0x151419)
                LinearGradient(colors: [Color.signal.opacity(0.095), Color.signal.opacity(0)],
                               startPoint: .topLeading, endPoint: UnitPoint(x: 0.1, y: 0.42))
                RibbonCorner()
            }
            .clipShape(shape)
            .overlay(shape.strokeBorder(.primary.opacity(0.12)).allowsHitTesting(false))
            .shadow(color: .black.opacity(0.28), radius: 32, y: 18)
            .padding(panel.showsDoneButton ? 18 : 0)
            .accessibilityElement(children: .contain)
            .accessibilityAddTraits(.isModal)
            .accessibilityLabel(design.title)
        }.ignoresSafeArea(.container, edges: .top)
    }

    @ViewBuilder private var hostDetails: some View {
        Circle().fill(app.online ? Color.studio(0x008564, 0x59D6AA) : Color.orange)
            .frame(width: 6, height: 6).accessibilityLabel(app.online ? "Online" : "Offline")
        Text(app.name).lineLimit(1)
        if let origin = app.api?.approvedOrigin {
            Text("·")
            Text(origin).lineLimit(1).truncationMode(.middle).help(origin).textSelection(.enabled)
        }
    }

    @ViewBuilder private var contents: some View {
        switch panel {
        case .search: StudioSearch(app: app).id(app.selectionKey)
        case .hosts: HostsView(app: app)
        case .setup: SetupView(app: app)
        case .work: AllRuns(app: app)
        case .library(let workspace):
            if let chat, chat.thread.id == workspace.threadId {
                LibrarySetupView(app: app, chat: chat, workspace: workspace)
            } else { unavailable }
        #if !NESTRA_SANDBOX
        #if NESTRA_DIRECT
        case .updates: UpdatePreferences(app: app)
        #endif
        case .tools(let tool): LocalTools(app: app, initial: tool)
        #endif
        case .run(let key):
            if let api = app.api { RunView(app: app, api: api, key: key).id(key) } else { unavailable }
        case .proposal(let job):
            if let chat { ProposalView(app: app, chat: chat, original: job) } else { unavailable }
        case .draft(let card): DraftView(app: app, card: card)
        case .attachment(let file):
            ScrollView {
                Text(verbatim: file.content).font(.system(size: 12.5, design: .monospaced)).textSelection(.enabled)
                    .lineSpacing(4).frame(maxWidth: .infinity, alignment: .leading).padding(16)
            }.insetSurface().dialogInsets()
        }
    }

    private var unavailable: some View {
        Notice("Reconnect and reopen this conversation to continue.").dialogInsets()
    }
}

private struct RibbonCorner: View {
    var body: some View {
        Canvas { canvas, size in
            let w = size.width
            for i in 0..<24 {
                let t = CGFloat(i) / 23
                var path = Path()
                path.move(to: CGPoint(x: w - 290, y: -3))
                path.addCurve(to: CGPoint(x: w + 5, y: 51 + 46 * t),
                              control1: CGPoint(x: w - 110, y: 135 * t),
                              control2: CGPoint(x: w - 140, y: -73 * t))
                canvas.stroke(path, with: .linearGradient(Gradient(colors: [Color.signal.opacity(0), Color.signal.opacity(0.30), Color.signal.opacity(0)]),
                    startPoint: CGPoint(x: w - 275, y: 0), endPoint: CGPoint(x: w, y: 0)), lineWidth: 0.65)
            }
        }.accessibilityHidden(true).allowsHitTesting(false)
    }
}

struct DialogClose: View {
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Image(systemName: "xmark").font(.system(size: 12, weight: .semibold)).frame(width: 28, height: 28)
                .background(.primary.opacity(0.065), in: Circle()).contentShape(Circle())
        }.buttonStyle(.plain).keyboardShortcut(.cancelAction).accessibilityLabel("Close").help("Close (Esc)")
    }
}

struct DialogButton: ButtonStyle {
    var primary = false
    @Environment(\.isEnabled) private var enabled
    @Environment(\.colorScheme) private var scheme
    @State private var hovered = false

    func makeBody(configuration: Configuration) -> some View {
        let destructive = configuration.role == .destructive
        let ink: Color = destructive ? .studio(0xBD2844, 0xFF899A) : primary ? (scheme == .dark ? .black : .white) : .primary
        let fill: Color = destructive ? ink.opacity(0.11) : primary ? .signal : .primary.opacity(0.065)
        return configuration.label.font(.system(size: 13, weight: .medium))
            .padding(.horizontal, 13).frame(minHeight: 34)
            .foregroundStyle(ink).background(fill, in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).fill(.primary.opacity(hovered && enabled ? 0.07 : 0)))
            .contentShape(Rectangle()).onHover { hovered = $0 }
            .opacity(enabled ? (configuration.isPressed ? 0.68 : 1) : 0.58)
    }
}

struct DialogFieldSurface: ViewModifier {
    @FocusState private var active: Bool

    func body(content: Content) -> some View {
        content.focused($active).padding(.horizontal, 12).padding(.vertical, 10)
            .insetSurface()
            .overlay(RoundedRectangle(cornerRadius: 11)
                .strokeBorder(Color.signal.opacity(active ? 0.75 : 0)).allowsHitTesting(false))
            .contentShape(Rectangle()).onTapGesture { active = true }
    }
}

extension View {
    func insetSurface() -> some View {
        let shape = RoundedRectangle(cornerRadius: 11)
        return background(Color.studio(0xF7F6FA, 0x100F14), in: shape)
            .overlay(shape.strokeBorder(.primary.opacity(0.09)).allowsHitTesting(false))
    }

    func dialogInsets() -> some View {
        padding(.horizontal, 26).padding(.bottom, 24)
    }
}

struct DialogFooter<Content: View>: View {
    @ViewBuilder var content: () -> Content
    var body: some View {
        HStack(spacing: 10, content: content).padding(.horizontal, 26).padding(.vertical, 16)
            .background(.primary.opacity(0.025)).overlay(alignment: .top) { Divider().opacity(0.6) }
    }
}

struct DialogTab: View {
    let title: String
    let icon: String
    let selected: Bool
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                Image(systemName: icon)
                Text(title)
            }.font(.system(size: 13, weight: .medium))
                .foregroundStyle(selected ? Color.signal : Color.secondary)
                .padding(.horizontal, 12).frame(height: 33)
                .background(selected ? Color.signal.opacity(0.13) : Color.clear, in: RoundedRectangle(cornerRadius: 9))
                .contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityAddTraits(selected ? .isSelected : [])
    }
}

struct DialogRow: ViewModifier {
    @State private var hovered = false
    func body(content: Content) -> some View {
        content.contentShape(Rectangle())
            .background(.primary.opacity(hovered ? 0.055 : 0), in: RoundedRectangle(cornerRadius: 9))
            .onHover { hovered = $0 }
    }
}
