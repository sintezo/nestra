import Foundation
import NestraCore

enum CompletedOutcomeKind: Equatable, Sendable {
    case app
    case code
    case noArtifact

    var badgeTitle: String {
        switch self {
        case .app: "App & preview"
        case .code: "Code change"
        case .noArtifact: "Summary only"
        }
    }

    var symbol: String {
        switch self {
        case .app: "photo.on.rectangle.angled"
        case .code: "chevron.left.forwardslash.chevron.right"
        case .noArtifact: "doc.plaintext"
        }
    }
}

enum OutcomeNextAction: Equatable, Sendable {
    case openTask(runKey: String)
    case openLocalFiles
    case openLocalGit
    case draftFollowUp(prompt: String)
}

struct OutcomeNextStep: Equatable, Sendable {
    let title: String
    let detail: String
    let symbol: String
    let action: OutcomeNextAction
}

struct OutcomeFileItem: Identifiable, Equatable, Sendable {
    var id: String { path }
    let path: String
    let insertions: Int?
    let deletions: Int?
    let isDirty: Bool
    let isPlannedScopeOnly: Bool
}

struct OutcomeDeliveryLine: Identifiable, Equatable, Sendable {
    let id: String
    let title: String
    let status: String
    let safeURL: URL?
}

struct CompletedOutcome: Equatable, Sendable {
    let runKey: String
    let goal: String
    let kind: CompletedOutcomeKind
    let statusLabel: String
    let summary: String
    let previewImageFilename: String?
    let totalImageCount: Int
    let previewNote: String
    let branch: String?
    let commitCount: Int
    let latestCommitSubject: String?
    let totalInsertions: Int
    let totalDeletions: Int
    let files: [OutcomeFileItem]
    let filesAccessGated: Bool
    let filesEmptyMessage: String
    let limitations: [String]
    let deploymentNote: String?
    let deliveryLines: [OutcomeDeliveryLine]
    let nextStep: OutcomeNextStep

    static func isCompletedStatus(_ status: String) -> Bool {
        ["COMPLETED", "DONE", "VERIFIED", "PARTIAL", "PARTIAL_DELIVERY"]
            .contains(status.trimmed.uppercased())
    }

    static func primaryPreviewImage(for detail: RunDetail) -> String? {
        if let primary = detail.primaryImage?.trimmed, !primary.isEmpty {
            if detail.evidence.images.isEmpty || detail.evidence.images.contains(primary) {
                return primary
            }
        }
        return detail.evidence.images.first
    }

