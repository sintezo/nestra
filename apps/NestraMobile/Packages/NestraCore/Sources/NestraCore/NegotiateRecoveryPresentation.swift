import Foundation

public enum NegotiateTone: Equatable, Sendable {
    case approved
    case attention
    case neutral
}

public enum NegotiatePresentation {
    private static let allowedDraftSuggestionLabels: Set<String> = [
        "Przygotuj plan",
        "Prepare plan",
        "Spróbuj ponownie przygotować plan",
        "Retry drafting plan",
    ]

    /// Returns a safe, localized button label for a host-suggested action, or `nil` for unsupported kinds.
    /// `resume_negotiate` always uses the native localized label regardless of server text.
    public static func safeActionLabel(for action: SuggestedAction, polish: Bool) -> String? {
        guard !action.isConsumed else { return nil }
        switch action.kind {
        case "resume_negotiate":
            return polish ? "Dokończ porównanie" : "Resume negotiation"
        case "negotiate_and_plan":
            return polish ? "Porównaj podejścia" : "Compare approaches"
        case "draft_plan":
            if ["Przygotuj plan (SOLO)", "Prepare plan (SOLO)", "Przygotuj plan bez porównania", "Plan without comparing"].contains(action.label) {
                return polish ? "Przygotuj plan bez porównania" : "Plan without comparing"
            }
            let fallback = polish ? "Przygotuj plan" : "Prepare plan"
            return allowedDraftSuggestionLabels.contains(action.label) ? action.label : fallback
        default:
            return nil
        }
    }

    /// Suppress the separate `draft.failed` banner on negotiation turns because the server's
    /// localized assistant reply and `NegotiateSummary` card already explain the cause.
    public static func shouldShowDraftFailureBanner(
        summary: NegotiateSummary?,
        draftFailed: DraftFailureInfo?
    ) -> Bool {
        summary == nil && draftFailed != nil
    }

    /// Always show the assistant bubble on negotiation turns (when non-empty) so the server's
    /// localized explanation is visible, while keeping SOLO draft-failure deduplication intact.
    public static func shouldShowAssistantBubble(
        content: String,
        summary: NegotiateSummary?,
        draftFailed: DraftFailureInfo?
    ) -> Bool {
        let trimmed = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        if summary != nil { return true }
        guard let draftFailed else { return true }
        return trimmed != draftFailed.message.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public static func safeDraftFailureMessage(_ failure: DraftFailureInfo, polish: Bool) -> String {
        let trimmed = failure.message.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty && !looksLikeRawTechnicalCode(trimmed) {
            return trimmed
        }
        switch failure.error.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "model_unavailable", "partners_unavailable":
            return polish
                ? "Model na Macu był chwilowo niedostępny — nie udało się przygotować planu."
                : "The model on your Mac was temporarily unavailable — couldn’t prepare the plan."
        case "budget_exhausted":
            return polish
                ? "Przekroczono limit czasu przygotowania planu."
                : "Plan preparation reached its time limit."
        case "project_required":
            return polish
                ? "Wybierz projekt, aby przygotować plan."
                : "Select a project to prepare a plan."
        default:
            return polish ? "Nie udało się przygotować planu." : "Couldn’t prepare the plan."
        }
    }

    /// The saved comparison may still carry verdicts for the previous revision.
    public static func isRevisionPause(_ summary: NegotiateSummary) -> Bool {
        summary.isResumable && summary.vetoes.contains { $0 == "revision_conflict" || $0 == "revision_moved" }
    }

    public static func tone(for summary: NegotiateSummary) -> NegotiateTone {
        if isRevisionPause(summary) { return .attention }
        let consensus = summary.consensus.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if consensus == "approved" { return .approved }
        if summary.isResumable || consensus == "veto" || consensus == "single_model" { return .attention }
        return .neutral
    }

