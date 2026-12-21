import NestraCore
import SwiftUI

extension DraftLifecyclePhase {
    func badgeStatus(online: Bool) -> String {
        switch self {
        case .draft: "DRAFT"
        case .approvedReady: "APPROVED_READY"
        case .approvedUnlinked: "APPROVED_UNLINKED"
        case .started(_, let status): online ? status : "OFFLINE"
        }
    }
}

struct PlanPreview: View {
    let coordinator: NestraCoordinator
    let draft: PlanDraft
    var preferPolish: Bool? = nil
    @State private var runName = ""
    @State private var message: String?
    @State private var busy = false
    @State private var openedRun: FederatedRunItem?

    private var polish: Bool {
        if let preferPolish { return preferPolish }
        guard current.isHillClimb else { return false }
        let sample = ([current.goal] + (current.climb?.guards ?? [])).joined(separator: " ")
        return HillClimbPresentation.preferPolish(text: sample)
    }

    private var needsManualCheckReview: Bool {
        current.executionGate == "manual_review_required"
    }

    private var retryBlockedByManualReview: Bool {
        needsManualCheckReview && !current.reviewedOnMac
    }

    // Keep the reviewed snapshot available through transient failures listing plans.
    private var current: PlanDraft {
        coordinator.drafts(for: draft.nodeId, projectId: draft.projectId)
            .first { $0.id == draft.id && $0.planSha256 == draft.planSha256 } ?? draft
    }

