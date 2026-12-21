import Charts
import NestraCore
import SwiftUI

// MARK: - Visual Styling Helpers

enum ClimbAuthorStyle {
    static func color(for author: String) -> Color {
        switch author.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "astra": NestraTheme.astra
        case "neon": NestraTheme.neon
        default: NestraTheme.emerald
        }
    }

    static func symbolGlyph(for author: String) -> String {
        switch author.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "astra": "●"
        case "neon": "◆"
        default: "■"
        }
    }

    static func isDiamond(_ author: String) -> Bool {
        author.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "neon"
    }

    static func outcomeColor(_ outcome: ClimbTrialOutcome) -> Color {
        switch outcome {
        case .kept: NestraTheme.emerald
        case .regression, .noise: NestraTheme.muted
        case .guardFailed, .challenge: NestraTheme.rose
        case .infra, .interrupted: NestraTheme.amber
        }
    }

    static func verdictColor(_ tone: ClimbVerdictTone) -> Color {
        switch tone {
        case .verified: NestraTheme.emerald
        case .progress: NestraTheme.cyan
        case .warning: NestraTheme.amber
        case .neutral: NestraTheme.muted
        }
    }

    static func evidenceColor(_ tone: ClimbReviewEvidenceTone) -> Color {
        switch tone {
        case .verifiedIssue: NestraTheme.rose
        case .unconfirmed: NestraTheme.amber
        case .passed: NestraTheme.emerald
        case .unavailable: NestraTheme.muted
        }
    }

    static func evidenceSymbol(_ tone: ClimbReviewEvidenceTone) -> String {
        switch tone {
        case .verifiedIssue: "exclamationmark.shield.fill"
        case .unconfirmed: "questionmark.circle.fill"
        case .passed: "checkmark.shield.fill"
        case .unavailable: "minus.circle"
        }
    }

    static func reviewOutcomeColor(_ outcome: String) -> Color {
        if let parsed = ClimbTrialOutcome(rawValue: outcome.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) {
            return outcomeColor(parsed)
        }
        return outcome.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "pending"
            ? NestraTheme.cyan
            : NestraTheme.muted
    }
}

private struct ClimbDiamondShape: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.midX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
        path.addLine(to: CGPoint(x: rect.midX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX, y: rect.midY))
        path.closeSubpath()
        return path
    }
}

/// Accessible non-color-only point mark: shape encodes author (circle = Astra, diamond = Neon),
/// fill encodes decision (solid = kept, hollow = rejected, cross = error/missing metric).
private struct ClimbPointGlyph: View, Equatable {
    let author: String
    let outcome: ClimbTrialOutcome
    let isMissingMetric: Bool
    let selected: Bool
    let dimmed: Bool
    let compact: Bool

    var body: some View {
        let tint = ClimbAuthorStyle.color(for: author)
        let size: CGFloat = compact ? 9 : 13
        let isDiamond = ClimbAuthorStyle.isDiamond(author)
        ZStack {
            if selected {
                Circle()
                    .stroke(NestraTheme.ink, lineWidth: 1.8)
                    .frame(width: size + 9, height: size + 9)
            }
            if isDiamond {
                if outcome.isKept {
                    ClimbDiamondShape()
                        .fill(tint)
                        .frame(width: size + 2, height: size + 2)
                } else {
                    ClimbDiamondShape()
                        .fill(NestraTheme.surface)
                        .overlay {
                            ClimbDiamondShape()
                                .stroke(isMissingMetric ? NestraTheme.amber : tint, lineWidth: 2)
                        }
                        .frame(width: size + 2, height: size + 2)
                }
            } else {
                if outcome.isKept {
                    Circle()
                        .fill(tint)
                        .frame(width: size, height: size)
                } else {
                    Circle()
                        .fill(NestraTheme.surface)
                        .overlay {
                            Circle()
                                .stroke(isMissingMetric ? NestraTheme.amber : tint, lineWidth: 2)
                        }
                        .frame(width: size, height: size)
                }
            }
            if outcome.isFailureCross || isMissingMetric {
                Image(systemName: "xmark")
                    .font(.system(size: compact ? 6 : 7.5, weight: .bold))
                    .foregroundStyle(isMissingMetric ? NestraTheme.amber : NestraTheme.rose)
            }
        }
        .opacity(dimmed ? 0.24 : 1.0)
    }
}

// MARK: - Inline Draft Climb Card (ChatView)

struct HillClimbDraftCard: View {
    let card: ChatPlanCard
    let climb: ClimbObjective
    let projectName: String?
    let polish: Bool
    let hostUnsupported: Bool
    let disabled: Bool
    let onReview: () -> Void
    let onRevise: () -> Void

    private var gate: String { card.executionGate ?? "manual_review_required" }
    private var isReady: Bool { gate == "ready" }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Label(polish ? "Optymalizacja" : "Optimization", systemImage: "chart.line.uptrend.xyaxis")
                    .font(.subheadline.bold())
                    .foregroundStyle(NestraTheme.cyan)
                Spacer()
                Text(polish ? (isReady ? "Gotowy" : "Do sprawdzenia") : (isReady ? "Ready" : "Manual review"))
                    .font(.caption.weight(.semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .foregroundStyle(isReady ? NestraTheme.emerald : NestraTheme.amber)
                    .background((isReady ? NestraTheme.emerald : NestraTheme.amber).opacity(0.12), in: Capsule())
            }

            if let projectName, !projectName.isEmpty {
                Label(projectName, systemImage: "folder")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(NestraTheme.muted)
            }

            Text(card.goal)
                .font(.title3.bold())
                .fixedSize(horizontal: false, vertical: true)

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    metricChip(
                        title: polish ? "Cel" : "Target",
                        value: "\(HillClimbPresentation.metricLabel(climb.metric, polish: polish)) \(HillClimbPresentation.formatTarget(climb, polish: polish))",
                        tint: NestraTheme.emerald
                    )
                    metricChip(
                        title: polish ? "Min. zysk" : "Min gain",
                        value: HillClimbPresentation.formatMinDelta(climb, polish: polish),
                        tint: NestraTheme.cyan
                    )
                }
                HStack(spacing: 12) {
                    Label(
                        polish ? "\(climb.maxTrials) prób" : "\(climb.maxTrials) trials",
                        systemImage: "number"
                    )
                    Label(
                        HillClimbPresentation.formatDuration(climb.wallS, polish: polish),
                        systemImage: "clock"
                    )
                    if climb.patience > 0 {
                        Label(
                            polish ? "Stop: \(climb.patience)" : "Patience: \(climb.patience)",
                            systemImage: "pause.circle"
                        )
                    }
                }
                .font(.caption.weight(.medium))
                .foregroundStyle(NestraTheme.muted)

                if !climb.authors.isEmpty {
                    HStack(spacing: 8) {
                        Text(polish ? "Autorzy:" : "Authors:")
                            .font(.caption)
                            .foregroundStyle(NestraTheme.muted)
                        ForEach(climb.authors, id: \.self) { author in
                            Text("\(ClimbAuthorStyle.symbolGlyph(for: author)) \(HillClimbPresentation.authorDisplayName(author))")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(ClimbAuthorStyle.color(for: author))
                        }
                    }
                }

