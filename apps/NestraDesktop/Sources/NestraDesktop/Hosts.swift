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
    let app: Desktop
    @State private var port = ""
    @State private var uri = ""
    @State private var removing: PairedNodeConfig?
    @State private var adding = false
    private var pairing: PairingPayload? { try? PairingURIParser.parse(uri, allowHTTPLoopback: false) }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let host = removing {
                Label("Forget \(host.displayName)?", systemImage: "exclamationmark.triangle")
                    .font(.headline).foregroundStyle(.orange)
                Text(host.origin).textSelection(.enabled)
                Text("This removes the Keychain token, saved drafts and offline history for this Mac. To revoke access, remove this device on the host.")
                HStack {
                    Button("Cancel") { removing = nil }
                    Button("Forget Mac", role: .destructive) {
                        app.perform { try await app.forget(host); removing = nil }
                    }
                }
            } else if adding {
                Button("All Macs", systemImage: "chevron.left") { adding = false; uri = "" }
                    .buttonStyle(.plain).foregroundStyle(Color.signal)
                Text("Pair another Mac").font(.system(size: 17, weight: .semibold))
                Text("Paste a single-use pairing link from the other Mac. Check the address and permissions before pairing.").foregroundStyle(.secondary)
                SecureField("nestra://pair…", text: $uri).textFieldStyle(.plain)
                    .modifier(DialogFieldSurface()).accessibilityLabel("Single-use pairing link")
                if let payload = pairing {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(payload.origin).fontWeight(.medium)
                            Text(payload.scopes.joined(separator: ", ")).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    }
                    HStack { Spacer(); Button("Pair with this Mac") { app.perform { try await app.pair(payload) } }.buttonStyle(DialogButton(primary: true)) }
                } else if !uri.isEmpty { Notice("Use a valid, unexpired HTTPS pairing link from your host.") }
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        VStack(alignment: .leading, spacing: 12) {
                            HStack(spacing: 12) {
                                Image(systemName: "desktopcomputer").font(.title2).foregroundStyle(Color.signal)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text("This Mac").fontWeight(.semibold)
                                    Text("No pairing needed").font(.callout).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if app.local && app.online {
                                    Label("Connected", systemImage: "checkmark.circle.fill")
                                        .foregroundStyle(Color.studio(0x08745F, 0x67D6B0))
                                } else {
                                    Button("Connect") { connect() }.buttonStyle(DialogButton(primary: true))
                                }
                            }
                            if app.local && !app.online {
                                Text("Start the host with nestra ui in Terminal, then connect.").textSelection(.enabled)
                            }
                            Divider()
                            DisclosureGroup("Local connection settings") {
                                HStack {
                                    Text("127.0.0.1").monospacedDigit()
                                    Text(":").foregroundStyle(.secondary)
                                    TextField("Port", text: $port).modifier(DialogFieldSurface()).frame(width: 78)
                                    Spacer()
                                    #if !NESTRA_SANDBOX
                                    Button("Start local host") {
                                        app.perform {
                                            try Bootstrap.launch(port: Int(port) ?? 0)
                                            try await Task.sleep(for: .seconds(1))
                                            connect()
                                        }
                                    }.disabled(app.local && app.online && Int(port) == app.port)
                                    #endif
                                    Button(app.local && app.online && Int(port) == app.port ? "Reconnect" : "Connect") { connect() }.buttonStyle(DialogButton(primary: true))
                                }.padding(.top, 8)
                            }
                        }.padding(16).insetSurface()
                        HStack {
                            Text("Paired Macs").fontWeight(.semibold)
                            Spacer()
                            Button("Pair a Mac", systemImage: "plus") { adding = true }.buttonStyle(DialogButton(primary: true))
                        }
                        if app.hosts.isEmpty {
                            Text("Pair another Mac to access its projects here.").foregroundStyle(.secondary)
                        }
                        ForEach(app.hosts) { host in
                            HStack(spacing: 10) {
                                Image(systemName: "laptopcomputer").font(.title3).foregroundStyle(Color.signal)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(host.displayName).fontWeight(.medium)
                                    Text(host.origin).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                                }
                                Spacer()
                                Button(app.selected == host.id && app.online ? "Reconnect" : "Connect") { app.switchHost(host.id) }
                                Button("Forget…", role: .destructive) { removing = host }
                            }
                        }
                        AuthorizationSettings(app.authorization, polish: SharedFoldersPresentation.preferPolish(threadLanguage: nil))
                            .padding(16).insetSurface().disabled(app.busy)
                        if let info = app.info {
                            DisclosureGroup("Version and permissions · " + app.name) {
                                Text([info.version, info.role, info.scopes?.joined(separator: ", ")].compactMap { $0 }.joined(separator: " · "))
                                    .font(.callout).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6)
                            }.foregroundStyle(.secondary)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }.dialogInsets().onAppear { port = String(app.port) }
    }

    private func connect() {
        guard let value = Int(port), (1...65535).contains(value) else { app.issue = "Choose a port from 1 through 65535."; return }
        app.port = value
        app.switchHost("")
    }
}

