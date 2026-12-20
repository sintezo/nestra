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

public struct PipelineBlockingDecision: Equatable, Sendable {
    public let title: String
    public let detail: String
    public let unlockStep: String?
    public let requiresMacAuthority: Bool
    public let canResolveInApp: Bool

    public init(
        title: String,
        detail: String,
        unlockStep: String?,
        requiresMacAuthority: Bool,
        canResolveInApp: Bool
    ) {
        self.title = title
        self.detail = detail
        self.unlockStep = unlockStep
        self.requiresMacAuthority = requiresMacAuthority
        self.canResolveInApp = canResolveInApp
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
        case "import_device_evidence": polish ? "Zaimportuj pomiary z fizycznego iPhone’a" : "Import physical iPhone measurements"
        case "local_result": polish ? "Sprawdź gałąź lokalną" : "Inspect the local branch"
        case "start": polish ? "Uruchom misję" : "Start mission"
        case "resume": polish ? "Wznów misję" : "Resume mission"
        case "renew_budget": polish ? "Zatwierdź nowy budżet" : "Approve a new budget"
        case "inspect_evidence": polish ? "Sprawdź dowody" : "Inspect evidence"
        case "monitor": polish ? "Obserwuj postępy" : "Monitor progress"
        case "target_unconfirmed": polish ? "Sprawdź niepotwierdzony cel" : "Review unconfirmed target"
        case "read_only": polish ? "Tylko podgląd" : "Read only"
        case "delivery_confirmed": polish ? "Sprawdź potwierdzenia dostawy" : "View delivery receipts"
        case "owner_changed": polish ? "Sprawdź uprawnienia na Macu" : "Check access on Mac"
        case "integrated_check_failed": polish ? "Sprawdź błędy testów końcowych" : "Inspect failed final checks"
        case "scope_changed": polish ? "Sprawdź zakres zmian" : "Check the change scope"
        case "handoff_changed": polish ? "Sprawdź przekazanie do optymalizacji" : "Check the optimization handoff"
        case "candidate_changed": polish ? "Sprawdź zmienioną wersję kodu" : "Check the changed candidate"
        case "immutable_input_changed": polish ? "Sprawdź chronione pliki" : "Check protected files"
        case "review_missing": polish ? "Uzupełnij niezależną recenzję" : "Obtain an independent review"
        case "deadline": polish ? "Upłynął termin" : "Deadline reached"
        case "check_delivery": polish ? "Sprawdź dostawę" : "Review delivery"
        case let value where value.hasPrefix("check_"):
            (polish ? "Sprawdź krok · " : "Check step · ") + deliveryActionLabel(String(value.dropFirst(6)), polish: polish)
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
        case "intake", "goal", "establish_goal", "scope", "plan":
            polish ? "Ustal cel" : "Establish goal"
        case "build", "implement", "execute":
            polish ? "Zbuduj" : "Build"
        case "optimize", "climb", "hill_climb":
            polish ? "Optymalizuj" : "Optimize"
        case "verify", "verifying", "final_verify", "review":
            polish ? "Weryfikacja" : "Verify"
        case "ship", "deliver", "delivery", "release", "publish":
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
        case "intake", "goal", "establish_goal", "scope", "plan": 0
        case "build", "implement", "execute": 1
        case "optimize", "climb", "hill_climb": 2
        case "verify", "verifying", "final_verify", "review", "ship", "deliver", "delivery", "release", "publish": 3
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
        case "WAITING_FOR_OWNER", "NEEDS_DECISION": polish ? "Wymaga decyzji" : "Needs decision"
        case "BLOCKED", "STALLED": polish ? "Zablokowano" : "Blocked"
        case "FAILED", "ERROR": polish ? "Niepowodzenie" : "Failed"
        case "CANCELLED", "CANCELED", "STOPPED": polish ? "Zatrzymano" : "Stopped"
        case "EXPIRED", "BUDGET_EXHAUSTED", "BUDGET_EXCEEDED": polish ? "Wyczerpano limit" : "Budget reached"
        case "OBSERVING": polish ? "Podgląd" : "Observing"
        case "WAITING": polish ? "Oczekiwanie" : "Waiting"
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
        if status == "BLOCKED" || (status == "WAITING" && pipeline.nextAction == "answer_question") || status == "WAITING_FOR_OWNER" || status == "NEEDS_DECISION" || status == "STALLED" {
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

    // MARK: - v0.30 External Delivery & Blocking Decisions

    public static func deliveryActionLabel(_ action: String, polish: Bool) -> String {
        switch action.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "push_branch", "git_push", "push", "branch_push":
            polish ? "Wypchnięcie gałęzi" : "Branch push"
        case "open_pr", "pull_request", "pr":
            polish ? "Pull Request" : "Pull Request"
        case "ci", "ci_checks", "checks":
            polish ? "Kontrole CI" : "CI checks"
        case "merge_pr", "merge", "pr_merge":
            polish ? "Scalenie zmian" : "Merge changes"
        case "push_tag", "tag", "git_tag":
            polish ? "Tag wydania" : "Release tag"
        case "github_release", "release":
            polish ? "Wydanie GitHub" : "GitHub Release"
        case "testflight_upload", "upload_testflight", "ipa_upload":
            polish ? "Wysłanie do Apple (TestFlight)" : "Upload to Apple (TestFlight)"
        case "testflight_group", "testflight_distribute", "internal_group", "testflight":
            polish ? "Dostęp grupy TestFlight" : "TestFlight group access"
        case "deploy", "host_update":
            polish ? "Aktualizacja hosta" : "Host update"
        default:
            action.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    public static func deliveryStatusLabel(_ status: String, polish: Bool) -> String {
        switch status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "confirmed", "delivered", "verified":
            polish ? "Potwierdzono" : "Confirmed"
        case "passed", "approved":
            polish ? "Zaliczono" : "Passed"
        case "published":
            polish ? "Opublikowano" : "Published"
        case "done", "completed":
            polish ? "Zakończono" : "Completed"
        case "uploaded":
            polish ? "Wysłano (oczekuje na potwierdzenie)" : "Uploaded (awaiting confirmation)"
        case "processing", "waiting_apple":
            polish ? "Przetwarzanie w Apple" : "Processing at Apple"
        case "waiting_ci":
            polish ? "Oczekuje na CI" : "Waiting on CI"
        case "pending", "queued", "waiting", "in_progress", "running":
            polish ? "W trakcie" : "In progress"
        case "partial":
            polish ? "Dostawa częściowa" : "Partial delivery"
        case "blocked":
            polish ? "Zablokowano" : "Blocked"
        case "denied", "rejected":
            polish ? "Odrzucono" : "Denied"
        case "needs_decision", "waiting_owner":
            polish ? "Wymaga decyzji" : "Needs decision"
        case "failed", "error":
            polish ? "Niepowodzenie" : "Failed"
        case "skipped":
            polish ? "Pominięto" : "Skipped"
        default:
            polish ? "Stan nieznany" : "Unknown status"
        }
    }

    public static func deliveryStatusTone(_ item: PipelineDeliveryItem) -> PipelineTone {
        if item.isConfirmed { return .verified }
        if item.isBlocking { return .blocked }
        if item.normalizedStatus == "partial" || item.normalizedStatus == "uploaded" || item.normalizedStatus == "waiting_apple" {
            return .warning
        }
        if item.isIntermediate { return .progress }
        return .neutral
    }

    public static func deliverySymbol(_ item: PipelineDeliveryItem) -> String {
        if item.isConfirmed { return "checkmark.circle.fill" }
        if item.isBlocking { return "exclamationmark.octagon.fill" }
        if item.isIntermediate { return "clock.fill" }
        return "circle"
    }

    public static func safeURLDisplayHost(_ url: URL) -> String {
        let host = url.host ?? url.absoluteString
        let path = url.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !path.isEmpty else { return host }
        let parts = path.split(separator: "/")
        if parts.count >= 2 {
            return "\(host)/…/\(parts.suffix(2).joined(separator: "/"))"
        }
        return "\(host)/\(path)"
    }

    public static func partialDeliveryNotice(for pipeline: PipelineSnapshot, polish: Bool) -> String {
        polish
            ? "Dostawa częściowa (\(pipeline.confirmedDeliveryCount) z \(pipeline.deliveryItems.count) potwierdzonych). Nie powtarzaj ręcznie tagu ani uploadu — poczekaj na uzgodnienie stanu."
            : "Partial delivery (\(pipeline.confirmedDeliveryCount) of \(pipeline.deliveryItems.count) confirmed). Do not re-push tags or uploads — wait for state reconciliation."
    }

    public static func unsafeLinkNotice(polish: Bool) -> String {
        polish ? "Niebezpieczny adres zablokowany" : "Unsafe URL blocked"
    }

    public static func blockingDecision(
        for pipeline: PipelineSnapshot,
        openQuestion: OpenQuestion?,
        polish: Bool
    ) -> PipelineBlockingDecision? {
        let unlock = pipeline.nextAction.isEmpty ? nil : actionLabel(pipeline.nextAction, polish: polish)
        if let openQuestion {
            return PipelineBlockingDecision(
                title: polish ? "Decyzja blokująca postęp" : "Blocking owner decision",
                detail: openQuestion.prompt,
                unlockStep: unlock,
                requiresMacAuthority: false,
                canResolveInApp: true
            )
        }
        let blockedDelivery = pipeline.blockingDeliveryItems
        if !blockedDelivery.isEmpty {
            let names = blockedDelivery.map { deliveryActionLabel($0.action, polish: polish) }.joined(separator: ", ")
            return PipelineBlockingDecision(
                title: polish ? "Zablokowana dostawa zewnętrzna" : "External delivery blocked",
                detail: polish
                    ? "Wymagane rozstrzygnięcie dla: \(names). Uprawnienia zewnętrzne zatwierdzasz wyłącznie na Macu."
                    : "Decision required for: \(names). External delivery permissions are granted on your Mac only.",
                unlockStep: unlock,
                requiresMacAuthority: true,
                canResolveInApp: false
            )
        }
        if pipeline.hasBlockingDecision {
            return PipelineBlockingDecision(
                title: polish ? "Misja oczekuje na odblokowanie" : "Mission blocked awaiting decision",
                detail: unlock ?? (polish
                    ? "Sprawdź szczegóły na Macu, aby odblokować kolejny etap."
                    : "Review details on your Mac to unblock the next phase."),
                unlockStep: unlock,
                requiresMacAuthority: pipeline.normalizedPhase == "ship" || pipeline.normalizedPhase == "deliver" || pipeline.normalizedPhase == "delivery",
                canResolveInApp: false
            )
        }
        return nil
    }

    // MARK: - v0.31 Queue, Policy Learning & Device Evidence

    public static func queueIndependenceNotice(polish: Bool) -> String {
        polish
            ? "Zablokowane zadanie nie wstrzymuje niezależnych pozycji w zatwierdzonej kolejce."
            : "Blocked items do not halt independent tasks in the approved queue."
    }

    public static func learningBadge(_ learning: PipelineLearningSummary, polish: Bool) -> String {
        if learning.isProposalEligible {
            return polish ? "Gotowe do propozycji polityki" : "Eligible for policy proposal"
        }
        return polish ? "Zbieranie dowodów" : "Gathering evidence"
    }

    public static func learningDetail(_ learning: PipelineLearningSummary, polish: Bool) -> String {
        let minTasks = PipelineLearningSummary.minimumMatchedTasks
        if learning.isProposalEligible {
            return polish
                ? "Zebrano \(learning.tasks) dopasowanych zadań PL/EN (próg \(minTasks)). Zmiana polityki wymaga osobnej zgody właściciela."
                : "Collected \(learning.tasks) matched PL/EN tasks (threshold \(minTasks)). Policy changes still require explicit owner approval."
        }
        return polish
            ? "\(learning.tasks) z \(minTasks) dopasowanych zadań PL/EN. Domyślna polityka pozostaje bez zmian."
            : "\(learning.tasks) of \(minTasks) matched PL/EN tasks. Default policy remains unchanged."
    }

    public static func deviceEvidenceLabel(verified: Bool, polish: Bool) -> String {
        if verified {
            return polish ? "Potwierdzone na fizycznym iPhonie" : "Verified on physical iPhone"
        }
        return polish ? "Niezweryfikowane na fizycznym iPhonie" : "Not verified on physical iPhone"
    }

    public static func deviceEvidenceDetail(verified: Bool, polish: Bool) -> String {
        if verified {
            return polish
                ? "Dowód pochodzi z rzeczywistego pomiaru Release na fizycznym urządzeniu."
                : "Evidence comes from genuine Release measurements on a physical device."
        }
        return polish
            ? "Pomiary z symulatora lub Maca nie zastępują dowodu z fizycznego iPhone’a (Release)."
            : "Simulator or Mac sandbox runs never substitute for physical iPhone Release evidence."
    }
}
