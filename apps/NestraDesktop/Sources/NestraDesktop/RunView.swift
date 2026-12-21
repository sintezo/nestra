import SwiftUI
import NestraCore

struct RunView: View {
    let app: Desktop
    let api: NestraAPIClient
    let key: String
    @State private var run: RunDetail?
    @State private var answer = ""
    @State private var notice = ""
    @State private var changes: RunChanges?
    @State private var image: NSImage?
    @State private var error: String?
    @State private var refresh = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let error { Notice(error) }
            if let run {
                Text(run.goal).font(.title2.bold()).lineLimit(3).textSelection(.enabled)
                Text(taskProgress(status: run.status, done: run.milestonesDone, total: run.milestonesTotal))
                    .foregroundStyle(.secondary)
                if run.milestonesTotal > 0 {
                    ProgressView(value: Double(run.milestonesDone), total: Double(run.milestonesTotal)).controlSize(.small)
                }
                if run.hasLiveActivity, let activity = ActivitySummary.latest(run.liveActivity) {
                    Text(activity).lineLimit(2).textSelection(.enabled)
                }
                if !notice.isEmpty { Text(notice).foregroundStyle(Color.accentColor) }
                Divider()
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if let reason = run.reason?.nonempty { Text(reason).textSelection(.enabled) }
                        if let question = run.openQuestion { questionView(question, run) }
                        if let digest = run.validMorningDigest {
                            Text(digest.blockers.joined(separator: "\n"))
                            if let next = digest.nextDecision { Text(next) }
                        }
                        if !run.milestones.isEmpty {
                            DisclosureGroup("Milestones (\(run.milestones.count))") {
                                ForEach(run.milestones) { item in
                                    DisclosureGroup("\(item.status)  ·  \(item.title)") {
                                        Text(pretty(item)).font(.body.monospaced()).textSelection(.enabled)
                                    }
                                }
                            }
                        }
                        Divider()
                        Text("Results & changes").font(.headline)
                        ForEach(run.evidence.images, id: \.self) { file in
                            Button(file, systemImage: "photo") {
                                app.perform { image = NSImage(data: try await api.fetchEvidencePNG(runKey: key, filename: file)) }
                            }.buttonStyle(.link)
                        }
                        if let image { Image(nsImage: image).resizable().scaledToFit() }
                        Button("Inspect Git changes", systemImage: "arrow.triangle.branch") {
                            app.perform { changes = try await api.fetchRunChanges(runKey: key) }
                        }
                        if let changes {
                            if changes.available {
                                ForEach(changes.commits) { commit in Text(commit.sha.prefix(8) + "  " + commit.subject) }
                                ForEach(changes.files) { file in Text("\(file.path)   +\(file.insertions)  −\(file.deletions)") }
                                Text(changes.diffPreview).font(.body.monospaced()).textSelection(.enabled)
                                if changes.diffTruncated { Text("Preview truncated.") }
                            } else { Text("No diff available.") }
                        }
                        DisclosureGroup("Usage & activity log") {
                            Text("\(run.sessionsUsed)/\(run.sessionsLimit) sessions  ·  \(Int(run.wallUsedS))/\(Int(run.wallLimitS)) s")
                            Text(pretty(run.journal)).font(.body.monospaced()).textSelection(.enabled)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(5)
                }
                actions(run)
            } else if error == nil { ProgressView() }
        }.padding(20).frame(width: 710, height: 565).task(id: refresh) {
            while !Task.isCancelled {
                do {
                    let result = try await api.fetchRunDetail(runKey: key)
                    guard !Task.isCancelled else { return }
                    run = result
                    error = nil
                } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
                try? await Task.sleep(for: .seconds(4))
            }
        }
    }

    var disabled: Bool { !app.online || app.api !== api || error != nil || (!app.local && app.info?.scopes?.contains("decide") != true) }

    func questionView(_ question: OpenQuestion, _ detail: RunDetail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(question.prompt).font(.title3.bold()).textSelection(.enabled)
            if let comparison = detail.seamComparison {
                DisclosureGroup("Compare recommendations") { Text(pretty(comparison)).textSelection(.enabled) }
            }
            ForEach(question.options ?? [], id: \.self) { option in
                Button(option) { answer = option }.buttonStyle(.link)
            }
            TextField("Your decision", text: $answer, axis: .vertical).textFieldStyle(.roundedBorder)
            Button("Send decision without resuming") {
                let value = answer.trimmed
                app.perform {
                    try await app.authorize("Answer the displayed question without resuming", on: api)
                    let receipts = ReceiptBook(api, thread: "question-" + key, defaults: app.defaults)
                    let id = receipts.requestID([question.questionId, String(question.seq), value])
                    let result = try await api.submitDecisionAnswer(runKey: key, questionId: question.questionId,
                        answer: value, expectedStateSeq: question.seq, idempotencyKey: id, resume: false)
                    notice = result.alreadyCommitted == true ? "Decision recorded." : "Decision queued."
                    answer = ""
                    refresh += 1
                }
            }.disabled(disabled || answer.trimmed.isEmpty || !detail.pendingAnswers.isEmpty)
            if !detail.pendingAnswers.isEmpty { Text("A decision is queued. Resume to continue.") }
        }
    }

    func actions(_ detail: RunDetail) -> some View {
        HStack {
            if detail.isRunning { Button("Stop", role: .destructive) { control("Stop", detail) } }
            else if detail.isExplicitlyReadyForInitialStart {
                Button("Start approved task") { control("Start", detail) }.buttonStyle(InkButton())
            } else if !["DONE","COMPLETED","ARCHIVED"].contains(detail.status) {
                Button("Resume") { control("Resume", detail) }
            }
            Spacer()
            Text(detail.branch ?? "").font(.caption.monospaced()).foregroundStyle(.secondary)
        }.disabled(disabled)
    }

    func control(_ action: String, _ detail: RunDetail) {
        app.perform {
            try await app.authorize("\(action) \(detail.goal.prefix(80))", on: api)
            let current = try await api.fetchRunDetail(runKey: key)
            guard current.status == detail.status, current.isRunning == detail.isRunning,
                  current.sessionsUsed == detail.sessionsUsed, current.openQuestion == detail.openQuestion
            else { throw DesktopError("Task changed. Review the current state.") }
            let result: RunActionResult
            switch action {
            case "Start": result = try await api.startRun(runKey: key)
            case "Stop": result = try await api.stopRun(runKey: key)
            default: result = try await api.resumeRun(runKey: key)
            }
            notice = result.error ?? result.message ?? result.status ?? (result.ok ? "Request received." : "Request not accepted.")
            refresh += 1
            await app.refresh()
        }
    }
}
