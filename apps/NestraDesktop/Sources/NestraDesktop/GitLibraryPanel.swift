import NestraCore
import SwiftUI

struct GitLibraryPanel: View {
    let app: Desktop
    let chat: Conversation
    let workspace: ConversationWorkspace
    @State private var show = false
    @State private var setup = GitLibrarySetup()
    @State private var peerNames = ""
    @State private var transport = "local"
    @State private var preview: LibraryReview?
    @State private var error: String?
    @State private var pending = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button("Tool library", systemImage: "books.vertical") {
                preview = nil
                show = true
            }.buttonStyle(.link)
            if let info = workspace.library {
                Text(info.configured && info.decision == "library" ? "Git · " + info.sync :
                     info.decision == "project" ? "Project only" : info.decision == "defer" ? "Deferred" : "Choose storage")
                    .foregroundStyle(.secondary)
            }
        }
        .sheet(isPresented: $show) {
            VStack(alignment: .leading, spacing: 14) {
                Text("Tools for future projects").font(.title2.bold())
                Text("Keep project data here. Only reviewed, reusable tools belong in Git. Sharing and activation require separate decisions.")
                if let error { Notice(error) }
                if let review = preview, let digest = review.approval {
                    ScrollView { Text(review.preview ?? "").font(.body.monospaced()).textSelection(.enabled) }
                    HStack {
                        Button("Back") { preview = nil }
                        Spacer()
                        Button("Confirm Git setup") { submit(approval: digest) }.buttonStyle(InkButton())
                    }
                } else {
                    if workspace.library?.configured == true {
                        Text("A library is connected. Use the Nestra library commands on this Mac to review or exchange versions.")
                        Button("Use connected library") { submit(decision: "library") }
                    } else {
                        Form {
                            TextField("Library name", text: $setup.library)
                            TextField("This Mac", text: $setup.host, prompt: Text("garden-mac"))
                            TextField("Other Macs", text: $peerNames, prompt: Text("studio, laptop"))
                            TextField("Local Git repository", text: $setup.repo)
                            Toggle("Connect an existing dedicated bare repository", isOn: $setup.existing)
                            Picker("Sync", selection: $transport) {
                                Text("Local only").tag("local")
                                Text("Git remote").tag("remote")
                                Text("Shared folder").tag("folder")
                            }
                            if transport == "remote" { TextField("Remote URL", text: $setup.remote) }
                            if transport == "folder" { TextField("Exchange folder", text: $setup.folder) }
                            Text("Use lowercase names with hyphens. Check that the chosen location is private. Setup does not send files.")
                                .foregroundStyle(.secondary)
                        }
                        Button("Preview private library") { submit() }
                            .disabled(setup.host.isEmpty || setup.repo.isEmpty ||
                                      (transport == "remote" && setup.remote.isEmpty) ||
                                      (transport == "folder" && setup.folder.isEmpty))
                    }
                    Divider()
                    HStack {
                        Button("Keep in this project") { submit(decision: "project") }
                        Button("Ask later") { submit(decision: "defer") }
                        Spacer()
                        Button("Cancel") { show = false }.keyboardShortcut(.cancelAction)
                    }
                }
            }.disabled(pending).padding(24).frame(width: 580).frame(minHeight: 340, maxHeight: 620)
        }
    }

    private func submit(decision: String? = nil, approval: String? = nil) {
        guard !pending else { return }
        var chosen = setup
        chosen.peers = peerNames.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        if transport != "remote" { chosen.remote = "" }
        if transport != "folder" { chosen.folder = "" }
        pending = true
        error = nil
        Task {
            defer { pending = false }
            do {
                guard let api = chat.api else { throw DesktopError("Reconnect to update the library.") }
                if decision != nil || approval != nil {
                    try await app.authorize("Confirm tool storage for this project", on: api)
                }
                guard app.local, app.api === api, app.activeID == workspace.threadId,
                      chat.workspace?.projectUid == workspace.projectUid else { throw DesktopError("Reopen the current conversation.") }
                let response = try await api.libraryChoice(in: workspace, setup: decision == nil ? chosen : nil,
                                                           decision: decision, approval: approval)
                if response.approval != nil { preview = response }
                else { show = false; chat.revision += 1 }
            } catch {
                self.error = "Unable to update the library. Check names, paths, and permissions on this Mac."
            }
        }
    }
}
