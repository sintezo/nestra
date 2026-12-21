import SwiftUI
import PDFKit
import NestraCore

enum Tool: String, CaseIterable {
    case files = "Files & preview", git = "Changes & Git", terminal = "Terminal"
    var symbol: String {
        switch self {
        case .files: "doc.text"
        case .git: "arrow.triangle.branch"
        case .terminal: "terminal"
        }
    }
}

struct Repository: Sendable {
    let root: URL

    static func local(_ project: RegisteredProject, auth: URL? = nil) throws -> Repository {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let directory = auth ?? ProcessInfo.processInfo.environment["NESTRA_AUTH_DIR"].map { URL(fileURLWithPath: $0) }
            ?? home.appendingPathComponent(".nestra/auth")
        struct Entry: Decodable { let repo_path: String; let project_uid: String }
        struct Registry: Decodable { let projects: [String: Entry] }
        let data = try Data(contentsOf: directory.appendingPathComponent("projects.json"))
        let entry = try JSONDecoder().decode(Registry.self, from: data).projects[project.id]
        guard let entry, !entry.project_uid.isEmpty, entry.project_uid == project.projectUid else {
            throw DesktopError("This project is not in the local registry or its identity changed.")
        }
        let root = URL(fileURLWithPath: entry.repo_path, isDirectory: true).standardizedFileURL
        guard root.resolvingSymlinksInPath().path == root.path,
              try root.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true
        else { throw DesktopError("Choose a registered folder without symbolic links.") }
        return Repository(root: root)
    }

    func check(_ url: URL) throws {
        let resolved = url.resolvingSymlinksInPath().standardizedFileURL.path
        guard resolved == url.path, resolved == root.path || resolved.hasPrefix(root.path + "/"),
              !url.pathComponents.contains(".git")
        else { throw DesktopError("The file is outside the project or follows a symbolic link.") }
    }

    func list(_ url: URL) throws -> [URL] {
        try check(url)
        return try FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey])
            .filter { $0.lastPathComponent != ".git" && (try? $0.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == false }
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
    }

    func read(_ url: URL) throws -> Data {
        try check(url)
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
        guard info.isRegularFile == true, let size = info.fileSize, size <= 8_000_000 else {
            throw DesktopError("Preview supports regular files up to 8 MB.")
        }
        return try Data(contentsOf: url)
    }

    func save(_ text: String, at url: URL, original: Data) throws {
        guard try read(url) == original else { throw DesktopError("The file changed on disk. Copy your edits before reloading.") }
        try Data(text.utf8).write(to: url, options: .atomic)
    }

    func git(_ args: [String]) async throws -> String {
        try await Task.detached {
            let process = Process(), pipe = Pipe()
            process.currentDirectoryURL = root
            process.executableURL = URL(fileURLWithPath: "/usr/bin/git")
            process.arguments = ["--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "color.ui=false"] + args
            process.environment = ["PATH": "/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"]
            process.standardInput = FileHandle.nullDevice
            process.standardOutput = pipe
            process.standardError = pipe
            try process.run()
            var data = Data()
            while let chunk = try pipe.fileHandleForReading.read(upToCount: 65536), !chunk.isEmpty {
                data += chunk
                if data.count > 700_000 {
                    process.terminate()
                    return String(decoding: data, as: UTF8.self) + "\n… Output truncated"
                }
            }
            process.waitUntilExit()
            return String(decoding: data, as: UTF8.self)
        }.value
    }
}

