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
        VStack(spacing: 12) {
            HStack {
                hostMenu.fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                Text(app.online ? "Online" : app.refreshing ? "Connecting" : "Offline")
                    .font(.caption).foregroundStyle(.secondary).fixedSize()
            }
            HStack(spacing: 6) {
                Button("Find a project or conversation", systemImage: "magnifyingglass") { searching = true }
                    .keyboardShortcut("f").labelStyle(.iconOnly).foregroundStyle(.secondary)
                TextField("Find projects or chats", text: $search)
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
                }
            }.padding(7).background(.background, in: RoundedRectangle(cornerRadius: 7))
            HStack {
                Text("Projects").font(.headline).foregroundStyle(.secondary)
                Spacer()
                Button("Add project", systemImage: "folder.badge.plus") { app.sheet = .setup }
                    .labelStyle(.iconOnly).help("Create or register a project").disabled(!app.online || !app.canSetup)
            }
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
            Divider()
            Button("All tasks", systemImage: "tray") { app.sheet = .work }
                .help("See every task on \(app.name)")
                .frame(maxWidth: .infinity, alignment: .leading).disabled(!app.online)
        }.buttonStyle(.plain).padding(13).disabled(app.busy && app.sheet == nil)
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
            Label(app.name, systemImage: "desktopcomputer").font(.headline).lineLimit(1)
        }.menuStyle(.borderlessButton).help("Switch or manage Macs")
    }

    private func header(_ group: ProjectGroup, open: Bool) -> some View {
        let collapsible = !group.threads.isEmpty && search.trimmed.isEmpty
        return HStack(spacing: 6) {
            let label = HStack(spacing: 6) {
                Image(systemName: open ? "chevron.down" : "chevron.right")
                    .font(.caption.bold()).frame(width: 10).opacity(collapsible ? 1 : 0)
                Image(systemName: group.id == nil ? "bubble.left.and.bubble.right" : "folder")
                    .foregroundStyle(.secondary)
                Text(group.name).fontWeight(.semibold).lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 0)
                Text("\(group.threads.count)").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }.frame(height: 27).contentShape(Rectangle())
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
        }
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
                        Circle().fill(Color.accentColor).frame(width: 6, height: 6)
                            .accessibilityLabel("New results")
                    }
                    Text(title).lineLimit(1)
                    Spacer(minLength: 0)
                    if hasDraft {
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
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 9).padding(.vertical, 6)
                .background(app.activeID == thread.id ? Color.accentColor.opacity(0.16) : .clear,
                            in: RoundedRectangle(cornerRadius: 7)).contentShape(Rectangle())
        }.padding(.leading, 14).help([title, thread.lastMessagePreview].joined(separator: "\n"))
    }
}
