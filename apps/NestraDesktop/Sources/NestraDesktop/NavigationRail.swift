import SwiftUI
import NestraCore

struct ProjectGroup: Identifiable {
    let id: String?
    let name: String
    let canCreate: Bool
    let threads: [ChatThread]

    static func groups(projects: [RegisteredProject], threads: [ChatThread], search: String) -> [Self] {
        let grouped = Dictionary(grouping: threads, by: \.projectId)
        let registered = Set(projects.map(\.id))
        let terms = search.split(whereSeparator: \.isWhitespace).map(String.init)
        var results: [Self] = []
        func add(_ id: String?, _ name: String, alias: String = "", canCreate: Bool = true) {
            let remaining = terms.filter { term in
                ![name, id ?? "", alias].contains { $0.localizedStandardContains(term) }
            }
            let rows = grouped[id] ?? []
            let matches = remaining.isEmpty ? rows : rows.filter { row in
                remaining.allSatisfy {
                    row.title.localizedStandardContains($0) || row.lastMessagePreview.localizedStandardContains($0)
                }
            }
            if remaining.isEmpty || !matches.isEmpty {
                results.append(Self(id: id, name: name, canCreate: canCreate, threads: matches))
            }
        }
        for project in projects { add(project.id, project.label, alias: project.name) }
        // Keep history accessible even if a project is no longer registered.
        for id in grouped.keys.compactMap({ $0 }) where !registered.contains(id) {
            add(id, id, canCreate: false)
        }
        results.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        add(nil, "General")
        return results
    }
}

struct NavigationRail: View {
    let app: Desktop
    @State private var search = ""
    @State private var expanded: Set<String?> = []
    @FocusState private var searching: Bool
    @State private var filtering = false

