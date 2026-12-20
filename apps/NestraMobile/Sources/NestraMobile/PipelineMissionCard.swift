import NestraCore
import SwiftUI

struct PipelineMissionCard: View {
    let pipeline: PipelineSnapshot
    let openQuestion: OpenQuestion?
    let canResolveOpenQuestion: Bool
    let updatedAt: Date?
    let online: Bool
    let connected: Bool
    let polish: Bool
    let hasCharts: Bool
    let onOpenCharts: (() -> Void)?
    let onOpenActivity: () -> Void
    let onOpenDiff: () -> Void
    let onResolveDecision: (() -> Void)?
    let onOpenPerfExport: (() -> Void)?

    private var verdict: PipelineVerdictPresentation {
        PipelinePresentation.verdict(for: pipeline, polish: polish)
    }

    private var blockingDecision: PipelineBlockingDecision? {
        PipelinePresentation.blockingDecision(for: pipeline, openQuestion: openQuestion, polish: polish)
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
            Text(HillClimbPresentation.formatDataAge(since: updatedAt, polish: polish))
                .font(.caption2)
                .foregroundStyle(online ? NestraTheme.muted : NestraTheme.amber)
            if pipeline.phase != "observe" { stageRail }
            if let blockingDecision {
                blockingDecisionSection(blockingDecision)
            } else {
                verdictBanner
                if !pipeline.nextAction.isEmpty && verdict.detail != PipelinePresentation.actionLabel(pipeline.nextAction, polish: polish) {
                    goalAndNextAction
                }
            }
            if !pipeline.criteria.isEmpty {
                criteriaSection
            }
            if !pipeline.deliveryItems.isEmpty { deliverySection }
            if let deviceVerified = pipeline.deviceVerified {
                deviceEvidenceSection(verified: deviceVerified)
            }
            if let queue = pipeline.queue {
                queueSection(queue)
            }
            if let learning = pipeline.learning {
                learningSection(learning)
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

            Spacer(minLength: 0)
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

    // MARK: - v0.30 Blocking Decisions & External Delivery Evidence

    private func blockingDecisionSection(_ decision: PipelineBlockingDecision) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "hand.raised.fill")
                    .foregroundStyle(NestraTheme.rose)
                    .accessibilityHidden(true)
                Text(decision.title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(NestraTheme.rose)
                Spacer(minLength: 4)
                if decision.requiresMacAuthority {
                    Text(polish ? "Tylko Mac" : "Mac only")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(NestraTheme.amber)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(NestraTheme.amber.opacity(0.14), in: Capsule())
                }
            }
            Text(decision.detail)
                .font(.footnote)
                .foregroundStyle(NestraTheme.ink)
                .fixedSize(horizontal: false, vertical: true)
            if let unlockStep = decision.unlockStep, unlockStep != decision.detail {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(polish ? "Krok odblokowujący:" : "Unlock step:")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(NestraTheme.muted)
                    Text(unlockStep)
                        .font(.caption)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if decision.canResolveInApp, canResolveOpenQuestion, let onResolveDecision {
                Button(action: onResolveDecision) {
                    Label(polish ? "Rozstrzygnij decyzję" : "Resolve decision", systemImage: "checkmark.shield")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle(tint: NestraTheme.amber))
                .accessibilityIdentifier("pipeline-resolve-decision-button")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.rose.opacity(0.10), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-blocking-decision")
    }

    private var deliverySection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label(polish ? "Dostawa i dowody" : "Delivery & evidence", systemImage: "shippingbox")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Text("\(pipeline.confirmedDeliveryCount)/\(pipeline.deliveryItems.count)")
                    .font(.caption.weight(.semibold).monospacedDigit())
                    .foregroundStyle(pipeline.confirmedDeliveryCount == pipeline.deliveryItems.count ? NestraTheme.emerald : NestraTheme.amber)
            }

            if pipeline.hasPartialDelivery {
                Label(
                    PipelinePresentation.partialDeliveryNotice(for: pipeline, polish: polish),
                    systemImage: "exclamationmark.triangle.fill"
                )
                .font(.caption)
                .foregroundStyle(NestraTheme.amber)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("pipeline-partial-delivery-banner")
            }

            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(pipeline.deliveryItems.enumerated()), id: \.offset) { _, item in
                    let tint = toneColor(PipelinePresentation.deliveryStatusTone(item))
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Image(systemName: PipelinePresentation.deliverySymbol(item))
                                .font(.subheadline)
                                .foregroundStyle(tint)
                                .accessibilityHidden(true)
                            Text(PipelinePresentation.deliveryActionLabel(item.action, polish: polish))
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(NestraTheme.ink)
                            Spacer(minLength: 4)
                            Text(PipelinePresentation.deliveryStatusLabel(item.status, polish: polish))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(tint)
                                .multilineTextAlignment(.trailing)
                        }
                        if let safeURL = item.safeExternalURL {
                            Link(destination: safeURL) {
                                HStack(spacing: 5) {
                                    Image(systemName: "arrow.up.right.square")
                                        .font(.caption)
                                    Text(PipelinePresentation.safeURLDisplayHost(safeURL))
                                        .font(.caption.monospaced())
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                }
                                .foregroundStyle(NestraTheme.cyan)
                                .padding(.vertical, 4)
                                .frame(minHeight: 32, alignment: .leading)
                            }
                            .accessibilityIdentifier("pipeline-delivery-link-\(item.action)")
                        } else if item.hasUnsafeURL {
                            Label(
                                PipelinePresentation.unsafeLinkNotice(polish: polish),
                                systemImage: "shield.slash"
                            )
                            .font(.caption2)
                            .foregroundStyle(NestraTheme.rose)
                            .accessibilityIdentifier("pipeline-delivery-unsafe-\(item.action)")
                        }
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .accessibilityElement(children: .contain)
                    .accessibilityIdentifier("pipeline-delivery-item-\(item.action)")
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-delivery-section")
    }

    // MARK: - v0.31 Device Evidence, Queue & Policy Learning

    private func deviceEvidenceSection(verified: Bool) -> some View {
        let tint: Color = verified ? NestraTheme.emerald : NestraTheme.amber
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: verified ? "iphone.badge.checkmark" : "iphone.slash")
                    .foregroundStyle(tint)
                    .accessibilityHidden(true)
                Text(PipelinePresentation.deviceEvidenceLabel(verified: verified, polish: polish))
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(tint)
                Spacer(minLength: 4)
            }
            Text(PipelinePresentation.deviceEvidenceDetail(verified: verified, polish: polish))
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
            if let onOpenPerfExport {
                Button(action: onOpenPerfExport) {
                    Label(
                        polish ? "Eksport pomiarów (offline)" : "Offline Performance Export",
                        systemImage: "square.and.arrow.up"
                    )
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.cyan)
                    .padding(.vertical, 6)
                    .frame(minHeight: 36, alignment: .leading)
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("pipeline-open-perf-export-button")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-device-evidence")
    }

    private func queueSection(_ queue: PipelineQueueSummary) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(polish ? "Kolejka zadań" : "Bounded queue", systemImage: "list.number")
                .font(.caption.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
            HStack(spacing: 8) {
                queueMetricPill(
                    title: polish ? "Oczekuje" : "Waiting",
                    value: queue.waiting,
                    tint: NestraTheme.cyan
                )
                queueMetricPill(
                    title: polish ? "Zablokowane" : "Blocked",
                    value: queue.blocked,
                    tint: queue.blocked > 0 ? NestraTheme.rose : NestraTheme.muted
                )
                queueMetricPill(
                    title: polish ? "Ukończone" : "Completed",
                    value: queue.completed,
                    tint: queue.completed > 0 ? NestraTheme.emerald : NestraTheme.muted
                )
            }
            if queue.hasIndependentProgressAlongsideBlocked {
                Text(PipelinePresentation.queueIndependenceNotice(polish: polish))
                    .font(.caption2)
                    .foregroundStyle(NestraTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-queue-section")
    }

    private func queueMetricPill(title: String, value: Int, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(NestraTheme.muted)
            Text("\(value)")
                .font(.headline.bold().monospacedDigit())
                .foregroundStyle(tint)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .combine)
    }

    private func learningSection(_ learning: PipelineLearningSummary) -> some View {
        let tint: Color = learning.isProposalEligible ? NestraTheme.emerald : NestraTheme.muted
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label(polish ? "Uczenie polityki" : "Policy learning", systemImage: "brain")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Text(PipelinePresentation.learningBadge(learning, polish: polish))
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(tint)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(tint.opacity(0.12), in: Capsule())
            }
            ProgressView(value: learning.progressFraction)
                .tint(learning.isProposalEligible ? NestraTheme.emerald : NestraTheme.cyan)
            Text(PipelinePresentation.learningDetail(learning, polish: polish))
                .font(.caption2)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("pipeline-learning-section")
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
