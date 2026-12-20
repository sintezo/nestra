import NestraCore
import SwiftUI

struct PipelineMissionCard: View {
    let pipeline: PipelineSnapshot
    let updatedAt: Date?
    let online: Bool
    let connected: Bool
    let polish: Bool
    let hasCharts: Bool
    let onOpenCharts: (() -> Void)?
    let onOpenActivity: () -> Void
    let onOpenDiff: () -> Void

    private var verdict: PipelineVerdictPresentation {
        PipelinePresentation.verdict(for: pipeline, polish: polish)
    }

    private func toneColor(_ tone: PipelineTone) -> Color {
        switch tone {
        case .verified: NestraTheme.emerald
        case .progress: NestraTheme.cyan
        case .warning: NestraTheme.amber
        case .blocked: NestraTheme.rose
        case .neutral: NestraTheme.muted
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            headerRow
            if pipeline.phase != "observe" { stageRail }
            verdictBanner
            goalAndNextAction
            if !pipeline.criteria.isEmpty {
                criteriaSection
            }
            if pipeline.phase != "observe" { budgetAndTelemetrySection }
            if let activity = pipeline.activity {
                t3ActivitySection(activity)
            }
            if pipeline.phase != "observe" {
                quickLinksRow
                macOnlyPermissionsFootnote
            }
        }
        .nestraCard(padding: 16, radius: 22)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-mission-card")
    }

    // MARK: - Header & Phase Rail

    private var headerRow: some View {
        HStack(spacing: 8) {
            Label(
                PipelinePresentation.phaseLabel(pipeline.phase, polish: polish),
                systemImage: "flag.checkered"
            )
            .font(NestraTheme.Typography.label)
            .foregroundStyle(NestraTheme.cyan)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(NestraTheme.cyan.opacity(0.12), in: Capsule())
            .accessibilityIdentifier("pipeline-phase-badge")

            let tint = toneColor(verdict.tone)
            HStack(spacing: 5) {
                if verdict.tone == .progress && online && connected {
                    LivePulseDot(color: tint)
                } else {
                    Image(systemName: pipeline.isVerifiedOutcome ? "checkmark.seal.fill" : "circle.dashed")
                        .imageScale(.small)
                        .accessibilityHidden(true)
                }
                Text(pipeline.isVerifiedOutcome
                     ? (polish ? "Zweryfikowano" : "Verified")
                     : PipelinePresentation.statusLabel(pipeline.status, polish: polish))
            }
            .font(NestraTheme.Typography.label)
            .foregroundStyle(tint)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(tint.opacity(0.12), in: Capsule())

            Spacer(minLength: 4)

            Text(HillClimbPresentation.formatDataAge(since: updatedAt, polish: polish))
                .font(.caption2)
                .foregroundStyle(online ? NestraTheme.muted : NestraTheme.amber)
                .lineLimit(1)
        }
    }