                let metadata = [
                    HillClimbPresentation.samplingLabel(climb.sampling, polish: polish),
                    HillClimbPresentation.profileLabel(climb.profile, polish: polish),
                    climb.contextPolicy.map { HillClimbPresentation.contextPolicyLabel($0, polish: polish) }
                ].compactMap { $0 }
                VStack(alignment: .leading, spacing: 4) {
                    Text(metadata.joined(separator: " · "))
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        if let policy = climb.reviewPolicy {
                            Text(HillClimbPresentation.reviewPolicyLabel(policy, polish: polish))
                                .fixedSize(horizontal: false, vertical: true)
                            Spacer(minLength: 0)
                        }
                        Text(String(climb.objectiveSha256.prefix(8)))
                            .font(.caption.monospaced())
                            .fixedSize()
                    }
                }
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))

            if !climb.guards.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text(polish ? "Obowiązkowe kontrole" : "Mandatory guards")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    ForEach(climb.guards.prefix(3), id: \.self) { guardCheck in
                        Label(guardCheck, systemImage: "checkmark.shield")
                            .font(.caption)
                            .foregroundStyle(NestraTheme.ink)
                    }
                }
            }

            if hostUnsupported {
                Label(HillClimbPresentation.unsupportedHostMessage(polish: polish), systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.amber)
            }

            if !isReady, let reason = card.executionGateReason, !reason.isEmpty {
                Text(reason)
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.amber)
            }

            Button(action: onReview) {
                Label(polish ? "Sprawdź i uruchom" : "Review & Launch", systemImage: "doc.text.magnifyingglass")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .accessibilityIdentifier("climb-review-launch-button")

            Button(polish ? "Popraw w czacie" : "Revise in chat", action: onRevise)
                .frame(maxWidth: .infinity, minHeight: 44)
                .accessibilityIdentifier("climb-revise-chat-button")
        }
        .nestraCard()
        .disabled(disabled)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-draft-card")
    }

    private func metricChip(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(NestraTheme.muted)
            Text(value)
                .font(.subheadline.bold().monospacedDigit())
                .foregroundStyle(tint)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

// MARK: - Live Inline Climb Card (ChatView)

struct InlineLiveClimbCard: View {
    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let objectiveHint: ClimbObjective?
    let polish: Bool
    let highlightTrial: Int?
    let highlightAuthor: String?
    let disabled: Bool
    @Environment(\.demoPreview) private var preview
    @Environment(\.scenePhase) private var scenePhase
    @State private var fetchError: String?

    private var online: Bool {
        coordinator.nodeStatuses[item.node.id]?.online == true
    }

    private var snapshot: ClimbSnapshot? {
        coordinator.climbSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
    }

    private var updatedAt: Date? {
        coordinator.climbUpdatedAt(nodeId: item.node.id, runKey: item.run.runKey)
    }

    var body: some View {
        let objective = snapshot?.objective ?? objectiveHint
        let statusText = snapshot.map { HillClimbPresentation.statusLabel($0.normalizedStatus, polish: polish) }
            ?? (online ? item.run.status : (polish ? "Offline" : "Offline"))

        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                if let snapshot, snapshot.isRunningLike, online {
                    LivePulseDot(color: NestraTheme.emerald)
                }
                Text(statusText)
                    .font(NestraTheme.Typography.label)
                    .foregroundStyle(snapshot?.isRunningLike == true && online ? NestraTheme.emerald : NestraTheme.cyan)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(NestraTheme.secondarySurface, in: Capsule())
                Spacer()
                Text(item.node.displayName)
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }

            Text(item.run.goal)
                .font(.headline)
                .fixedSize(horizontal: false, vertical: true)

            if let snapshot {
                let unit = snapshot.objective.unit
                HStack(alignment: .firstTextBaseline) {
                    Text("\(HillClimbPresentation.formatMetric(snapshot.baseline, unit: unit, polish: polish)) → \(HillClimbPresentation.formatMetric(snapshot.best, unit: unit, polish: polish))")
                        .font(.title2.bold().monospacedDigit())
                    Spacer()
                    Text("\(polish ? "Cel" : "Target") \(HillClimbPresentation.formatTarget(snapshot.objective, polish: polish))")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(NestraTheme.emerald)
                }

                if let score = snapshot.holdout {
                    let result = HillClimbPresentation.formatMetric(score, unit: unit, polish: polish)
                    let label = snapshot.verified
                        ? (polish ? "Potwierdzony wynik końcowy" : "Verified holdout")
                        : (polish ? "Pomiar końcowy bez potwierdzenia" : "Unverified holdout")
                    Text("\(label) · \(result)")
                        .font(.footnote.weight(.semibold).monospacedDigit())
                        .accessibilityIdentifier("climb-inline-holdout")
                }
                CompactClimbChart(
                    snapshot: snapshot,
                    polish: polish,
                    highlightTrial: highlightTrial,
                    highlightAuthor: highlightAuthor
                )

                ProgressView(value: snapshot.timeProgressFraction) {
                    HStack {
                        Text(polish
                             ? "Próby: \(snapshot.trials.count)/\(snapshot.objective.maxTrials)"
                             : "Trials: \(snapshot.trials.count)/\(snapshot.objective.maxTrials)")
                        Spacer()
                        Text("\(HillClimbPresentation.formatDuration(snapshot.elapsedS, polish: polish)) / \(HillClimbPresentation.formatDuration(snapshot.objective.wallS, polish: polish))")
                    }
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(NestraTheme.muted)
                }
                .tint(NestraTheme.cyan)

                HStack(spacing: 8) {
                    if let active = snapshot.activeAuthor, snapshot.isRunningLike {
                        Label(
                            polish ? "Aktywny: \(HillClimbPresentation.authorDisplayName(active))"
                                   : "Active: \(HillClimbPresentation.authorDisplayName(active))",
                            systemImage: "sparkles"
                        )
                        .font(.caption.weight(.medium))
                        .foregroundStyle(ClimbAuthorStyle.color(for: active))
                    } else if let reason = HillClimbPresentation.stopLabel(for: snapshot, polish: polish) {
                        Text(reason)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(NestraTheme.muted)
                    }
                    Spacer()
                    Text(HillClimbPresentation.formatDataAge(since: updatedAt, polish: polish))
                        .font(.caption2)
                        .foregroundStyle(online ? NestraTheme.muted : NestraTheme.amber)
                }
            } else if let objective {
                HStack {
                    Text("\(HillClimbPresentation.metricLabel(objective.metric, polish: polish)) \(HillClimbPresentation.formatTarget(objective, polish: polish))")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(NestraTheme.emerald)
                    Spacer()
                    if fetchError == nil {
                        ProgressView().controlSize(.small)
                    }
                }
            }

            if let fetchError {
                Text(fetchError)
                    .font(.caption)
                    .foregroundStyle(NestraTheme.amber)
            }

            if highlightTrial != nil || highlightAuthor != nil {
                NavigationLink {
                    ProjectDetailView(
                        coordinator: coordinator,
                        item: item,
                        initialTrial: highlightTrial,
                        initialAuthor: highlightAuthor
                    )
                } label: {
                    Label(
                        polish ? "Otwórz wykresy i szczegóły" : "Open Charts & Details",
                        systemImage: "chart.xyaxis.line"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .accessibilityIdentifier("climb-open-details-button")
            } else {
                NavigationLink(value: item) {
                    Label(
                        polish ? "Otwórz wykresy i szczegóły" : "Open Charts & Details",
                        systemImage: "chart.xyaxis.line"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .accessibilityIdentifier("climb-open-details-button")
            }
        }
        .nestraCard()
        .disabled(disabled)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-inline-live-card")
        .task(id: item.id) {
            guard preview == nil else { return }
            await refreshReadOnly()
            await listenClimbStream()
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active, preview == nil {
                Task { await refreshReadOnly() }
            }
        }
    }

    private func refreshReadOnly() async {
        do {
            _ = try await coordinator.refreshClimbSnapshot(on: item.node, runKey: item.run.runKey)
            fetchError = nil
        } catch is CancellationError {
            return
        } catch {
            if snapshot == nil {
                fetchError = HillClimbPresentation.errorMessage(for: error, polish: polish)
            }
        }
    }

    private func listenClimbStream() async {
        let api: NestraAPIClient
        do { api = try coordinator.client(for: item.node) }
        catch { return }
        var cursor: String?
        while !Task.isCancelled {
            do {
                for try await event in api.streamEvents(runKey: item.run.runKey, lastEventId: cursor) {
                    guard !Task.isCancelled else { return }
                    if let id = event.id { cursor = id }
                    if let climb = event.climbUpdate(nodeId: item.node.nodeId, runKey: item.run.runKey) {
                        let merge = coordinator.applyClimbStreamSnapshot(climb, nodeId: item.node.id, runKey: item.run.runKey)
                        if merge == .appliedWithGap {
                            await refreshReadOnly()
                        }
                    } else if event.shouldTriggerDetailRefresh {
                        await refreshReadOnly()
                    }
                }
                if !Task.isCancelled { await refreshReadOnly() }
            } catch NestraError.unauthorized, NestraError.forbidden, NestraError.missingToken {
                coordinator.clearClimbSnapshot(nodeId: item.node.id, runKey: item.run.runKey)
                return
            } catch NestraError.permissionsChanged {
                guard !Task.isCancelled, coordinator.currentNode(for: item.node) == item.node else { return }
                await refreshReadOnly()
            } catch {
                if !Task.isCancelled { await refreshReadOnly() }
            }
            try? await Task.sleep(for: .seconds(3))
        }
    }
}

@AxisContentBuilder
private func climbAxis(_ series: ClimbChartSeries, polish: Bool, count: Int) -> some AxisContent {
    AxisMarks(position: .leading, values: .automatic(desiredCount: count)) { value in
        if let y = value.as(Double.self), series.isNumericTick(y) {
            AxisGridLine()
            AxisValueLabel()
        }
    }
    if let band = series.missingBandY {
        AxisMarks(position: .leading, values: [band]) { _ in
            AxisValueLabel(collisionResolution: .disabled) {
                Text(polish ? "Brak pomiaru" : "No metric")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(NestraTheme.amber)
            }
        }
    }
}

private struct CompactClimbChart: View {
    let snapshot: ClimbSnapshot
    let polish: Bool
    let highlightTrial: Int?
    let highlightAuthor: String?

    var body: some View {
        let series = HillClimbPresentation.buildChartSeries(for: snapshot)
        let unit = snapshot.objective.unit
        let xMax = max(1, max(snapshot.objective.maxTrials, snapshot.trials.count))

        Chart {
            RuleMark(y: .value("Target", snapshot.objective.target))
                .foregroundStyle(NestraTheme.emerald)
                .lineStyle(StrokeStyle(lineWidth: 1.3, dash: [4, 3]))

            if let sep = series.missingSeparatorY {
                RuleMark(y: .value("MissingSeparator", sep))
                    .foregroundStyle(NestraTheme.hairline)
                    .lineStyle(StrokeStyle(lineWidth: 1, dash: [2, 2]))
            }

            ForEach(series.stepPoints) { point in
                LineMark(
                    x: .value("Trial", point.trial),
                    y: .value("Best", point.best)
                )
                .interpolationMethod(.stepEnd)
                .foregroundStyle(NestraTheme.ink)
                .lineStyle(StrokeStyle(lineWidth: 2))
            }

            ForEach(series.trialPoints) { point in
                let authorMatch = highlightAuthor == nil
                    || point.trial.author.caseInsensitiveCompare(highlightAuthor ?? "") == .orderedSame
                let isHighlighted = highlightTrial == point.trial.trial
                PointMark(
                    x: .value("Trial", point.trial.trial),
                    y: .value("Score", point.plottedY)
                )
                .symbol {
                    ClimbPointGlyph(
                        author: point.trial.author,
                        outcome: point.trial.outcome,
                        isMissingMetric: point.isMissingMetric,
                        selected: isHighlighted,
                        dimmed: !authorMatch && !isHighlighted,
                        compact: true
                    )
                }
            }
        }
        .chartXScale(domain: 0...xMax)
        .chartYScale(domain: series.yMin...series.yMax)
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4))
        }
        .chartYAxis {
            climbAxis(series, polish: polish, count: 3)
        }
        .frame(height: 112)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(polish ? "Wykres postępu optymalizacji" : "Optimization progress chart")
        .accessibilityValue(
            polish
                ? "Start \(HillClimbPresentation.formatMetric(snapshot.baseline, unit: unit, polish: true)), najlepszy \(HillClimbPresentation.formatMetric(snapshot.best, unit: unit, polish: true)), cel \(HillClimbPresentation.formatTarget(snapshot.objective, polish: true)), \(snapshot.trials.count) prób."
                : "Start \(HillClimbPresentation.formatMetric(snapshot.baseline, unit: unit, polish: false)), best \(HillClimbPresentation.formatMetric(snapshot.best, unit: unit, polish: false)), target \(HillClimbPresentation.formatTarget(snapshot.objective, polish: false)), \(snapshot.trials.count) trials."
        )
    }
}

// MARK: - Chat Climb Control Card (explicit owner confirmation, never automatic)

struct ClimbControlChatCard: View {
    let coordinator: NestraCoordinator
    let node: PairedNodeConfig
    let control: ClimbControlInstruction
    let polish: Bool
    let disabled: Bool
    @State private var confirmingAction: ClimbOwnerAction?
    @State private var busy = false
    @State private var feedback: String?
    @State private var feedbackIsError = false

    private var federatedItem: FederatedRunItem? {
        coordinator.federatedRun(nodeId: node.id, runKey: control.runKey)
    }

    private var snapshot: ClimbSnapshot? {
        coordinator.climbSnapshot(nodeId: node.id, runKey: control.runKey)
    }

    private var online: Bool {
        coordinator.nodeStatuses[node.id]?.online == true
    }

    var body: some View {
        Group {
            if control.action == .status {
                if let item = federatedItem {
                    InlineLiveClimbCard(
                        coordinator: coordinator,
                        item: item,
                        objectiveHint: nil,
                        polish: polish,
                        highlightTrial: control.trial,
                        highlightAuthor: control.author,
                        disabled: disabled
                    )
                } else {
                    Label(
                        polish ? "Odśwież, aby zobaczyć aktualny wykres misji." : "Refresh to view the latest optimization chart.",
                        systemImage: "chart.line.uptrend.xyaxis"
                    )
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
                    .nestraCard()
                }
            } else if let ownerAction = control.action.ownerAction {
                VStack(alignment: .leading, spacing: 10) {
                    Label(
                        polish ? "Potwierdzenie właściciela" : "Owner confirmation required",
                        systemImage: "checkmark.shield"
                    )
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.amber)

                    let confirmation = HillClimbPresentation.confirmation(for: ownerAction, polish: polish)
                    Text(confirmation.message)
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.muted)

                    if let feedback {
                        Text(feedback)
                            .font(.footnote.weight(.medium))
                            .foregroundStyle(feedbackIsError ? NestraTheme.rose : NestraTheme.emerald)
                    }

                    Button {
                        confirmingAction = ownerAction
                    } label: {
                        Label(
                            HillClimbPresentation.actionTitle(ownerAction, polish: polish),
                            systemImage: HillClimbPresentation.actionSymbol(ownerAction)
                        )
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle(tint: confirmation.isDestructive ? NestraTheme.rose : nil))
                    .disabled(disabled || busy || !online || !node.hasScope("decide")
                              || snapshot.map { !HillClimbPresentation.availableActions(for: $0).contains(ownerAction) } == true)
                    .accessibilityIdentifier("climb-chat-control-\(ownerAction.rawValue)")
                }
                .nestraCard()
                .confirmationDialog(
                    confirmingAction.map { HillClimbPresentation.confirmation(for: $0, polish: polish).title } ?? "",
                    isPresented: Binding(
                        get: { confirmingAction != nil },
                        set: { if !$0 { confirmingAction = nil } }
                    ),
                    titleVisibility: .visible
                ) {
                    if let action = confirmingAction {
                        let copy = HillClimbPresentation.confirmation(for: action, polish: polish)
                        Button(copy.confirmTitle, role: copy.isDestructive ? .destructive : nil) {
                            Task { await execute(action) }
                        }
                        Button(polish ? "Anuluj" : "Cancel", role: .cancel) {}
                    }
                } message: {
                    if let action = confirmingAction {
                        Text(HillClimbPresentation.confirmation(for: action, polish: polish).message)
                    }
                }
            }
        }
    }

    private func execute(_ action: ClimbOwnerAction) async {
        guard !busy else { return }
        busy = true
        feedback = nil
        feedbackIsError = false
        defer { busy = false }
        do {
            let currentSeq: Int
            if let existing = snapshot {
                currentSeq = existing.seq
            } else {
                let fetched = try await coordinator.refreshClimbSnapshot(on: node, runKey: control.runKey)
                guard HillClimbPresentation.availableActions(for: fetched).contains(action) else { throw NestraError.staleClimb }
                currentSeq = fetched.seq
            }
            _ = try await coordinator.performClimbAction(
                on: node,
                runKey: control.runKey,
                action: action,
                seq: currentSeq,
                polish: polish
            )
            NestraHaptics.success()
            feedback = polish ? "Potwierdzono i zapisano na Macu." : "Confirmed and recorded on your Mac."
            feedbackIsError = false
        } catch {
            NestraHaptics.warning()
            feedback = HillClimbPresentation.errorMessage(for: error, polish: polish)
            feedbackIsError = true
        }
    }
}

// MARK: - Plan Agreement Section for PlanPreview