    var body: some View {
        let phase = coordinator.lifecyclePhase(for: current)
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if coordinator.nodeStatuses[draft.nodeId]?.unauthorized == true {
                    ContentUnavailableView("Plan locked", systemImage: "lock")
                } else if let node = coordinator.nodes.first(where: { $0.id == draft.nodeId }), !node.canViewDrafts {
                    ContentUnavailableView("Plan access required", systemImage: "lock")
                } else if let node = coordinator.nodes.first(where: { $0.id == draft.nodeId }) {
                    HStack {
                        StatusPill(status: phase.badgeStatus(online: coordinator.nodeStatuses[node.id]?.online == true))
                        Spacer()
                        Text(node.displayName).font(.footnote).foregroundStyle(NestraTheme.muted)
                    }
                    if let project = coordinator.projectsByNode[node.id]?.first(where: { $0.id == draft.projectId }) {
                        Label(project.name, systemImage: "folder").font(.subheadline).foregroundStyle(NestraTheme.cyan)
                    }
                    Text(draft.goal).font(NestraTheme.Typography.title)
                    if let climb = current.climb {
                        HillClimbPlanAgreementCard(draft: current, climb: climb, polish: polish)
                        if coordinator.nodeStatuses[node.id]?.supportsHillClimb == false {
                            Label(HillClimbPresentation.unsupportedHostMessage(polish: polish),
                                  systemImage: "exclamationmark.triangle.fill")
                                .font(.subheadline)
                                .foregroundStyle(NestraTheme.amber)
                                .nestraCard(padding: 12, radius: 14)
                        }
                    }
                    if draft.plannerStatus == "model_unavailable" {
                        Label("The planner was unavailable. Check this fallback plan carefully before approving.",
                              systemImage: "exclamationmark.triangle")
                            .font(.subheadline).foregroundStyle(NestraTheme.amber)
                    }
                    if !draft.milestones.isEmpty {
                        MissionHeading(title: current.isHillClimb && polish ? "Podgląd etapów" : "Milestone Preview",
                                       count: draft.milestones.count)
                        ForEach(Array(draft.milestones.enumerated()), id: \.element.id) { index, milestone in
                            milestoneCard(milestone, index: index)
                        }
                    }
                    review
                    if let message {
                        Text(message).font(.subheadline).foregroundStyle(NestraTheme.amber)
                    }
                    if busy { ProgressView().frame(maxWidth: .infinity) }
                    actions(node, phase: phase).disabled(busy)
                } else {
                    ContentUnavailableView("Mac no longer paired", systemImage: "desktopcomputer")
                }
            }
            .padding()
        }
        .scrollDismissesKeyboard(.interactively)
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle(current.isHillClimb ? (polish ? "Przegląd optymalizacji" : "Optimization Review") : "Plan Review")
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(NestraTheme.canvas, for: .navigationBar)
        .toolbarBackground(.visible, for: .navigationBar)
        .navigationDestination(item: $openedRun) { item in
            ProjectDetailView(coordinator: coordinator, item: item)
        }
        .refreshable { await coordinator.refreshAndNotify() }
    }

    private func milestoneCard(_ milestone: MilestoneView, index: Int) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(String(format: "%02d", index + 1))
                    .monospacedDigit()
                    .foregroundStyle(NestraTheme.cyan)
                Text(milestone.title).frame(maxWidth: .infinity, alignment: .leading)
            }
            .font(.headline)
            if !milestone.risk.isEmpty {
                Label(milestone.risk.joined(separator: " · "), systemImage: "flag.fill")
                    .font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            DisclosureGroup("Task details") {
                Text(milestone.task)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .foregroundStyle(NestraTheme.muted)
                    .padding(.top, 8)
            }
            .font(.subheadline)
            if let check = milestone.check, !check.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Milestone check").font(.caption.weight(.medium)).foregroundStyle(NestraTheme.amber)
                    Text(check.joined(separator: " "))
                        .font(NestraTheme.Typography.code)
                        .foregroundStyle(NestraTheme.muted)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .nestraCard()
    }

    private var review: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Access & limits").font(.headline)
            if needsManualCheckReview {
                VStack(alignment: .leading, spacing: 6) {
                    Label("Manual Review Required", systemImage: "exclamationmark.shield.fill")
                        .font(.subheadline.bold())
                        .foregroundStyle(NestraTheme.amber)
                    Text("Review and approve custom verification checks on your Mac before launching this mission.")
                        .font(.footnote)
                    if let reason = current.executionGateReason, !reason.isEmpty {
                        Text(reason)
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.ink)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(NestraTheme.amber.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
            }
            if let paths = draft.permissions?.allowedScope, !paths.isEmpty {
                LabeledContent("May edit", value: paths.joined(separator: ", "))
            }
            if !draft.secrets.isEmpty {
                LabeledContent("Requested secrets", value: draft.secrets.joined(separator: ", "))
            }
            if let limits = draft.limits {
                if let wall = limits.wallS, wall.isFinite, wall >= 0, wall < 1e10 {
                    LabeledContent("Time limit", value: Duration.seconds(wall).formatted(
                        .units(allowed: [.hours, .minutes, .seconds], width: .abbreviated)
                    ))
                }
                if let sessions = limits.sessions { LabeledContent("Sessions", value: String(sessions)) }
                if let retries = limits.retries { LabeledContent("Retries", value: String(retries)) }
            }
            if !draft.criteria.isEmpty {
                Divider()
                Text("Acceptance checks").font(.headline)
                ForEach(draft.criteria) { criterion in
                    Label(criterion.text, systemImage: "checkmark.circle")
                    if criterion.behavioral == true {
                        Text("Must fail before the change and pass afterward.")
                            .font(.caption).foregroundStyle(NestraTheme.cyan)
                    }
                    if let check = criterion.check, !check.isEmpty {
                        if needsManualCheckReview {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Verification command").font(.caption.weight(.medium)).foregroundStyle(NestraTheme.amber)
                                Text(check.joined(separator: " "))
                                    .font(NestraTheme.Typography.code)
                                    .foregroundStyle(NestraTheme.ink)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(8)
                                    .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                            }
                        } else {
                            DisclosureGroup("Verification command") {
                                Text(check.joined(separator: " "))
                                    .font(NestraTheme.Typography.code)
                                    .foregroundStyle(NestraTheme.muted)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.top, 6)
                            }
                            .font(.caption.weight(.medium))
                            .foregroundStyle(NestraTheme.muted)
                        }
                    }
                }
            }
        }
        .font(.subheadline)
        .nestraCard()
    }

    @ViewBuilder private func actions(_ node: PairedNodeConfig, phase: DraftLifecyclePhase) -> some View {
        let online = coordinator.nodeStatuses[node.id]?.online == true
        let allowed = node.hasScope("decide")
        let climbUnsupported = current.isHillClimb && coordinator.nodeStatuses[node.id]?.supportsHillClimb == false
        if !online || !allowed {
            Text(online
                 ? (current.isHillClimb && polish ? "To urządzenie wymaga uprawnień do zatwierdzania na tym Macu." : "Approval access is required on this Mac.")
                 : (current.isHillClimb && polish ? "Połącz ponownie z Makiem, aby wprowadzić zmiany." : "Reconnect to your Mac to make changes."))
                .font(.footnote).foregroundStyle(NestraTheme.amber)
        }
        switch phase {
        case .draft:
            DisclosureGroup(current.isHillClimb && polish ? "Własna nazwa misji" : "Custom mission name") {
                TextField(current.isHillClimb && polish ? "Automatyczna" : "Automatic", text: $runName)
                    .padding(.top, 10)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
            }
            .nestraCard()
            PlanConsentButton(target: "\(node.displayName) · \(current.goal.prefix(120)) · \(current.planSha256.prefix(10))",
                              polish: polish, start: true, perform: { Task { await approve(node) } }) {
                Label(
                    polish ? "Zatwierdź i uruchom" : "Approve & Launch",
                    systemImage: "play.fill"
                ).frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(!online || !allowed || needsManualCheckReview || climbUnsupported)
            .accessibilityIdentifier("plan-approve-launch-button")
        case .approvedReady:
            Button { Task { await retry(node) } } label: {
                Label(
                    polish ? "Ponów start" : "Retry Start",
                    systemImage: "play.fill"
                ).frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle(tint: NestraTheme.amber))
            .disabled(!online || !allowed || retryBlockedByManualReview || climbUnsupported)
        case .approvedUnlinked:
            Text(current.isHillClimb && polish
                 ? "Zatwierdzono. Odśwież, aby znaleźć misję na Macu."
                 : "Approved. Refresh to find the mission on your Mac.").font(.footnote)
            Button { Task { await coordinator.refreshNode(node) } } label: {
                Label(current.isHillClimb && polish ? "Odśwież Maca" : "Refresh Mac", systemImage: "arrow.clockwise")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraSecondaryButtonStyle())
        case .started:
            EmptyView()
        }
        if let key = phase.runKey, let item = coordinator.federatedRun(nodeId: node.id, runKey: key) {
            Button { openedRun = item } label: {
                Label(
                    current.isHillClimb && polish ? "Otwórz wykresy i szczegóły" : "Open Run",
                    systemImage: current.isHillClimb ? "chart.xyaxis.line" : "arrow.up.right.square"
                ).frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraSecondaryButtonStyle())
        }
    }

    private func approve(_ node: PairedNodeConfig) async {
        let plan = current
        guard !busy, !needsManualCheckReview, case .draft = coordinator.lifecyclePhase(for: plan) else { return }
        busy = true
        message = nil
        defer { busy = false }
        do {
            let customName = runName.trimmingCharacters(in: .whitespacesAndNewlines)
            let suggested = plan.suggestedRunId ?? "mobile-\(Int(Date().timeIntervalSince1970))"
            let outcome = try await coordinator.approveAndStartDraft(
                node: node, draft: plan, runId: customName.isEmpty ? suggested : customName,
                startImmediately: true
            )
            if outcome.started {
                showStartedRun(node, key: outcome.approval.runKey)
            } else {
                NestraHaptics.warning()
                message = "Plan approved. Your Mac hasn’t confirmed the start yet."
            }
        } catch { message = mobileMessage(error) }
    }

    private func retry(_ node: PairedNodeConfig) async {
        let plan = current
        guard !busy, !retryBlockedByManualReview, case .approvedReady(let key) = coordinator.lifecyclePhase(for: plan) else { return }
        busy = true
        message = nil
        defer { busy = false }
        do {
            _ = try await coordinator.retryStartApprovedDraft(node: node, draft: plan)
            showStartedRun(node, key: key)
        } catch {
            NestraHaptics.warning()
            message = mobileMessage(error)
        }
    }

    private func showStartedRun(_ node: PairedNodeConfig, key: String) {
        NestraHaptics.success()
        openedRun = coordinator.federatedRun(nodeId: node.id, runKey: key)
        message = openedRun == nil ? "Launch confirmed. Refresh to open the mission." : nil
    }
}
