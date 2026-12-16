import NestraCore
import SwiftUI

struct ProjectDetailView: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem

    @State private var detail: RunDetail?
    @State private var changes: RunChanges?
    @State private var livingEyesImages: [(name: String, image: UIImage)] = []
    @State private var zoomedImage: UIImage?
    @State private var sseEvents: [SSEEvent] = []
    @State private var lastCursor: String?
    @State private var sseConnected = false
    @State private var actionError: String?
    @State private var isMutating = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                headerCard
                if let digest = detail?.validMorningDigest {
                    morningDigestCard(digest)
                }
                controlsCard
                if !livingEyesImages.isEmpty {
                    livingEyesCard
                }
                milestonesCard
                if let changes, changes.available {
                    changesCard(changes)
                }
                liveStreamCard
            }
            .padding()
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle(item.run.runId)
        .navigationBarTitleDisplayMode(.inline)
        .task {
            await loadAll()
            await listenSSE()
        }
        .refreshable {
            await loadAll()
        }
        .sheet(isPresented: Binding(get: { zoomedImage != nil }, set: { if !$0 { zoomedImage = nil } })) {
            if let zoomedImage {
                ZoomableImageSheet(image: zoomedImage)
            }
        }
    }

    private var headerCard: some View {
        let st = detail?.status ?? item.run.status
        let done = detail?.milestonesDone ?? item.run.milestonesDone
        let total = detail?.milestonesTotal ?? item.run.milestonesTotal
        let progress = total > 0 ? Double(done) / Double(total) : 0

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                StatusPill(status: st)
                Spacer()
                Label(item.node.displayName, systemImage: "desktopcomputer")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }
            Text(detail?.goal ?? item.run.goal)
                .font(.body)
                .foregroundStyle(NestraTheme.slate)
            ProgressView(value: progress)
                .tint(NestraTheme.teal)
            HStack {
                Text("\(done) of \(total) steps complete")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                if sseConnected {
                    Label("Live SSE", systemImage: "dot.radiowaves.left.and.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(NestraTheme.teal)
                }
            }
            if let reason = detail?.reason, !reason.isEmpty {
                Text(reason)
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.amber)
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private func morningDigestCard(_ digest: MorningDigest) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("Morning Digest", systemImage: "sun.horizon.fill")
                    .font(.headline)
                    .foregroundStyle(NestraTheme.slate)
                Spacer()
                if let st = digest.status {
                    StatusPill(status: st)
                }
            }
            if let next = digest.nextDecision, !next.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Next Decision")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    Text(next)
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.slate)
                }
            }
            if !digest.blockers.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Blockers")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.amber)
                    ForEach(Array(digest.blockers.prefix(4).enumerated()), id: \.offset) { _, blocker in
                        HStack(alignment: .top, spacing: 6) {
                            Text("•")
                                .foregroundStyle(NestraTheme.amber)
                            Text(digest.milestone.map { "\($0) — \(blocker)" } ?? blocker)
                                .font(.caption)
                                .foregroundStyle(NestraTheme.slate)
                        }
                    }
                }
            }
            if digest.observationsCaptured > 0 {
                Divider()
                HStack(spacing: 6) {
                    Image(systemName: "lightbulb")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)
                    Text("Idea Hive: \(digest.observationsCaptured) observation\(digest.observationsCaptured == 1 ? "" : "s") captured during this run")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)
                }
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private var controlsCard: some View {
        let isRunning = detail?.isRunning ?? item.run.isRunning
        let canDecide = item.node.hasScope("decide")

        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                if isRunning {
                    Button {
                        Task { await runAction("stop") }
                    } label: {
                        Label("Stop", systemImage: "stop.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NestraTheme.crimson)
                    .disabled(!canDecide || isMutating)
                } else {
                    Button {
                        Task { await runAction((detail?.sessionsUsed ?? 0) > 0 ? "resume" : "start") }
                    } label: {
                        Label((detail?.sessionsUsed ?? 0) > 0 ? "Resume" : "Start", systemImage: "play.fill")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NestraTheme.teal)
                    .disabled(!canDecide || isMutating || (detail?.status == "COMPLETED"))
                }
            }
            if !canDecide {
                Text("This device does not have the `decide` scope on \(item.node.displayName).")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }
            if let actionError {
                Text(actionError)
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.crimson)
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private var livingEyesCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Living Eyes")
                .font(.headline)
                .foregroundStyle(NestraTheme.slate)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 12) {
                    ForEach(livingEyesImages, id: \.name) { entry in
                        Button {
                            zoomedImage = entry.image
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Image(uiImage: entry.image)
                                    .resizable()
                                    .scaledToFill()
                                    .frame(width: 220, height: 140)
                                    .clipShape(RoundedRectangle(cornerRadius: 12))
                                Text(entry.name)
                                    .font(.caption2)
                                    .foregroundStyle(NestraTheme.muted)
                                    .lineLimit(1)
                            }
                        }
                    }
                }
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private var milestonesCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Steps")
                .font(.headline)
                .foregroundStyle(NestraTheme.slate)
            ForEach(detail?.milestones ?? []) { ms in
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: ms.status == "DONE" ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(ms.status == "DONE" ? NestraTheme.teal : NestraTheme.muted)
                        .padding(.top, 2)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(ms.id) · \(ms.title)")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(NestraTheme.slate)
                        if !ms.lastError.isEmpty && ms.status != "DONE" {
                            Text(ms.lastError)
                                .font(.caption)
                                .foregroundStyle(NestraTheme.crimson)
                                .lineLimit(3)
                        }
                    }
                }
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private func changesCard(_ ch: RunChanges) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("What Changed")
                    .font(.headline)
                    .foregroundStyle(NestraTheme.slate)
                Spacer()
                Text("+\(ch.totalInsertions) / -\(ch.totalDeletions)")
                    .font(.caption.monospaced().weight(.semibold))
                    .foregroundStyle(NestraTheme.teal)
            }
            ForEach(ch.files.prefix(12)) { f in
                HStack {
                    Text(f.path)
                        .font(.caption.monospaced())
                        .lineLimit(1)
                    Spacer()
                    Text("+\(f.insertions) -\(f.deletions)")
                        .font(.caption2.monospaced())
                        .foregroundStyle(NestraTheme.muted)
                }
            }
            if !ch.diffPreview.isEmpty {
                ScrollView(.horizontal, showsIndicators: true) {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(Array(ch.diffPreview.split(separator: "\n", omittingEmptySubsequences: false).prefix(120).enumerated()), id: \.offset) { _, line in
                            let s = String(line)
                            Text(s)
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(diffLineColor(s))
                        }
                    }
                    .padding(10)
                }
                .background(Color.black.opacity(0.04), in: RoundedRectangle(cornerRadius: 10))
            }
            if ch.diffTruncated {
                Text("Diff preview truncated for mobile transfer.")
                    .font(.caption2)
                    .foregroundStyle(NestraTheme.amber)
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private var liveStreamCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Recent Timeline")
                .font(.headline)
                .foregroundStyle(NestraTheme.slate)
            ForEach(Array((detail?.journal.suffix(12) ?? []).reversed())) { entry in
                HStack(alignment: .top, spacing: 8) {
                    Text(entry.event ?? "EVENT")
                        .font(.caption2.monospaced().weight(.semibold))
                        .foregroundStyle(NestraTheme.teal)
                        .frame(width: 95, alignment: .leading)
                    Text(entry.note ?? "")
                        .font(.caption)
                        .foregroundStyle(NestraTheme.slate)
                        .lineLimit(2)
                }
            }
            if !sseEvents.isEmpty {
                Divider()
                Text("Live SSE stream (\(sseEvents.count) event(s))")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
            }
        }
        .padding()
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 16))
    }

    private func diffLineColor(_ line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return NestraTheme.teal }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return NestraTheme.crimson }
        if line.hasPrefix("@@") { return NestraTheme.amber }
        return NestraTheme.slate
    }

    private func loadAll() async {
        do {
            let api = try coordinator.client(for: item.node)
            async let dTask = api.fetchRunDetail(runKey: item.run.runKey)
            async let cTask = api.fetchRunChanges(runKey: item.run.runKey)
            let (d, c) = try await (dTask, cTask)
            detail = d
            changes = c

            var loaded: [(String, UIImage)] = []
            for imgName in d.evidence.images.prefix(4) {
                if let png = try? await api.fetchEvidencePNG(runKey: item.run.runKey, filename: imgName),
                   let uiImg = UIImage(data: png) {
                    loaded.append((imgName, uiImg))
                }
            }
            livingEyesImages = loaded
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func listenSSE() async {
        guard let api = try? coordinator.client(for: item.node) else { return }
        while !Task.isCancelled {
            do {
                sseConnected = true
                for try await ev in api.streamEvents(runKey: item.run.runKey, lastEventId: lastCursor) {
                    if let eid = ev.id { lastCursor = eid }
                    sseEvents.append(ev)
                    if sseEvents.count > 50 { sseEvents.removeFirst() }
                    if ev.shouldTriggerDetailRefresh {
                        await loadAll()
                    }
                }
            } catch let err as NestraError {
                sseConnected = false
                if case .unauthorized = err {
                    actionError = err.localizedDescription
                    return
                }
            } catch {
                sseConnected = false
            }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
        }
    }

    private func runAction(_ action: String) async {
        isMutating = true
        actionError = nil
        defer { isMutating = false }
        do {
            _ = try await coordinator.triggerRunAction(node: item.node, runKey: item.run.runKey, action: action)
            await loadAll()
        } catch {
            actionError = error.localizedDescription
        }
    }
}

private struct ZoomableImageSheet: View {
    @Environment(\.dismiss) private var dismiss
    let image: UIImage
    @State private var scale: CGFloat = 1.0

    var body: some View {
        NavigationStack {
            GeometryReader { _ in
                ScrollView([.horizontal, .vertical]) {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFit()
                        .scaleEffect(scale)
                        .gesture(
                            MagnificationGesture()
                                .onChanged { value in scale = max(1.0, min(value, 5.0)) }
                        )
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .background(Color.black.ignoresSafeArea())
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }
}