struct HillClimbPlanAgreementCard: View {
    let draft: PlanDraft
    let climb: ClimbObjective
    let polish: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label(
                    polish ? "Kontrakt optymalizacji" : "Optimization contract",
                    systemImage: "chart.line.uptrend.xyaxis"
                )
                .font(.headline)
                .foregroundStyle(NestraTheme.cyan)
                Spacer()
                if let version = draft.schemaVersion {
                    Text("v\(version)")
                        .font(.caption.monospaced().weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                LabeledContent(polish ? "Metryka" : "Metric", value: "\(HillClimbPresentation.metricLabel(climb.metric, polish: polish)) (\(HillClimbPresentation.directionLabel(climb.direction, polish: polish)))")
                LabeledContent(polish ? "Cel" : "Target", value: HillClimbPresentation.formatTarget(climb, polish: polish))
                LabeledContent(polish ? "Min. poprawa" : "Min delta", value: HillClimbPresentation.formatMinDelta(climb, polish: polish))
                LabeledContent(polish ? "Profil" : "Profile", value: HillClimbPresentation.profileLabel(climb.profile, polish: polish))
                if let policy = climb.contextPolicy {
                    LabeledContent(
                        polish ? "Polityka kontekstu" : "Context policy",
                        value: HillClimbPresentation.contextPolicyLabel(policy, polish: polish)
                    )
                    .accessibilityIdentifier("climb-context-policy-row")
                }
                if let reviewPolicy = climb.reviewPolicy {
                    LabeledContent(
                        polish ? "Polityka recenzji" : "Review policy",
                        value: HillClimbPresentation.reviewPolicyLabel(reviewPolicy, polish: polish)
                    )
                    .accessibilityIdentifier("climb-review-policy-row")
                }
                LabeledContent(polish ? "Próbkowanie" : "Sampling", value: HillClimbPresentation.samplingLabel(climb.sampling, polish: polish))
                LabeledContent(polish ? "Limit prób" : "Max trials", value: String(climb.maxTrials))
                if climb.patience > 0 {
                    LabeledContent(polish ? "Limit stagnacji" : "Patience", value: polish ? "\(climb.patience) próby" : "\(climb.patience) trials")
                }
                LabeledContent(polish ? "Limit czasu" : "Time limit", value: HillClimbPresentation.formatDuration(climb.wallS, polish: polish))
                if !climb.authors.isEmpty {
                    LabeledContent(
                        polish ? "Autorzy" : "Authors",
                        value: climb.authors.map(HillClimbPresentation.authorDisplayName).joined(separator: ", ")
                    )
                }
                LabeledContent(polish ? "Odcisk celu" : "Objective hash", value: String(climb.objectiveSha256.prefix(12)))
                LabeledContent(polish ? "Wersja bazowa" : "Base commit", value: String(draft.baseCommit.prefix(10)))
            }
            .font(.subheadline)

            if !climb.guards.isEmpty {
                Divider()
                Text(polish ? "Obowiązkowe kontrole poprawności" : "Mandatory correctness guards")
                    .font(.subheadline.bold())
                ForEach(climb.guards, id: \.self) { guardText in
                    Label(guardText, systemImage: "checkmark.shield.fill")
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.emerald)
                }
            }

            if let reviewSummary = HillClimbPresentation.reviewPolicySummary(climb.reviewPolicy, polish: polish) {
                Divider()
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "checkmark.shield.fill")
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.top, 2)
                    Text(reviewSummary)
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("climb-review-policy-note")
            }

            Divider()
            Label(
                polish
                    ? "Jedna zgoda obejmuje całą misję w tych granicach. Zmiany nie zostaną automatycznie scalone ani wdrożone."
                    : "One approval covers this entire optimization within these boundaries. Changes are never auto-merged or deployed.",
                systemImage: "lock.shield"
            )
            .font(.footnote)
            .foregroundStyle(NestraTheme.muted)
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-agreement-card")
    }
}

// MARK: - Full Interactive Climb Detail & Swift Charts View (ProjectDetailView)

struct HillClimbDetailView: View {
    private enum XAxisMode: String, CaseIterable {
        case trial
        case time
    }

    let coordinator: NestraCoordinator
    let item: FederatedRunItem
    let snapshot: ClimbSnapshot
    let updatedAt: Date?
    let online: Bool
    let connected: Bool
    let polish: Bool
    let initialTrial: Int?
    let initialAuthor: String?
    let onRefresh: () async -> Void
    var managed = false

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var axisMode: XAxisMode = .trial
    @State private var expandedReviewGroups: Set<String> = []
    @State private var selectedTrialID: Int?
    @State private var focusedAuthor: String?
    @State private var showHistoryTable = false
    @State private var pendingAction: ClimbOwnerAction?
    @State private var isMutating = false
    @State private var actionError: String?
    @State private var actionNotice: String?
    @State private var cachedSeries: ClimbChartSeries?
    @State private var cachedAuthors: [String] = []
    @State private var trialById: [Int: ClimbTrial] = [:]
    @State private var cachedEfficiencySeries: ClimbEfficiencyChartSeries?
    @State private var efficiencyPointsByTrial: [Int: ClimbEfficiencyPoint] = [:]
    @State private var cachedPerfPoints: [ClimbPerformanceTrialPoint] = []
    @State private var reviewCheckByTrial: [Int: ClimbReviewCheck] = [:]

    private var series: ClimbChartSeries {
        cachedSeries ?? HillClimbPresentation.buildChartSeries(for: snapshot)
    }

    private var activeSelectedTrial: ClimbTrial? {
        if let id = selectedTrialID, let found = trialById[id] {
            return found
        }
        if let initial = initialTrial, let found = trialById[initial] {
            return found
        }
        return snapshot.trials.last
    }

    private var distinctAuthors: [String] { cachedAuthors }

    private var hasAppPerformanceData: Bool {
        snapshot.appPerformance != nil || cachedPerfPoints.contains(where: \.hasMeasurement)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if !online || !connected {
                connectionBanner
            }
            verdictAndMetricCard
            if cachedSeries != nil { interactiveChartCard }
            if let trial = activeSelectedTrial {
                selectedTrialInspector(trial)
            }
            if hasAppPerformanceData {
                ClimbAppPerformanceCard(
                    snapshot: snapshot,
                    selectedTrial: activeSelectedTrial,
                    trialPoints: cachedPerfPoints,
                    polish: polish,
                    onSelectTrial: { selectTrial($0) }
                )
            }
            if let efficiency = snapshot.efficiency {
                ClimbEfficiencyCard(
                    snapshot: snapshot,
                    efficiency: efficiency,
                    series: cachedEfficiencySeries,
                    selectedTrial: activeSelectedTrial,
                    polish: polish,
                    onSelectTrial: { selectTrial($0) }
                )
            }
            agentContributionCard
            accessibleHistoryTable
            if !snapshot.reviewChecks.isEmpty {
                ClimbReviewEvidenceCard(
                    snapshot: snapshot,
                    selectedTrial: activeSelectedTrial,
                    trialById: trialById,
                    polish: polish,
                    onSelectTrial: { selectTrial($0) }
                )
            }
            if let proof = snapshot.crossReview {
                VStack(alignment: .leading, spacing: 8) {
                    Label(proof.summary(polish: polish), systemImage: "person.2")
                        .font(.subheadline.bold())
                    let names = proof.authors.map(HillClimbPresentation.authorDisplayName).joined(separator: ", ")
                    Text(polish ? "Autorzy zmian · \(names)" : "Change authors · \(names)")
                        .font(.footnote)
                    Text(proof.independent
                         ? (polish ? "Oddzielne sesje. Recenzent nie tworzył ocenianych zmian."
                                   : "Separate sessions. The reviewer did not author any of these changes.")
                         : (polish ? "Nie potwierdzono niezależności końcowej recenzji."
                                   : "Final reviewer independence is unconfirmed."))
                        .font(.footnote).foregroundStyle(NestraTheme.muted)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .nestraCard()
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("climb-cross-review")
            }
            if !managed { ownerControlsCard }
        }
        .onAppear {
            if focusedAuthor == nil, let initialAuthor {
                focusedAuthor = HillClimbPresentation.authorDisplayName(initialAuthor)
            }
        }
        .onChange(of: snapshot, initial: true) { _, updated in
            let (builtSeries, buildMs) = AppPerformanceMonitor.shared.measure("ClimbChartSeriesUpdate") {
                HillClimbPresentation.buildChartSeries(for: updated)
            }
            cachedSeries = builtSeries
            cachedAuthors = HillClimbPresentation.distinctAuthors(for: updated)
            trialById = Dictionary(updated.trials.map { ($0.trial, $0) }, uniquingKeysWith: { _, latest in latest })
            cachedPerfPoints = HillClimbPresentation.buildAppPerformancePoints(for: updated)
            cachedEfficiencySeries = HillClimbPresentation.buildEfficiencyChartSeries(for: updated)
            efficiencyPointsByTrial = Dictionary(
                (updated.efficiency?.points ?? []).map { ($0.trial, $0) }, uniquingKeysWith: { _, latest in latest }
            )
            reviewCheckByTrial = Dictionary(
                updated.reviewChecks.map { ($0.trial, $0) }, uniquingKeysWith: { _, latest in latest }
            )
            selectedTrialID = HillClimbPresentation.trialSelection(
                current: selectedTrialID, requested: initialTrial, trials: trialById,
                latest: updated.trials.last?.trial
            )
            if !updated.trials.isEmpty {
                AppPerformanceMonitor.shared.record(
                    PerformanceSample(totalMs: buildMs, phasesMs: ["render": buildMs]),
                    for: .appChart
                )
            }
        }
        .alert(
            pendingAction.map { HillClimbPresentation.confirmation(for: $0, polish: polish).title } ?? "",
            isPresented: Binding(
                get: { pendingAction != nil },
                set: { if !$0 { pendingAction = nil } }
            )
        ) {
            if let action = pendingAction {
                let copy = HillClimbPresentation.confirmation(for: action, polish: polish)
                Button(copy.confirmTitle, role: copy.isDestructive ? .destructive : nil) {
                    Task { await performOwnerAction(action) }
                }
                Button(polish ? "Anuluj" : "Cancel", role: .cancel) {}
            }
        } message: {
            if let action = pendingAction {
                Text(HillClimbPresentation.confirmation(for: action, polish: polish).message)
            }
        }
    }

    private var connectionBanner: some View {
        HStack(spacing: 10) {
            Image(systemName: online ? "arrow.triangle.2.circlepath" : "wifi.slash")
                .foregroundStyle(online ? NestraTheme.muted : NestraTheme.amber)
            VStack(alignment: .leading, spacing: 2) {
                Text(online
                     ? (polish ? "Ostatnia synchronizacja · tylko odczyt" : "Read-only sync")
                     : (polish ? "Brak łączności · widok tylko do odczytu" : "Offline · read-only view"))
                    .font(.footnote.weight(.semibold))
                Text(HillClimbPresentation.formatDataAge(since: updatedAt, polish: polish))
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }
            Spacer()
            if online {
                Button(polish ? "Odśwież" : "Refresh") {
                    Task { await onRefresh() }
                }
                .font(.caption.weight(.semibold))
            }
        }
        .nestraCard(padding: 12, radius: 14)
        .accessibilityIdentifier("climb-data-age-banner")
    }

    private var verdictAndMetricCard: some View {
        let verdict = HillClimbPresentation.verdict(for: snapshot, polish: polish)
        let toneColor = ClimbAuthorStyle.verdictColor(verdict.tone)
        let unit = snapshot.objective.unit

        return VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 8) {
                if snapshot.isRunningLike && online && connected {
                    LivePulseDot(color: NestraTheme.emerald)
                }
                Text(verdict.title)
                    .font(.subheadline.bold())
                    .foregroundStyle(toneColor)
                Spacer()
                Text("seq #\(snapshot.seq)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(NestraTheme.muted)
            }

            Text(verdict.detail)
                .font(.footnote)
                .foregroundStyle(NestraTheme.muted)

            if let reason = HillClimbPresentation.stopLabel(for: snapshot, polish: polish), reason != verdict.detail {
                Label(reason, systemImage: "flag.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.amber)
                    .accessibilityIdentifier("climb-stop-reason")
            }

            Divider()

            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(HillClimbPresentation.metricLabel(snapshot.objective.metric, polish: polish)) · \(HillClimbPresentation.directionLabel(snapshot.objective.direction, polish: polish))")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(NestraTheme.muted)
                    Text("\(HillClimbPresentation.formatMetric(snapshot.baseline, unit: unit, polish: polish)) → \(HillClimbPresentation.formatMetric(snapshot.best, unit: unit, polish: polish))")
                        .font(.title.bold().monospacedDigit())
                        .accessibilityIdentifier("climb-headline-metric")
                }
                Spacer()
                if let gain = snapshot.totalGain {
                    Text(HillClimbPresentation.formatSignedGain(gain, unit: unit, polish: polish))
                        .font(.headline.monospacedDigit())
                        .foregroundStyle(gain > 0 ? NestraTheme.emerald : NestraTheme.muted)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background((gain > 0 ? NestraTheme.emerald : NestraTheme.muted).opacity(0.12), in: Capsule())
                }
            }