struct SetupView: View {
    let app: Desktop
    @State private var mode = ProjectSetupMode.create
    @State private var browse: ProjectSetupBrowseResponse?
    @State private var path = ""
    @State private var name = ""
    @State private var preview: ProjectSetupPreview?
    @State private var applied: RegisteredProject?
    @State private var failed = false
    @State private var retry = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let applied {
                VStack(spacing: 16) {
                    Image(systemName: "checkmark.circle.fill").font(.largeTitle).foregroundStyle(Color.signal)
                    Text("\(applied.label) is registered.").font(.headline)
                    Button("New conversation") { app.perform { try await app.newThread(applied.id) } }
                        .buttonStyle(DialogButton(primary: true))
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let preview {
                confirm(preview)
            } else {
                location
                DialogFooter {
                    Text(path.isEmpty ? "Choose a workspace to continue." :
                         mode == .create ? "Create inside the selected folder." : "Use the selected folder.")
                        .font(.callout).foregroundStyle(.secondary)
                    Spacer()
                    Button("Preview changes") {
                        app.perform {
                            guard let api = app.api else { throw DesktopError("Reconnect to your host.") }
                            preview = try await api.previewProjectSetup(mode: mode, folder: path, name: mode == .create ? name.trimmed : "")
                        }
                    }.buttonStyle(DialogButton(primary: true))
                        .disabled(!canPreview)
                }
            }
        }.task(id: [path, String(retry)]) {
            failed = false
            browse = nil
            do {
                guard let api = app.api else { throw DesktopError("Reconnect to browse folders.") }
                let result = try await api.browseProjectFolders(folder: path)
                guard !Task.isCancelled else { return }
                guard result.folder == path else { throw DesktopError("The folder changed. Reload this location.") }
                browse = result
            } catch {
                if !Task.isCancelled { failed = true; app.issue = error.localizedDescription }
            }
        }
    }

    private var canPreview: Bool {
        guard let browse, browse.folder == path, app.online else { return false }
        return mode == .create ? browse.canCreate && !name.trimmed.isEmpty : browse.canSelect
    }

    private var location: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 4) {
                DialogTab(title: "Create new", icon: "plus", selected: mode == .create) { mode = .create }
                DialogTab(title: "Use existing", icon: "folder", selected: mode == .existing) { mode = .existing }
            }
            if mode == .create {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Project name").fontWeight(.medium)
                    TextField("Name your project", text: $name).modifier(DialogFieldSurface())
                }
            }
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 8) {
                    Button("Up one level", systemImage: "arrow.up") {
                        path = path.split(separator: "/").dropLast().joined(separator: "/")
                    }.labelStyle(.iconOnly).buttonStyle(.plain).disabled(path.isEmpty).help("Up one level")
                    Text(path.isEmpty ? "Shared workspaces" : path).lineLimit(1).truncationMode(.middle)
                        .fontWeight(.medium).help(path)
                    Spacer()
                    if browse?.truncated == true { Text("First 250 folders").font(.caption) }
                }.padding(.horizontal, 15).frame(height: 39).background(.primary.opacity(0.035))
                Divider()
                if let browse, browse.folder == path {
                    if browse.folders.isEmpty {
                        Text("No subfolders here").foregroundStyle(.secondary).frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        ScrollView {
                            LazyVStack(spacing: 1) {
                                ForEach(browse.folders) { folder in
                                    Button { path = folder.folder } label: {
                                        HStack(spacing: 10) {
                                            Image(systemName: "folder.fill").foregroundStyle(Color.signal)
                                            Text(folder.name).lineLimit(1).truncationMode(.middle)
                                            Spacer()
                                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.secondary)
                                        }.padding(.horizontal, 10).frame(height: 36).modifier(DialogRow())
                                    }.buttonStyle(.plain).help(folder.name)
                                }
                            }.padding(5)
                        }.id(path)
                    }
                } else if failed {
                    Button("Retry") { app.issue = nil; retry += 1 }.frame(maxWidth: .infinity, maxHeight: .infinity)
                } else { ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity) }
            }.clipShape(RoundedRectangle(cornerRadius: 11)).insetSurface()
        }.dialogInsets()
    }

    @ViewBuilder private func confirm(_ preview: ProjectSetupPreview) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text("Review changes").font(.system(size: 17, weight: .semibold))
                VStack(alignment: .leading, spacing: 12) {
                    Label(preview.label, systemImage: "folder.fill").fontWeight(.medium).foregroundStyle(Color.signal)
                    Text(preview.folder).font(.body.monospaced()).textSelection(.enabled)
                    Divider()
                    Text("Project ID  ·  " + preview.projectId)
                    Text("Git  ·  " + preview.gitState.rawValue.capitalized)
                }.padding(16).insetSurface()
                if preview.alreadyRegistered { Text("This project is already registered.") }
                if preview.gitState.createsEmptyInitialCommit { Text("Create an empty initial Git commit.") }
                if preview.gitState.leavesExistingFilesOutsideGit { Notice("Existing files will stay untracked.") }
            }.frame(maxWidth: .infinity, alignment: .leading)
        }.dialogInsets()
        DialogFooter {
            Button("Back") { self.preview = nil }
            Spacer()
            Button("Register & open conversation") {
                app.perform {
                    guard let api = app.api else { throw DesktopError("Reconnect to your host.") }
                    try await app.authorize(.sensitive, "Register \(preview.folder)", on: api)
                    let result = try await api.applyProjectSetup(ticket: preview.ticket)
                    applied = result.project
                    await app.refresh()
                    try await app.newThread(result.project.id)
                }
            }.buttonStyle(DialogButton(primary: true))
        }
    }
}
