import SwiftUI
import NestraCore

#if !NESTRA_SANDBOX
enum Bootstrap {
    static func launch(port: Int) throws {
        guard (1...65535).contains(port),
              let script = Bundle.main.url(forResource: "bootstrap", withExtension: "sh")
        else { throw DesktopError("Build the .app to start a bundled host, or start nestra ui separately.") }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = [script.path, String(port)]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
    }
}

#endif

struct HostsView: View {
    @Bindable var app: Desktop
    @State var port = "8787"
    @State var uri = ""
    @State var removing: PairedNodeConfig?
    var pairing: PairingPayload? { try? PairingURIParser.parse(uri, allowHTTPLoopback: false) }
    var body: some View {
        Form {
            Section("This Mac") {
                HStack {
                    TextField("Loopback port", text: $port)
                    Button("Connect") { connect() }
                    #if !NESTRA_SANDBOX
                    Button("Start local host") {
                        app.perform {
                            try Bootstrap.launch(port: Int(port) ?? 0)
                            try await Task.sleep(for: .seconds(1))
                            connect()
                        }
                    }.disabled(app.local && app.online && Int(port) == app.port)
                    #endif
                }
                #if NESTRA_SANDBOX
                Text("This Mac connects directly to the local Nestra host. No pairing is needed.").foregroundStyle(.secondary)
                if app.local && !app.online {
                    Text("Start the installed host in Terminal with nestra ui, then click Connect.").textSelection(.enabled)
                }
                #else
                Text("The bundled host listens on 127.0.0.1 and continues running after the window closes.").foregroundStyle(.secondary)
                #endif
                if let info = app.info { Text("Connected · \(info.version ?? "") · \(info.role ?? "") · \(info.scopes?.joined(separator: ", ") ?? "")") }
            }
            Section("Paired Macs") {
                if app.hosts.isEmpty { Text("No paired Macs").foregroundStyle(.secondary) }
                ForEach(app.hosts) { host in
                    HStack {
                        VStack(alignment: .leading) {
                            Text(host.displayName).bold()
                            Text(host.origin).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Connect") { app.switchHost(host.id) }
                        Button("Forget…") { removing = host }
                    }
                }
            }
            Section("Add a Mac") {
                SecureField("Single-use nestra://pair link", text: $uri)
                if let payload = pairing {
                    Text(payload.origin + " · " + payload.scopes.joined(separator: ", ")).textSelection(.enabled)
                    Button("Pair with this host") { app.perform { try await app.pair(payload) } }
                } else if !uri.isEmpty { Notice("Use a valid, unexpired HTTPS pairing link from your host.") }
            }
        }.formStyle(.grouped).frame(width: 625, height: 480).onAppear { port = String(app.port) }
            .confirmationDialog("Remove this host and its Keychain token?", isPresented: Binding(
                get: { removing != nil }, set: { if !$0 { removing = nil } }), presenting: removing) { host in
                    Button("Forget \(host.displayName)", role: .destructive) { app.perform { try app.forget(host) } }
                }
    }
    func connect() {
        guard let value = Int(port), (1...65535).contains(value) else { app.issue = "Choose a port from 1 through 65535."; return }
        app.port = value
        app.switchHost("")
    }
}

struct SetupView: View {
    let app: Desktop
    @State var mode = ProjectSetupMode.create
    @State var browse: ProjectSetupBrowseResponse?
    @State var path = ""
    @State var name = ""
    @State var preview: ProjectSetupPreview?
    @State var applied: RegisteredProject?
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let applied {
                Text("\(applied.label) is registered.").font(.title2)
                Button("New conversation") { app.perform { try await app.newThread(applied.id) } }
            } else if let preview {
                Text("Confirm project setup").font(.title2)
                Text(preview.folder).font(.headline).textSelection(.enabled)
                Text("\(preview.label)  ·  \(preview.projectId)  ·  Git \(preview.gitState.rawValue)")
                if preview.alreadyRegistered { Text("This project is already registered.") }
                if preview.gitState.createsEmptyInitialCommit { Text("Create an empty initial Git commit.") }
                if preview.gitState.leavesExistingFilesOutsideGit { Notice("Existing files will stay untracked.") }
                HStack {
                    Button("Back") { self.preview = nil }
                    Button("Register & open conversation") {
                        app.perform {
                            guard let api = app.api else { throw DesktopError("Reconnect to your host.") }
                            try await app.authorize("Register \(preview.folder)", on: api)
                            let result = try await api.applyProjectSetup(ticket: preview.ticket)
                            applied = result.project
                            await app.refresh()
                            try await app.newThread(result.project.id)
                        }
                    }.buttonStyle(InkButton())
                }
            } else {
                Picker("Project", selection: $mode) {
                    Text("Create new").tag(ProjectSetupMode.create)
                    Text("Register existing").tag(ProjectSetupMode.existing)
                }.pickerStyle(.segmented)
                HStack {
                    Button("Up", systemImage: "chevron.backward") {
                        path = path.split(separator: "/").dropLast().joined(separator: "/")
                    }.disabled(path.isEmpty)
                    Text(path.isEmpty ? "Shared workspaces" : path).lineLimit(2)
                }
                if let browse, browse.folder == path {
                    List(browse.folders) { folder in
                        Button(folder.name, systemImage: "folder") { path = folder.folder }.buttonStyle(.plain)
                    }
                    if browse.truncated { Text("Showing the first 250 folders.") }
                    if mode == .create { TextField("Project name", text: $name).textFieldStyle(.roundedBorder) }
                    Button("Preview changes") {
                        app.perform {
                            preview = try await app.api?.previewProjectSetup(mode: mode, folder: path, name: mode == .create ? name.trimmed : "")
                        }
                    }.buttonStyle(InkButton()).disabled(mode == .create ? (!browse.canCreate || name.trimmed.isEmpty) : !browse.canSelect)
                } else { ProgressView() }
            }
        }.padding(24).frame(width: 610, height: 440)
            .task(id: path) {
                do {
                    let result = try await app.api?.browseProjectFolders(folder: path)
                    if !Task.isCancelled { browse = result }
                } catch { if !Task.isCancelled { app.issue = error.localizedDescription } }
            }
    }
}