    static func build(
        detail: RunDetail,
        changes: RunChanges?,
        canReadCode: Bool,
        isLocalHost: Bool,
        hasLocalProject: Bool
    ) -> CompletedOutcome {
        let previewImage = primaryPreviewImage(for: detail)
        let imageCount = max(detail.evidence.images.count, previewImage == nil ? 0 : 1)
        let allowedChanges = canReadCode ? changes : nil
        let hasRecordedChanges = allowedChanges?.available == true && (
            !(allowedChanges?.files.isEmpty ?? true)
            || !(allowedChanges?.commits.isEmpty ?? true)
            || !(allowedChanges?.dirtyFiles.isEmpty ?? true)
        )
        let hasMilestoneCommits = detail.milestones.contains { !($0.commitSha?.trimmed.isEmpty ?? true) }
        let hasBranch = !(detail.branch?.trimmed.isEmpty ?? true)

        let kind: CompletedOutcomeKind
        if previewImage != nil {
            kind = .app
        } else if hasRecordedChanges || hasMilestoneCommits || (!canReadCode && hasBranch) {
            kind = .code
        } else {
            kind = .noArtifact
        }

        let normalizedStatus = detail.status.trimmed.uppercased()
        let statusLabel: String
        if detail.pipeline?.isVerifiedOutcome == true || detail.climb?.holdoutTargetConfirmed == true {
            statusLabel = "Verified"
        } else if normalizedStatus == "PARTIAL" || normalizedStatus == "PARTIAL_DELIVERY"
            || (detail.pipeline != nil && detail.pipeline?.isVerifiedOutcome == false) {
            statusLabel = "Partial result"
        } else {
            statusLabel = "Completed"
        }

        let summary = buildSummary(detail: detail, kind: kind, statusLabel: statusLabel)

        // Code-access gated file extraction: never reveal file paths or diffs when `!canReadCode`.
        let files: [OutcomeFileItem]
        let filesEmptyMessage: String
        if !canReadCode {
            files = []
            filesEmptyMessage = "File list and diff require code-read permission on this Mac."
        } else if let allowedChanges, allowedChanges.available,
                  (!allowedChanges.files.isEmpty || !allowedChanges.dirtyFiles.isEmpty) {
            let dirtySet = Set(allowedChanges.dirtyFiles)
            var items = allowedChanges.files.map { file in
                OutcomeFileItem(
                    path: file.path,
                    insertions: file.insertions,
                    deletions: file.deletions,
                    isDirty: dirtySet.contains(file.path),
                    isPlannedScopeOnly: false
                )
            }
            let seen = Set(items.map(\.path))
            for dirty in allowedChanges.dirtyFiles where !seen.contains(dirty) {
                items.append(OutcomeFileItem(
                    path: dirty, insertions: nil, deletions: nil, isDirty: true, isPlannedScopeOnly: false
                ))
            }
            files = items
            filesEmptyMessage = ""
        } else {
            files = []
            filesEmptyMessage = "No changed files were saved by this task."
        }

        let branch = canReadCode ? detail.branch?.trimmed.nonempty : nil
        let commitCount = canReadCode ? (allowedChanges?.commits.count ?? 0) : 0
        let latestCommitSubject = canReadCode ? allowedChanges?.commits.first?.subject.trimmed.nonempty : nil
        let totalInsertions = canReadCode ? (allowedChanges?.totalInsertions ?? 0) : 0
        let totalDeletions = canReadCode ? (allowedChanges?.totalDeletions ?? 0) : 0

        let previewNote = buildPreviewNote(
            kind: kind,
            imageCount: imageCount,
            canReadCode: canReadCode,
            branch: branch,
            commitCount: commitCount,
            latestCommitSubject: latestCommitSubject,
            fileCount: files.count,
            totalInsertions: totalInsertions,
            totalDeletions: totalDeletions
        )

        let deliveryLines = (detail.pipeline?.deliveryItems ?? []).map { item in
            OutcomeDeliveryLine(
                id: item.id,
                title: PipelinePresentation.deliveryActionLabel(item.action, polish: false),
                status: PipelinePresentation.deliveryStatusLabel(item.status, polish: false),
                safeURL: item.safeExternalURL
            )
        }

        let limitations = buildLimitations(
            detail: detail,
            kind: kind,
            changes: allowedChanges,
            canReadCode: canReadCode,
            isLocalHost: isLocalHost
        )

        let deploymentNote = buildDeploymentNote(detail: detail, kind: kind)

        let nextStep = buildNextStep(
            detail: detail,
            kind: kind,
            canReadCode: canReadCode,
            isLocalHost: isLocalHost,
            hasLocalProject: hasLocalProject
        )

        return CompletedOutcome(
            runKey: detail.runKey,
            goal: detail.goal,
            kind: kind,
            statusLabel: statusLabel,
            summary: summary,
            previewImageFilename: previewImage,
            totalImageCount: imageCount,
            previewNote: previewNote,
            branch: branch,
            commitCount: commitCount,
            latestCommitSubject: latestCommitSubject,
            totalInsertions: totalInsertions,
            totalDeletions: totalDeletions,
            files: files,
            filesAccessGated: !canReadCode,
            filesEmptyMessage: filesEmptyMessage,
            limitations: limitations,
            deploymentNote: deploymentNote,
            deliveryLines: deliveryLines,
            nextStep: nextStep
        )
    }

    private static func buildSummary(detail: RunDetail, kind: CompletedOutcomeKind, statusLabel: String) -> String {
        if let reason = detail.reason?.trimmed, !reason.isEmpty {
            return humanizeRunReason(reason)
        }
        if let climb = detail.climb {
            return HillClimbPresentation.verdict(for: climb, polish: false).detail
        }
        if let pipeline = detail.pipeline {
            return PipelinePresentation.verdict(for: pipeline, polish: false).detail
        }
        if detail.milestonesTotal > 0 {
            return "\(statusLabel) · \(detail.milestonesDone) of \(detail.milestonesTotal) milestones finished."
        }
        switch kind {
        case .app: return "Completed with a visual preview ready to review."
        case .code: return "Completed with saved code changes ready to review."
        case .noArtifact: return "Completed without a preview image or file diff."
        }
    }