    @ViewBuilder
    private var stageRail: some View {
        let labels = PipelinePresentation.canonicalStageLabels(polish: polish)
        let activeIdx = PipelinePresentation.canonicalStageIndex(for: pipeline.phase)
        HStack(spacing: 6) {
            ForEach(Array(labels.enumerated()), id: \.offset) { idx, label in
                let isCurrent = activeIdx == idx
                let isDone = (activeIdx ?? -1) > idx || (pipeline.isVerifiedOutcome && idx <= (activeIdx ?? 4))
                let tint: Color = isDone ? NestraTheme.emerald : (isCurrent ? NestraTheme.cyan : NestraTheme.muted)
                VStack(spacing: 4) {
                    Capsule()
                        .fill(isDone || isCurrent ? tint : NestraTheme.hairline)
                        .frame(height: 4)
                    Text(label)
                        .font(.caption2.weight(isCurrent ? .semibold : .regular))
                        .foregroundStyle(isCurrent ? NestraTheme.ink : NestraTheme.muted)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(polish ? "Etap misji" : "Mission phase")
        .accessibilityValue(PipelinePresentation.phaseLabel(pipeline.phase, polish: polish))
    }

    private var verdictBanner: some View {
        let tint = toneColor(verdict.tone)
        return VStack(alignment: .leading, spacing: 4) {
            Text(verdict.title)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(tint)
            Text(verdict.detail)
                .font(.footnote)
                .foregroundStyle(NestraTheme.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("pipeline-verdict-banner")
    }

    private var goalAndNextAction: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(polish ? "Cel misji" : "Mission outcome")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Text(pipeline.pipelineId)
                    .font(.caption2.monospaced())
                    .foregroundStyle(NestraTheme.muted)
                    .lineLimit(1)
            }
            Text(pipeline.goal)
                .font(.headline)
                .fixedSize(horizontal: false, vertical: true)
            if !pipeline.nextAction.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "arrow.turn.down.right")
                        .font(.caption.bold())
                        .foregroundStyle(NestraTheme.cyan)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(polish ? "Następna akcja" : "Next action")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(NestraTheme.muted)
                        Text(PipelinePresentation.actionLabel(pipeline.nextAction, polish: polish))
                            .font(.subheadline.weight(.medium))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.top, 2)
            }
        }
    }

    // MARK: - Acceptance Criteria

    private var criteriaSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(PipelinePresentation.criteriaSummary(for: pipeline, polish: polish))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Text(pipeline.allCriteriaPassed
                     ? (polish ? "Wszystkie zaliczone" : "All passed")
                     : (polish ? "W toku" : "Pending"))
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(pipeline.allCriteriaPassed ? NestraTheme.emerald : NestraTheme.amber)
            }
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(pipeline.criteria.enumerated()), id: \.offset) { _, criterion in
                    HStack(alignment: .top, spacing: 8) {
                        Image(systemName: criterion.passed ? "checkmark.circle.fill" : "circle")
                            .font(.subheadline)
                            .foregroundStyle(criterion.passed ? NestraTheme.emerald : NestraTheme.muted)
                            .accessibilityHidden(true)
                        Text(criterion.name)
                            .font(.footnote)
                            .foregroundStyle(criterion.passed ? NestraTheme.ink : NestraTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .accessibilityElement(children: .combine)
                    .accessibilityValue(criterion.passed ? (polish ? "Zaliczone" : "Passed") : (polish ? "Oczekuje" : "Pending"))
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-criteria-list")
    }

    // MARK: - Budget & Token Coverage

    private var budgetAndTelemetrySection: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label(polish ? "Budżet czasu" : "Time budget", systemImage: "clock")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    Spacer()
                    Text(PipelinePresentation.budgetSummary(for: pipeline, polish: polish))
                        .font(.caption.weight(.semibold).monospacedDigit())
                }
                if pipeline.wallS > 0 {
                    ProgressView(value: pipeline.budgetFraction)
                        .tint(pipeline.budgetFraction >= 0.9 ? NestraTheme.amber : NestraTheme.cyan)
                    Text(PipelinePresentation.remainingBudgetLabel(for: pipeline, polish: polish))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(NestraTheme.muted)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("pipeline-budget-row")

            Divider()

            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Label(polish ? "Koszt i telemetria" : "Cost & telemetry", systemImage: "gauge.with.dots.needle.67percent")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    Spacer()
                    Text(PipelinePresentation.tokenHeadline(for: pipeline, polish: polish))
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(pipeline.hasCompleteTokenCoverage ? NestraTheme.ink : NestraTheme.amber)
                }
                Text(PipelinePresentation.tokenCoverageDetail(for: pipeline, polish: polish))
                    .font(.caption2)
                    .foregroundStyle(pipeline.hasCompleteTokenCoverage ? NestraTheme.muted : NestraTheme.amber)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("pipeline-telemetry-row")
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    // MARK: - T3 Read-Only Activity

    private func t3ActivitySection(_ activity: PipelineActivity) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Label(
                    PipelinePresentation.activitySourceBadge(activity, polish: polish),
                    systemImage: "eye"
                )
                .font(NestraTheme.Typography.label)
                .foregroundStyle(activity.connected ? NestraTheme.cyan : NestraTheme.amber)
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .background((activity.connected ? NestraTheme.cyan : NestraTheme.amber).opacity(0.12), in: Capsule())

                Spacer(minLength: 4)

                HStack(spacing: 5) {
                    if activity.connected {
                        LivePulseDot(color: NestraTheme.emerald)
                    } else {
                        Image(systemName: "wifi.slash")
                            .font(.caption2)
                            .foregroundStyle(NestraTheme.amber)
                            .accessibilityHidden(true)
                    }
                    Text(PipelinePresentation.activityFreshness(activity, polish: polish))
                        .font(.caption2)
                        .foregroundStyle(activity.connected ? NestraTheme.muted : NestraTheme.amber)
                }
            }

            HStack(spacing: 8) {
                if !activity.actor.isEmpty {
                    Text(HillClimbPresentation.authorDisplayName(activity.actor))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(ClimbAuthorStyle.color(for: activity.actor))
                }
                if !activity.phase.isEmpty {
                    Text("·")
                        .foregroundStyle(NestraTheme.muted)
                    Text(PipelinePresentation.phaseLabel(activity.phase, polish: polish))
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.ink)
                }
                Spacer(minLength: 0)
            }

            if !activity.connected {
                Label(
                    PipelinePresentation.activityDisconnectedNotice(activity, polish: polish),
                    systemImage: "exclamationmark.triangle.fill"
                )
                .font(.caption)
                .foregroundStyle(NestraTheme.amber)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("pipeline-t3-disconnected-banner")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-t3-activity")
    }

    // MARK: - Quick Links to Charts & Controls

    private var quickLinksRow: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                if hasCharts, let onOpenCharts {
                    linkChip(
                        title: polish ? "Wykresy" : "Charts",
                        symbol: "chart.xyaxis.line",
                        identifier: "pipeline-link-charts",
                        action: onOpenCharts
                    )
                }
                linkChip(
                    title: polish ? "Aktywność" : "Activity",
                    symbol: "list.bullet.rectangle",
                    identifier: "pipeline-link-activity",
                    action: onOpenActivity
                )
                linkChip(
                    title: polish ? "Zmiany" : "Diff",
                    symbol: "plus.forwardslash.minus",
                    identifier: "pipeline-link-diff",
                    action: onOpenDiff
                )
            }
        }
    }

    private func linkChip(title: String, symbol: String, identifier: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: symbol)
                .font(.caption.weight(.semibold))
                .foregroundStyle(NestraTheme.ink)
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .frame(minHeight: 44)
                .background(NestraTheme.secondarySurface, in: Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier(identifier)
    }

    private var macOnlyPermissionsFootnote: some View {
        Label(PipelinePresentation.macOnlyPermissionsNote(polish: polish), systemImage: "lock.desktopcomputer")
            .font(.caption2)
            .foregroundStyle(NestraTheme.muted)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("pipeline-mac-permissions-note")
    }
}