    var body: some View {
        let groups = ProjectGroup.groups(projects: app.projects, threads: app.threads, search: search)
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                StudioMark().frame(width: 19, height: 19)
                Text("Nestra").font(.system(size: 15, weight: .semibold)).tracking(-0.45)
                Spacer()
            }.padding(.leading, 77).frame(height: 34).padding(.bottom, 20)
            Button {
                app.perform { try await app.newThread(app.project?.id) }
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: "plus").font(.system(size: 15, weight: .medium)).frame(width: 18)
                    Text("New chat").fontWeight(.medium)
                    Spacer()
                    KeyHint(keys: "⌘N")
                }
                .foregroundStyle(Color.studio(0x48218E, 0xF5EFFF))
                .padding(.horizontal, 12).frame(height: 39)
                .background { ComposeSurface() }
                .contentShape(Rectangle()).modifier(RailHover())
            }.disabled(!app.online || app.chatError != nil)
                .help("New conversation in " + (app.project?.label ?? "General"))
                .padding(.bottom, 7)
            if !filtering && search.isEmpty {
                Button { app.sheet = .search } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "magnifyingglass").frame(width: 18).foregroundStyle(.secondary)
                        Text("Quick search").foregroundStyle(.primary.opacity(0.84))
                        Spacer()
                        KeyHint(keys: "⌘K").foregroundStyle(.secondary)
                    }.padding(.horizontal, 12).frame(height: 36).contentShape(Rectangle()).modifier(RailHover())
                }.help("Find conversations and tasks on \(app.name)")
            } else {
                HStack(spacing: 10) {
                    Image(systemName: "line.3.horizontal.decrease").foregroundStyle(.secondary).frame(width: 18)
                    TextField("Search", text: $search, prompt: Text("Filter chats").foregroundStyle(Color.primary.opacity(0.82)))
                        .textFieldStyle(.plain).focused($searching)
                        .onSubmit {
                            if !search.trimmed.isEmpty, let first = groups.lazy.compactMap({ $0.threads.first }).first {
                                select(first)
                            }
                        }
                        .onExitCommand { search = ""; filtering = false }
                    Button("Clear search", systemImage: "xmark.circle.fill") { search = ""; filtering = false }
                        .labelStyle(.iconOnly).foregroundStyle(.secondary)
                }.padding(.horizontal, 12).frame(height: 36)
                    .background(searching || !search.isEmpty ? Color.bubble : .clear, in: RoundedRectangle(cornerRadius: 8))
                    .contentShape(Rectangle()).modifier(RailHover()).onTapGesture { searching = true }
                .onAppear { searching = true }
                #if NESTRA_DIRECT && !NESTRA_SANDBOX
                .onAppear { app.updates.filtering = true }
                .onDisappear { app.updates.filtering = false }
                #endif
            }
            Button { app.sheet = .work } label: {
                HStack(spacing: 10) {
                    Image(systemName: "checklist").frame(width: 18).foregroundStyle(.secondary)
                    Text("All tasks").foregroundStyle(.primary.opacity(0.84))
                    Spacer()
                    let waiting = app.runs.filter { $0.ownerPriority < 2 }.count
                    if app.online && waiting > 0 {
                        Text(waiting.formatted()).font(.system(size: 11, weight: .semibold)).monospacedDigit()
                            .foregroundStyle(Color.studio(0x96480F, 0xFFC687)).padding(.horizontal, 6).frame(height: 18)
                            .background(.orange.opacity(0.12), in: Capsule())
                            .accessibilityLabel("\(waiting) need attention")
                    }
                }.padding(.horizontal, 12).frame(height: 36).contentShape(Rectangle()).modifier(RailHover())
            }.help("See every task on \(app.name)").disabled(!app.online)
            HStack {
                Text("PROJECTS").font(.system(size: 11, weight: .semibold)).tracking(1.05).foregroundStyle(.secondary)
                Spacer()
                Button {
                    filtering = true
                    searching = true
                } label: {
                    Image(systemName: "line.3.horizontal.decrease").frame(width: 24, height: 24)
                        .contentShape(Rectangle()).modifier(RailHover())
                }.foregroundStyle(filtering ? Color.signal : .secondary)
                    .help("Filter conversations").keyboardShortcut("f").accessibilityLabel("Filter conversations")
                Button { app.sheet = .setup } label: {
                    Image(systemName: "plus").font(.system(size: 13, weight: .medium))
                        .frame(width: 24, height: 24).contentShape(Rectangle()).modifier(RailHover())
                }.help("Create or register a project").accessibilityLabel("Add project")
                    .disabled(!app.online || !app.canSetup).foregroundStyle(.secondary)
            }.padding(.leading, 11).padding(.trailing, 5).padding(.top, 21).padding(.bottom, 5)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        Color.clear.frame(height: 0).id("searchStart")
                        if let error = app.chatError { Notice(error) }
                        if groups.isEmpty {
                            Text("No matches on \(app.name)").foregroundStyle(.secondary).padding(.vertical, 8)
                        }
                        ForEach(groups) { group in
                            let open = !search.trimmed.isEmpty || expanded.contains(group.id)
                            ProjectHeader(app: app, group: group, open: open, filtering: !search.trimmed.isEmpty) {
                                if open { expanded.remove(group.id) } else { expanded.insert(group.id) }
                            }
                            if open {
                                ForEach(group.threads) { thread in
                                    row(thread).id(thread.id)
                                }
                            }
                        }
                    }
                }
                .onChange(of: app.activeID) { _, _ in search = ""; filtering = false }
                .task(id: [app.activeID ?? "", search]) {
                    if search.trimmed.isEmpty, let active = app.active {
                        expanded.insert(active.projectId)
                        await Task.yield()
                        if !Task.isCancelled { proxy.scrollTo(active.id) }
                    } else { proxy.scrollTo("searchStart", anchor: .top) }
                }
            }
            Divider().padding(.horizontal, 8)
            #if NESTRA_DIRECT && !NESTRA_SANDBOX
            if app.updates.staged || (app.updates.enabled && app.updates.needsManualInstall) {
                Button(app.updates.staged ? "Update ready" : "Update available", systemImage: "arrow.triangle.2.circlepath") { app.sheet = .updates }
                    .foregroundStyle(Color.signal).padding(.top, 10)
            }
            #endif
            hostMenu.padding(.vertical, 9)
        }.buttonStyle(.plain).font(.system(size: 13)).padding(.horizontal, 12)
            .background(alignment: .top) {
                LinearGradient(colors: [Color.signal.opacity(0.075), Color.signal.opacity(0)],
                               startPoint: .top, endPoint: .bottom).frame(height: 205)
            }
            .disabled(app.busy && app.sheet == nil)
    }

    private var hostMenu: some View {
        Menu {
            Picker("Mac", selection: Binding(get: { app.selected }, set: { app.switchHost($0) })) {
                Text("This Mac").tag("")
                ForEach(app.hosts) { host in Text(host.displayName).tag(host.id) }
            }.pickerStyle(.inline)
            Divider()
            Button("Manage hosts…") { app.sheet = .hosts }
            #if NESTRA_DIRECT && !NESTRA_SANDBOX
            Button("Software Updates…") { app.sheet = .updates }
            #endif
        } label: {
            HStack(spacing: 11) {
                Image(systemName: "desktopcomputer")
                    .font(.system(size: 16, weight: .medium))
                    .foregroundStyle(Color.signal)
                    .frame(width: 34, height: 34)
                    .background(Color.signal.opacity(0.13), in: RoundedRectangle(cornerRadius: 10))
                    .overlay(alignment: .bottomTrailing) {
                        Circle().fill(app.online ? Color.studio(0x008564, 0x59D6AA) : Color.orange)
                            .frame(width: 9, height: 9).overlay(Circle().stroke(Color.rail, lineWidth: 2))
                    }
                VStack(alignment: .leading, spacing: 2) {
                    Text(app.name).font(.system(size: 13, weight: .medium)).lineLimit(1).truncationMode(.middle)
                    Text(app.online ? "Online" : app.refreshing ? "Connecting" : "Offline")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                Image(systemName: "chevron.up.chevron.down").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
            }.padding(.horizontal, 10).frame(height: 50).contentShape(Rectangle()).modifier(RailHover())
        }.menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).help("Switch or manage Macs")
    }

    private func select(_ thread: ChatThread) {
        expanded.insert(thread.projectId)
        app.choose(thread.id)
        search = ""
        filtering = false
        searching = false
    }

    private func row(_ thread: ChatThread) -> some View {
        let title = thread.title.nonempty ?? "New conversation"
        let selected = app.activeID == thread.id
        let hasDraft = app.hasDraft(for: thread)
        let hasUnread = app.hasUnreadUpdates(for: thread)
        return Button { select(thread) } label: {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    if hasUnread {
                        Circle().fill(Color.signal).frame(width: 6, height: 6)
                            .accessibilityLabel("New results")
                    }
                    Text(title).font(.system(size: 12.5, weight: selected ? .medium : .regular)).lineLimit(1)
                        .foregroundStyle(selected ? Color.studio(0x4F219F, 0xE2D6FF) : Color.primary.opacity(0.74))
                    Spacer(minLength: 0)
                    if hasDraft && thread.id != app.activeID {
                        Text("Draft")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(.quaternary, in: Capsule())
                    }
                }
                if !search.trimmed.isEmpty && !thread.lastMessagePreview.isEmpty {
                    Text(thread.lastMessagePreview).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 10).padding(.vertical, 8).frame(minHeight: 32)
                .background {
                    if selected {
                        RoundedRectangle(cornerRadius: 8)
                            .fill(LinearGradient(colors: [Color.signal.opacity(0.21), Color.signal.opacity(0.09)],
                                                 startPoint: .leading, endPoint: .trailing))
                    }
                }
                .contentShape(Rectangle()).modifier(RailHover()).padding(.leading, 30)
                .overlay(alignment: .leading) {
                    Rectangle().fill(Color.primary.opacity(0.13)).frame(width: 1)
                        .overlay {
                            if selected {
                                Capsule().fill(Color.signal).frame(width: 3, height: 17)
                                    .shadow(color: Color.signal.opacity(0.5), radius: 4)
                            }
                        }.padding(.leading, 19)
                }
        }.accessibilityAddTraits(selected ? .isSelected : [])
            .help([title, thread.lastMessagePreview].joined(separator: "\n"))
    }
}