    private static func buildPreviewNote(
        kind: CompletedOutcomeKind,
        imageCount: Int,
        canReadCode: Bool,
        branch: String?,
        commitCount: Int,
        latestCommitSubject: String?,
        fileCount: Int,
        totalInsertions: Int,
        totalDeletions: Int
    ) -> String {
        switch kind {
        case .app:
            return imageCount > 1
                ? "Captured \(imageCount) preview screenshots. Open the task to inspect every capture."
                : "Captured preview screenshot from this completed task."
        case .code:
            guard canReadCode else {
                return "Code changes are ready on this Mac. Grant code-read access to preview commits and files here."
            }
            var parts: [String] = []
            if let branch { parts.append("Branch \(branch)") }
            if commitCount > 0 { parts.append(commitCount == 1 ? "1 commit" : "\(commitCount) commits") }
            if fileCount > 0 {
                let stats = (totalInsertions > 0 || totalDeletions > 0) ? " (+\(totalInsertions) −\(totalDeletions))" : ""
                parts.append("\(fileCount == 1 ? "1 file" : "\(fileCount) files")\(stats)")
            }
            if let subject = latestCommitSubject {
                parts.append(subject)
            }
            return parts.isEmpty ? "Code changes recorded on this Mac." : parts.joined(separator: " · ")
        case .noArtifact:
            return "No preview image or changed files were produced by this task."
        }
    }

    private static func buildLimitations(
        detail: RunDetail,
        kind: CompletedOutcomeKind,
        changes: RunChanges?,
        canReadCode: Bool,
        isLocalHost: Bool
    ) -> [String] {
        var notes: [String] = []
        if detail.milestonesTotal > 0 && detail.milestonesDone < detail.milestonesTotal {
            notes.append("Finished \(detail.milestonesDone) of \(detail.milestonesTotal) planned milestones.")
        }
        if let pipeline = detail.pipeline {
            if !pipeline.isVerifiedOutcome {
                let failed = pipeline.criteria.filter { !$0.passed }.map(\.name)
                if failed.isEmpty {
                    notes.append("Final verification has not confirmed all acceptance checks.")
                } else {
                    notes.append("Unverified checks: \(failed.prefix(3).joined(separator: ", ")).")
                }
            }
            if pipeline.deviceVerified == false {
                notes.append("Not verified on a physical device.")
            }
            if pipeline.hasPartialDelivery {
                notes.append(PipelinePresentation.partialDeliveryNotice(for: pipeline, polish: false))
            }
        }
        if let climb = detail.climb, !climb.verified {
            notes.append("Optimization result has not passed independent holdout verification.")
        }
        if let digest = detail.validMorningDigest {
            for blocker in digest.blockers.prefix(2) {
                notes.append(humanizeRunReason(blocker))
            }
        }
        let milestoneErrors = detail.milestones.map(\.lastError).map(\.trimmed).filter { !$0.isEmpty }
        if let firstError = milestoneErrors.first {
            notes.append(humanizeRunReason(firstError))
        }
        if !canReadCode {
            notes.append("Code diff and file list are hidden because this device lacks code-read permission.")
        } else if let changes, changes.available {
            if !changes.dirtyFiles.isEmpty {
                let count = changes.dirtyFiles.count
                notes.append("Contains \(count == 1 ? "1 uncommitted local file" : "\(count) uncommitted local files").")
            }
            if changes.diffTruncated {
                notes.append("Diff preview is truncated; open the task or Git tools to inspect everything.")
            }
        }
        if kind == .noArtifact {
            notes.append("No visual preview or saved file diff is attached to this completed result.")
        }
        if !isLocalHost {
            notes.append("Opening local project files or running commands requires the Mac that owns this project.")
        }
        if notes.isEmpty {
            notes.append("Changes remain local until you separately review, merge, or deploy them.")
        }
        return notes
    }

    private static func buildDeploymentNote(detail: RunDetail, kind: CompletedOutcomeKind) -> String? {
        if let pipeline = detail.pipeline, !pipeline.deliveryItems.isEmpty {
            return "External delivery and deployment are never automatic and require separate approval on your Mac."
        }
        if kind == .app || kind == .code {
            return "Not merged or deployed automatically. Deployment requires a separate approval."
        }
        return nil
    }

