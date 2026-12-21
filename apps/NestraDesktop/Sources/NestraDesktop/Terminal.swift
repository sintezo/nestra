import SwiftUI

/// macOS script supplies a controlling PTY to the interactive shell. Never
/// write a transcript to disk or interpret terminal control sequences as UI.
@MainActor @Observable
final class Shell {
    #if NESTRA_DIRECT && !NESTRA_SANDBOX
    weak var owner: DirectUpdates?
    #endif
    private var process: Process?
    private var input: Pipe?
    private var output: Pipe?
    private var session = UUID()
    private var bytes = Data()
    var transcript = ""
    var running = false

    func launch(_ root: URL) throws {
        stop()
        let child = Process(), writer = Pipe(), reader = Pipe()
        child.currentDirectoryURL = root
        child.executableURL = URL(fileURLWithPath: "/usr/bin/script")
        child.arguments = ["-q", "/dev/null", "/bin/zsh", "-f", "-i"]
        child.environment = ProcessInfo.processInfo.environment.merging(["TERM": "dumb", "PS1": "%1~ % ", "HISTFILE": "/dev/null"]) { _, rhs in rhs }
        child.standardInput = writer
        child.standardOutput = reader
        child.standardError = reader
        let current = session
        reader.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            Task { @MainActor in
                guard let self, self.session == current else { return }
                self.bytes.append(data)
                self.bytes = self.bytes.suffix(180_000)
                self.transcript = String(decoding: self.bytes, as: UTF8.self)
                    .replacingOccurrences(of: "\r", with: "")
                    .replacingOccurrences(of: #"\x1B\[[0-?]*[ -/]*[@-~]"#, with: "", options: .regularExpression)
            }
        }
        #if NESTRA_DIRECT && !NESTRA_SANDBOX
        let tracker = owner
        #endif
        child.terminationHandler = { [weak self] _ in
            Task { @MainActor in
                #if NESTRA_DIRECT && !NESTRA_SANDBOX
                tracker?.sessions.remove(current)
                #endif
                if self?.session == current { self?.running = false }
            }
        }
        try child.run()
        #if NESTRA_DIRECT && !NESTRA_SANDBOX
        tracker?.sessions.insert(current)
        #endif
        process = child
        input = writer
        output = reader
        running = true
        bytes = Data()
        transcript = ""
    }

    func write(_ text: String) throws { try input?.fileHandleForWriting.write(contentsOf: Data(text.utf8)) }

    func stop() {
        session = UUID()
        output?.fileHandleForReading.readabilityHandler = nil
        try? input?.fileHandleForWriting.close()
        if process?.isRunning == true { process?.terminate() }
        process = nil
        output = nil
        input = nil
        running = false
    }
}

struct TerminalView: View {
    let app: Desktop
    let shell: Shell
    let root: URL
    @State private var command = ""
    @State private var error = ""

    var body: some View {
        VStack {
            HStack {
                Text("Local zsh · Commands run with your Mac account’s permissions.").foregroundStyle(.secondary)
                Spacer()
                if shell.running {
                    Button("Interrupt") { send("\u{03}") }
                    Button("End session") { shell.stop() }
                } else {
                    Button("Start shell") {
                        app.perform {
                            guard app.local else { throw CancellationError() }
                            try await app.authorization.authorize(.sensitive, reason: "Start a shell in \(root.lastPathComponent)")
                            #if !NESTRA_SANDBOX
                            guard case .tools = app.sheet else { throw CancellationError() }
                            #endif
                            guard app.local, let project = app.project,
                                  try Repository.local(project).root == root else { throw CancellationError() }
                            try shell.launch(root)
                            error = ""
                        }
                    }
                }
            }
            if !error.isEmpty { Notice(error) }
            ScrollViewReader { reader in
                ScrollView {
                    Text(shell.transcript).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    Color.clear.frame(height: 1).id("end")
                }.onChange(of: shell.transcript) { _, _ in reader.scrollTo("end") }
            }.font(.system(.body, design: .monospaced)).foregroundStyle(.white).padding(10)
                .background(Color(white: 0.1), in: RoundedRectangle(cornerRadius: 8))
            TextField("Enter a command", text: $command).modifier(DialogFieldSurface())
                .font(.body.monospaced()).disabled(!shell.running).onSubmit { send(command + "\n"); command = "" }
        }
    }

    func send(_ text: String) {
        do { try shell.write(text) } catch { self.error = error.localizedDescription }
    }
}
