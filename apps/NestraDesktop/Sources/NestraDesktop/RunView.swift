import SwiftUI
import NestraCore

struct RunView: View {
    let app: Desktop
    let api: NestraAPIClient
    let key: String
    @State private var run: RunDetail?
    @State private var card = RunCardVisit()
    @State private var answer = ""
    @State private var notice = ""
    @State private var changes: RunChanges?
    @State private var image: NSImage?
    @State private var selectedImageName: String?
    @State private var error: String?
    @State private var refresh = 0
    @State private var loadedInitialArtifacts = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let error { Notice(error) }
            if let run {
                Text(run.goal).font(.system(size: 17, weight: .semibold)).lineLimit(3).help(run.goal).textSelection(.enabled)
                let headerTotal = card.sections.contains(.progress) ? 0 : run.milestonesTotal
                Label(taskProgress(status: run.status, done: run.milestonesDone, total: headerTotal),
                      systemImage: run.isRunning ? "waveform.path.ecg" : "list.bullet")
                    .fontWeight(.medium).foregroundStyle(Color.signal)
                if headerTotal > 0 {
                    ProgressView(value: Double(run.milestonesDone), total: Double(run.milestonesTotal)).controlSize(.small)
                }
                if run.hasLiveActivity, let activity = ActivitySummary.latest(run.liveActivity) {
                    Text(activity).lineLimit(2).textSelection(.enabled)
                }
                if !notice.isEmpty { Text(notice).foregroundStyle(Color.signal) }
                Divider()
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if CompletedOutcome.isCompletedStatus(run.status) && !run.isRunning {
                            completedOverview(run).padding(16).insetSurface()
                        } else if let reason = run.reason?.nonempty {
                            Text(humanizeRunReason(reason)).textSelection(.enabled)
                        }
                        if let question = run.openQuestion { questionView(question, run).padding(16).insetSurface() }
                        if let digest = run.validMorningDigest {
                            if !digest.blockers.isEmpty {
                                ForEach(digest.blockers, id: \.self) { blocker in
                                    Text("• " + humanizeRunReason(blocker))
                                }
                            }
                            if let next = digest.nextDecision {
                                Text(humanizeRunReason(next)).foregroundStyle(.secondary)
                            }
                        }
                        RunFacts(run: run, sections: card.sections, canReadCode: app.canReadCode)
                        Divider()
                        Label("Results & changes", systemImage: "square.stack").font(.headline)
                        if !run.evidence.images.isEmpty {
                            ScrollView(.horizontal) {
                                HStack(spacing: 8) {
                                    ForEach(run.evidence.images, id: \.self) { file in
                                        Button(file, systemImage: "photo") {
                                            loadPreviewImage(filename: file)
                                        }
                                        .buttonStyle(.link)
                                        .fontWeight(selectedImageName == file ? .semibold : .regular)
                                    }
                                }
                            }
                        }
                        if let image {
                            Image(nsImage: image)
                                .resizable()
                                .scaledToFit()
                                .frame(maxHeight: 300)
                                .clipShape(RoundedRectangle(cornerRadius: 8))
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(.quaternary))
                        }
                        if app.canReadCode {
                            Button("Inspect Git changes", systemImage: "arrow.triangle.branch") {
                                app.perform { changes = try await api.fetchRunChanges(runKey: key) }
                            }
                            if let changes {
                                if changes.available {
                                    if !changes.commits.isEmpty {
                                        VStack(alignment: .leading, spacing: 3) {
                                            ForEach(changes.commits) { commit in
                                                Text(commit.sha.prefix(8) + "  " + commit.subject).font(.callout)
                                            }
                                        }
                                    }
                                    if !changes.files.isEmpty {
                                        VStack(alignment: .leading, spacing: 3) {
                                            ForEach(changes.files) { file in
                                                Text("\(file.path)   +\(file.insertions)  −\(file.deletions)").font(.caption.monospaced())
                                            }
                                        }
                                    }
                                    if !changes.diffPreview.trimmed.isEmpty {
                                        Text(changes.diffPreview).font(.caption.monospaced()).textSelection(.enabled)
                                    }
                                    if changes.diffTruncated { Text("Preview truncated.").font(.caption).foregroundStyle(.secondary) }
                                } else {
                                    Text("No saved Git diff is available for this task.").foregroundStyle(.secondary)
                                }
                            }
                        } else {
                            Label("Code diff and file details require code-read permission on this Mac.", systemImage: "lock.fill")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                        }
                        let remaining = [RunPresentation.Section.sessions, .duration].filter { !card.sections.contains($0) }
                        DisclosureGroup(remaining.isEmpty ? "Activity log" : "Usage & activity log") {
                            VStack(alignment: .leading, spacing: 4) {
                                if card.sections.isEmpty {
                                    Text("\(run.sessionsUsed)/\(run.sessionsLimit) sessions  ·  \(Int(run.wallUsedS))/\(Int(run.wallLimitS)) s")
                                        .font(.callout).foregroundStyle(.secondary)
                                } else if !remaining.isEmpty {
                                    RunCardSections(remaining, values: RunCardValues(run)) { EmptyView() }
                                }
                                if run.journal.isEmpty {
                                    Text("No activity entries recorded yet.").font(.caption).foregroundStyle(.secondary)
                                } else {
                                    ForEach(run.journal.suffix(40)) { entry in
                                        Text(CompletedOutcome.journalLine(for: entry))
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                            .textSelection(.enabled)
                                    }
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 4)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(5)
                }
                Divider()
                actions(run)
            } else if error == nil { ProgressView() }
        }.dialogInsets().task(id: refresh) {
            while !Task.isCancelled {
                do {
                    let result = try await api.fetchRunDetail(runKey: key)
                    guard !Task.isCancelled else { return }
                    card.receive(result)
                    run = result
                    error = nil
                    if !loadedInitialArtifacts {
                        loadedInitialArtifacts = true
                        if let filename = CompletedOutcome.primaryPreviewImage(for: result) {
                            await fetchImageSilently(filename: filename)
                        }
                        if app.canReadCode && CompletedOutcome.isCompletedStatus(result.status) && changes == nil {
                            if let fetched = try? await api.fetchRunChanges(runKey: key), !Task.isCancelled {
                                changes = fetched
                            }
                        }
                    }
                    if !app.canReadCode {
                        changes = nil
                    }
                } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
                try? await Task.sleep(for: .seconds(4))
            }
        }
    }

    @ViewBuilder
    private func completedOverview(_ detail: RunDetail) -> some View {
        let outcome = CompletedOutcome.build(
            detail: detail,
            changes: changes,
            canReadCode: app.canReadCode,
            isLocalHost: app.local
        )
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(outcome.kind.badgeTitle, systemImage: outcome.kind.symbol)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.signal)
                Text("·").foregroundStyle(.secondary)
                Text(outcome.statusLabel).font(.caption).foregroundStyle(.secondary)
            }
            Text(outcome.summary).textSelection(.enabled)
            Text(outcome.previewNote).font(.callout).foregroundStyle(.secondary)
            if !outcome.limitations.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Limitations").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(outcome.limitations, id: \.self) { note in
                        Text("• \(note)").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if !outcome.deliveryLines.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Delivery").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ForEach(outcome.deliveryLines) { line in
                        HStack(spacing: 8) {
                            Text(line.title).font(.caption)
                            Text(line.status).font(.caption).foregroundStyle(.secondary)
                            if let url = line.safeURL {
                                Link(PipelinePresentation.safeURLDisplayHost(url), destination: url).font(.caption)
                            }
                        }
                    }
                }
            }
            if let deploymentNote = outcome.deploymentNote {
                Label(deploymentNote, systemImage: "hand.raised")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(12)
        .background(Color.rail, in: RoundedRectangle(cornerRadius: 10))
    }

    private func loadPreviewImage(filename: String) {
        app.perform {
            let data = try await api.fetchEvidencePNG(runKey: key, filename: filename)
            image = NSImage(data: data)
            selectedImageName = filename
        }
    }

    private func fetchImageSilently(filename: String) async {
        if let data = try? await api.fetchEvidencePNG(runKey: key, filename: filename),
           let loaded = NSImage(data: data), !Task.isCancelled {
            image = loaded
            selectedImageName = filename
        }
    }

    var disabled: Bool { !app.online || app.api !== api || error != nil || (!app.local && app.info?.scopes?.contains("decide") != true) }

    func questionView(_ question: OpenQuestion, _ detail: RunDetail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(question.prompt).font(.title3.bold()).textSelection(.enabled)
            if let comparison = detail.seamComparison {
                DisclosureGroup("Compare recommendations") {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(CompletedOutcome.comparisonRows(for: comparison)) { row in
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(row.reviewer) · \(row.option)").font(.callout.weight(.semibold))
                                Text(row.summary).font(.callout)
                                Text(row.consequence).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 4)
                }
            }
            ForEach(question.options ?? [], id: \.self) { option in
                Button(option) { answer = option }.buttonStyle(.link)
            }
            TextField("Your decision", text: $answer, axis: .vertical).modifier(DialogFieldSurface())
            Button("Send decision without resuming") {
                let value = answer.trimmed
                app.perform {
                    try await app.authorize(.sensitive, "Answer the displayed question without resuming", on: api)
                    let receipts = ReceiptBook(api, thread: "question-" + key, defaults: app.defaults)
                    let result = try await receipts.submit([question.questionId, String(question.seq), value]) { id in
                        try await api.submitDecisionAnswer(runKey: key, questionId: question.questionId,
                            answer: value, expectedStateSeq: question.seq, idempotencyKey: id, resume: false)
                    }
                    notice = result.alreadyCommitted == true ? "Decision recorded." : "Decision queued."
                    answer = ""
                    refresh += 1
                }
            }.buttonStyle(DialogButton(primary: true)).disabled(disabled || answer.trimmed.isEmpty || !detail.pendingAnswers.isEmpty)
            if !detail.pendingAnswers.isEmpty { Text("A decision is queued. Resume to continue.") }
        }
    }

    func actions(_ detail: RunDetail) -> some View {
        HStack {
            if detail.isRunning { Button("Stop", role: .destructive) { control("Stop", detail) } }
            else if detail.isExplicitlyReadyForInitialStart {
                Button("Start approved task") { control("Start", detail) }.buttonStyle(DialogButton(primary: true))
            } else if !CompletedOutcome.isCompletedStatus(detail.status) && detail.status != "ARCHIVED" {
                Button("Resume") { control("Resume", detail) }.buttonStyle(DialogButton(primary: true))
            }
            Spacer()
            if app.canReadCode, let branch = detail.branch?.nonempty {
                Text(branch).font(.caption.monospaced()).foregroundStyle(.secondary)
            }
        }.disabled(disabled)
    }

    func control(_ action: String, _ detail: RunDetail) {
        app.perform {
            try await app.authorize(.run(action.lowercased(), detail: detail), "\(action) \(detail.goal.prefix(80))", on: api)
            let current = try await api.fetchRunDetail(runKey: key)
            guard current.status == detail.status, current.isRunning == detail.isRunning,
                  current.approvedAt == detail.approvedAt, current.sessionsLimit == detail.sessionsLimit,
                  current.wallLimitS == detail.wallLimitS, current.runId == detail.runId,
                  current.sessionsUsed == detail.sessionsUsed, current.openQuestion == detail.openQuestion
            else { throw DesktopError("Task changed. Review the current state.") }
            let result: RunActionResult
            switch action {
            case "Start": result = try await api.startRun(runKey: key)
            case "Stop": result = try await api.stopRun(runKey: key)
            case "Resume": result = try await api.resumeRun(runKey: key)
            default: throw DesktopError("Unknown task action.")
            }
            notice = result.error ?? result.message ?? result.status ?? (result.ok ? "Request received." : "Request not accepted.")
            refresh += 1
            await app.refresh()
        }
    }
}

/// Keep the full milestone disclosure available even when a host only promotes usage.
struct RunFacts: View {
    let run: RunDetail
    let sections: [RunPresentation.Section]
    let canReadCode: Bool

    var body: some View {
        if !sections.isEmpty {
            RunCardSections(sections, values: RunCardValues(run)) { milestones }
                .tint(Color.signal)
        }
        if !sections.contains(.milestones) { milestones }
    }

    @ViewBuilder private var milestones: some View {
        if !run.milestones.isEmpty {
            DisclosureGroup("Milestones (\(run.milestones.count))") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(run.milestones) { item in
                        DisclosureGroup("\(item.status.replacingOccurrences(of: "_", with: " ").lowercased().capitalized)  ·  \(item.title)") {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(CompletedOutcome.milestoneLines(for: item, canReadCode: canReadCode), id: \.self) { line in
                                    Text(line).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 4)
                        }
                    }
                }
            }
        }
    }
}