private struct KeyHint: View {
    let keys: String
    var body: some View {
        Text(keys).font(.system(size: 11, weight: .medium)).opacity(0.85)
            .frame(width: 30, height: 19)
            .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(.primary.opacity(0.12)))
            .accessibilityHidden(true)
    }
}

/// A cropped continuation of the folded ribbon on the welcome screen.
private struct ComposeSurface: View {
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10)
        shape.fill(LinearGradient(colors: [Color.studio(0xE8DEFF, 0x39275D), Color.studio(0xEEE7FF, 0x251D39)],
                                  startPoint: .topLeading, endPoint: .bottomTrailing))
            .overlay {
                Canvas { context, size in
                    let w = size.width, h = size.height
                    for i in 0..<12 {
                        let t = CGFloat(i) / 11
                        var path = Path()
                        path.move(to: CGPoint(x: w * (0.32 + t * 0.26), y: h + 8))
                        path.addCurve(to: CGPoint(x: w * (0.71 + t * 0.23), y: -8),
                                      control1: CGPoint(x: 0.74*w, y: h * (1.10 - t)),
                                      control2: CGPoint(x: 0.54*w, y: h * (-0.1 + t)))
                        context.stroke(path, with: .color(Color.signal.opacity(0.34)), lineWidth: 0.65)
                    }
                }.clipShape(shape)
            }
            .overlay(shape.strokeBorder(Color.signal.opacity(0.27)))
    }
}

private struct ProjectHeader: View {
    let app: Desktop
    let group: ProjectGroup
    let open: Bool
    let filtering: Bool
    let toggle: () -> Void
    @State private var hovered = false
    @FocusState private var composeFocused: Bool

