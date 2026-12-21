import Foundation
import NestraCore

extension ConversationMode {
    var menuTitle: String {
        switch self {
        case .auto: "Auto"
        case .solo: "One model"
        case .challenge: "Review changes"
        case .negotiate: "Compare approaches"
        case .architect: "Plan a project"
        case .plan: "Draft a plan"
        case .climb: "Optimize"
        }
    }
}

extension WorkspaceJob {
    var stageTitle: String {
        switch stage {
        case "planning": "Preparing a plan"
        case "assessing": "Checking requirements"
        case "reviewing": "Reviewing the plan"
        case "approving": "Recording approval"
        case "draft": "Plan ready for review"
        case "reviewed": "Plan ready for approval"
        case "approved": "Plan approved"
        case "declined": "Plan declined"
        case "failed": "Planning failed"
        default: stage.capitalized
        }
    }
}

func taskProgress(status: String, done: Int, total: Int) -> String {
    let state = status == "WAITING_FOR_OWNER" ? "Waiting for you" :
        status.replacingOccurrences(of: "_", with: " ").lowercased().capitalized
    return total > 0 ? "\(state) · \(done) of \(total) milestones" : state
}

extension RunSummary {
    var progressText: String {
        taskProgress(status: status, done: milestonesDone, total: milestonesTotal)
    }
}

/// A shortcut to inspect one item. Only the detail sheets can authorize decisions.
enum NextStep {
    case question(RunSummary), proposal(WorkspaceJob), start(RunSummary), inspect(RunSummary)

    static func first(jobs: [WorkspaceJob], linked: [RunSummary]) -> Self? {
        if let run = linked.first(where: { $0.openQuestion != nil }) { return .question(run) }
        if let job = jobs.first(where: { ["draft", "reviewed"].contains($0.stage) }) { return .proposal(job) }
        if let run = linked.first(where: { $0.ownerPriority < 2 }) { return .inspect(run) }
        if let run = linked.first(where: \.isExplicitlyReadyForInitialStart) { return .start(run) }
        if let run = linked.first(where: \.isRunning) { return .inspect(run) }
        return nil
    }
}

extension Conversation {
    func linkedKeys(in app: Desktop) -> [String] {
        guard let api, api === app.api, thread.id == app.activeID else { return [] }
        var keys = (workspace?.runs ?? []).filter(\.linked).map(\.runKey)
        var seen = Set(keys)
        for link in app.active?.linkedRuns ?? [] where link.nodeId == api.nodeId && seen.insert(link.runKey).inserted {
            keys.append(link.runKey)
        }
        return keys
    }

    func nextStep(in app: Desktop) -> NextStep? {
        let keys = Set(linkedKeys(in: app))
        return .first(jobs: workspace?.jobs ?? [], linked: app.runs.filter { keys.contains($0.runKey) })
    }
}

/// Only collapse known provider progress labels. Keep specific steps such as file reads.
enum ActivitySummary {
    static func meaningful(_ text: String) -> String? {
        var parts = text.components(separatedBy: "·").map(\.trimmed)
        if let first = parts.first, ["Neon", "Astra", "Nestra"].contains(first) { parts.removeFirst() }
        let noise = ["Receiving response", "Odbieranie odpowiedzi", "Connected", "Połączono",
                     "Working", "Praca w toku", "Preparing a progress update", "Received result", "Odebrano wynik"]
        if parts.isEmpty || parts.contains(where: noise.contains) { return nil }
        // Optimization updates append changing event and token totals.
        if parts.count >= 4, parts[2].hasSuffix(" updates"), parts[3].hasSuffix(" tool events") {
            parts = Array(parts.prefix(2))
        }
        return parts.joined(separator: " · ").nonempty
    }

    static func latest(_ steps: [LiveActivityStep]) -> String? {
        steps.reversed().lazy.compactMap { meaningful($0.summary) }.first
    }
}

extension ChatMessage {
    var availableActions: [SuggestedAction] {
        guard role == .assistant, planCard == nil else { return [] }
        var seen = Set<String>()
        return (suggestedActions ?? []).filter {
            !$0.id.trimmed.isEmpty && seen.insert($0.id).inserted &&
            NegotiatePresentation.safeActionLabel(for: $0, polish: false) != nil
        }
    }
}
