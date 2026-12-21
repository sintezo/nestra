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

    var body: some View {
        let groups = ProjectGroup.groups(projects: app.projects, threads: app.threads, search: search)
        VStack(spacing: 4) {
            HStack(spacing: 9) {
                StudioMark().frame(width: 18, height: 18)
                Text("Nestra").font(.system(size: 16, weight: .semibold)).tracking(-0.45)
                Spacer()
            }.padding(.leading, 77).frame(height: 34).padding(.bottom, 14)
            Button {
                app.perform { try await app.newThread(app.project?.id) }
            } label: {
                railAction("New chat", "square.and.pencil", shortcut: "⌘N")
            }.disabled(!app.online || app.chatError != nil)
                .help("New conversation in " + (app.project?.label ?? "General"))
            HStack(spacing: 10) {
                Button("Search", systemImage: "magnifyingglass") { searching = true }
                    .keyboardShortcut("f").labelStyle(.iconOnly).foregroundStyle(.secondary).frame(width: 18)
                TextField("Search", text: $search, prompt: Text("Search").foregroundStyle(.secondary))
                    .textFieldStyle(.plain).focused($searching)
                    .onSubmit {
                        if !search.trimmed.isEmpty, let first = groups.lazy.compactMap({ $0.threads.first }).first {
                            select(first)
                        }
                    }
                    .onExitCommand { search = ""; searching = false }
                if !search.isEmpty {
                    Button("Clear search", systemImage: "xmark.circle.fill") { search = "" }
                        .labelStyle(.iconOnly).foregroundStyle(.secondary)
                } else {
                    Text("⌘F").font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }.padding(.horizontal, 10).frame(height: 34)
                .background(searching || !search.isEmpty ? Color.bubble : .clear, in: RoundedRectangle(cornerRadius: 8))
                .contentShape(Rectangle()).onTapGesture { searching = true }
            Button { app.sheet = .work } label: {
                railAction("All tasks", "checklist")
            }.help("See every task on \(app.name)").disabled(!app.online)
            HStack {
                Text("Projects").font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
                Spacer()
                Button("Add project", systemImage: "folder.badge.plus") { app.sheet = .setup }
                    .labelStyle(.iconOnly).help("Create or register a project").disabled(!app.online || !app.canSetup)
                    .foregroundStyle(.secondary)
            }.padding(.horizontal, 10).padding(.top, 16).frame(height: 40)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        Color.clear.frame(height: 0).id("searchStart")
                        if let error = app.chatError { Notice(error) }
                        if groups.isEmpty {
                            Text("No matches on \(app.name)").foregroundStyle(.secondary).padding(.vertical, 8)
                        }
                        ForEach(groups) { group in
                            let open = !search.trimmed.isEmpty || expanded.contains(group.id)
                            header(group, open: open)
                            if open {
                                ForEach(group.threads) { thread in
                                    row(thread).id(thread.id)
                                }
                            }
                        }
                    }
                }
                .onChange(of: app.activeID) { _, _ in search = "" }
                .task(id: [app.activeID ?? "", search]) {
                    if search.trimmed.isEmpty, let active = app.active {
                        expanded.insert(active.projectId)
                        await Task.yield()
                        if !Task.isCancelled { proxy.scrollTo(active.id) }
                    } else { proxy.scrollTo("searchStart", anchor: .top) }
                }
            }
            Divider().padding(.horizontal, 6)
            HStack(spacing: 8) {
                Image(systemName: "desktopcomputer").font(.system(size: 16)).foregroundStyle(.secondary)
                hostMenu
                Spacer(minLength: 0)
                Circle().fill(app.online ? Color.mint : Color.orange).frame(width: 7, height: 7)
                Text(app.online ? "Online" : app.refreshing ? "Connecting" : "Offline")
                    .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize()
            }.frame(height: 52).padding(.horizontal, 9)
        }.buttonStyle(.plain).font(.system(size: 14)).padding(.horizontal, 11)
            .disabled(app.busy && app.sheet == nil)
    }

    private func railAction(_ label: String, _ symbol: String, shortcut: String? = nil) -> some View {
        HStack(spacing: 10) {
            Image(systemName: symbol).frame(width: 18).foregroundStyle(.secondary)
            Text(label)
            Spacer()
            if let shortcut { Text(shortcut).font(.system(size: 12)).foregroundStyle(.secondary) }
        }.padding(.horizontal, 10).frame(height: 34).contentShape(Rectangle()).modifier(RailHover())
    }

    private var hostMenu: some View {
        Menu {
            Picker("Mac", selection: Binding(get: { app.selected }, set: { app.switchHost($0) })) {
                Text("This Mac").tag("")
                ForEach(app.hosts) { host in Text(host.displayName).tag(host.id) }
            }.pickerStyle(.inline)
            Divider()
            Button("Manage hosts…") { app.sheet = .hosts }
        } label: {
            Text(app.name).font(.system(size: 13, weight: .medium)).lineLimit(1)
        }.menuStyle(.borderlessButton).help("Switch or manage Macs")
    }

    private func header(_ group: ProjectGroup, open: Bool) -> some View {
        let collapsible = !group.threads.isEmpty && search.trimmed.isEmpty
        return HStack(spacing: 6) {
            let label = HStack(spacing: 6) {
                Image(systemName: open ? "chevron.down" : "chevron.right")
                    .font(.system(size: 9, weight: .semibold)).foregroundStyle(.secondary).frame(width: 10).opacity(collapsible ? 1 : 0)
                Image(systemName: group.id == nil ? "bubble.left.and.bubble.right" : open ? "folder.fill" : "folder")
                    .foregroundStyle(open ? Color.signal : Color.secondary)
                Text(group.name).font(.system(size: 13, weight: .semibold)).lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 0)
            }.frame(height: 32).contentShape(Rectangle())
            if collapsible {
                Button {
                    if open { expanded.remove(group.id) } else { expanded.insert(group.id) }
                } label: { label }
                .help(group.name)
                .accessibilityValue(open ? "Expanded" : "Collapsed")
            } else { label.help(group.name) }
            if group.canCreate {
                Button("New conversation in \(group.name)", systemImage: "square.and.pencil") {
                    app.perform { try await app.newThread(group.id) }
                }.labelStyle(.iconOnly).foregroundStyle(.secondary)
                    .help("New conversation in \(group.name)").disabled(!app.online || app.chatError != nil)
            }
        }.padding(.leading, 3).padding(.trailing, 10)
    }

    private func select(_ thread: ChatThread) {
        expanded.insert(thread.projectId)
        app.choose(thread.id)
        search = ""
        searching = false
    }

    private func row(_ thread: ChatThread) -> some View {
        let title = thread.title.nonempty ?? "New conversation"
        let hasDraft = app.hasDraft(for: thread)
        let hasUnread = app.hasUnreadUpdates(for: thread)
        return Button { select(thread) } label: {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    if hasUnread {
                        Circle().fill(Color.signal).frame(width: 6, height: 6)
                            .accessibilityLabel("New results")
                    }
                    Text(title).font(.system(size: 13, weight: app.activeID == thread.id ? .medium : .regular)).lineLimit(1)
                        .foregroundStyle(app.activeID == thread.id ? Color.signal : Color.primary.opacity(0.85))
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
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 9).padding(.vertical, 8)
                .background(app.activeID == thread.id ? Color.signal.opacity(0.16) : .clear,
                            in: RoundedRectangle(cornerRadius: 7)).contentShape(Rectangle())
                .modifier(RailHover())
        }.padding(.leading, 29).help([title, thread.lastMessagePreview].joined(separator: "\n"))
    }
}

private struct RailHover: ViewModifier {
    @State private var hovering = false
    func body(content: Content) -> some View {
        content.background(Color.primary.opacity(hovering ? 0.045 : 0), in: RoundedRectangle(cornerRadius: 8))
            .onHover { hovering = $0 }
    }
}
