import Foundation

public enum PipelineTone: Equatable, Sendable {
    case verified
    case progress
    case warning
    case blocked
    case neutral
}

public struct PipelineVerdictPresentation: Equatable, Sendable {
    public let title: String
    public let detail: String
    public let tone: PipelineTone

    public init(title: String, detail: String, tone: PipelineTone) {
        self.title = title
        self.detail = detail
        self.tone = tone
    }
}

public enum PipelinePresentation {
    public static func preferPolish(
        threadLanguage: String? = nil,
        text: String? = nil,
        preferredLanguages: [String] = Locale.preferredLanguages
    ) -> Bool {
        if HillClimbPresentation.preferPolish(
            threadLanguage: threadLanguage,
            text: text,
            preferredLanguages: preferredLanguages
        ) {
            return true
        }
        if let sample = text?.lowercased(), !sample.isEmpty {
            for token in ["dostaw", "kryteri", "budżet", "budzet", "etap", "kolejk", "urządzeni", "urzadzeni", "zweryfik", "wiadomo"]
                where sample.contains(token) {
                return true
            }
        }
        return false
    }

    public static func actionLabel(_ action: String, polish: Bool) -> String {
        switch action {
        case "answer_question": polish ? "Odpowiedz na pytanie" : "Answer the open question"
        case "local_result": polish ? "Sprawdź gałąź lokalną" : "Inspect the local branch"
        case "start": polish ? "Uruchom misję" : "Start mission"
        case "resume": polish ? "Wznów misję" : "Resume mission"
        case "renew_budget": polish ? "Zatwierdź nowy budżet" : "Approve a new budget"
        case "inspect_evidence": polish ? "Sprawdź dowody" : "Inspect evidence"
        case "monitor": polish ? "Obserwuj postępy" : "Monitor progress"
        case "target_unconfirmed": polish ? "Sprawdź niepotwierdzony cel" : "Review unconfirmed target"
        case "read_only": polish ? "Tylko podgląd" : "Read only"
        default: action
        }
    }

    public static func phaseLabel(_ phase: String, polish: Bool) -> String {
        switch phase.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "observe": polish ? "Podgląd T3" : "T3 activity"
        case "running": polish ? "Pracuje" : "Running"
        case "idle": polish ? "Bezczynny" : "Idle"
        case "waiting": polish ? "Czeka" : "Waiting"
        case "verified": polish ? "Sprawdzono" : "Verified"
        case "goal", "establish_goal", "scope", "plan":
            polish ? "Ustal cel" : "Establish goal"
        case "build", "implement", "execute":
            polish ? "Zbuduj" : "Build"
        case "optimize", "climb", "hill_climb":
            polish ? "Optymalizuj" : "Optimize"
        case "verify", "verifying", "final_verify", "review":
            polish ? "Weryfikacja" : "Verify"
        case "deliver", "delivery", "release", "publish":
            polish ? "Dostarcz" : "Deliver"
        case "learn", "settle", "account", "settle_and_learn":
            polish ? "Rozlicz i ucz się" : "Settle & learn"
        case "queue", "queued":
            polish ? "Kolejka" : "Queue"
        case "":
            polish ? "Etap nieznany" : "Unknown phase"
        default:
            phase.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    /// Maps the 5 autonomous delivery phases (`goal` -> `build` -> `optimize` -> `deliver` -> `learn`) to 0...4.
    public static func canonicalStageIndex(for phase: String) -> Int? {
        switch phase.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "goal", "establish_goal", "scope", "plan": 0
        case "build", "implement", "execute": 1
        case "optimize", "climb", "hill_climb": 2
        case "verify", "verifying", "final_verify", "review", "deliver", "delivery", "release", "publish": 3
        case "learn", "settle", "account", "settle_and_learn": 4
        default: nil
        }
    }

    public static func canonicalStageLabels(polish: Bool) -> [String] {
        polish
            ? ["Cel", "Budowa", "Optym.", "Dostawa", "Wnioski"]
            : ["Goal", "Build", "Optimize", "Deliver", "Learn"]
    }