    public static func stageLabel(_ stage: String?, polish: Bool) -> String? {
        guard let stage else { return nil }
        switch stage.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "r0": return polish ? "Runda 0" : "Round 0"
        case "r1": return polish ? "Runda 1" : "Round 1"
        case "plan": return "Plan"
        case "r2": return polish ? "Runda 2" : "Round 2"
        default: return nil
        }
    }

    public static func partnerLabel(_ partner: String, polish: Bool) -> String {
        switch partner.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "astra": return "Astra"
        case "neon": return "Neon"
        case "planner": return polish ? "Planer" : "Planner"
        default: return "Partner"
        }
    }

    public static func headerTitle(for summary: NegotiateSummary, polish: Bool) -> String {
        if isRevisionPause(summary) {
            return polish ? "Projekt się zmienił · Postęp zapisany" : "Project changed · Progress saved"
        }
        let consensus = summary.consensus.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if consensus == "approved" {
            if summary.wasResumed {
                return polish ? "Neon × Astra · Uzgodniono po wznowieniu" : "Neon × Astra · Approved after resume"
            }
            return polish ? "Neon × Astra · Uzgodniono" : "Neon × Astra · Approved"
        }
        let stageSuffix = stageLabel(summary.stage, polish: polish).map { " (\($0))" } ?? ""
        if summary.isResumable {
            switch summary.stage {
            case "r0": return polish ? "Zbieranie propozycji wstrzymane" : "Proposals paused"
            case "r1": return polish ? "Porównanie wstrzymane" : "Comparison paused"
            case "plan": return polish ? "Planowanie wstrzymane" : "Planning paused"
            case "r2": return polish ? "Weryfikacja planu wstrzymana" : "Plan review paused"
            default: return polish ? "Możesz wznowić pracę" : "Ready to resume"
            }
        }
        switch consensus {
        case "veto":
            return polish ? "Neon × Astra · Wymaga decyzji" : "Neon × Astra · Decision needed"
        case "single_model":
            return polish
                ? "Neon × Astra · Brak pełnego konsensusu\(stageSuffix)"
                : "Neon × Astra · Incomplete consensus\(stageSuffix)"
        default:
            return polish
                ? "Neon × Astra · Niedostępne\(stageSuffix)"
                : "Neon × Astra · Unavailable\(stageSuffix)"
        }
    }

    public static func verdictLabel(_ verdict: String, polish: Bool) -> String? {
        let normalized = verdict.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !normalized.isEmpty, normalized != "pending", normalized != "skipped" else { return nil }
        switch normalized {
        case "approve", "approved":
            return polish ? "Zatwierdzone" : "Approved"
        case "ok", "ready", "done", "completed", "single_model":
            return polish ? "Gotowe" : "Ready"
        case "veto", "vetoed":
            return polish ? "Weto" : "Veto"
        case "timeout", "timed_out", "budget_exhausted":
            return polish ? "Przekroczono czas" : "Timed out"
        case "quota":
            return polish ? "Limit użycia" : "Usage limit"
        case "unavailable", "missing_binary", "disabled":
            return polish ? "Niedostępny" : "Unavailable"
        default:
            return polish ? "Przerwano" : "Interrupted"
        }
    }

    public static func reasonLabel(_ reason: String, polish: Bool) -> String {
        switch reason.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "timeout":
            return polish ? "przekroczono limit czasu" : "timed out"
        case "quota":
            return polish ? "osiągnięto limit użycia" : "reached its usage limit"
        case "empty_response":
            return polish ? "pusta odpowiedź" : "returned an empty reply"
        case "process_error":
            return polish ? "błąd procesu" : "stopped unexpectedly"
        case "budget_exhausted":
            return polish ? "wykorzystano czas negocjacji" : "reached the negotiation time limit"
        case "unavailable":
            return polish ? "brak odpowiedzi" : "was temporarily unavailable"
        case "invalid_response":
            return polish ? "nieczytelna odpowiedź" : "returned an unreadable reply"
        case "disabled":
            return polish ? "wyłączono na Macu" : "is turned off on your Mac"
        case "recursion_guard":
            return polish ? "zablokowano zagnieżdżone wywołanie" : "was paused to prevent a loop"
        case "missing_binary":
            return polish ? "brak programu na Macu" : "is not installed on your Mac"
        case "stale_context":
            return polish ? "wymagane odświeżenie wątku" : "needed fresh thread context"
        default:
            return polish ? "nie ukończono kroku" : "couldn’t finish this step"
        }
    }

    public static func diagnosticsToggleTitle(for summary: NegotiateSummary, polish: Bool) -> String? {
        let count = summary.diagnosticEntries.count
        guard count > 0 else { return nil }
        if summary.consensus.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "approved" {
            if polish {
                return count == 1 ? "Wcześniejsza próba (1)" : "Wcześniejsze próby (\(count))"
            }
            return count == 1 ? "Prior attempt (1)" : "Prior attempts (\(count))"
        }
        if polish {
            return count == 1 ? "Szczegóły próby (1)" : "Szczegóły prób (\(count))"
        }
        return "Attempt details (\(count))"
    }

    public static func diagnosticLine(_ diagnostic: NegotiateDiagnostic, polish: Bool) -> String {
        var parts = [partnerLabel(diagnostic.partner, polish: polish)]
        if let stage = stageLabel(diagnostic.stage, polish: polish) {
            parts.append(stage)
        }
        let attemptText = polish ? "Próba \(diagnostic.attempt)" : "Attempt \(diagnostic.attempt)"
        parts.append(attemptText)
        let cause = reasonLabel(diagnostic.reason, polish: polish)
        let timing = formatTiming(elapsedS: diagnostic.elapsedS, limitS: diagnostic.limitS)
        let header = parts.joined(separator: " · ")
        if let timing {
            return "\(header) — \(cause) (\(timing))"
        }
        return "\(header) — \(cause)"
    }

    public static func humanizeVeto(_ veto: String, polish: Bool) -> String? {
        let trimmed = veto.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        var prefix: String?
        var body = trimmed
        for partner in ["Neon", "Astra"] {
            let tag = "\(partner): "
            if trimmed.hasPrefix(tag) {
                prefix = partner
                body = String(trimmed.dropFirst(tag.count)).trimmingCharacters(in: .whitespacesAndNewlines)
                break
            }
        }

        let mapped: String
        switch body.lowercased() {
        case "budget_exhausted":
            mapped = polish ? "Negocjacje osiągnęły limit czasu." : "Negotiation reached its time limit."
        case "canonical_plan_failed", "plan_failed":
            mapped = polish ? "Nie udało się zbudować uzgodnionego planu." : "Couldn’t build the agreed plan."
        case "partners_unavailable", "partner_unavailable", "model_unavailable", "unavailable":
            mapped = polish ? "Partner był chwilowo niedostępny." : "Partner was temporarily unavailable."
        case "plan_sha256_mismatch":
            mapped = polish ? "Weryfikacja planu się nie zgadzała." : "Plan verification didn’t match."
        case "partner_veto":
            mapped = polish ? "Partner zgłosił zastrzeżenie." : "Partner raised an objection."
        default:
            if looksLikeRawTechnicalCode(body) {
                mapped = polish ? "Krok został przerwany." : "This step was interrupted."
            } else {
                mapped = body
            }
        }

        if let prefix {
            return "\(prefix): \(mapped)"
        }
        return mapped
    }

    private static func formatTiming(elapsedS: Double, limitS: Double) -> String? {
        let hasElapsed = elapsedS > 0 && elapsedS <= 86400
        let hasLimit = limitS > 0 && limitS <= 86400
        guard hasElapsed || hasLimit else { return nil }

        let limitText = hasLimit ? "\(max(1, Int(limitS.rounded()))) s" : nil
        if !hasElapsed, let limitText {
            return "limit \(limitText)"
        }
        let elapsedText = elapsedS < 1 ? "<1 s" : "\(Int(elapsedS.rounded())) s"
        if let limitText {
            return "\(elapsedText) / \(limitText)"
        }
        return elapsedText
    }

    private static func looksLikeRawTechnicalCode(_ value: String) -> Bool {
        guard !value.isEmpty, !value.contains(" "), !value.contains("\n") else { return false }
        let knownRaw = Set([
            "timeout", "quota", "empty_response", "process_error", "budget_exhausted",
            "unavailable", "invalid_response", "disabled", "recursion_guard",
            "missing_binary", "stale_context", "canonical_plan_failed",
            "partners_unavailable", "partner_unavailable", "model_unavailable",
            "plan_draft_failed", "plan_sha256_mismatch", "partner_veto", "single_model",
        ])
        if knownRaw.contains(value.lowercased()) { return true }
        return value.contains("_") && value.allSatisfy { $0.isLetter || $0.isNumber || $0 == "_" || $0 == ":" || $0 == "-" }
    }
}