            HStack(spacing: 12) {
                Label(
                    "\(polish ? "Cel" : "Target") \(HillClimbPresentation.formatTarget(snapshot.objective, polish: polish))",
                    systemImage: "target"
                )
                .foregroundStyle(NestraTheme.emerald)
                if let holdout = snapshot.holdout {
                    Label(
                        "\(polish ? "Końcowy" : "Holdout"): \(HillClimbPresentation.formatMetric(holdout, unit: unit, polish: polish))",
                        systemImage: snapshot.verified ? "checkmark.seal.fill" : "seal"
                    )
                    .foregroundStyle(snapshot.verified ? NestraTheme.emerald : NestraTheme.amber)
                }
            }
            .font(.caption.weight(.semibold).monospacedDigit())

            ProgressView(value: snapshot.timeProgressFraction) {
                HStack {
                    Text(polish
                         ? "\(snapshot.trials.count) z \(snapshot.objective.maxTrials) prób"
                         : "\(snapshot.trials.count) of \(snapshot.objective.maxTrials) trials")
                    Spacer()
                    Text("\(HillClimbPresentation.formatDuration(snapshot.elapsedS, polish: polish)) / \(HillClimbPresentation.formatDuration(snapshot.objective.wallS, polish: polish))")
                }
                .font(.caption.monospacedDigit())
                .foregroundStyle(NestraTheme.muted)
            }
            .tint(NestraTheme.cyan)
        }
        .nestraCard()
    }

    private var interactiveChartCard: some View {
        let currentSeries = series
        let xTrialMax = max(1, max(snapshot.objective.maxTrials, snapshot.trials.count))
        let xTimeMax = max(
            1.0,
            max(snapshot.objective.wallS / 60.0, currentSeries.trialPoints.map(\.cumulativeElapsedMinutes).max() ?? 1.0)
        )

        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(polish ? "Przebieg prób" : "Trial progression")
                    .font(.headline)
                Spacer()
                Picker(polish ? "Oś X" : "X Axis", selection: $axisMode) {
                    Text(polish ? "Próba" : "Trial").tag(XAxisMode.trial)
                    Text(polish ? "Czas" : "Time").tag(XAxisMode.time)
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 150)
                .accessibilityIdentifier("climb-axis-picker")
            }

            // Legend (color-independent shapes and fills)
            HStack(spacing: 12) {
                legendItem(symbol: "—", text: polish ? "Zachowany" : "Kept best", color: NestraTheme.ink)
                legendItem(symbol: "┄", text: polish ? "Cel" : "Target", color: NestraTheme.emerald)
                legendItem(symbol: "○", text: polish ? "Odrzucona" : "Rejected", color: NestraTheme.muted)
                legendItem(symbol: "×", text: polish ? "Błąd / brak" : "Error / missing", color: NestraTheme.rose)
            }
            .font(.caption2)
            .foregroundStyle(NestraTheme.muted)

            Chart {
                // Dashed target line
                RuleMark(y: .value("Target", snapshot.objective.target))
                    .foregroundStyle(NestraTheme.emerald)
                    .lineStyle(StrokeStyle(lineWidth: 1.5, dash: [5, 4]))
                    .annotation(position: .top, alignment: .trailing) {
                        Text("\(polish ? "Cel" : "Target") \(HillClimbPresentation.formatMetric(snapshot.objective.target, unit: snapshot.objective.unit, polish: polish))")
                            .font(.caption2.bold().monospacedDigit())
                            .foregroundStyle(NestraTheme.emerald)
                            .padding(.horizontal, 4)
                    }

                // Missing-metric band separator & label (never plotted as 0)
                if let sepY = currentSeries.missingSeparatorY {
                    RuleMark(y: .value("MissingBandSeparator", sepY))
                        .foregroundStyle(NestraTheme.amber.opacity(0.55))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                }
                // Step line of accepted best results
                ForEach(currentSeries.stepPoints) { point in
                    LineMark(
                        x: .value("X", axisMode == .trial ? Double(point.trial) : point.elapsedMinutes),
                        y: .value("Best", point.best)
                    )
                    .interpolationMethod(.stepEnd)
                    .foregroundStyle(NestraTheme.ink)
                    .lineStyle(StrokeStyle(lineWidth: 2.2, lineJoin: .round))
                }

                if let baseline = snapshot.baseline {
                    PointMark(
                        x: .value("X", 0.0),
                        y: .value("Baseline", baseline)
                    )
                    .symbolSize(32)
                    .foregroundStyle(NestraTheme.ink)
                }

                // Individual trial points
                ForEach(currentSeries.trialPoints) { point in
                    let xVal = axisMode == .trial ? Double(point.trial.trial) : point.cumulativeElapsedMinutes
                    let isSelected = activeSelectedTrial?.trial == point.trial.trial
                    let authorDisplay = HillClimbPresentation.authorDisplayName(point.trial.author)
                    let isDimmed = focusedAuthor != nil && focusedAuthor != authorDisplay && !isSelected

                    PointMark(
                        x: .value("X", xVal),
                        y: .value("Score", point.plottedY)
                    )
                    .symbol {
                        ClimbPointGlyph(
                            author: point.trial.author,
                            outcome: point.trial.outcome,
                            isMissingMetric: point.isMissingMetric,
                            selected: isSelected,
                            dimmed: isDimmed,
                            compact: false
                        )
                    }
                }
            }
            .chartXScale(domain: axisMode == .trial ? 0.0...Double(xTrialMax) : 0.0...xTimeMax)
            .chartYScale(domain: currentSeries.yMin...currentSeries.yMax)
            .chartYAxis { climbAxis(currentSeries, polish: polish, count: 5) }
            .chartXAxisLabel(axisMode == .trial
                             ? (polish ? "Numer próby" : "Trial #")
                             : (polish ? "Czas (min)" : "Elapsed (min)"))
            .chartYAxisLabel("\(HillClimbPresentation.metricLabel(snapshot.objective.metric, polish: polish)) (\(snapshot.objective.unit))")
            .chartOverlay { proxy in
                GeometryReader { geo in
                    Rectangle()
                        .fill(.clear)
                        .contentShape(Rectangle())
                        .onTapGesture { location in
                            guard let plotFrame = proxy.plotFrame else { return }
                            let origin = geo[plotFrame].origin
                            let relX = location.x - origin.x
                            guard let xValue: Double = proxy.value(atX: relX) else { return }
                            selectNearestTrial(to: xValue, series: currentSeries)
                        }
                }
            }
            .frame(height: 224)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(polish ? "Interaktywny wykres wyników prób" : "Interactive trial performance chart")
            .accessibilityValue(
                polish
                    ? "\(snapshot.trials.count) prób, najlepszy wynik \(HillClimbPresentation.formatMetric(snapshot.best, unit: snapshot.objective.unit, polish: true)), cel \(HillClimbPresentation.formatTarget(snapshot.objective, polish: true)). Pełne dane w tabeli poniżej."
                    : "\(snapshot.trials.count) trials, best \(HillClimbPresentation.formatMetric(snapshot.best, unit: snapshot.objective.unit, polish: false)), target \(HillClimbPresentation.formatTarget(snapshot.objective, polish: false)). Full data in the table below."
            )
            .accessibilityIdentifier("climb-detail-chart")

            // Author filter pills (preserves full mission trajectory!)
            if !distinctAuthors.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        authorFilterButton(label: polish ? "Wszyscy" : "All", author: nil, id: "climb-filter-all")
                        ForEach(distinctAuthors, id: \.self) { author in
                            authorFilterButton(
                                label: "\(ClimbAuthorStyle.symbolGlyph(for: author)) \(author)",
                                author: author,
                                id: "climb-filter-\(author.lowercased())"
                            )
                        }
                    }
                }
            }

            // Accessible trial selector chips (lazy for 100+ trial missions; supports VoiceOver & direct XCUITest selection)
            if !snapshot.trials.isEmpty {
                ScrollViewReader { strip in
                    ScrollView(.horizontal, showsIndicators: false) {
                        LazyHStack(spacing: 8) {
                            ForEach(snapshot.trials) { trial in
                                let isSelected = activeSelectedTrial?.trial == trial.trial
                                let tint = ClimbAuthorStyle.color(for: trial.author)
                                let check = reviewCheckByTrial[trial.trial]
                                Button {
                                    selectTrial(trial.trial)
                                } label: {
                                    HStack(spacing: 4) {
                                        Text("#\(trial.trial)")
                                            .font(.caption.bold().monospacedDigit())
                                        Text(ClimbAuthorStyle.symbolGlyph(for: trial.author))
                                            .font(.caption2)
                                            .foregroundStyle(isSelected ? NestraTheme.onAction : tint)
                                        if check?.isRepairAttempt == true {
                                            Text("↺")
                                                .font(.caption2.bold())
                                                .foregroundStyle(isSelected ? NestraTheme.onAction : NestraTheme.cyan)
                                        }
                                        if trial.score == nil {
                                            Text("×").font(.caption2.bold())
                                        }
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 7)
                                    .frame(minHeight: 36)
                                    .foregroundStyle(isSelected ? NestraTheme.onAction : NestraTheme.ink)
                                    .background(isSelected ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .id(trial.trial)
                                .accessibilityIdentifier("climb-trial-button-\(trial.trial)")
                                .accessibilityLabel(trialChipAccessibilityLabel(trial, check: check))
                                .accessibilityAddTraits(isSelected ? .isSelected : [])
                            }
                        }
                    }
                    .accessibilityIdentifier("climb-trial-strip")
                    .onChange(of: activeSelectedTrial?.trial, initial: true) { _, number in
                        if let number { strip.scrollTo(number, anchor: .center) }
                    }
                }
            }
        }
        .nestraCard()
    }

    private func legendItem(symbol: String, text: String, color: Color) -> some View {
        HStack(spacing: 3) {
            Text(symbol).bold().foregroundStyle(color)
            Text(text)
        }
    }

    private func authorFilterButton(label: String, author: String?, id: String) -> some View {
        let selected = focusedAuthor == author
        return Button {
            if reduceMotion {
                focusedAuthor = author
            } else {
                withAnimation(.snappy(duration: 0.18)) { focusedAuthor = author }
            }
            if let author,
               let first = snapshot.trials.first(where: { HillClimbPresentation.authorDisplayName($0.author) == author }) {
                selectedTrialID = first.trial
            }
        } label: {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(selected ? NestraTheme.onAction : NestraTheme.ink)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .frame(minHeight: 36)
                .background(selected ? NestraTheme.actionFill : NestraTheme.secondarySurface, in: Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier(id)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func selectTrial(_ number: Int) {
        if reduceMotion {
            selectedTrialID = number
        } else {
            withAnimation(.snappy(duration: 0.18)) { selectedTrialID = number }
        }
    }

    private func selectNearestTrial(to xValue: Double, series: ClimbChartSeries) {
        if let nearest = HillClimbPresentation.nearestTrial(in: series, to: xValue, byTime: axisMode == .time) {
            selectTrial(nearest)
        }
    }

    private func selectedTrialInspector(_ trial: ClimbTrial) -> some View {
        let unit = snapshot.objective.unit
        let outcomeColor = ClimbAuthorStyle.outcomeColor(trial.outcome)
        let authorName = HillClimbPresentation.authorDisplayName(trial.author)

        return VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("\(polish ? "Próba" : "Trial") #\(trial.trial) · \(ClimbAuthorStyle.symbolGlyph(for: trial.author)) \(authorName)")
                    .font(.headline)
                    .foregroundStyle(NestraTheme.ink)
                Spacer()
                Text(HillClimbPresentation.outcomeLabel(trial.outcome, polish: polish))
                    .font(.caption.bold())
                    .foregroundStyle(outcomeColor)
                    .padding(.horizontal, 9)
                    .padding(.vertical, 4)
                    .background(outcomeColor.opacity(0.12), in: Capsule())
            }

            if !trial.hypothesis.isEmpty {
                Text(HillClimbPresentation.hypothesisLabel(trial.hypothesis, polish: polish))
                    .font(.subheadline)
                    .foregroundStyle(NestraTheme.ink)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(alignment: .leading, spacing: 6) {
                LabeledContent(
                    polish ? "Pomiar" : "Score",
                    value: HillClimbPresentation.formatMetric(trial.score, unit: unit, polish: polish)
                )
                if let spread = trial.spread, snapshot.objective.sampling == .pairedAB {
                    LabeledContent(
                        polish ? "Rozstęp pomiarów" : "Sample range",
                        value: HillClimbPresentation.formatMetric(spread, unit: unit, polish: polish)
                    )
                }
                if let before = trial.before, let after = trial.after {
                    LabeledContent(
                        polish ? "Najlepszy przed → po" : "Best before → after",
                        value: "\(HillClimbPresentation.formatMetric(before, unit: unit, polish: polish)) → \(HillClimbPresentation.formatMetric(after, unit: unit, polish: polish))"
                    )
                }
                if trial.outcome.isKept {
                    LabeledContent(
                        polish ? "Zysk" : "Gain",
                        value: HillClimbPresentation.formatSignedGain(trial.gain, unit: unit, polish: polish)
                    )
                }
                LabeledContent(
                    polish ? "Czas próby" : "Duration",
                    value: HillClimbPresentation.formatDuration(trial.elapsedS, polish: polish)
                )
                LabeledContent(
                    polish ? "Zmienione pliki" : "Changed files",
                    value: String(trial.changedFiles)
                )
                if let reviewer = trial.reviewer {
                    LabeledContent(
                        polish ? "Recenzent" : "Reviewer",
                        value: HillClimbPresentation.authorDisplayName(reviewer)
                    )
                }
                if let effPoint = efficiencyPointsByTrial[trial.trial] {
                    LabeledContent(
                        polish ? "Tokeny próby" : "Trial tokens",
                        value: HillClimbPresentation.formatTokenCount(effPoint.tokens, polish: polish)
                    )
                    .accessibilityIdentifier("climb-trial-efficiency-tokens")
                }
            }
            .font(.footnote)

            if let check = reviewCheckByTrial[trial.trial] {
                Divider()
                trialReviewEvidenceSection(check, trial: trial)
            }

            if let perf = trial.appPerformance {
                Divider()
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Label(
                            polish ? "Pomiar wydajności próby" : "Trial performance breakdown",
                            systemImage: "gauge.with.dots.needle.67percent"
                        )
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.cyan)
                        Spacer()
                        Text(perf.deviceVerified
                             ? (polish ? "Urządzenie" : "Device")
                             : (polish ? "Niezweryfikowane" : "Unverified"))
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(perf.deviceVerified ? NestraTheme.emerald : NestraTheme.amber)
                    }
                    LabeledContent(
                        "p50 / p95",
                        value: "\(HillClimbPresentation.formatMetric(perf.p50Ms, unit: "ms", polish: polish)) / \(HillClimbPresentation.formatMetric(perf.p95Ms, unit: "ms", polish: polish))"
                    )
                    LabeledContent(
                        polish ? "Próby pomiarowe" : "Samples",
                        value: String(perf.samples)
                    )
                    if let mem = perf.memoryMb {
                        LabeledContent(
                            polish ? "Szczyt pamięci" : "Peak memory",
                            value: HillClimbPresentation.formatMetric(mem, unit: "MB", polish: polish)
                        )
                    }
                    if let hitches = perf.hitchesMsPerMin {
                        LabeledContent(
                            polish ? "Przycięcia" : "Frame hitches",
                            value: HillClimbPresentation.formatMetric(hitches, unit: "ms/min", polish: polish)
                        )
                    }
                    let phases = HillClimbPresentation.sortedPhases(for: perf, polish: polish)
                    if !phases.isEmpty {
                        Text(
                            phases.map {
                                "\($0.label): \(HillClimbPresentation.formatMetric($0.milliseconds, unit: "ms", polish: polish))"
                            }.joined(separator: " · ")
                        )
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(NestraTheme.muted)
                    }
                }
                .font(.footnote)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("climb-trial-app-performance")
            }
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-trial-inspector")
    }

    private func trialChipAccessibilityLabel(_ trial: ClimbTrial, check: ClimbReviewCheck?) -> String {
        var parts = [
            polish
                ? "Próba \(trial.trial), \(HillClimbPresentation.authorDisplayName(trial.author)), \(HillClimbPresentation.outcomeLabel(trial.outcome, polish: true))"
                : "Trial \(trial.trial), \(HillClimbPresentation.authorDisplayName(trial.author)), \(HillClimbPresentation.outcomeLabel(trial.outcome, polish: false))"
        ]
        if let check {
            if let badge = HillClimbPresentation.reviewRepairBadge(for: check, polish: polish) {
                parts.append(badge)
            }
            if check.isReproduced || check.isUnconfirmedVeto {
                parts.append(HillClimbPresentation.reviewEvidenceLabel(check.evidence, polish: polish))
            }
        }
        return parts.joined(separator: ", ")
    }

    private func trialReviewEvidenceSection(_ check: ClimbReviewCheck, trial: ClimbTrial) -> some View {
        let tone = HillClimbPresentation.reviewEvidenceTone(check.evidence)
        let badgeColor = ClimbAuthorStyle.evidenceColor(tone)
        let outcomeColor = ClimbAuthorStyle.reviewOutcomeColor(check.outcome)
        let repairs = snapshot.repairs(ofTrial: trial.trial)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Label(
                    polish ? "Dowód recenzji" : "Review evidence",
                    systemImage: "checkmark.shield"
                )
                .font(.caption.weight(.semibold))
                .foregroundStyle(NestraTheme.cyan)
                Spacer()
                Label(
                    HillClimbPresentation.reviewEvidenceLabel(check.evidence, polish: polish),
                    systemImage: ClimbAuthorStyle.evidenceSymbol(tone)
                )
                .font(.caption2.bold())
                .foregroundStyle(badgeColor)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(badgeColor.opacity(0.12), in: Capsule())
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("climb-trial-review-evidence-badge")
            }

            if let repairBadge = HillClimbPresentation.reviewRepairBadge(for: check, polish: polish),
               let target = check.repairOf {
                if trialById[target] != nil {
                    Button {
                        selectTrial(target)
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "arrow.triangle.2.circlepath")
                            Text(repairBadge)
                                .font(.caption.weight(.semibold))
                            Spacer()
                            Text(polish ? "Zobacz #\(target)" : "View #\(target)")
                                .font(.caption2.weight(.semibold))
                            Image(systemName: "chevron.right")
                                .font(.caption2)
                        }
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(NestraTheme.cyan.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("climb-trial-repair-link")
                } else {
                    Label(repairBadge, systemImage: "arrow.triangle.2.circlepath")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(NestraTheme.cyan.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .accessibilityIdentifier("climb-trial-repair-link")
                }
            }

            ForEach(repairs) { repair in
                let repairOutcome = HillClimbPresentation.reviewOutcomeLabel(repair.outcome, polish: polish)
                let labelText = polish
                    ? "Próba naprawy: #\(repair.trial) · \(repairOutcome)"
                    : "Corrective attempt: #\(repair.trial) · \(repairOutcome)"
                if trialById[repair.trial] != nil {
                    Button {
                        selectTrial(repair.trial)
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "arrow.triangle.2.circlepath")
                            Text(labelText)
                                .font(.caption.weight(.semibold))
                            Spacer()
                            Image(systemName: "chevron.right")
                                .font(.caption2)
                        }
                        .foregroundStyle(ClimbAuthorStyle.reviewOutcomeColor(repair.outcome))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(
                            ClimbAuthorStyle.reviewOutcomeColor(repair.outcome).opacity(0.10),
                            in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                        )
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("climb-trial-repaired-by-link")
                } else {
                    Label(labelText, systemImage: "arrow.triangle.2.circlepath")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(ClimbAuthorStyle.reviewOutcomeColor(repair.outcome))
                        .accessibilityIdentifier("climb-trial-repaired-by-link")
                }
            }

            VStack(alignment: .leading, spacing: 5) {
                LabeledContent(
                    polish ? "Werdykt" : "Verdict",
                    value: HillClimbPresentation.reviewVerdictLabel(check, polish: polish)
                )
                LabeledContent(polish ? "Wynik kontroli" : "Check outcome") {
                    Text(HillClimbPresentation.reviewOutcomeLabel(check.outcome, polish: polish))
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(outcomeColor)
                }
            }
            .font(.footnote)

            Text(HillClimbPresentation.reviewCheckDetailNote(for: check, polish: polish))
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)

            if !check.cases.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(
                        polish
                            ? "Publiczne przykłady z katalogu hosta (\(check.cases.count))"
                            : "Public host catalog cases (\(check.cases.count))"
                    )
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.ink)

                    ForEach(ReviewCaseGroup.grouped(check.cases)) { group in
                        reviewExample(group.first)
                        if !group.others.isEmpty {
                            let key = "\(check.trial)-\(group.id)"
                            let expanded = expandedReviewGroups.contains(key)
                            Button {
                                if expanded { expandedReviewGroups.remove(key) }
                                else { expandedReviewGroups.insert(key) }
                            } label: {
                                HStack {
                                    Text(expanded
                                         ? (polish ? "Zwiń przykłady" : "Collapse examples")
                                         : (polish ? "Pozostałe przykłady (\(group.others.count))" : "More examples (\(group.others.count))"))
                                    Spacer()
                                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                                }
                                .font(.caption.weight(.semibold))
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(NestraTheme.ink)
                            .accessibilityIdentifier("climb-more-cases-\(group.id)")
                            if expanded {
                                ForEach(group.others) { reviewExample($0) }
                            }
                        }
                    }
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-trial-review-evidence")
    }

    private func reviewExample(_ reviewCase: ClimbReviewCase) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(reviewCase.id)
                .font(.caption2.monospaced().weight(.semibold))
                .foregroundStyle(NestraTheme.rose)
            Text(polish ? "„\(reviewCase.message)”" : "\"\(reviewCase.message)\"")
                .font(.caption)
                .foregroundStyle(NestraTheme.ink)
                .fixedSize(horizontal: false, vertical: true)
            Text(
                polish
                    ? "Oczekiwano: \(HillClimbPresentation.routingActionLabel(reviewCase.expected, polish: true)) · Otrzymano: \(HillClimbPresentation.routingActionLabel(reviewCase.actual, polish: true))"
                    : "Expected: \(HillClimbPresentation.routingActionLabel(reviewCase.expected, polish: false)) · Actual: \(HillClimbPresentation.routingActionLabel(reviewCase.actual, polish: false))"
            )
            .font(.caption2)
            .foregroundStyle(NestraTheme.muted)
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("climb-trial-review-case-\(reviewCase.id)")
    }

    private var agentContributionCard: some View {
        let unit = snapshot.objective.unit
        let positiveTotal = max(0.0001, snapshot.agents.reduce(0.0) { $0 + max(0, $1.gain) })

        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text(polish ? "Wkład autorów" : "Agent contributions")
                    .font(.headline)
                Text(polish
                     ? "Suma zysku z przyjętych prób i pełne mianowniki w tej misji"
                     : "Total gain from kept trials and full denominators in this mission")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }

            if snapshot.agents.isEmpty {
                Text(polish ? "Brak danych o autorach." : "No agent data yet.")
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
            } else {
                ForEach(snapshot.agents) { agent in
                    let color = ClimbAuthorStyle.color(for: agent.author)
                    let name = HillClimbPresentation.authorDisplayName(agent.author)
                    let barFraction = snapshot.hasAcceptedImprovement && agent.gain > 0
                        ? min(1.0, max(0.04, agent.gain / positiveTotal))
                        : 0.0

                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("\(ClimbAuthorStyle.symbolGlyph(for: agent.author)) \(name)")
                                .font(.subheadline.bold())
                                .foregroundStyle(color)
                            Spacer()
                            Text(HillClimbPresentation.formatSignedGain(agent.gain, unit: unit, polish: polish))
                                .font(.subheadline.bold().monospacedDigit())
                        }
                        GeometryReader { proxy in
                            Capsule()
                                .fill(NestraTheme.secondarySurface)
                                .overlay(alignment: .leading) {
                                    Capsule()
                                        .fill(color)
                                        .frame(width: proxy.size.width * barFraction)
                                }
                        }
                        .frame(height: 8)

                        Text(HillClimbPresentation.acceptanceText(for: agent, polish: polish))
                            .font(.caption.weight(.medium))
                            .foregroundStyle(NestraTheme.ink)

                        HStack(spacing: 10) {
                            Text("\(polish ? "Mediana" : "Median"): \(HillClimbPresentation.medianGainText(for: agent, unit: unit, polish: polish))")
                            Text("·")
                            Text(HillClimbPresentation.timeShareText(for: agent, totalElapsedS: snapshot.elapsedS, polish: polish))
                        }
                        .font(.caption)
                        .foregroundStyle(NestraTheme.muted)

                        Text(
                            polish
                                ? "Rozpoczęte: \(agent.attempts) · Rozstrzygnięte: \(agent.valid) · Awarie lab.: \(agent.infra) · Przerwane: \(agent.interrupted)"
                                : "Started: \(agent.attempts) · Resolved: \(agent.valid) · Lab errors: \(agent.infra) · Interrupted: \(agent.interrupted)"
                        )
                        .font(.caption2)
                        .foregroundStyle(NestraTheme.muted)
                        if agent.reviews > 0 {
                            Text(polish ? "Recenzje: \(agent.reviews) · Odrzucone zmiany: \(agent.vetoes)"
                                        : "Reviews: \(agent.reviews) · Vetoes: \(agent.vetoes)")
                                .font(.caption)
                                .foregroundStyle(NestraTheme.muted)
                        }
                    }
                    .padding(12)
                    .background(NestraTheme.secondarySurface.opacity(0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .accessibilityElement(children: .combine)
                }

                if snapshot.overheadElapsedS >= 1 {
                    Text(
                        polish
                            ? "Czas poza zakończonymi próbami: \(HillClimbPresentation.formatDuration(snapshot.overheadElapsedS, polish: true))."
                            : "Time outside completed trials: \(HillClimbPresentation.formatDuration(snapshot.overheadElapsedS, polish: false))."
                    )
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
                }
            }

            Text(HillClimbPresentation.nonWinnerFootnote(polish: polish))
                .font(.caption2)
                .foregroundStyle(NestraTheme.muted)
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-agents-card")
    }

    private var accessibleHistoryTable: some View {
        let unit = snapshot.objective.unit
        return DisclosureGroup(isExpanded: $showHistoryTable) {
            if snapshot.trials.isEmpty {
                Text(polish ? "Brak zarejestrowanych prób." : "No trials recorded yet.")
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
                    .padding(.top, 8)
            } else {
                LazyVStack(alignment: .leading, spacing: 8) {
                    ForEach(snapshot.trials) { trial in
                        let repairTarget = reviewCheckByTrial[trial.trial]?.repairOf
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(repairTarget.map { "#\(trial.trial)↺\($0)" } ?? "#\(trial.trial)")
                                .font(.caption.bold().monospacedDigit())
                                .frame(minWidth: 28, alignment: .leading)
                            Text(HillClimbPresentation.authorDisplayName(trial.author))
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(ClimbAuthorStyle.color(for: trial.author))
                                .frame(width: 46, alignment: .leading)
                            Text(HillClimbPresentation.formatMetric(trial.score, unit: unit, polish: polish))
                                .font(.caption.monospacedDigit())
                                .frame(maxWidth: .infinity, alignment: .leading)
                            Text(HillClimbPresentation.outcomeLabel(trial.outcome, polish: polish))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(ClimbAuthorStyle.outcomeColor(trial.outcome))
                            Text(HillClimbPresentation.formatMetric(trial.after, unit: unit, polish: polish))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(NestraTheme.muted)
                        }
                        .padding(.vertical, 4)
                        .accessibilityElement(children: .combine)
                        if trial.trial != snapshot.trials.last?.trial {
                            Divider()
                        }
                    }
                }
                .padding(.top, 8)
            }
        } label: {
            Label(
                polish ? "Tabela wszystkich prób (\(snapshot.trials.count))" : "All trials table (\(snapshot.trials.count))",
                systemImage: "tablecells"
            )
            .font(.subheadline.weight(.semibold))
        }
        .nestraCard()
        .accessibilityIdentifier("climb-history-table-toggle")
    }

    private var ownerControlsCard: some View {
        let actions = HillClimbPresentation.availableActions(for: snapshot)
        let canDecide = online && item.node.hasScope("decide")

        return VStack(alignment: .leading, spacing: 12) {
            Label(polish ? "Sterowanie właściciela" : "Owner controls", systemImage: "checkmark.shield")
                .font(.headline)

            if let actionNotice {
                Label(actionNotice, systemImage: "checkmark.circle.fill")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(NestraTheme.emerald)
                    .accessibilityIdentifier("climb-action-notice")
            }

            if let actionError {
                Label(actionError, systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(NestraTheme.rose)
                    .accessibilityIdentifier("climb-action-error")
            }

            if actions.isEmpty {
                Text(polish
                     ? "Brak dalszych akcji sterujących dla bieżącego stanu misji."
                     : "No further control actions are available for this mission state.")
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
            } else {
                ForEach(actions, id: \.self) { action in
                    let conf = HillClimbPresentation.confirmation(for: action, polish: polish)
                    Button {
                        pendingAction = action
                    } label: {
                        Label(
                            HillClimbPresentation.actionTitle(action, polish: polish),
                            systemImage: HillClimbPresentation.actionSymbol(action)
                        )
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(
                        action == .keep || action == .resume
                            ? NestraPrimaryButtonStyle(tint: nil)
                            : NestraPrimaryButtonStyle(tint: conf.isDestructive ? NestraTheme.rose : NestraTheme.amber)
                    )
                    .disabled(!canDecide || isMutating)
                    .accessibilityIdentifier("climb-action-\(action.rawValue)")
                }
            }

            if !online {
                Text(polish
                     ? "Offline · Połącz z Makiem, aby sterować misją."
                     : "Offline · Reconnect to your Mac to control this mission.")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.amber)
            } else if !item.node.hasScope("decide") {
                Text(polish
                     ? "To urządzenie ma dostęp tylko do odczytu."
                     : "This device has read-only access.")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.muted)
            }
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-controls-card")
    }

    private func performOwnerAction(_ action: ClimbOwnerAction) async {
        guard !isMutating else { return }
        isMutating = true
        actionError = nil
        actionNotice = nil
        defer { isMutating = false }
        do {
            _ = try await coordinator.performClimbAction(
                on: item.node,
                runKey: item.run.runKey,
                action: action,
                seq: snapshot.seq,
                polish: polish
            )
            NestraHaptics.success()
            actionNotice = polish
                ? "Zatwierdzono: \(HillClimbPresentation.actionTitle(action, polish: true))."
                : "Confirmed: \(HillClimbPresentation.actionTitle(action, polish: false))."
            await onRefresh()
        } catch {
            NestraHaptics.warning()
            actionError = HillClimbPresentation.errorMessage(for: error, polish: polish)
        }
    }
}