    var body: some View {
        let canToggle = !group.threads.isEmpty && !filtering
        let canWrite = group.canCreate && app.online && app.chatError == nil
        HStack(spacing: 2) {
            let label = HStack(spacing: 10) {
                ProjectSymbol(id: group.id)
                Text(group.name).font(.system(size: 13, weight: .medium)).lineLimit(1).truncationMode(.middle)
            }.frame(maxWidth: .infinity, alignment: .leading).frame(height: 39).contentShape(Rectangle())
            if canToggle {
                Button(action: toggle) { label }
                    .help(group.name).accessibilityValue(open ? "Expanded" : "Collapsed")
            } else { label.help(group.name) }
            if group.canCreate {
                Button { app.perform { try await app.newThread(group.id) } } label: {
                    Image(systemName: "square.and.pencil").frame(width: 24, height: 28).contentShape(Rectangle())
                        .foregroundStyle(.secondary)
                }.accessibilityLabel("New conversation in \(group.name)")
                    .help("New conversation in \(group.name)").disabled(!canWrite)
                    .focused($composeFocused)
                    .opacity(hovered || composeFocused || open || !canToggle ? 1 : 0)
                    .allowsHitTesting(hovered || open || !canToggle)
            }
            if canToggle {
                Button(action: toggle) {
                    Image(systemName: open ? "chevron.down" : "chevron.right")
                        .font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
                        .frame(width: 20, height: 28).contentShape(Rectangle())
                }.accessibilityHidden(true)
            }
        }.padding(.leading, 9).padding(.trailing, 7)
            .background(.primary.opacity(hovered ? 0.05 : 0), in: RoundedRectangle(cornerRadius: 8))
            .contentShape(Rectangle()).onHover { hovered = $0 }
    }
}

private struct ProjectSymbol: View {
    let id: String?

    var body: some View {
        if let id {
            // Swift's Hasher is randomized per process. Keep a project's mark stable across launches.
            let seed = Int(id.utf8.reduce(UInt32(2166136261)) { ($0 ^ UInt32($1)) &* 16777619 })
            let tint = Self.palette[(seed >> 8) % Self.palette.count]
            let faces = Self.shapes[seed % Self.shapes.count]
            Canvas { context, _ in
                for (i, face) in faces.enumerated() {
                    var path = Path()
                    path.addLines(face.map { CGPoint(x: $0.0, y: $0.1) })
                    path.closeSubpath()
                    context.fill(path, with: .linearGradient(
                        Gradient(colors: [tint, tint.opacity(0.72)]),
                        startPoint: .zero, endPoint: CGPoint(x: 18, y: 20)))
                    context.fill(path, with: .color([Color.clear, .white.opacity(0.24), .black.opacity(0.26)][i]))
                }
            }.frame(width: 20, height: 20).frame(width: 21, height: 21).accessibilityHidden(true)
        } else {
            Image(systemName: "bubble.left.and.bubble.right").foregroundStyle(.secondary)
                .frame(width: 21, height: 21).accessibilityHidden(true)
        }
    }

    private static let palette: [Color] = [
        .studio(0xB46030, 0xFFB88A), .studio(0x177D71, 0x69DEC6),
        .studio(0x753AC7, 0xCB98FF), .studio(0x5041C0, 0xAC94FF),
        .studio(0xB54C80, 0xF99CCB), .studio(0x296ABC, 0x81BDFF),
        .studio(0x127B9B, 0x83DFF5)
    ]

    // Three facets per silhouette, in a 20 pt square.
    private static let shapes: [[[(CGFloat, CGFloat)]]] = [
        [[(1,10),(10,5),(19,10),(10,15)], [(1,6),(10,1),(19,6),(10,11)], [(1,14),(10,9),(19,14),(10,19)]],
        [[(2,10),(8,1),(10,10),(8,19)], [(8,1),(18,10),(10,10)], [(10,10),(18,10),(8,19)]],
        [[(2,5.5),(10,10),(10,19),(2,14.5)], [(2,5.5),(10,1),(18,5.5),(10,10)], [(10,10),(18,5.5),(18,14.5),(10,19)]],
        [[(1,17),(5,3),(10,3),(6,17)], [(7,17),(11,3),(16,3),(12,17)], [(13,17),(16,7),(19,7),(16,17)]],
        [[(1,17),(10,1),(10,12)], [(10,1),(19,17),(10,12)], [(1,17),(10,12),(19,17)]],
        [[(1,16),(7,4),(12,4),(6,16)], [(7,4),(12,4),(18,16),(13,16)], [(12,4),(19,4),(15,10)]]
    ]
}

private struct RailHover: ViewModifier {
    @State private var hovering = false
    func body(content: Content) -> some View {
        content.background(Color.primary.opacity(hovering ? 0.045 : 0), in: RoundedRectangle(cornerRadius: 8))
            .onHover { hovering = $0 }
    }
}