    private static func buildNextStep(
        detail: RunDetail,
        kind: CompletedOutcomeKind,
        canReadCode: Bool,
        isLocalHost: Bool,
        hasLocalProject: Bool
    ) -> OutcomeNextStep {
        if let question = detail.openQuestion {
            return OutcomeNextStep(
                title: "Answer open question",
                detail: question.prompt,
                symbol: "questionmark.circle",
                action: .openTask(runKey: detail.runKey)
            )
        }
        if let pipeline = detail.pipeline, pipeline.hasBlockingDecision || pipeline.hasPartialDelivery {
            return OutcomeNextStep(
                title: "Review delivery status",
                detail: "Check external delivery state before approving any follow-up step.",
                symbol: "shippingbox",
                action: .openTask(runKey: detail.runKey)
            )
        }
        if let climb = detail.climb, climb.isFinishedForDecision, climb.verified, climb.hasAcceptedImprovement {
            return OutcomeNextStep(
                title: "Decide whether to keep branch",
                detail: "Review the verified optimization result in the task sheet.",
                symbol: "checkmark.seal",
                action: .openTask(runKey: detail.runKey)
            )
        }
        switch kind {
        case .app:
            if isLocalHost && hasLocalProject && canReadCode {
                return OutcomeNextStep(
                    title: "Inspect project files & preview",
                    detail: "Verify the result locally before any separate merge or deployment approval.",
                    symbol: "doc.text.magnifyingglass",
                    action: .openLocalFiles
                )
            }
            return OutcomeNextStep(
                title: "Inspect preview & task report",
                detail: "Review screenshots and checks before approving any next step.",
                symbol: "photo.on.rectangle",
                action: .openTask(runKey: detail.runKey)
            )
        case .code:
            if canReadCode && isLocalHost && hasLocalProject {
                return OutcomeNextStep(
                    title: "Review changes in Git",
                    detail: "Inspect the branch diff locally. Merging and deployment remain separate approvals.",
                    symbol: "arrow.triangle.branch",
                    action: .openLocalGit
                )
            }
            if canReadCode {
                return OutcomeNextStep(
                    title: "Review diff in task",
                    detail: "Inspect commits and changed files before deciding whether to merge.",
                    symbol: "doc.text.magnifyingglass",
                    action: .openTask(runKey: detail.runKey)
                )
            }
            return OutcomeNextStep(
                title: "Open task summary",
                detail: "Grant code-read access on your Mac to inspect files and diffs from this device.",
                symbol: "lock.doc",
                action: .openTask(runKey: detail.runKey)
            )
        case .noArtifact:
            if detail.evidence.hasFinalReport || !detail.milestones.isEmpty || detail.validMorningDigest != nil {
                return OutcomeNextStep(
                    title: "Review task summary",
                    detail: "Check what finished and decide if a follow-up artifact is needed.",
                    symbol: "list.bullet.rectangle",
                    action: .openTask(runKey: detail.runKey)
                )
            }
            return OutcomeNextStep(
                title: "Draft follow-up in chat",
                detail: "Ask Nestra to produce a concrete deliverable or explain what was verified.",
                symbol: "text.bubble",
                action: .draftFollowUp(prompt: "Summarize the outcome of \"\(detail.goal)\" and what deliverable we should produce next.")
            )
        }
    }

    // MARK: - Human-Readable Task Details (Zero Raw JSON)

    static func milestoneLines(for milestone: MilestoneView, canReadCode: Bool) -> [String] {
        var lines: [String] = []
        let state = milestone.status.replacingOccurrences(of: "_", with: " ").lowercased().capitalized
        lines.append("Status: \(state)\(milestone.attempt > 0 ? " · Attempt \(milestone.attempt)" : "")")
        if !milestone.task.trimmed.isEmpty {
            lines.append(milestone.task.trimmed)
        }
        if canReadCode, let sha = milestone.commitSha?.trimmed, !sha.isEmpty {
            lines.append("Saved commit: \(sha.prefix(8))")
        }
        if !milestone.covers.isEmpty {
            let shown = milestone.covers.prefix(4).joined(separator: ", ")
            let suffix = milestone.covers.count > 4 ? " (+\(milestone.covers.count - 4) more)" : ""
            lines.append("Covers criteria: \(shown)\(suffix)")
        }
        if !milestone.risk.isEmpty {
            lines.append("Risks: \(milestone.risk.prefix(2).joined(separator: "; "))")
        }
        if !milestone.lastError.trimmed.isEmpty {
            lines.append("Note: \(humanizeRunReason(milestone.lastError))")
        }
        return lines
    }

    static func journalLine(for entry: JournalEntryView) -> String {
        var parts: [String] = []
        if let milestone = entry.milestone?.trimmed, !milestone.isEmpty {
            parts.append(milestone)
        }
        if let event = entry.event?.trimmed, !event.isEmpty {
            parts.append(event.replacingOccurrences(of: "_", with: " ").lowercased().capitalized)
        }
        if let note = entry.note?.trimmed, !note.isEmpty {
            parts.append(humanizeRunReason(note))
        }
        if parts.isEmpty {
            return "Activity recorded"
        }
        return parts.joined(separator: " · ")
    }

    struct ComparisonRow: Identifiable, Equatable, Sendable {
        let id: String
        let reviewer: String
        let option: String
        let summary: String
        let consequence: String
    }

    static func comparisonRows(for comparison: SeamComparison) -> [ComparisonRow] {
        comparison.options.map { item in
            ComparisonRow(
                id: item.id,
                reviewer: HillClimbPresentation.authorDisplayName(item.reviewer),
                option: item.option,
                summary: item.summary,
                consequence: item.consequence
            )
        }
    }
}