struct LocalTools: View {
    let app: Desktop
    let initial: Tool
    @State private var tool: Tool = .files
    @State private var repo: Repository?
    @State private var folder: URL?
    @State private var files: [URL] = []
    @State private var file: URL?
    @State private var original = Data()
    @State private var text = ""
    @State private var editing = false
    @State private var preview = false
    @State private var discard = false
    @State private var terminal = Shell()
    var dirty: Bool { editing && Data(text.utf8) != original }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if discard {
                Notice("Closing this workspace ends the shell and discards unsaved edits.")
                HStack {
                    Button("Keep working") { discard = false }.keyboardShortcut(.cancelAction)
                    Button("Close workspace", role: .destructive) { app.sheet = nil }
                }
            } else {
                HStack {
                    ForEach(Tool.allCases, id: \.self) { item in
                        DialogTab(title: item.rawValue, icon: item.symbol, selected: tool == item) { tool = item }
                    }
                    Spacer()
                    DialogClose {
                        if dirty || terminal.running { discard = true } else { app.sheet = nil }
                    }
                }
                if let repo {
                    Text(repo.root.path).textSelection(.enabled).font(.caption).foregroundStyle(.secondary)
                    switch tool {
                    case .files: browser(repo)
                    case .git: GitView(repo: repo)
                    case .terminal: TerminalView(app: app, shell: terminal, root: repo.root)
                    }
                }
            }
        }.dialogInsets()
            .onAppear {
                #if NESTRA_DIRECT && !NESTRA_SANDBOX
                terminal.owner = app.updates
                #endif
                tool = initial
                guard app.local, let project = app.project else { return }
                do {
                    let local = try Repository.local(project)
                    repo = local
                    navigate(local.root, local)
                } catch { app.issue = error.localizedDescription }
            }
            .onDisappear { terminal.stop() }
    }

    func navigate(_ url: URL, _ repo: Repository) {
        do {
            app.issue = nil
            try repo.check(url)
            if try url.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true {
                files = try repo.list(url)
                folder = url
            } else {
                let data = try repo.read(url)
                let string = data.contains(0) ? nil : String(data: data, encoding: .utf8)
                file = url
                original = data
                text = string ?? ""
                editing = string != nil && data.count <= 1_000_000
                preview = !editing
            }
        } catch { app.issue = error.localizedDescription }
    }

    func browser(_ repo: Repository) -> some View {
        HSplitView {
            VStack(alignment: .leading) {
                if let folder {
                    HStack {
                        Button("Up", systemImage: "chevron.up") { navigate(folder.deletingLastPathComponent(), repo) }
                            .disabled(folder.path == repo.root.path)
                        Text(folder.lastPathComponent).lineLimit(1)
                        Spacer()
                        Button("Refresh", systemImage: "arrow.clockwise") { navigate(folder, repo) }.labelStyle(.iconOnly)
                    }
                }
                ScrollView { LazyVStack(alignment: .leading, spacing: 1) { ForEach(files, id: \.self) { item in
                    Button(item.lastPathComponent, systemImage: item.hasDirectoryPath ? "folder" : "doc") {
                        navigate(item, repo)
                    }.buttonStyle(.plain).lineLimit(1).padding(7).modifier(DialogRow())
                } }.padding(5) }.insetSurface()
            }.frame(minWidth: 200, idealWidth: 230, maxWidth: 320).disabled(dirty)
            VStack {
                if let file {
                    HStack {
                        Text(file.lastPathComponent).bold()
                        Spacer()
                        if editing {
                            Toggle("Preview", isOn: $preview).toggleStyle(.button)
                            Button("Revert") { navigate(file, repo) }.disabled(!dirty)
                            Button("Save") {
                                do { try repo.save(text, at: file, original: original); original = Data(text.utf8); app.issue = nil }
                                catch { app.issue = error.localizedDescription }
                            }.keyboardShortcut("s").disabled(!dirty)
                        }
                    }
                    if !preview { TextEditor(text: $text).font(.body.monospaced()).autocorrectionDisabled() }
                    else if file.pathExtension.lowercased() == "pdf", let pdf = PDFDocument(data: original) {
                        PDFPreview(document: pdf).id(file)
                    } else if let image = NSImage(data: original) {
                        Image(nsImage: image).resizable().scaledToFit()
                    } else if editing || !text.isEmpty {
                        ScrollView {
                            if file.pathExtension.lowercased() == "md",
                               let attributed = try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
                                Text(attributed).textSelection(.enabled)
                            } else { Text(text).font(.body.monospaced()).textSelection(.enabled) }
                        }
                    } else { Text("Unsupported binary file.") }
                } else { ContentUnavailableView("Choose a file", systemImage: "doc.text") }
                Spacer(minLength: 0)
            }.padding(.leading, 8).frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

struct PDFPreview: NSViewRepresentable {
    let document: PDFDocument
    func makeNSView(context: Context) -> PDFView { let view = PDFView(); view.autoScales = true; view.document = document; return view }
    func updateNSView(_ nsView: PDFView, context: Context) {}
}

struct GitView: View {
    let repo: Repository
    @State var index = 0
    @State var output = ""
    @State var revision = 0
    var body: some View {
        HStack {
            ForEach(Array(["Status", "Working tree", "Staged", "History"].enumerated()), id: \.offset) { i, label in
                DialogTab(title: label, icon: ["list.bullet", "doc", "checkmark", "clock"][i], selected: index == i) { index = i }
            }
            Spacer()
            Button("Refresh") { revision += 1 }
        }
        ScrollView([.horizontal, .vertical]) {
            Text(output).font(.body.monospaced()).textSelection(.enabled)
        }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .task(id: [index, revision]) {
                let diff = ["diff", "--no-ext-diff", "--no-textconv"]
                do {
                    let value = try await repo.git([["status", "--short", "--branch"], diff, diff + ["--cached"], ["log", "-30", "--oneline"]][index])
                    if !Task.isCancelled { output = value.nonempty ?? "No changes." }
                } catch { output = error.localizedDescription }
            }
    }
}

// Keep editing in a document-modal sheet so closing the parent cannot discard local work.
struct LocalToolPresentation: ViewModifier {
    let app: Desktop
    let chat: Conversation?

    private var toolPanel: Binding<Panel?> {
        Binding(get: { app.sheet?.showsDoneButton == false ? app.sheet : nil }, set: { app.sheet = $0 })
    }

    func body(content: Content) -> some View {
        content.sheet(item: toolPanel) { panel in
            StudioDialog(app: app, chat: chat, panel: panel)
                .frame(width: panel.presentation.width, height: panel.presentation.height)
                .interactiveDismissDisabled()
        }
    }
}