// MARK: - 0.27 App Performance Card (p50/p95, Phases, Memory/Hitches, Protected Guards)

private struct ClimbAppPerformanceCard: View {
    let snapshot: ClimbSnapshot
    let selectedTrial: ClimbTrial?
    let trialPoints: [ClimbPerformanceTrialPoint]
    let polish: Bool
    let onSelectTrial: (Int) -> Void

    private var activePerf: ClimbAppPerformance? {
        selectedTrial?.appPerformance ?? snapshot.appPerformance ?? snapshot.trials.last(where: { $0.appPerformance != nil })?.appPerformance
    }

    private var isShowingSelectedTrial: Bool {
        selectedTrial?.appPerformance != nil
    }

    private var measuredTrialPoints: [ClimbPerformanceTrialPoint] {
        trialPoints.filter(\.hasMeasurement)
    }

    private var memorySeries: [ClimbPerformanceTrialPoint] {
        trialPoints.filter { $0.memoryMb != nil }
    }

    private var hitchSeries: [ClimbPerformanceTrialPoint] {
        trialPoints.filter { $0.hitchesMsPerMin != nil }
    }

    private var targetMs: Double? {
        snapshot.objective.unit.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "ms"
            ? snapshot.objective.target
            : nil
    }

    private static let phasePalette: [Color] = [
        NestraTheme.cyan,
        NestraTheme.astra,
        NestraTheme.emerald,
        NestraTheme.amber,
        NestraTheme.rose,
        NestraTheme.muted
    ]