    public static func statusLabel(_ status: String, polish: Bool) -> String {
        switch status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "RUNNING", "IN_PROGRESS", "STARTED": polish ? "W trakcie" : "Running"
        case "VERIFIED": polish ? "Potwierdzony wynik" : "Verified outcome"
        case "COMPLETED", "DONE": polish ? "Zakończono" : "Completed"
        case "PARTIAL", "PARTIAL_DELIVERY": polish ? "Wynik częściowy" : "Partial result"
        case "PAUSED", "INTERRUPTED": polish ? "Wstrzymano" : "Paused"
        case "WAITING", "WAITING_FOR_OWNER", "NEEDS_DECISION": polish ? "Wymaga decyzji" : "Needs decision"
        case "BLOCKED", "STALLED": polish ? "Zablokowano" : "Blocked"
        case "FAILED", "ERROR": polish ? "Niepowodzenie" : "Failed"
        case "CANCELLED", "CANCELED", "STOPPED": polish ? "Zatrzymano" : "Stopped"
        case "EXPIRED", "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": polish ? "Wyczerpano limit" : "Budget reached"
        case "OBSERVING": polish ? "Podgląd" : "Observing"
        case "READY": polish ? "Gotowa" : "Ready"
        default: polish ? "Stan niedostępny" : "Status unavailable"
        }
    }

    public static func verdict(for pipeline: PipelineSnapshot, polish: Bool) -> PipelineVerdictPresentation {
        let status = pipeline.normalizedStatus
        if status == "OBSERVING" {
            return PipelineVerdictPresentation(title: polish ? "Podgląd T3" : "T3 activity",
                detail: polish ? "Sterowanie pozostaje w T3." : "Controls remain in T3.", tone: .neutral)
        }
        if pipeline.isVerifiedOutcome {
            return PipelineVerdictPresentation(
                title: polish ? "Wynik potwierdzony" : "Outcome verified",
                detail: polish
                    ? "Kryteria odbioru zostały potwierdzone przez niezależną weryfikację."
                    : "Acceptance criteria were confirmed by independent verification.",
                tone: .verified
            )
        }
        if status == "BLOCKED" || status == "WAITING" || status == "WAITING_FOR_OWNER" || status == "NEEDS_DECISION" || status == "STALLED" {
            return PipelineVerdictPresentation(
                title: polish ? "Wymagana decyzja lub odblokowanie" : "Decision or unblock needed",
                detail: pipeline.nextAction.isEmpty
                    ? (polish ? "Misja zatrzymała się na granicy uprawnień lub kryteriów." : "Mission paused at an authority or criteria boundary.")
                    : actionLabel(pipeline.nextAction, polish: polish),
                tone: .blocked
            )
        }
        if status == "FAILED" || status == "ERROR" || status == "EXPIRED" || status == "BUDGET_EXHAUSTED" || status == "BUDGET_EXCEEDED" {
            return PipelineVerdictPresentation(
                title: statusLabel(status, polish: polish),
                detail: pipeline.nextAction == "renew_budget" ? actionLabel(pipeline.nextAction, polish: polish) : polish
                    ? "Cel nie został potwierdzony. Sprawdź zachowane dowody i następny krok."
                    : "Goal not verified. Inspect preserved evidence and the next step.",
                tone: .warning
            )
        }
        if status == "PARTIAL" || status == "PARTIAL_DELIVERY" || (status == "COMPLETED" && !pipeline.isVerifiedOutcome) {
            return PipelineVerdictPresentation(
                title: polish ? "Wynik częściowy (niezweryfikowany)" : "Partial result (unverified)",
                detail: polish
                    ? "Część kryteriów lub dowodów wymaga jeszcze potwierdzenia przed zamknięciem misji."
                    : "Some criteria or evidence still require verification before closing the mission.",
                tone: .warning
            )
        }
        if status == "RUNNING" || status == "IN_PROGRESS" || status == "STARTED" {
            return PipelineVerdictPresentation(
                title: polish ? "Misja w toku · \(phaseLabel(pipeline.phase, polish: true))" : "Mission running · \(phaseLabel(pipeline.phase, polish: false))",
                detail: pipeline.nextAction.isEmpty
                    ? (polish ? "Trwa realizacja bieżącego etapu przed końcowym odbiorem." : "Executing the current phase ahead of final verification.")
                    : actionLabel(pipeline.nextAction, polish: polish),
                tone: .progress
            )
        }
        return PipelineVerdictPresentation(
            title: statusLabel(status, polish: polish),
            detail: pipeline.nextAction.isEmpty
                ? (polish ? "Brak potwierdzenia końcowego." : "Final verification has not been completed.")
                : actionLabel(pipeline.nextAction, polish: polish),
            tone: .neutral
        )
    }

    public static func budgetSummary(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        let elapsed = HillClimbPresentation.formatDuration(pipeline.elapsedS, polish: polish)
        guard pipeline.wallS > 0 else { return elapsed }
        let limit = HillClimbPresentation.formatDuration(pipeline.wallS, polish: polish)
        return "\(elapsed) / \(limit)"
    }

    public static func remainingBudgetLabel(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        guard pipeline.wallS > 0 else {
            return polish ? "Brak limitu czasu" : "No wall limit"
        }
        let remaining = HillClimbPresentation.formatDuration(pipeline.remainingWallS, polish: polish)
        return polish ? "Pozostało: \(remaining)" : "Remaining: \(remaining)"
    }

    public static func tokenHeadline(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        if pipeline.hasCompleteTokenCoverage, let tokens = pipeline.tokens {
            let formatted = HillClimbPresentation.formatTokenCount(tokens, polish: polish)
            return polish ? "\(formatted) tokenów" : "\(formatted) tokens"
        }
        if let tokens = pipeline.tokens, tokens > 0 {
            let formatted = HillClimbPresentation.formatTokenCount(tokens, polish: polish)
            return polish ? "≥ \(formatted) (niepełne)" : "≥ \(formatted) (partial)"
        }
        return polish ? "brak pełnej telemetrii" : "Incomplete telemetry"
    }

    public static func tokenCoverageDetail(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        if pipeline.calls == 0 {
            return polish ? "0 wywołań modeli" : "0 model calls"
        }
        if pipeline.hasCompleteTokenCoverage {
            return polish
                ? "Pokrycie: \(pipeline.reported)/\(pipeline.calls) wywołań (pełne)"
                : "Coverage: \(pipeline.reported)/\(pipeline.calls) calls (complete)"
        }
        return polish
            ? "Niepełna telemetria: \(pipeline.reported) z \(pipeline.calls) wywołań — bez deklaracji oszczędności"
            : "Incomplete telemetry: \(pipeline.reported) of \(pipeline.calls) calls — no savings claimed"
    }

    public static func criteriaSummary(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        guard !pipeline.criteria.isEmpty else {
            return polish ? "Brak kryteriów odbioru" : "No acceptance criteria"
        }
        return polish
            ? "Kryteria: \(pipeline.passedCriteriaCount)/\(pipeline.totalCriteriaCount)"
            : "Criteria: \(pipeline.passedCriteriaCount)/\(pipeline.totalCriteriaCount)"
    }

    public static func activitySourceBadge(_ activity: PipelineActivity, polish: Bool) -> String {
        let src = activity.source.isEmpty ? "T3" : activity.source
        return polish ? "\(src) · tylko do odczytu" : "\(src) · Read-only"
    }

    public static func activityFreshness(_ activity: PipelineActivity, now: Date = Date(), polish: Bool) -> String {
        HillClimbPresentation.formatDataAge(since: activity.updatedAtDate, now: now, polish: polish)
    }

    public static func activityDisconnectedNotice(_ activity: PipelineActivity, polish: Bool) -> String {
        let src = activity.source.isEmpty ? "T3" : activity.source
        return polish
            ? "Przerwa w źródle \(src) — stan zewnętrzny nieznany. Praca agenta nie została anulowana."
            : "\(src) source disconnected — external state unknown. The agent was not cancelled."
    }

    public static func macOnlyPermissionsNote(polish: Bool) -> String {
        polish
            ? "Uprawnienia zewnętrzne (PR, tag, GitHub, TestFlight) zatwierdzasz wyłącznie na Macu."
            : "External delivery permissions (PR, tag, GitHub, TestFlight) are managed on your Mac only."
    }
}
