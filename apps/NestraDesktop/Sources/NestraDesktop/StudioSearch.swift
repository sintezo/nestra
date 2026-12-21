import SwiftUI
import NestraCore

struct StudioMatch: Identifiable {
    enum Target: Hashable { case thread(String), run(String) }
    let id: Target
    let title: String
    let context: String
    let icon: String
    let attention: Bool

    static func moved(_ selection: Target?, by step: Int, in rows: [Self]) -> Target? {
        guard !rows.isEmpty else { return nil }
        let index = rows.firstIndex { $0.id == selection } ?? 0
        return rows[(index + step + rows.count) % rows.count].id
    }

    static func results(_ query: String, projects: [RegisteredProject], threads: [ChatThread], runs: [RunSummary]) -> [Self] {
        let terms = query.split(whereSeparator: \.isWhitespace).map(String.init)
        func matches(_ fields: String...) -> Bool {
            terms.allSatisfy { term in fields.contains { $0.localizedStandardContains(term) } }
        }
        let labels = Dictionary(projects.map { ($0.id, $0.label) }, uniquingKeysWith: { first, _ in first })
        let chats = threads.compactMap { chat -> Self? in
            let project = chat.projectId.map { labels[$0] ?? $0 } ?? "General"
            let title = chat.title.nonempty ?? "New conversation"
            guard matches(title, project, chat.projectId ?? "", chat.lastMessagePreview) else { return nil }
            return Self(id: .thread(chat.id), title: title, context: project, icon: "bubble.left", attention: false)
        }
        let tasks = runs.compactMap { task -> Self? in
            guard matches(task.goal, task.progressText, task.openQuestion?.prompt ?? "") else { return nil }
            let attention = task.ownerPriority < 2
            let status = task.progressText.components(separatedBy: " · ").first ?? task.progressText
            return Self(id: .run(task.runKey), title: task.goal.nonempty ?? "Open task", context: status,
                        icon: attention ? "exclamationmark.circle" : task.isRunning ? "waveform.path.ecg" : "checklist",
                        attention: attention)
        }
        // Keep both kinds within reach even with a long conversation history.
        if terms.isEmpty { return Array(chats.prefix(4)) + tasks.prefix(4) }
        return chats + tasks
    }
}

struct StudioSearch: View {
    let app: Desktop
    @State private var query = ""
    @State private var selection: StudioMatch.Target?
    @FocusState private var focused: Bool

    private var matches: [StudioMatch] {
        StudioMatch.results(query, projects: app.projects, threads: app.threads, runs: app.online ? app.runs : [])
    }

    var body: some View {
        let rows = matches
        let firstTask = rows.first(where: { isTask($0.id) })?.id
        let current = rows.firstIndex { $0.id == selection } ?? 0
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "magnifyingglass").foregroundStyle(Color.signal)
                TextField(app.online ? "Search conversations and tasks" : "Search saved conversations", text: $query)
                    .focused($focused).textFieldStyle(.plain)
                    .onChange(of: query) { _, _ in selection = nil }
                    .onKeyPress(.downArrow) { move(1) }
                    .onKeyPress(.upArrow) { move(-1) }
                    .onSubmit { openHighlighted() }
                if !query.isEmpty {
                    Button("Clear", systemImage: "xmark.circle.fill") { query = ""; focused = true }
                        .buttonStyle(.plain).labelStyle(.iconOnly).foregroundStyle(.secondary)
                }
            }.font(.system(size: 15)).padding(.horizontal, 14).frame(height: 44).insetSurface()
                .overlay(RoundedRectangle(cornerRadius: 11).strokeBorder(Color.signal.opacity(focused ? 0.6 : 0)))
                .padding(.horizontal, 24).padding(.bottom, 12)
            if rows.isEmpty {
                ContentUnavailableView("No matches", systemImage: "magnifyingglass",
                    description: Text("Try a project name or a different phrase."))
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(rows) { row in
                                let active = rows[current].id == row.id
                                if row.id == rows.first?.id || row.id == firstTask {
                                    Text(isTask(row.id) ? "Tasks" : query.trimmed.isEmpty ? "Recent conversations" : "Conversations")
                                        .font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .padding(.leading, 12).padding(.top, 7).padding(.bottom, 4)
                                }
                                Button { open(row.id) } label: {
                                    HStack(spacing: 12) {
                                        Image(systemName: row.icon).frame(width: 20)
                                            .foregroundStyle(row.attention ? Color.studio(0x9E510F, 0xFFBA76) : .signal)
                                        Text(row.title).fontWeight(.medium).lineLimit(1)
                                        Spacer(minLength: 4)
                                        Text(row.context).font(.system(size: 12)).foregroundStyle(.secondary)
                                            .lineLimit(1).truncationMode(.middle).frame(maxWidth: 140, alignment: .trailing)
                                        if active { Image(systemName: "return").foregroundStyle(Color.signal) }
                                    }.padding(.horizontal, 12).frame(height: 37)
                                        .background(Color.signal.opacity(active ? 0.15 : 0), in: RoundedRectangle(cornerRadius: 10))
                                        .modifier(DialogRow())
                                }.buttonStyle(.plain).id(row.id).help(row.title)
                                    .accessibilityAddTraits(active ? .isSelected : [])
                                    .accessibilityHint(isTask(row.id) ? "Open task details" : "Open conversation")
                            }
                        }.padding(.horizontal, 18)
                    }
                    .id(query)
                    .onChange(of: selection) { _, id in if let id { proxy.scrollTo(id) } }
                }
            }
            HStack(spacing: 16) {
                Text("↑ ↓  Navigate")
                Text("↵  Open")
                Spacer()
                Text("Esc  Close")
            }.font(.system(size: 12)).foregroundStyle(.secondary).padding(.horizontal, 28).frame(height: 43)
                .overlay(alignment: .top) { Divider().opacity(0.55) }
        }.onAppear { focused = true }
    }

    private func isTask(_ id: StudioMatch.Target) -> Bool {
        if case .run = id { return true }
        return false
    }

    // AppKit can retain the field's submit closure across SwiftUI highlight changes.
    // Read the current query and selection at key time, including on repeated arrows.
    private func openHighlighted() {
        let rows = matches
        if let target = selection ?? rows.first?.id, rows.contains(where: { $0.id == target }) {
            open(target)
        }
    }

    private func move(_ step: Int) -> KeyPress.Result {
        selection = StudioMatch.moved(selection, by: step, in: matches)
        return .handled
    }

    private func open(_ id: StudioMatch.Target) {
        guard !app.busy else { return }
        switch id {
        case .thread(let key):
            guard app.threads.contains(where: { $0.id == key }) else { return }
            app.choose(key)
            app.sheet = nil
        case .run(let key):
            guard app.online, app.runs.contains(where: { $0.runKey == key }) else { return }
            app.sheet = .run(key)
        }
    }
}