    var body: some View {
        if let perf = activePerf {
            let phases = HillClimbPresentation.sortedPhases(for: perf, polish: polish)

            VStack(alignment: .leading, spacing: 14) {
                headerSection(perf: perf)

                if let trial = selectedTrial, trial.appPerformance == nil {
                    Label(
                        polish
                            ? "Próba #\(trial.trial): brak pomiaru wydajności — pokazano podsumowanie misji."
                            : "Trial #\(trial.trial): no performance measurement — showing mission summary.",
                        systemImage: "exclamationmark.triangle"
                    )
                    .font(.caption)
                    .foregroundStyle(NestraTheme.amber)
                }

                kpiStrip(perf: perf)

                if !measuredTrialPoints.isEmpty {
                    p50p95TrialChart(points: measuredTrialPoints)
                } else {
                    singleSummaryChart(perf: perf)
                }

                if !phases.isEmpty {
                    phaseBreakdownSection(phases: phases)
                }

                resourceMetricsSection(perf: perf)

                if !snapshot.objective.guards.isEmpty {
                    guardsSection
                }
            }
            .nestraCard()
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("climb-app-performance-card")
        }
    }

    private func headerSection(perf: ClimbAppPerformance) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 8) {
                Label(
                    polish ? "Wydajność aplikacji" : "App performance",
                    systemImage: "gauge.with.dots.needle.67percent"
                )
                .font(.headline)
                .foregroundStyle(NestraTheme.ink)
                Spacer()
                if isShowingSelectedTrial, let trial = selectedTrial {
                    Text(polish ? "Próba #\(trial.trial)" : "Trial #\(trial.trial)")
                        .font(.caption2.bold().monospacedDigit())
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(NestraTheme.cyan.opacity(0.12), in: Capsule())
                } else {
                    Text(polish ? "Misja" : "Mission")
                        .font(.caption2.bold())
                        .foregroundStyle(NestraTheme.muted)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(NestraTheme.secondarySurface, in: Capsule())
                }
            }

            Text(HillClimbPresentation.scenarioLabel(perf.scenario, polish: polish))
                .font(.subheadline.weight(.medium))
                .foregroundStyle(NestraTheme.muted)

            HStack(spacing: 8) {
                Label(
                    HillClimbPresentation.performanceVerificationLabel(perf, polish: polish),
                    systemImage: perf.deviceVerified ? "checkmark.seal.fill" : "iphone.gen3"
                )
                .font(.caption2.weight(.semibold))
                .foregroundStyle(perf.deviceVerified ? NestraTheme.emerald : NestraTheme.amber)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background((perf.deviceVerified ? NestraTheme.emerald : NestraTheme.amber).opacity(0.12), in: Capsule())

                if !perf.source.isEmpty {
                    Text(HillClimbPresentation.sourceLabel(perf.source, polish: polish))
                        .font(.caption2)
                        .foregroundStyle(NestraTheme.muted)
                }
            }
        }
    }

    private func kpiStrip(perf: ClimbAppPerformance) -> some View {
        HStack(spacing: 8) {
            metricTile(
                title: "p50",
                value: HillClimbPresentation.formatMetric(perf.p50Ms, unit: "ms", polish: polish),
                tint: NestraTheme.cyan
            )
            metricTile(
                title: "p95",
                value: HillClimbPresentation.formatMetric(perf.p95Ms, unit: "ms", polish: polish),
                tint: targetMs.map { perf.p95Ms <= $0 ? NestraTheme.emerald : NestraTheme.astra } ?? NestraTheme.astra
            )
            metricTile(
                title: polish ? "Pomiary" : "Samples",
                value: String(perf.samples),
                tint: NestraTheme.ink
            )
        }
    }

    private func p50p95TrialChart(points: [ClimbPerformanceTrialPoint]) -> some View {
        let xMax = max(1, max(snapshot.objective.maxTrials, snapshot.trials.count))
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 12) {
                HStack(spacing: 4) {
                    Circle().fill(NestraTheme.astra).frame(width: 7, height: 7)
                    Text("p95")
                }
                HStack(spacing: 4) {
                    Circle().fill(NestraTheme.cyan).frame(width: 7, height: 7)
                    Text("p50")
                }
                if let targetMs {
                    Text("┄ \(polish ? "Cel" : "Target") ≤ \(HillClimbPresentation.formatMetric(targetMs, unit: "ms", polish: polish))")
                        .foregroundStyle(NestraTheme.emerald)
                }
            }
            .font(.caption2.weight(.medium))
            .foregroundStyle(NestraTheme.muted)

            Chart {
                if let targetMs {
                    RuleMark(y: .value("Target", targetMs))
                        .foregroundStyle(NestraTheme.emerald)
                        .lineStyle(StrokeStyle(lineWidth: 1.4, dash: [5, 3]))
                }
                if let sel = selectedTrial?.trial {
                    RuleMark(x: .value("Selected", sel))
                        .foregroundStyle(NestraTheme.ink.opacity(0.22))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [2, 2]))
                }
                ForEach(points) { point in
                    if let p95 = point.p95Ms {
                        LineMark(
                            x: .value("Trial", point.trial),
                            y: .value("ms", p95),
                            series: .value("Percentile", "p95")
                        )
                        .foregroundStyle(NestraTheme.astra)
                        .lineStyle(StrokeStyle(lineWidth: 2))
                        PointMark(
                            x: .value("Trial", point.trial),
                            y: .value("ms", p95)
                        )
                        .foregroundStyle(NestraTheme.astra)
                        .symbolSize(selectedTrial?.trial == point.trial ? 70 : 34)
                    }
                    if let p50 = point.p50Ms {
                        LineMark(
                            x: .value("Trial", point.trial),
                            y: .value("ms", p50),
                            series: .value("Percentile", "p50")
                        )
                        .foregroundStyle(NestraTheme.cyan)
                        .lineStyle(StrokeStyle(lineWidth: 1.8, dash: [4, 2]))
                        PointMark(
                            x: .value("Trial", point.trial),
                            y: .value("ms", p50)
                        )
                        .foregroundStyle(NestraTheme.cyan)
                        .symbolSize(selectedTrial?.trial == point.trial ? 56 : 26)
                    }
                }
            }
            .chartXScale(domain: 1...xMax)
            .chartYAxisLabel("ms")
            .chartOverlay { proxy in
                GeometryReader { geo in
                    Rectangle()
                        .fill(.clear)
                        .contentShape(Rectangle())
                        .onTapGesture { location in
                            guard let frame = proxy.plotFrame else { return }
                            let relX = location.x - geo[frame].origin.x
                            guard let tappedX: Double = proxy.value(atX: relX) else { return }
                            if let nearest = points.min(by: { abs(Double($0.trial) - tappedX) < abs(Double($1.trial) - tappedX) }) {
                                onSelectTrial(nearest.trial)
                            }
                        }
                }
            }
            .frame(height: 148)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(polish ? "Wykres opóźnień p50 i p95 w próbach" : "p50 and p95 latency chart across trials")
            .accessibilityIdentifier("climb-app-performance-chart")
        }
    }

    private func singleSummaryChart(perf: ClimbAppPerformance) -> some View {
        Chart {
            BarMark(x: .value("Metric", "p50"), y: .value("ms", perf.p50Ms))
                .foregroundStyle(NestraTheme.cyan)
                .cornerRadius(6)
            BarMark(x: .value("Metric", "p95"), y: .value("ms", perf.p95Ms))
                .foregroundStyle(NestraTheme.astra)
                .cornerRadius(6)
            if let targetMs {
                RuleMark(y: .value("Target", targetMs))
                    .foregroundStyle(NestraTheme.emerald)
                    .lineStyle(StrokeStyle(lineWidth: 1.4, dash: [5, 3]))
            }
        }
        .chartYAxisLabel("ms")
        .frame(height: 120)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(polish ? "Wykres p50 i p95" : "p50 and p95 latency chart")
        .accessibilityIdentifier("climb-app-performance-chart")
    }

    private func phaseBreakdownSection(phases: [ClimbPerformancePhaseItem]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(polish ? "Podział czasu na etapy" : "Latency phase breakdown")
                .font(.subheadline.bold())

            GeometryReader { proxy in
                HStack(spacing: 2) {
                    ForEach(Array(phases.enumerated()), id: \.element.id) { index, phase in
                        let color = Self.phasePalette[index % Self.phasePalette.count]
                        RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .fill(color)
                            .frame(width: max(6, proxy.size.width * phase.share))
                    }
                }
            }
            .frame(height: 10)
            .clipShape(Capsule())

            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(phases.enumerated()), id: \.element.id) { index, phase in
                    let color = Self.phasePalette[index % Self.phasePalette.count]
                    let pct = Int((phase.share * 100.0).rounded())
                    HStack(spacing: 8) {
                        Circle()
                            .fill(color)
                            .frame(width: 8, height: 8)
                        Text(phase.label)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(NestraTheme.ink)
                        Spacer()
                        Text("\(HillClimbPresentation.formatMetric(phase.milliseconds, unit: "ms", polish: polish)) (\(pct)%)")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(NestraTheme.muted)
                    }
                }
            }
        }
        .padding(12)
        .background(NestraTheme.secondarySurface.opacity(0.6), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-app-performance-phases")
    }

    private func resourceMetricsSection(perf: ClimbAppPerformance) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                metricTile(
                    title: polish ? "Pamięć" : "Memory",
                    value: perf.memoryMb.map { HillClimbPresentation.formatMetric($0, unit: "MB", polish: polish) }
                        ?? (polish ? "brak pomiaru" : "No data"),
                    tint: perf.memoryMb == nil ? NestraTheme.muted : NestraTheme.ink
                )
                metricTile(
                    title: polish ? "Przycięcia" : "Hitches",
                    value: perf.hitchesMsPerMin.map { HillClimbPresentation.formatMetric($0, unit: "ms/min", polish: polish) }
                        ?? (polish ? "brak pomiaru" : "No data"),
                    tint: perf.hitchesMsPerMin == nil ? NestraTheme.muted : NestraTheme.ink
                )
                if let energy = perf.energy {
                    metricTile(
                        title: polish ? "Energia" : "Energy",
                        value: HillClimbPresentation.formatMetric(energy, unit: "", polish: polish),
                        tint: NestraTheme.ink
                    )
                }
            }

            if memorySeries.count >= 2 || hitchSeries.count >= 2 {
                HStack(spacing: 10) {
                    if memorySeries.count >= 2 {
                        miniTrendChart(
                            title: polish ? "Pamięć (MB)" : "Memory (MB)",
                            points: memorySeries.compactMap { pt in pt.memoryMb.map { (pt.trial, $0) } },
                            tint: NestraTheme.cyan
                        )
                    }
                    if hitchSeries.count >= 2 {
                        miniTrendChart(
                            title: polish ? "Przycięcia (ms/min)" : "Hitches (ms/min)",
                            points: hitchSeries.compactMap { pt in pt.hitchesMsPerMin.map { (pt.trial, $0) } },
                            tint: NestraTheme.amber
                        )
                    }
                }
            }
        }
    }

    private func miniTrendChart(title: String, points: [(trial: Int, value: Double)], tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption2.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
            Chart(points, id: \.trial) { item in
                BarMark(
                    x: .value("Trial", item.trial),
                    y: .value("Value", item.value)
                )
                .foregroundStyle(selectedTrial?.trial == item.trial ? NestraTheme.ink : tint)
                .cornerRadius(3)
            }
            .chartXAxis(.hidden)
            .chartYAxis(.hidden)
            .frame(height: 52)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var guardsSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(polish ? "Chronione przed regresją" : "Regression guards")
                .font(.caption.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
            ForEach(snapshot.objective.guards, id: \.self) { guardText in
                Label(guardText, systemImage: "checkmark.shield.fill")
                    .font(.caption)
                    .foregroundStyle(NestraTheme.emerald)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.5), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-app-performance-guards")
    }

    private func metricTile(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(NestraTheme.muted)
            Text(value)
                .font(.subheadline.bold().monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

// MARK: - 0.28 Efficiency Card (Quality vs Token Cost, Coverage, Role Breakdown)

@AxisContentBuilder
private func efficiencyXAxis(_ series: ClimbEfficiencyChartSeries, polish: Bool) -> some AxisContent {
    AxisMarks(position: .bottom, values: .automatic(desiredCount: 4)) { value in
        if let x = value.as(Double.self), series.isNumericTokenTick(x) {
            AxisGridLine()
            AxisValueLabel {
                Text(compactTokenTick(x, polish: polish))
                    .font(.caption2.monospacedDigit())
            }
        }
    }
    if let band = series.missingTokenBandX {
        AxisMarks(position: .bottom, values: [band]) { _ in
            AxisValueLabel(collisionResolution: .disabled) {
                Text(polish ? "Brak" : "None")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(NestraTheme.amber)
            }
        }
    }
}

@AxisContentBuilder
private func efficiencyYAxis(_ series: ClimbEfficiencyChartSeries, polish: Bool) -> some AxisContent {
    AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { value in
        if let y = value.as(Double.self), series.isNumericScoreTick(y) {
            AxisGridLine()
            AxisValueLabel()
        }
    }
    if let band = series.missingScoreBandY {
        AxisMarks(position: .leading, values: [band]) { _ in
            AxisValueLabel(collisionResolution: .disabled) {
                Text(polish ? "Brak" : "None")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(NestraTheme.amber)
            }
        }
    }
}

private func compactTokenTick(_ value: Double, polish: Bool) -> String {
    let rounded = max(0, value)
    if rounded >= 1000 {
        let k = rounded / 1000.0
        let raw = String(format: "%.2g", locale: Locale(identifier: "en_US_POSIX"), k)
        let localized = polish ? raw.replacingOccurrences(of: ".", with: ",") : raw
        return "\(localized)k"
    }
    return String(Int(rounded.rounded()))
}

private struct ClimbEfficiencyCard: View {
    let snapshot: ClimbSnapshot
    let efficiency: ClimbEfficiency
    let series: ClimbEfficiencyChartSeries?
    let selectedTrial: ClimbTrial?
    let polish: Bool
    let onSelectTrial: (Int) -> Void

    private var failedCallCount: Int {
        snapshot.calls.filter { $0.failure != nil }.count
    }

    var body: some View {
        let coverageNotice = HillClimbPresentation.efficiencyCoverageNotice(
            for: efficiency,
            calls: snapshot.calls,
            polish: polish
        )
        let incompleteOrUnverified = !efficiency.hasCompleteTelemetry || efficiency.verifiedSuccesses == 0 || failedCallCount > 0

        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .center, spacing: 8) {
                Label(
                    polish ? "Jakość a koszt tokenów" : "Quality vs token cost",
                    systemImage: "chart.dots.scatter"
                )
                .font(.headline)
                .foregroundStyle(NestraTheme.ink)
                Spacer()
                if !efficiency.policy.isEmpty {
                    Text(HillClimbPresentation.contextPolicyLabel(efficiency.policy, polish: polish))
                        .font(.caption2.bold())
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(NestraTheme.cyan.opacity(0.12), in: Capsule())
                }
            }

            HStack(alignment: .top, spacing: 8) {
                Image(systemName: incompleteOrUnverified ? "exclamationmark.triangle.fill" : "info.circle.fill")
                    .foregroundStyle(incompleteOrUnverified ? NestraTheme.amber : NestraTheme.cyan)
                    .font(.caption)
                    .padding(.top, 2)
                Text(coverageNotice)
                    .font(.caption)
                    .foregroundStyle(incompleteOrUnverified ? NestraTheme.amber : NestraTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                (incompleteOrUnverified ? NestraTheme.amber : NestraTheme.cyan).opacity(0.10),
                in: RoundedRectangle(cornerRadius: 12, style: .continuous)
            )
            .accessibilityIdentifier("climb-efficiency-coverage-notice")

            LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)], spacing: 8) {
                kpiTile(
                    title: polish ? "Tokeny" : "Tokens",
                    value: HillClimbPresentation.formatEfficiencyTotalTokens(efficiency, polish: polish),
                    tint: efficiency.hasCompleteTelemetry ? NestraTheme.ink : NestraTheme.amber
                )
                kpiTile(
                    title: polish ? "Tokeny / sukces" : "Tokens / success",
                    value: HillClimbPresentation.formatTokensPerSuccess(efficiency, polish: polish),
                    tint: efficiency.canReportTokensPerSuccess ? NestraTheme.emerald : NestraTheme.muted
                )
                kpiTile(
                    title: polish ? "Pokrycie telemetrią" : "Telemetry coverage",
                    value: "\(efficiency.reported)/\(efficiency.calls)",
                    tint: efficiency.hasCompleteTelemetry ? NestraTheme.emerald : NestraTheme.amber
                )
                kpiTile(
                    title: polish ? "Koszt USD" : "Cost USD",
                    value: HillClimbPresentation.formatCostUsd(efficiency, polish: polish),
                    tint: efficiency.canReportCostUsd ? NestraTheme.ink : NestraTheme.muted
                )
            }

            if let series {
                qualityVsTokenChart(series: series)
            }

            if !efficiency.byRole.isEmpty {
                roleBreakdownSection
            }

            if !snapshot.calls.isEmpty {
                HStack(spacing: 8) {
                    Label(
                        polish
                            ? "Wywołania dostawców: \(snapshot.calls.count) · Awarie: \(failedCallCount)"
                            : "Provider calls: \(snapshot.calls.count) · Failures: \(failedCallCount)",
                        systemImage: failedCallCount > 0 ? "exclamationmark.circle" : "checkmark.circle"
                    )
                    .font(.caption)
                    .foregroundStyle(failedCallCount > 0 ? NestraTheme.amber : NestraTheme.muted)
                }
            }

            Text(HillClimbPresentation.efficiencyNonRankingFootnote(polish: polish))
                .font(.caption2)
                .foregroundStyle(NestraTheme.muted)
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-efficiency-card")
    }

    private func qualityVsTokenChart(series: ClimbEfficiencyChartSeries) -> some View {
        let unit = snapshot.objective.unit
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 12) {
                Text("● Astra").foregroundStyle(NestraTheme.astra)
                Text("◆ Neon").foregroundStyle(NestraTheme.neon)
                Text("┄ \(polish ? "Cel" : "Target")").foregroundStyle(NestraTheme.emerald)
                if series.hasMissingTokens || series.hasMissingScores {
                    Text("× \(polish ? "Brak danych" : "Missing")").foregroundStyle(NestraTheme.amber)
                }
            }
            .font(.caption2.weight(.medium))

            Chart {
                RuleMark(y: .value("Target", snapshot.objective.target))
                    .foregroundStyle(NestraTheme.emerald)
                    .lineStyle(StrokeStyle(lineWidth: 1.4, dash: [5, 3]))

                if let baseline = snapshot.baseline {
                    RuleMark(y: .value("Baseline", baseline))
                        .foregroundStyle(NestraTheme.muted.opacity(0.6))
                        .lineStyle(StrokeStyle(lineWidth: 1.1, dash: [2, 3]))
                }

                if let sepX = series.missingTokenSeparatorX {
                    RuleMark(x: .value("MissingTokenSep", sepX))
                        .foregroundStyle(NestraTheme.amber.opacity(0.55))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                }

                if let sepY = series.missingScoreSeparatorY {
                    RuleMark(y: .value("MissingScoreSep", sepY))
                        .foregroundStyle(NestraTheme.amber.opacity(0.55))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                }

                ForEach(series.points) { item in
                    let isSelected = selectedTrial?.trial == item.point.trial
                    PointMark(
                        x: .value("Tokens", item.plottedX),
                        y: .value("Quality", item.plottedY)
                    )
                    .symbol {
                        ClimbPointGlyph(
                            author: item.point.author,
                            outcome: item.point.parsedOutcome,
                            isMissingMetric: item.isMissingTokens || item.isMissingScore,
                            selected: isSelected,
                            dimmed: false,
                            compact: false
                        )
                    }
                }
            }
            .chartXScale(domain: series.xMin...series.xMax)
            .chartYScale(domain: series.yMin...series.yMax)
            .chartXAxis { efficiencyXAxis(series, polish: polish) }
            .chartYAxis { efficiencyYAxis(series, polish: polish) }
            .chartXAxisLabel(polish ? "Tokeny próby" : "Trial tokens")
            .chartYAxisLabel("\(HillClimbPresentation.metricLabel(snapshot.objective.metric, polish: polish)) (\(unit))")
            .chartOverlay { proxy in
                GeometryReader { geo in
                    Rectangle()
                        .fill(.clear)
                        .contentShape(Rectangle())
                        .onTapGesture { location in
                            guard let frame = proxy.plotFrame else { return }
                            let origin = geo[frame].origin
                            let relX = location.x - origin.x
                            let relY = location.y - origin.y
                            guard let xVal: Double = proxy.value(atX: relX),
                                  let yVal: Double = proxy.value(atY: relY),
                                  let nearest = series.nearestTrial(toX: xVal, yVal: yVal) else { return }
                            onSelectTrial(nearest)
                        }
                }
            }
            .frame(height: 184)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(polish ? "Wykres jakości względem kosztu tokenów" : "Quality versus token cost scatter chart")
            .accessibilityValue(
                polish
                    ? "\(series.points.count) prób, pokrycie telemetrią \(efficiency.reported) z \(efficiency.calls) wywołań."
                    : "\(series.points.count) trials, telemetry coverage \(efficiency.reported) of \(efficiency.calls) calls."
            )
            .accessibilityIdentifier("climb-efficiency-chart")
        }
    }

    private var roleBreakdownSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(polish ? "Koszt według roli" : "Token breakdown by role")
                .font(.subheadline.bold())

            ForEach(efficiency.byRole) { row in
                let authorName = HillClimbPresentation.authorDisplayName(row.author)
                let color = ClimbAuthorStyle.color(for: row.author)
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(HillClimbPresentation.efficiencyRoleLabel(row.role, polish: polish))
                                .font(.caption.bold())
                                .foregroundStyle(NestraTheme.ink)
                            Text("\(ClimbAuthorStyle.symbolGlyph(for: row.author)) \(authorName)")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(color)
                        }
                        Text(
                            polish
                                ? "Telemetria: \(row.reported)/\(row.calls) wywołań"
                                : "Telemetry: \(row.reported)/\(row.calls) calls"
                        )
                        .font(.caption2)
                        .foregroundStyle(row.reported < row.calls ? NestraTheme.amber : NestraTheme.muted)
                    }
                    Spacer()
                    Text(
                        row.hasCompleteCoverage
                            ? HillClimbPresentation.formatTokenCount(row.tokens, polish: polish)
                            : (row.tokens.map { "≥ \(HillClimbPresentation.formatTokenCount($0, polish: polish))" }
                               ?? (polish ? "brak pełnych danych" : "Incomplete"))
                    )
                    .font(.caption.bold().monospacedDigit())
                    .foregroundStyle(row.hasCompleteCoverage ? NestraTheme.ink : NestraTheme.amber)
                }
                .padding(10)
                .background(NestraTheme.secondarySurface.opacity(0.55), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .accessibilityElement(children: .combine)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-efficiency-roles")
    }

    private func kpiTile(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(NestraTheme.muted)
            Text(value)
                .font(.subheadline.bold().monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

// MARK: - 0.33 Evidence-Backed Review & Repair Card

private struct ClimbReviewEvidenceCard: View {
    let snapshot: ClimbSnapshot
    let selectedTrial: ClimbTrial?
    let trialById: [Int: ClimbTrial]
    let polish: Bool
    let onSelectTrial: (Int) -> Void

    var body: some View {
        let summary = HillClimbPresentation.reviewEvidenceSummary(for: snapshot)

        VStack(alignment: .leading, spacing: 12) {
            Label(
                polish ? "Recenzje i poprawki" : "Reviews and repairs",
                systemImage: "checkmark.shield"
            )
            .font(.headline)
            .foregroundStyle(NestraTheme.ink)

            HStack(spacing: 8) {
                kpiTile(
                    title: polish ? "Błędy" : "Issues",
                    value: String(summary.uniqueCaseCount),
                    tint: summary.reproducedCount > 0 ? NestraTheme.rose : NestraTheme.muted
                )
                kpiTile(
                    title: polish ? "Do oceny" : "To review",
                    value: String(summary.unconfirmedVetoCount),
                    tint: summary.unconfirmedVetoCount > 0 ? NestraTheme.amber : NestraTheme.muted
                )
                kpiTile(
                    title: polish ? "Naprawy" : "Repairs",
                    value: "\(summary.repairedKeptCount)/\(summary.repairCount)",
                    tint: summary.repairedKeptCount > 0 ? NestraTheme.emerald : NestraTheme.muted
                )
            }

            VStack(alignment: .leading, spacing: 8) {
                ForEach(snapshot.reviewChecks) { check in
                    let isSelectable = trialById[check.trial] != nil
                    if isSelectable {
                        Button {
                            onSelectTrial(check.trial)
                        } label: {
                            checkRow(check)
                        }
                        .buttonStyle(.plain)
                        .accessibilityElement(children: .combine)
                        .accessibilityIdentifier("climb-review-check-\(check.trial)")
                    } else {
                        checkRow(check)
                            .accessibilityElement(children: .combine)
                            .accessibilityIdentifier("climb-review-check-\(check.trial)")
                    }
                }
            }

            Text(HillClimbPresentation.reviewEvidenceFootnote(polish: polish))
                .font(.caption2)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .nestraCard()
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("climb-review-evidence-card")
    }

    private func checkRow(_ check: ClimbReviewCheck) -> some View {
        let tone = HillClimbPresentation.reviewEvidenceTone(check.evidence)
        let badgeColor = ClimbAuthorStyle.evidenceColor(tone)
        let outcomeColor = ClimbAuthorStyle.reviewOutcomeColor(check.outcome)
        let isSelected = selectedTrial?.trial == check.trial
        let isSimplePassed = check.normalizedVerdict == "approved"
            && check.normalizedEvidence == "passed"
            && !check.isRepairAttempt
            && check.isKept
            && check.cases.isEmpty

        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text("#\(check.trial)")
                    .font(.caption.bold().monospacedDigit())
                    .foregroundStyle(NestraTheme.ink)
                Text("\(ClimbAuthorStyle.symbolGlyph(for: check.author)) \(HillClimbPresentation.authorDisplayName(check.author))")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(ClimbAuthorStyle.color(for: check.author))
                if !check.reviewer.isEmpty {
                    Text("→")
                        .font(.caption2)
                        .foregroundStyle(NestraTheme.muted)
                    Text(HillClimbPresentation.authorDisplayName(check.reviewer))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(ClimbAuthorStyle.color(for: check.reviewer))
                }
                if let repairOf = check.repairOf {
                    Text("↺ #\(repairOf)")
                        .font(.caption2.bold().monospacedDigit())
                        .foregroundStyle(NestraTheme.cyan)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(NestraTheme.cyan.opacity(0.12), in: Capsule())
                }
                Spacer()
                Label(
                    HillClimbPresentation.reviewEvidenceLabel(check.evidence, polish: polish),
                    systemImage: ClimbAuthorStyle.evidenceSymbol(tone)
                )
                .font(.caption2.weight(.semibold))
                .foregroundStyle(badgeColor)
                .fixedSize(horizontal: false, vertical: true)
            }

            if !isSimplePassed {
                HStack(spacing: 6) {
                    Text(HillClimbPresentation.reviewVerdictLabel(check, polish: polish))
                        .font(.caption)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Text(HillClimbPresentation.reviewOutcomeLabel(check.outcome, polish: polish))
                        .font(.caption2.bold())
                        .foregroundStyle(outcomeColor)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(outcomeColor.opacity(0.12), in: Capsule())
                }

                if let firstCase = check.cases.first {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(firstCase.id)
                                .font(.caption2.monospaced().weight(.semibold))
                                .foregroundStyle(NestraTheme.rose)
                            Text(
                                "\(HillClimbPresentation.routingActionLabel(firstCase.expected, polish: polish)) → \(HillClimbPresentation.routingActionLabel(firstCase.actual, polish: polish))"
                            )
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(NestraTheme.amber)
                            if check.cases.count > 1 {
                                Spacer()
                                Text(polish ? "+\(check.cases.count - 1) więcej" : "+\(check.cases.count - 1) more")
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(NestraTheme.muted)
                            }
                        }
                        Text(polish ? "„\(firstCase.message)”" : "\"\(firstCase.message)\"")
                            .font(.caption2)
                            .foregroundStyle(NestraTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.top, 2)
                } else if check.isUnconfirmedVeto {
                    Text(
                        polish
                            ? "Mac nie odtworzył błędu. Zmiana wymaga ręcznej oceny."
                            : "The Mac could not reproduce this issue. Manual review required."
                    )
                    .font(.caption2)
                    .foregroundStyle(NestraTheme.amber)
                } else if check.isApprovedThenGuardRejected {
                    Text(
                        polish
                            ? "Kontrola hosta odrzuciła zmianę mimo akceptacji recenzenta."
                            : "Host guard rejected despite reviewer approval."
                    )
                    .font(.caption2)
                    .foregroundStyle(NestraTheme.rose)
                }
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            NestraTheme.secondarySurface.opacity(isSelected ? 0.95 : 0.55),
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .overlay {
            if isSelected {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(NestraTheme.cyan.opacity(0.6), lineWidth: 1.2)
            }
        }
    }

    private func kpiTile(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(NestraTheme.muted)
            Text(value)
                .font(.subheadline.bold().monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}
