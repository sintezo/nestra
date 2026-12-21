import NestraCore
import SwiftUI

struct GitLibraryPanel: View {
    let app: Desktop
    let chat: Conversation
    let workspace: ConversationWorkspace
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button("Tool library", systemImage: "books.vertical") {
                app.sheet = .library(workspace)
            }.buttonStyle(.link)
            if let info = workspace.library {
                Text(info.configured && info.decision == "library" ? "Git · " + info.sync :
                     info.decision == "project" ? "Project only" : info.decision == "defer" ? "Deferred" : "Choose storage")
                    .foregroundStyle(.secondary)
            }
        }
    }
}

struct LibrarySetupView: View {
    let app: Desktop
    let chat: Conversation
    let workspace: ConversationWorkspace
    @State private var setup = GitLibrarySetup()
    @State private var peerNames = ""
    @State private var transport = "local"
    @State private var preview: LibraryReview?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let error { Notice(error) }
                    if let review = preview, review.approval != nil {
                        Text("Review Git setup").font(.headline)
                        Text(verbatim: review.preview ?? "").font(.body.monospaced()).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading).padding(14).insetSurface()
                    } else if workspace.library?.configured == true {
                        Text("A library is connected. Use the Nestra library commands on this Mac to review or exchange versions.")
                    } else {
                        Text("Keep reusable tools in a private Git repository. Sharing and activation require separate decisions.")
                            .foregroundStyle(.secondary)
                        HStack(spacing: 12) {
                            field("Library name", $setup.library)
                            field("This Mac", $setup.host, "garden-mac")
                            field("Other Macs", $peerNames, "studio, laptop")
                        }
                        field("Local Git repository", $setup.repo)
                        Toggle("Connect an existing dedicated bare repository", isOn: $setup.existing)
                            .toggleStyle(.switch).controlSize(.small)
                        HStack(spacing: 3) {
                            DialogTab(title: "Local only", icon: "internaldrive", selected: transport == "local") { transport = "local" }
                            DialogTab(title: "Git remote", icon: "arrow.triangle.branch", selected: transport == "remote") { transport = "remote" }
                            DialogTab(title: "Shared folder", icon: "folder", selected: transport == "folder") { transport = "folder" }
                        }
                        if transport == "remote" { field("Remote URL", $setup.remote) }
                        if transport == "folder" { field("Exchange folder", $setup.folder) }
                        Text("Use lowercase names with hyphens. Check that the chosen location is private. Setup does not send files.")
                            .font(.callout).foregroundStyle(.secondary)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }.dialogInsets()
            DialogFooter {
                if let digest = preview?.approval {
                    Button("Back") { preview = nil }
                    Spacer()
                    Button("Confirm Git setup") { submit(approval: digest) }.buttonStyle(DialogButton(primary: true))
                } else {
                    Button("Project only") { submit(decision: "project") }
                    Button("Ask later") { submit(decision: "defer") }
                    Spacer()
                    if workspace.library?.configured == true {
                        Button("Use connected library") { submit(decision: "library") }.buttonStyle(DialogButton(primary: true))
                    } else {
                        Button("Preview private library") { submit() }.buttonStyle(DialogButton(primary: true))
                            .disabled(setup.host.isEmpty || setup.repo.isEmpty ||
                                      (transport == "remote" && setup.remote.isEmpty) ||
                                      (transport == "folder" && setup.folder.isEmpty))
                    }
                }
            }
        }
    }

    private func field(_ label: String, _ text: Binding<String>, _ prompt: String = "") -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(label).fontWeight(.medium)
            TextField(label, text: text, prompt: Text(prompt)).modifier(DialogFieldSurface())
        }
    }

    private func submit(decision: String? = nil, approval: String? = nil) {
        var chosen = setup
        chosen.peers = peerNames.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        if transport != "remote" { chosen.remote = "" }
        if transport != "folder" { chosen.folder = "" }
        error = nil
        app.perform {
            do {
                guard let api = chat.api else { throw DesktopError("Reconnect to update the library.") }
                if decision != nil || approval != nil {
                    try await app.authorize(.sensitive, "Confirm tool storage for this project", on: api)
                }
                guard app.local, app.api === api, app.activeID == workspace.threadId,
                      chat.workspace?.projectUid == workspace.projectUid else { throw DesktopError("Reopen the current conversation.") }
                let response = try await api.libraryChoice(in: workspace, setup: decision == nil ? chosen : nil,
                                                           decision: decision, approval: approval)
                if response.approval != nil { preview = response }
                else { app.sheet = nil; chat.revision += 1 }
            } catch {
                self.error = "Unable to update the library. Check names, paths, and permissions on this Mac."
            }
        }
    }
}
