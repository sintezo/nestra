import Foundation

public enum ClimbVerdictTone: Equatable, Sendable {
    case verified
    case progress
    case warning
    case neutral
}

public struct ClimbVerdictPresentation: Equatable, Sendable {
    public let title: String
    public let detail: String
    public let tone: ClimbVerdictTone

    public init(title: String, detail: String, tone: ClimbVerdictTone) {
        self.title = title
        self.detail = detail
        self.tone = tone
    }
}

public struct ClimbActionConfirmation: Equatable, Sendable {
    public let title: String
    public let message: String
    public let confirmTitle: String
    public let isDestructive: Bool

    public init(title: String, message: String, confirmTitle: String, isDestructive: Bool) {
        self.title = title
        self.message = message
        self.confirmTitle = confirmTitle
        self.isDestructive = isDestructive
    }
}

public struct ClimbChartStepPoint: Identifiable, Hashable, Sendable {
    public let id: Int
    public let trial: Int
    public let elapsedMinutes: Double
    public let best: Double

    public init(trial: Int, elapsedMinutes: Double, best: Double) {
        self.id = trial
        self.trial = trial
        self.elapsedMinutes = elapsedMinutes
        self.best = best
    }
}

public struct ClimbChartTrialPoint: Identifiable, Hashable, Sendable {
    public var id: Int { trial.trial }
    public let trial: ClimbTrial
    public let cumulativeElapsedMinutes: Double
    public let plottedY: Double
    public let isMissingMetric: Bool
    public let bestAfter: Double?

    public init(
        trial: ClimbTrial,
        cumulativeElapsedMinutes: Double,
        plottedY: Double,
        isMissingMetric: Bool,
        bestAfter: Double?
    ) {
        self.trial = trial
        self.cumulativeElapsedMinutes = cumulativeElapsedMinutes
        self.plottedY = plottedY
        self.isMissingMetric = isMissingMetric
        self.bestAfter = bestAfter
    }
}

public struct ClimbChartSeries: Equatable, Sendable {
    public let stepPoints: [ClimbChartStepPoint]
    public let trialPoints: [ClimbChartTrialPoint]
    public let yMin: Double
    public let yMax: Double
    public let missingBandY: Double?
    public let missingSeparatorY: Double?
    public let hasMissingMetrics: Bool

    public func isNumericTick(_ y: Double) -> Bool {
        guard let separator = missingSeparatorY, let band = missingBandY else { return true }
        return band < separator ? y > separator : y < separator
    }

    public init(
        stepPoints: [ClimbChartStepPoint],
        trialPoints: [ClimbChartTrialPoint],
        yMin: Double,
        yMax: Double,
        missingBandY: Double?,
        missingSeparatorY: Double?,
        hasMissingMetrics: Bool
    ) {
        self.stepPoints = stepPoints
        self.trialPoints = trialPoints
        self.yMin = yMin
        self.yMax = yMax
        self.missingBandY = missingBandY
        self.missingSeparatorY = missingSeparatorY
        self.hasMissingMetrics = hasMissingMetrics
    }
}

public enum HillClimbPresentation {
    public static func preferPolish(
        threadLanguage: String? = nil,
        text: String? = nil,
        preferredLanguages: [String] = Locale.preferredLanguages
    ) -> Bool {
        if let lang = threadLanguage?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !lang.isEmpty {
            if lang.hasPrefix("pl") { return true }
            if lang.hasPrefix("en") { return false }
        }
        if let sample = text?.lowercased(), !sample.isEmpty {
            let polishChars = CharacterSet(charactersIn: "ąćęłńóśźż")
            if sample.rangeOfCharacter(from: polishChars) != nil { return true }
            for token in ["optymaliz", "przyspiesz", "przez ", "minut", "czatu", "wstrzymaj", "wznow", "anuluj", "zakoncz", "proby"]
                where sample.contains(token) {
                return true
            }
        }
        return preferredLanguages.first?.lowercased().hasPrefix("pl") == true
    }

    public static func authorDisplayName(_ author: String) -> String {
        let trimmed = author.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "Agent" }
        switch trimmed.lowercased() {
        case "astra": return "Astra"
        case "neon": return "Neon"
        default: return trimmed.prefix(1).uppercased() + trimmed.dropFirst()
        }
    }

    public static func formatMetric(_ value: Double?, unit: String, polish: Bool) -> String {
        guard let value, value.isFinite else {
            return polish ? "brak pomiaru" : "No metric"
        }
        let raw = String(format: "%.6g", locale: Locale(identifier: "en_US_POSIX"), value)
        let number = polish ? raw.replacingOccurrences(of: ".", with: ",") : raw
        let cleanUnit = unit.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleanUnit.isEmpty { return number }
        if cleanUnit == "%" { return "\(number)%" }
        return "\(number) \(cleanUnit)"
    }

    public static func formatSignedGain(_ gain: Double?, unit: String, polish: Bool) -> String {
        guard let gain, gain.isFinite else {
            return polish ? "brak danych" : "No data"
        }
        let sign = gain > 0.0001 ? "+" : (gain < -0.0001 ? "−" : "")
        let deltaUnit = unit == "%" ? (polish ? "p.p." : "pp") : unit
        return "\(sign)\(formatMetric(abs(gain), unit: deltaUnit, polish: polish))"
    }

    public static func formatTarget(_ objective: ClimbObjective, polish: Bool) -> String {
        let op = objective.direction == .max ? "≥" : "≤"
        return "\(op) \(formatMetric(objective.target, unit: objective.unit, polish: polish))"
    }

    public static func formatMinDelta(_ objective: ClimbObjective, polish: Bool) -> String {
        formatSignedGain(objective.minDelta,
                         unit: objective.unit, polish: polish)
    }

    public static func formatDuration(_ seconds: Double, polish: Bool) -> String {
        guard let value = Int(exactly: seconds.rounded()) else { return "—" }
        let total = max(0, value)
        if total < 60 {
            return "\(total) s"
        }
        let mins = total / 60
        let rem = total % 60
        if mins < 60 {
            return rem == 0 ? "\(mins) min" : "\(mins) min \(rem) s"
        }
        let hours = mins / 60
        let remMins = mins % 60
        if polish {
            return remMins == 0 ? "\(hours) godz." : "\(hours) godz. \(remMins) min"
        }
        return remMins == 0 ? "\(hours) h" : "\(hours) h \(remMins) min"
    }

    public static func formatDataAge(since updatedAt: Date?, now: Date = Date(), polish: Bool) -> String {
        guard let updatedAt else {
            return polish ? "Brak aktualizacji" : "Not updated yet"
        }
        let elapsed = max(0, Int(now.timeIntervalSince(updatedAt)))
        if elapsed < 15 {
            return polish ? "Zaktualizowano przed chwilą" : "Updated just now"
        }
        if elapsed < 60 {
            return polish ? "Dane sprzed \(elapsed) s" : "Updated \(elapsed)s ago"
        }
        let mins = elapsed / 60
        if mins < 60 {
            return polish ? "Dane sprzed \(mins) min" : "Updated \(mins)m ago"
        }
        let hours = mins / 60
        return polish ? "Dane sprzed \(hours) godz." : "Updated \(hours)h ago"
    }

    public static func metricLabel(_ metric: String, polish: Bool) -> String {
        switch metric.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "accuracy": polish ? "Trafność" : "Accuracy"
        case "latency", "latency_ms": polish ? "Czas odpowiedzi" : "Latency"
        case "p95", "p95_ms": polish ? "Czas p95" : "p95 latency"
        case "p50", "p50_ms": polish ? "Czas p50" : "p50 latency"
        default: metric.replacingOccurrences(of: "_", with: " ")
        }
    }

    public static func profileLabel(_ profile: String, polish: Bool) -> String {
        switch profile.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "app_start": polish ? "Zimny start" : "Cold start"
        case "app_chat": polish ? "Długi czat" : "Long chat"
        case "app_chart": polish ? "Wykres misji" : "Mission chart"
        case "app_latency": polish ? "Czas reakcji aplikacji" : "App latency"
        case "routing": polish ? "Routing czatu" : "Chat routing"
        default: profile.replacingOccurrences(of: "_", with: " ")
        }
    }

    public static func scenarioLabel(_ scenario: String, polish: Bool) -> String {
        let key = scenario.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return switch key {
        case "app_start", "cold_start": polish ? "Zimny start do pola wpisywania" : "Cold start to active composer"
        case "app_chat", "chat_10k", "long_chat": polish ? "Otwarcie długiego czatu (10 000 wiadomości)" : "Long chat open (10,000 messages)"
        case "app_chart", "chart_100", "mission_chart": polish ? "Wykres misji (100 prób)" : "Mission chart (100 trials)"
        case "app_latency": polish ? "Czas reakcji aplikacji" : "App latency"
        default: key.isEmpty ? (polish ? "Wydajność aplikacji" : "App performance") : key.replacingOccurrences(of: "_", with: " ")
        }
    }

    public static func phaseLabel(_ phase: String, polish: Bool) -> String {
        switch phase.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "network", "net": polish ? "Sieć" : "Network"
        case "host", "server": polish ? "Host" : "Host"
        case "decode", "decoding", "parse": polish ? "Dekodowanie" : "Decode"
        case "render", "rendering", "draw": polish ? "Renderowanie" : "Render"
        case "cache", "storage": polish ? "Pamięć podręczna" : "Cache"
        case "layout": polish ? "Układ" : "Layout"
        case "startup", "boot": polish ? "Start" : "Startup"
        default: phase.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    public static func sourceLabel(_ source: String, polish: Bool) -> String {
        switch source.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "device", "physical_device", "iphone": polish ? "Fizyczny iPhone" : "Physical iPhone"
        case "simulator", "ios_simulator": polish ? "Symulator (zachowanie UI)" : "Simulator (UI behavior)"
        case "host_sandbox": polish ? "Izolowane środowisko Maca" : "Mac sandbox"
        case "mac", "host": polish ? "Mac" : "Mac"
        case "unit_test", "benchmark": polish ? "Test pomiarowy" : "Instrumented test"
        case "synthetic": polish ? "Dane testowe" : "Synthetic fixture"
        case "": polish ? "Nieznane źródło" : "Unknown source"
        default: source.replacingOccurrences(of: "_", with: " ")
        }
    }

    public static func performanceVerificationLabel(_ perf: ClimbAppPerformance, polish: Bool) -> String {
        if perf.deviceVerified {
            return polish ? "Zweryfikowane na urządzeniu" : "Device verified"
        }
        return polish ? "Niezweryfikowane · wymaga fizycznego iPhone’a" : "Unverified · requires physical iPhone"
    }

    public static func directionLabel(_ direction: ClimbDirection, polish: Bool) -> String {
        switch direction {
        case .max: polish ? "Wyżej = lepiej" : "Higher is better"
        case .min: polish ? "Niżej = lepiej" : "Lower is better"
        }
    }

    public static func samplingLabel(_ sampling: ClimbSampling, polish: Bool) -> String {
        switch sampling {
        case .fixedBaseline: polish ? "Stały zestaw bazowy" : "Fixed baseline"
        case .pairedAB: polish ? "Pary pomiarów A/B" : "Paired A/B"
        case .other(let raw):
            raw.isEmpty
                ? (polish ? "Profil hosta" : "Host profile")
                : raw.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    public static func hypothesisLabel(_ text: String, polish: Bool) -> String {
        guard polish else { return text }
        return [
            "Improve input parsing": "Popraw rozpoznawanie danych wejściowych",
            "Refine matching rules": "Doprecyzuj reguły dopasowania",
            "Change evaluation order": "Zmień kolejność sprawdzania",
            "Batch repeated work": "Grupuj powtarzające się operacje",
            "Reuse earlier calculations": "Wykorzystaj wcześniejsze obliczenia",
            "Reduce allocations": "Ogranicz przydzielanie pamięci",
            "Change algorithm": "Zmień algorytm",
            "Check edge cases": "Sprawdź przypadki graniczne",
            "Alternative implementation": "Inny sposób realizacji",
            "Incomplete trial": "Niedokończona próba",
            "Invalid proposal": "Nieprawidłowa propozycja",
            "Repeated strategy": "Powtórzona strategia"
        ][text] ?? text
    }

    public static func outcomeLabel(_ outcome: ClimbTrialOutcome, polish: Bool) -> String {
        switch outcome {
        case .kept: polish ? "Zachowano" : "Kept"
        case .regression: polish ? "Pogorszenie" : "Regression"
        case .noise: polish ? "Za mały zysk / szum" : "Below threshold / noise"
        case .guardFailed: polish ? "Nie przeszła kontroli" : "Guard failed"
        case .challenge: polish ? "Weto recenzenta" : "Reviewer veto"
        case .infra: polish ? "Awaria środowiska" : "Lab / infra error"
        case .interrupted: polish ? "Przerwano" : "Interrupted"
        }
    }

    public static func lostAccess(_ error: Error) -> Bool {
        guard let error = error as? NestraError else { return false }
        switch error {
        case .forbidden, .unauthorized, .missingToken, .permissionsChanged: return true
        default: return false
        }
    }

    public static func stopLabel(for snapshot: ClimbSnapshot, polish: Bool) -> String? {
        guard snapshot.reason != "target" || snapshot.holdoutTargetConfirmed else { return nil }
        return reasonLabel(snapshot.reason, polish: polish)
    }

    public static func reasonLabel(_ reason: String, polish: Bool) -> String? {
        let key = reason.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty else { return nil }
        switch key {
        case "target":
            return polish ? "Osiągnięto cel" : "Target reached"
        case "plateau":
            return polish ? "Seria prób bez poprawy (stagnacja)" : "Stopped after plateau (no further gain)"
        case "budget":
            return polish ? "Wyczerpano limit czasu lub prób" : "Time or trial budget reached"
        case "cancelled", "canceled":
            return polish ? "Anulowano przez właściciela" : "Cancelled by owner"
        case "owner_finish":
            return polish ? "Zakończono na polecenie właściciela" : "Finished by owner"
        case "blocked":
            return polish ? "Zablokowano przez kontrolę lub środowisko" : "Blocked by guard or environment"
        case "no_gain":
            return polish ? "Brak potwierdzonej poprawy" : "No confirmed improvement"
        case "holdout":
            return polish ? "Niezaliczona weryfikacja na zbiorze końcowym" : "Holdout verification failed"
        case "repair_limit":
            return polish ? "Zabrakło czasu lub prób na poprawkę" : "No time or trials left for a repair"
        case "repair_failed":
            return polish ? "Poprawka nie przeszła kontroli" : "The repair did not pass verification"
        case "veto_unconfirmed":
            return polish ? "Nie udało się potwierdzić weta. Oceń zmianę ręcznie" : "Unconfirmed veto. Manual review required"
        case "review_probe":
            return polish ? "Nie udało się sprawdzić regresji" : "Regression check unavailable"
        case "review_suite_changed":
            return polish ? "Zmieniono zestaw testów. Zatwierdź nowy plan" : "Checks changed. Approve a new plan"
        case "review":
            return polish ? "Zatrzymano po niezależnej recenzji" : "Stopped by independent review"
        case "improved":
            return polish ? "Potwierdzono poprawę, ale cel pozostaje poza zasięgiem" : "Verified improvement below the target"
        case "owner_changed":
            return polish ? "Zmieniły się uprawnienia lub projekt" : "Project or permissions changed"
        case "provider":
            return polish ? "Agent niedostępny" : "Agent unavailable"
        case "quota":
            return polish ? "Wyczerpano limit modelu" : "Model usage limit reached"
        case "baseline":
            return polish ? "Nie udało się potwierdzić pomiaru początkowego" : "Baseline check failed"
        case "calibration_required":
            return polish ? "Skalibruj profil na Macu" : "Calibrate the profile on your Mac"
        case "immutable_path", "climb_profile_changed", "branch_changed", "no_editable_sources":
            return polish ? "Sprawdź zakres i profil na Macu" : "Review scope and profile on your Mac"
        case "paused":
            return polish ? "Wstrzymano przez właściciela" : "Paused by owner"
        default:
            return humanizeRunReason(reason)
        }
    }

    public static func statusLabel(_ status: String, polish: Bool) -> String {
        switch status.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "RUNNING", "STARTED", "IN_PROGRESS": polish ? "W trakcie" : "Running"
        case "PAUSED", "INTERRUPTED": polish ? "Wstrzymano" : "Paused"
        case "VERIFYING": polish ? "Weryfikacja końcowa" : "Final verification"
        case "COMPLETED", "DONE", "FINISHED": polish ? "Zakończono" : "Completed"
        case "CANCELLED", "CANCELED": polish ? "Anulowano" : "Cancelled"
        case "BLOCKED", "STALLED": polish ? "Zablokowano" : "Blocked"
        case "KEPT": polish ? "Zachowano gałąź" : "Branch kept"
        case "DISCARDED": polish ? "Odrzucono propozycję" : "Proposal discarded"
        case "BUDGET_EXHAUSTED": polish ? "Wyczerpano limit" : "Budget exhausted"
        case "READY": polish ? "Gotowa do startu" : "Ready to launch"
        default: polish ? "Stan niedostępny" : "Status unavailable"
        }
    }

    public static func verdict(for snapshot: ClimbSnapshot, polish: Bool) -> ClimbVerdictPresentation {
        if snapshot.normalizedStatus == "KEPT" {
            return ClimbVerdictPresentation(
                title: polish ? "Gałąź zachowana do przeglądu" : "Branch kept for review",
                detail: polish
                    ? "Decyzja zapisana. Włączenie do głównej gałęzi i wydanie pozostają osobnym krokiem."
                    : "Decision recorded. Merging to main and releasing remain separate steps.",
                tone: .verified
            )
        }
        if snapshot.normalizedStatus == "DISCARDED" {
            return ClimbVerdictPresentation(
                title: polish ? "Propozycja odrzucona" : "Proposal discarded",
                detail: polish
                    ? "Decyzja zapisana bez usuwania repozytorium. Historia prób pozostała zachowana."
                    : "Decision recorded without deleting your repository. Trial history is preserved.",
                tone: .neutral
            )
        }
        if snapshot.holdoutTargetConfirmed {
            let holdoutText = formatMetric(snapshot.holdout, unit: snapshot.objective.unit, polish: polish)
            return ClimbVerdictPresentation(
                title: polish ? "Cel potwierdzony na zbiorze końcowym" : "Target confirmed on holdout",
                detail: polish
                    ? "Osobne sprawdzenie końcowe potwierdziło \(holdoutText)."
                    : "Independent holdout verification confirmed \(holdoutText).",
                tone: .verified
            )
        }
        if snapshot.verified && snapshot.hasAcceptedImprovement {
            let holdoutText = snapshot.holdout.map { formatMetric($0, unit: snapshot.objective.unit, polish: polish) }
            return ClimbVerdictPresentation(
                title: polish ? "Potwierdzona poprawa poniżej celu" : "Verified improvement below target",
                detail: holdoutText.map {
                    polish ? "Zbiór końcowy: \($0). Cel nie został jeszcze w pełni osiągnięty."
                           : "Holdout score: \($0). Target was not fully reached."
                } ?? (polish ? "Zweryfikowano poprawę względem wersji początkowej." : "Verified improvement over baseline."),
                tone: .progress
            )
        }
        if snapshot.isPausedLike || snapshot.normalizedStatus == "READY" || snapshot.normalizedStatus == "CANCELLED" {
            return ClimbVerdictPresentation(
                title: statusLabel(snapshot.normalizedStatus, polish: polish),
                detail: stopLabel(for: snapshot, polish: polish) ?? (polish ? "Oczekiwanie na start." : "Waiting to start."),
                tone: .neutral
            )
        }
        if !snapshot.hasAcceptedImprovement && !snapshot.isRunningLike {
            return ClimbVerdictPresentation(
                title: polish ? "Brak poprawy" : "No improvement",
                detail: polish
                    ? "Żadna próba nie przyniosła bezpiecznej poprawy. Integracja nie jest proponowana."
                    : "No trial produced a safe improvement. Integration is not recommended.",
                tone: .warning
            )
        }
        if snapshot.isRunningLike {
            let actor = snapshot.activeAuthor.map(authorDisplayName)
            return ClimbVerdictPresentation(
                title: polish ? "Optymalizacja w trakcie" : "Optimization running",
                detail: actor.map {
                    polish ? "Aktywny autor: \($0). Wynik roboczy przed końcową weryfikacją."
                           : "Active author: \($0). Working score before final verification."
                } ?? (polish ? "Wynik roboczy przed końcową weryfikacją." : "Working score before final verification."),
                tone: .progress
            )
        }
        return ClimbVerdictPresentation(
            title: polish ? "Wynik roboczy (niezweryfikowany)" : "Working best (unverified)",
            detail: polish
                ? "Osiągnięcie celu zgłaszamy dopiero po niezależnej weryfikacji na zbiorze końcowym."
                : "Target attainment is only reported after independent holdout verification.",
            tone: .warning
        )
    }

    /// Formats resolved denominator string, strictly displaying "brak danych" / "No data" when `valid == 0`.
    public static func acceptanceText(for agent: ClimbAgentStats, polish: Bool) -> String {
        guard agent.valid > 0 else {
            return polish ? "brak danych (0 rozstrzygniętych)" : "No data (0 resolved)"
        }
        let pct = Int((min(1, Double(agent.kept) / Double(agent.valid)) * 100.0).rounded())
        return polish
            ? "Przyjęte: \(agent.kept) z \(agent.valid) (\(pct)%)"
            : "Kept: \(agent.kept) of \(agent.valid) (\(pct)%)"
    }

    public static func medianGainText(for agent: ClimbAgentStats, unit: String, polish: Bool) -> String {
        guard agent.valid > 0, agent.kept > 0, let median = agent.medianGain, median.isFinite else {
            return polish ? "brak danych" : "No data"
        }
        return formatSignedGain(median, unit: unit, polish: polish)
    }

    public static func timeShareText(for agent: ClimbAgentStats, totalElapsedS: Double, polish: Bool) -> String {
        let dur = formatDuration(agent.elapsedS, polish: polish)
        guard totalElapsedS > 0 else { return dur }
        let share = Int(min(100, max(0, (agent.elapsedS / totalElapsedS) * 100.0)).rounded())
        return "\(dur) (\(share)%)"
    }

    public static func nonWinnerFootnote(polish: Bool) -> String {
        polish
            ? "Wynik zależy od kolejności prób i trudności zadań w tej misji. Dane z końcowej weryfikacji nie zmieniają wkładu autorów. Nie wyłaniamy globalnego zwycięzcy."
            : "Results reflect trial order and task difficulty within this mission. Holdout verification does not alter author attribution. No global winner is declared."
    }

    public static func unsupportedHostMessage(polish: Bool) -> String {
        polish
            ? "Zaktualizuj Nestrę na Macu, aby uruchamiać i przeglądać optymalizację hill climbing."
            : "Update Nestra on your Mac to run and inspect hill climbing optimizations."
    }

    public static func actionTitle(_ action: ClimbOwnerAction, polish: Bool) -> String {
        switch action {
        case .pause: polish ? "Wstrzymaj" : "Pause"
        case .resume: polish ? "Wznów" : "Resume"
        case .finish: polish ? "Zakończ i sprawdź najlepszą" : "Finish & Verify Best"
        case .cancel: polish ? "Anuluj misję" : "Cancel Mission"
        case .keep: polish ? "Zachowaj gałąź do przeglądu" : "Keep Branch for Review"
        case .discard: polish ? "Odrzuć propozycję" : "Discard Proposal"
        }
    }

    public static func actionSymbol(_ action: ClimbOwnerAction) -> String {
        switch action {
        case .pause: "pause.fill"
        case .resume: "play.fill"
        case .finish: "checkmark.seal"
        case .cancel: "xmark.circle"
        case .keep: "checkmark.circle.fill"
        case .discard: "trash"
        }
    }

    public static func biometricReason(for action: ClimbOwnerAction, hostName: String, polish: Bool) -> String {
        switch action {
        case .pause:
            return polish ? "Wstrzymaj optymalizację na \(hostName)" : "Pause optimization on \(hostName)"
        case .resume:
            return polish ? "Wznów optymalizację na \(hostName)" : "Resume optimization on \(hostName)"
        case .finish:
            return polish ? "Zakończ i zweryfikuj najlepszą wersję na \(hostName)" : "Finish and verify best version on \(hostName)"
        case .cancel:
            return polish ? "Anuluj optymalizację na \(hostName)" : "Cancel optimization on \(hostName)"
        case .keep:
            return polish ? "Zapisz decyzję o zachowaniu gałęzi na \(hostName)" : "Record decision to keep branch on \(hostName)"
        case .discard:
            return polish ? "Zapisz decyzję o odrzuceniu propozycji na \(hostName)" : "Record decision to discard proposal on \(hostName)"
        }
    }

    public static func confirmation(for action: ClimbOwnerAction, polish: Bool) -> ClimbActionConfirmation {
        switch action {
        case .pause:
            return ClimbActionConfirmation(
                title: polish ? "Wstrzymać optymalizację?" : "Pause optimization?",
                message: polish
                    ? "Bieżąca praca zatrzyma się na bezpiecznej granicy. Zegar limitu czasu nadal biegnie."
                    : "Current work stops at a safe boundary. The wall-clock time limit continues running.",
                confirmTitle: polish ? "Wstrzymaj z Face ID" : "Pause with Face ID",
                isDestructive: false
            )
        case .resume:
            return ClimbActionConfirmation(
                title: polish ? "Wznowić optymalizację?" : "Resume optimization?",
                message: polish
                    ? "Nestra wznowi pętlę od ostatniej zatwierdzonej wersji w tych samych granicach."
                    : "Nestra will resume from the latest kept version within the approved boundaries.",
                confirmTitle: polish ? "Wznów z Face ID" : "Resume with Face ID",
                isDestructive: false
            )
        case .finish:
            return ClimbActionConfirmation(
                title: polish ? "Zakończyć i sprawdzić najlepszą wersję?" : "Finish and verify best version?",
                message: polish
                    ? "Przerwie dalsze próby i uruchomi niezależną końcową recenzję oraz sprawdzenie na zbiorze końcowym."
                    : "Stops searching and runs independent final review plus holdout verification on the best version.",
                confirmTitle: polish ? "Zakończ z Face ID" : "Finish with Face ID",
                isDestructive: false
            )
        case .cancel:
            return ClimbActionConfirmation(
                title: polish ? "Anulować optymalizację?" : "Cancel optimization?",
                message: polish
                    ? "Zatrzyma procesy, zachowa historię prób i nie uruchomi dalszych testów."
                    : "Stops running processes, preserves trial history, and skips further tests.",
                confirmTitle: polish ? "Anuluj z Face ID" : "Cancel with Face ID",
                isDestructive: true
            )
        case .keep:
            return ClimbActionConfirmation(
                title: polish ? "Zachować gałąź do przeglądu?" : "Keep branch for review?",
                message: polish
                    ? "Zapisuje wyłącznie decyzję właściciela. Nie scala zmian z główną gałęzią ani niczego nie wdraża."
                    : "Records your decision only. Does not merge into main or deploy.",
                confirmTitle: polish ? "Zachowaj z Face ID" : "Keep with Face ID",
                isDestructive: false
            )
        case .discard:
            return ClimbActionConfirmation(
                title: polish ? "Odrzucić propozycję?" : "Discard proposal?",
                message: polish
                    ? "Zapisuje decyzję o odrzuceniu propozycji bez usuwania repozytorium ani historii prób."
                    : "Records your decision to discard this proposal without deleting your repository or history.",
                confirmTitle: polish ? "Odrzuć z Face ID" : "Discard with Face ID",
                isDestructive: true
            )
        }
    }

    public static func errorMessage(for error: Error, polish: Bool) -> String {
        if let nestra = error as? NestraError {
            switch nestra {
            case .staleClimb:
                return polish
                    ? "Stan optymalizacji zmienił się na Macu. Odświeżono najnowszy wynik — sprawdź go przed kolejną akcją."
                    : "Optimization state changed on your Mac. Refreshed the latest snapshot — review it before acting."
            case .httpError(404, _):
                return unsupportedHostMessage(polish: polish)
            case .forbidden:
                return polish
                    ? "To urządzenie nie ma uprawnień do sterowania optymalizacją na tym Macu."
                    : "This device doesn’t have permission to control optimization on this Mac."
            case .unauthorized, .missingToken:
                return polish
                    ? "Dostęp wygasł lub został cofnięty. Sparuj ponownie to urządzenie z Makiem."
                    : "Access was revoked or expired. Pair this device with your Mac again."
            case .biometricsFailed, .biometricsUnavailable:
                return polish
                    ? "Potwierdzenie Face ID nie zostało ukończone. Żadna akcja nie została wykonana."
                    : "Face ID verification did not complete. No action was taken."
            default:
                break
            }
        }
        return polish
            ? "Nie udało się potwierdzić operacji na Macu. Odśwież widok."
            : "Couldn’t confirm the action on your Mac. Refresh and try again."
    }

    public static func availableActions(for snapshot: ClimbSnapshot) -> [ClimbOwnerAction] {
        if snapshot.isDecisionRecorded || (snapshot.pending != nil && snapshot.pending != "resume") { return [] }
        if snapshot.isRunningLike {
            return snapshot.normalizedStatus == "VERIFYING" ? [.pause, .cancel] : [.pause, .finish, .cancel]
        }
        if snapshot.isPausedLike {
            return [.resume, .cancel]
        }
        if snapshot.isFinishedForDecision && snapshot.verified && snapshot.hasAcceptedImprovement {
            return [.keep, .discard]
        }
        return []
    }

    /// Builds chart series separating valid numeric scores from missing metrics (`score == nil`),
    /// placing missing metrics beyond the worse end of the numeric scale so they are never plotted as `0`.
    /// Single-pass min/max and sorted-check avoid unnecessary allocations on 100+ trial missions.
    public static func buildChartSeries(for snapshot: ClimbSnapshot) -> ClimbChartSeries {
        let rawTrials = snapshot.trials
        var isSorted = true
        if rawTrials.count > 1 {
            for idx in 1..<rawTrials.count where rawTrials[idx].trial < rawTrials[idx - 1].trial {
                isSorted = false
                break
            }
        }
        let sortedTrials = isSorted ? rawTrials : rawTrials.sorted { $0.trial < $1.trial }
        let baseline = snapshot.baseline ?? sortedTrials.first?.before

        var rawMin = snapshot.objective.target
        var rawMax = snapshot.objective.target
        @inline(__always)
        func include(_ candidate: Double?) {
            guard let v = candidate, v.isFinite else { return }
            if v < rawMin { rawMin = v }
            if v > rawMax { rawMax = v }
        }
        include(baseline)
        include(snapshot.best)
        include(snapshot.holdout)

        var hasMissing = false
        for trial in sortedTrials {
            if let s = trial.score, s.isFinite {
                include(s)
            } else {
                hasMissing = true
            }
            include(trial.after)
        }

        let span = max(abs(rawMax - rawMin), max(abs(snapshot.objective.minDelta) * 2, 1.0))
        let pad = span * 0.14
        let validLower = rawMin - pad
        let validUpper = rawMax + pad

        let minimize = snapshot.objective.direction == .min
        let edge = minimize ? validUpper : validLower
        let step = minimize ? span : -span
        let missingSeparatorY: Double? = hasMissing ? edge + step * 0.06 : nil
        let missingBandY: Double? = hasMissing ? edge + step * 0.27 : nil
        let yMin = hasMissing && !minimize ? edge + step * 0.48 : validLower
        let yMax = hasMissing && minimize ? edge + step * 0.48 : validUpper

        var stepPoints: [ClimbChartStepPoint] = []
        stepPoints.reserveCapacity(sortedTrials.count + 1)
        var runningBest = baseline
        var cumulativeSeconds: Double = 0
        if let startBest = runningBest {
            stepPoints.append(ClimbChartStepPoint(trial: 0, elapsedMinutes: 0, best: startBest))
        }

        var trialPoints: [ClimbChartTrialPoint] = []
        trialPoints.reserveCapacity(sortedTrials.count)
        for trial in sortedTrials {
            cumulativeSeconds += max(0, trial.elapsedS)
            let minutes = cumulativeSeconds / 60.0
            if let after = trial.after, after.isFinite {
                runningBest = after
            } else if trial.outcome.isKept, let score = trial.score {
                runningBest = score
            }
            if let currentBest = runningBest {
                stepPoints.append(ClimbChartStepPoint(trial: trial.trial, elapsedMinutes: minutes, best: currentBest))
            }
            let isMissing = trial.score == nil
            let plottedY = trial.score ?? missingBandY ?? validLower
            trialPoints.append(
                ClimbChartTrialPoint(
                    trial: trial,
                    cumulativeElapsedMinutes: minutes,
                    plottedY: plottedY,
                    isMissingMetric: isMissing,
                    bestAfter: runningBest
                )
            )
        }

        return ClimbChartSeries(
            stepPoints: stepPoints,
            trialPoints: trialPoints,
            yMin: yMin,
            yMax: yMax,
            missingBandY: missingBandY,
            missingSeparatorY: missingSeparatorY,
            hasMissingMetrics: hasMissing
        )
    }

    /// O(log n) nearest trial lookup on sorted trial points for responsive chart tap selection.
    public static func trialSelection(
        current: Int?, requested: Int?, trials: [Int: ClimbTrial], latest: Int?
    ) -> Int? {
        if let current, trials[current] != nil { return current }
        if let requested, trials[requested] != nil { return requested }
        return latest
    }

    public static func nearestTrial(in series: ClimbChartSeries, to xValue: Double, byTime: Bool) -> Int? {
        let points = series.trialPoints
        guard !points.isEmpty else { return nil }
        @inline(__always)
        func xCoord(_ point: ClimbChartTrialPoint) -> Double {
            byTime ? point.cumulativeElapsedMinutes : Double(point.trial.trial)
        }
        var low = 0
        var high = points.count - 1
        while low < high {
            let mid = (low + high) / 2
            if xCoord(points[mid]) < xValue {
                low = mid + 1
            } else {
                high = mid
            }
        }
        if low == 0 {
            return points[0].trial.trial
        }
        let prev = points[low - 1]
        let curr = points[low]
        return abs(xCoord(prev) - xValue) <= abs(xCoord(curr) - xValue) ? prev.trial.trial : curr.trial.trial
    }

    public static func distinctAuthors(for snapshot: ClimbSnapshot) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for raw in snapshot.objective.authors + snapshot.agents.map(\.author) + snapshot.trials.map(\.author) {
            let key = raw.lowercased()
            if !key.isEmpty, seen.insert(key).inserted {
                result.append(authorDisplayName(raw))
            }
        }
        return result
    }

    public static func sortedPhases(for perf: ClimbAppPerformance, polish: Bool) -> [ClimbPerformancePhaseItem] {
        let total = perf.totalPhaseMs
        return perf.phasesMs
            .sorted { lhs, rhs in
                if lhs.value != rhs.value { return lhs.value > rhs.value }
                return lhs.key < rhs.key
            }
            .map { key, ms in
                ClimbPerformancePhaseItem(
                    key: key,
                    label: phaseLabel(key, polish: polish),
                    milliseconds: ms,
                    share: total > 0 ? min(1.0, max(0.0, ms / total)) : 0
                )
            }
    }

    public static func buildAppPerformancePoints(for snapshot: ClimbSnapshot) -> [ClimbPerformanceTrialPoint] {
        var points: [ClimbPerformanceTrialPoint] = []
        points.reserveCapacity(snapshot.trials.count)
        for trial in snapshot.trials {
            points.append(
                ClimbPerformanceTrialPoint(
                    trial: trial.trial,
                    author: trial.author,
                    outcome: trial.outcome,
                    p50Ms: trial.appPerformance?.p50Ms,
                    p95Ms: trial.appPerformance?.p95Ms,
                    memoryMb: trial.appPerformance?.memoryMb,
                    hitchesMsPerMin: trial.appPerformance?.hitchesMsPerMin
                )
            )
        }
        return points
    }

    // MARK: - 0.28 Efficiency & Context Policy Presentation

    public static func contextPolicyLabel(_ policy: String, polish: Bool) -> String {
        let key = policy.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return switch key {
        case "full": polish ? "Pełny kontekst" : "Full context"
        case "balanced": polish ? "Zbalansowana" : "Balanced"
        case "compact": polish ? "Kompaktowa" : "Compact"
        case "": polish ? "Domyślna" : "Default"
        default: key.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    public static func efficiencyRoleLabel(_ role: String, polish: Bool) -> String {
        let key = role.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return switch key {
        case "author", "propose", "proposal": polish ? "Autor" : "Author"
        case "reviewer", "review", "critic": polish ? "Recenzent" : "Reviewer"
        case "final_review", "holdout_review": polish ? "Recenzja końcowa" : "Final review"
        case "planner", "plan": polish ? "Planowanie" : "Planning"
        case "coordinator": polish ? "Koordynacja" : "Coordination"
        case "": polish ? "Rola" : "Role"
        default: key.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    public static func formatTokenCount(_ tokens: Int?, polish: Bool) -> String {
        guard let tokens, tokens >= 0 else {
            return polish ? "brak telemetrii" : "No telemetry"
        }
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.groupingSeparator = polish ? "\u{00A0}" : ","
        return formatter.string(from: NSNumber(value: tokens)) ?? String(tokens)
    }

    public static func formatEfficiencyTotalTokens(_ efficiency: ClimbEfficiency, polish: Bool) -> String {
        if efficiency.hasCompleteTelemetry, let total = efficiency.tokens {
            return formatTokenCount(total, polish: polish)
        }
        if efficiency.knownTokens > 0 {
            let known = formatTokenCount(efficiency.knownTokens, polish: polish)
            return polish ? "≥ \(known) (niepełne)" : "≥ \(known) (partial)"
        }
        return polish ? "brak danych" : "No data"
    }

    public static func formatTokensPerSuccess(_ efficiency: ClimbEfficiency, polish: Bool) -> String {
        guard efficiency.canReportTokensPerSuccess, let value = efficiency.tokensPerSuccess else {
            return polish ? "niezweryfikowane" : "Unverified"
        }
        return formatTokenCount(Int(value.rounded()), polish: polish)
    }

    public static func formatCostUsd(_ efficiency: ClimbEfficiency, polish: Bool) -> String {
        guard efficiency.canReportCostUsd, let usd = efficiency.costUsd else {
            return polish ? "niezweryfikowane" : "Unverified"
        }
        let raw = String(format: "%.2f", locale: Locale(identifier: "en_US_POSIX"), usd)
        return polish ? "$\(raw.replacingOccurrences(of: ".", with: ","))" : "$\(raw)"
    }

    public static func efficiencyCoverageNotice(
        for efficiency: ClimbEfficiency,
        calls: [ClimbCallRecord],
        polish: Bool
    ) -> String {
        let failedCalls = calls.filter { $0.failure != nil }.count
        if !efficiency.hasCompleteTelemetry {
            return polish
                ? "Niepełna telemetria (\(efficiency.reported) z \(efficiency.calls) wywołań) — oszczędności nie są ogłaszane."
                : "Incomplete telemetry (\(efficiency.reported) of \(efficiency.calls) calls) — no savings claimed."
        }
        if efficiency.verifiedSuccesses == 0 {
            return polish
                ? "Brak zweryfikowanych sukcesów — oszczędności nie są ogłaszane."
                : "No verified successes — no savings claimed."
        }
        if failedCalls > 0 {
            return polish
                ? "Zarejestrowano \(failedCalls) awarii wywołań — bez deklaracji oszczędności."
                : "\(failedCalls) call failures recorded — shown without savings claims."
        }
        return polish
            ? "Pełna telemetria w tej misji. Potwierdzenie oszczędności wymaga osobnego porównania 300 zadań w CLI."
            : "Complete mission telemetry. Confirmed savings require the separate 300-task paired CLI evaluation."
    }

    public static func efficiencyNonRankingFootnote(polish: Bool) -> String {
        polish
            ? "Zestawienie według roli nie tworzy rankingu agentów wykonujących różne zadania."
            : "Role breakdown does not rank agents performing different tasks."
    }

    /// Builds a 2D Quality vs Token Cost scatter series separating missing tokens (`tokens == nil`)
    /// and missing scores (`score == nil`) into dedicated bands so neither is ever plotted as `0`.
    public static func buildEfficiencyChartSeries(for snapshot: ClimbSnapshot) -> ClimbEfficiencyChartSeries? {
        guard let efficiency = snapshot.efficiency, !efficiency.points.isEmpty else { return nil }
        let points = efficiency.points

        var tokenMin = Double.greatestFiniteMagnitude
        var tokenMax = -Double.greatestFiniteMagnitude
        var hasNumericTokens = false
        var hasMissingTokens = false

        var scoreMin = snapshot.objective.target
        var scoreMax = snapshot.objective.target
        if let baseline = snapshot.baseline, baseline.isFinite {
            scoreMin = min(scoreMin, baseline)
            scoreMax = max(scoreMax, baseline)
        }
        var hasMissingScores = false

        for pt in points {
            if let tok = pt.tokens {
                let d = Double(tok)
                hasNumericTokens = true
                if d < tokenMin { tokenMin = d }
                if d > tokenMax { tokenMax = d }
            } else {
                hasMissingTokens = true
            }
            if let score = pt.score, score.isFinite {
                if score < scoreMin { scoreMin = score }
                if score > scoreMax { scoreMax = score }
            } else {
                hasMissingScores = true
            }
        }

        if !hasNumericTokens {
            tokenMin = 1000
            tokenMax = 2000
        }
        let tokenSpan = max(tokenMax - tokenMin, max(tokenMax * 0.2, 500.0))
        let tokenPad = tokenSpan * 0.14
        let validXMin = max(0, tokenMin - tokenPad)
        let validXMax = tokenMax + tokenPad

        let missingTokenSeparatorX: Double? = hasMissingTokens ? validXMin - tokenSpan * 0.08 : nil
        let missingTokenBandX: Double? = hasMissingTokens ? validXMin - tokenSpan * 0.28 : nil
        let xMin = hasMissingTokens ? validXMin - tokenSpan * 0.48 : validXMin
        let xMax = validXMax

        let scoreSpan = max(abs(scoreMax - scoreMin), max(abs(snapshot.objective.minDelta) * 2, 1.0))
        let scorePad = scoreSpan * 0.14
        let validYMin = scoreMin - scorePad
        let validYMax = scoreMax + scorePad

        let minimize = snapshot.objective.direction == .min
        let edge = minimize ? validYMax : validYMin
        let step = minimize ? scoreSpan : -scoreSpan
        let missingScoreSeparatorY: Double? = hasMissingScores ? edge + step * 0.06 : nil
        let missingScoreBandY: Double? = hasMissingScores ? edge + step * 0.27 : nil
        let yMin = hasMissingScores && !minimize ? edge + step * 0.48 : validYMin
        let yMax = hasMissingScores && minimize ? edge + step * 0.48 : validYMax

        var plotted: [ClimbEfficiencyPlottedPoint] = []
        plotted.reserveCapacity(points.count)
        for pt in points {
            let isMissingTok = pt.tokens == nil
            let isMissingScore = pt.score == nil
            let plottedX = pt.tokens.map(Double.init) ?? missingTokenBandX ?? validXMin
            let plottedY = pt.score ?? missingScoreBandY ?? validYMin
            plotted.append(
                ClimbEfficiencyPlottedPoint(
                    point: pt,
                    plottedX: plottedX,
                    plottedY: plottedY,
                    isMissingTokens: isMissingTok,
                    isMissingScore: isMissingScore
                )
            )
        }

        return ClimbEfficiencyChartSeries(
            points: plotted,
            xMin: xMin,
            xMax: xMax,
            yMin: yMin,
            yMax: yMax,
            missingTokenBandX: missingTokenBandX,
            missingTokenSeparatorX: missingTokenSeparatorX,
            missingScoreBandY: missingScoreBandY,
            missingScoreSeparatorY: missingScoreSeparatorY,
            hasMissingTokens: hasMissingTokens,
            hasMissingScores: hasMissingScores
        )
    }
}

public struct ClimbEfficiencyPlottedPoint: Identifiable, Hashable, Sendable {
    public var id: Int { point.trial }
    public let point: ClimbEfficiencyPoint
    public let plottedX: Double
    public let plottedY: Double
    public let isMissingTokens: Bool
    public let isMissingScore: Bool

    public init(
        point: ClimbEfficiencyPoint,
        plottedX: Double,
        plottedY: Double,
        isMissingTokens: Bool,
        isMissingScore: Bool
    ) {
        self.point = point
        self.plottedX = plottedX
        self.plottedY = plottedY
        self.isMissingTokens = isMissingTokens
        self.isMissingScore = isMissingScore
    }
}

public struct ClimbEfficiencyChartSeries: Equatable, Sendable {
    public let points: [ClimbEfficiencyPlottedPoint]
    public let xMin: Double
    public let xMax: Double
    public let yMin: Double
    public let yMax: Double
    public let missingTokenBandX: Double?
    public let missingTokenSeparatorX: Double?
    public let missingScoreBandY: Double?
    public let missingScoreSeparatorY: Double?
    public let hasMissingTokens: Bool
    public let hasMissingScores: Bool

    public func isNumericTokenTick(_ x: Double) -> Bool {
        guard let separator = missingTokenSeparatorX else { return true }
        return x > separator
    }

    public func isNumericScoreTick(_ y: Double) -> Bool {
        guard let separator = missingScoreSeparatorY, let band = missingScoreBandY else { return true }
        return band < separator ? y > separator : y < separator
    }

    public func nearestTrial(toX xVal: Double, yVal: Double) -> Int? {
        guard !points.isEmpty else { return nil }
        let xRange = max(1.0, xMax - xMin)
        let yRange = max(1.0, yMax - yMin)
        return points.min { lhs, rhs in
            let ldx = (lhs.plottedX - xVal) / xRange
            let ldy = (lhs.plottedY - yVal) / yRange
            let rdx = (rhs.plottedX - xVal) / xRange
            let rdy = (rhs.plottedY - yVal) / yRange
            return (ldx * ldx + ldy * ldy) < (rdx * rdx + rdy * rdy)
        }?.point.trial
    }
}

public struct ClimbPerformancePhaseItem: Identifiable, Hashable, Sendable {
    public var id: String { key }
    public let key: String
    public let label: String
    public let milliseconds: Double
    public let share: Double

    public init(key: String, label: String, milliseconds: Double, share: Double) {
        self.key = key
        self.label = label
        self.milliseconds = milliseconds
        self.share = share
    }
}

public struct ClimbPerformanceTrialPoint: Identifiable, Hashable, Sendable {
    public var id: Int { trial }
    public let trial: Int
    public let author: String
    public let outcome: ClimbTrialOutcome
    public let p50Ms: Double?
    public let p95Ms: Double?
    public let memoryMb: Double?
    public let hitchesMsPerMin: Double?

    public var hasMeasurement: Bool { p50Ms != nil && p95Ms != nil }

    public init(
        trial: Int,
        author: String,
        outcome: ClimbTrialOutcome,
        p50Ms: Double?,
        p95Ms: Double?,
        memoryMb: Double?,
        hitchesMsPerMin: Double?
    ) {
        self.trial = trial
        self.author = author
        self.outcome = outcome
        self.p50Ms = p50Ms
        self.p95Ms = p95Ms
        self.memoryMb = memoryMb
        self.hitchesMsPerMin = hitchesMsPerMin
    }
}

public enum ClimbReviewEvidenceTone: Equatable, Sendable {
    case verifiedIssue
    case unconfirmed
    case passed
    case unavailable
}

public struct ClimbReviewEvidenceSummary: Equatable, Sendable {
    public let totalChecks: Int
    public let reproducedCount: Int
    public let unconfirmedVetoCount: Int
    public let guardRejectedAfterApprovalCount: Int
    public let repairCount: Int
    public let repairedKeptCount: Int
    public let uniqueCaseCount: Int

    public init(
        totalChecks: Int,
        reproducedCount: Int,
        unconfirmedVetoCount: Int,
        guardRejectedAfterApprovalCount: Int,
        repairCount: Int,
        repairedKeptCount: Int,
        uniqueCaseCount: Int
    ) {
        self.totalChecks = totalChecks
        self.reproducedCount = reproducedCount
        self.unconfirmedVetoCount = unconfirmedVetoCount
        self.guardRejectedAfterApprovalCount = guardRejectedAfterApprovalCount
        self.repairCount = repairCount
        self.repairedKeptCount = repairedKeptCount
        self.uniqueCaseCount = uniqueCaseCount
    }
}

/// Keep the first example of each distinct routing change visible in catalog order.
public struct ReviewCaseGroup: Identifiable {
    public var id: String { first.id }
    public let first: ClimbReviewCase
    public let others: [ClimbReviewCase]

    public static func grouped(_ cases: [ClimbReviewCase]) -> [Self] {
        struct Route: Hashable { let expected: String; let actual: String }
        var groups = Dictionary(grouping: cases) { Route(expected: $0.expected, actual: $0.actual) }
        return cases.compactMap { item in
            let route = Route(expected: item.expected, actual: item.actual)
            guard let matches = groups.removeValue(forKey: route) else { return nil }
            return Self(first: item, others: Array(matches.dropFirst()))
        }
    }
}

public extension HillClimbPresentation {
    // MARK: - 0.33 Evidence-Backed Review & Repair Presentation

    static func reviewPolicyLabel(_ policy: String, polish: Bool) -> String {
        let key = policy.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch key {
        case "evidence_v1", "evidence_v2", "evidence_v3":
            return polish ? "Weryfikacja weta i poprawka" : "Evidence-backed review & repair"
        case "":
            return polish ? "Standardowa" : "Standard"
        default:
            return key.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    static func reviewPolicySummary(_ policy: String?, polish: Bool) -> String? {
        guard let raw = policy?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        if ["evidence_v1", "evidence_v2", "evidence_v3"].contains(raw.lowercased()) {
            return polish
                ? "Mac sprawdza obu autorów na tych samych publicznych przykładach. Jeśli odtworzy błąd i wystarczy budżetu, autor może raz poprawić zmianę. Drugi model oceni ją ponownie. Niepotwierdzone weto zatrzymuje misję."
                : "The Mac checks both authors against the same public examples. If it reproduces a failure and budget remains, the author gets one repair with a fresh review by the other model. Unconfirmed vetoes still block the mission."
        }
        return nil
    }

    static func vetoCodeLabel(_ code: String?, polish: Bool) -> String? {
        guard let raw = code?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        switch raw.lowercased() {
        case "regression": return polish ? "regresja" : "regression"
        case "scope": return polish ? "zakres" : "scope"
        case "weakened_check": return polish ? "osłabione testy" : "weakened checks"
        case "shortcut": return polish ? "obejście kryteriów" : "shortcut"
        case "incomplete": return polish ? "braki" : "incomplete"
        case "safety": return polish ? "bezpieczeństwo" : "safety"
        case "routing_regression": return polish ? "regresja routingu" : "routing regression"
        default: return raw.replacingOccurrences(of: "_", with: " ")
        }
    }

    static func reviewEvidenceLabel(_ evidence: String, polish: Bool) -> String {
        switch evidence.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "reproduced": return polish ? "Potwierdzony błąd (host)" : "Verified issue (reproduced)"
        case "unconfirmed": return polish ? "Niepotwierdzone weto" : "Unconfirmed objection"
        case "passed": return polish ? "Kontrola zaliczona" : "Checks passed"
        case "unavailable": return polish ? "Dowód niedostępny" : "Evidence unavailable"
        default:
            let cleaned = evidence.trimmingCharacters(in: .whitespacesAndNewlines)
            return cleaned.isEmpty
                ? (polish ? "Dowód niedostępny" : "Evidence unavailable")
                : cleaned.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    static func reviewEvidenceTone(_ evidence: String) -> ClimbReviewEvidenceTone {
        switch evidence.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "reproduced": return .verifiedIssue
        case "unconfirmed": return .unconfirmed
        case "passed": return .passed
        default: return .unavailable
        }
    }

    static func reviewVerdictLabel(_ check: ClimbReviewCheck, polish: Bool) -> String {
        let reviewerName = check.reviewer.isEmpty
            ? (polish ? "Recenzent" : "Reviewer")
            : authorDisplayName(check.reviewer)
        switch check.normalizedVerdict {
        case "approved":
            if check.isApprovedThenGuardRejected {
                return polish
                    ? "Zgoda modelu \(reviewerName) · kontrola hosta odrzuciła zmianę"
                    : "\(reviewerName) approved · host guard rejected"
            }
            return polish ? "Zgoda modelu \(reviewerName)" : "\(reviewerName) approved"
        case "veto":
            let base = polish ? "Weto modelu \(reviewerName)" : "\(reviewerName) vetoed"
            if let reason = vetoCodeLabel(check.vetoCode, polish: polish) {
                return "\(base) · \(reason)"
            }
            return base
        case "unavailable":
            return polish ? "Brak werdyktu" : "No verdict"
        default:
            return polish ? "Brak werdyktu" : "No verdict"
        }
    }

    static func reviewOutcomeLabel(_ outcome: String, polish: Bool) -> String {
        let key = outcome.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if let parsed = ClimbTrialOutcome(rawValue: key) {
            return outcomeLabel(parsed, polish: polish)
        }
        switch key {
        case "pending": return polish ? "W toku" : "Pending"
        case "": return polish ? "W toku" : "Pending"
        default: return key.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    static func routingActionLabel(_ action: String, polish: Bool) -> String {
        let key = action.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch key {
        case "chat": return polish ? "czat" : "chat"
        case "shared_folders": return polish ? "udostępnione foldery" : "shared folders"
        case "project_setup": return polish ? "zakładanie projektu" : "project setup"
        case "list_projects": return polish ? "lista projektów" : "list projects"
        case "list_ideas": return polish ? "lista pomysłów" : "list ideas"
        case "save_idea": return polish ? "zapis pomysłu" : "save idea"
        case "confirm_idea": return polish ? "potwierdzenie pomysłu" : "confirm idea"
        case "plan_status": return polish ? "stan planu" : "plan status"
        case "project_status": return polish ? "stan projektu" : "project status"
        case "negotiate_and_plan": return polish ? "negocjacje i plan" : "negotiate and plan"
        case "resume_negotiate": return polish ? "wznowienie negocjacji" : "resume negotiation"
        case "negotiation_status": return polish ? "stan negocjacji" : "negotiation status"
        case "decline": return polish ? "odmowa" : "decline"
        case "plan", "plan_draft", "draft_plan", "draft": return polish ? "plan" : "plan"
        case "hill_climb", "hill_climb_draft", "climb": return polish ? "optymalizacja" : "optimization"
        case "action", "run", "mission", "execute", "launch": return polish ? "akcja" : "action"
        case "approve", "approval": return polish ? "zatwierdzenie" : "approval"
        case "control", "climb_control": return polish ? "sterowanie" : "control"
        case "": return polish ? "brak" : "none"
        default: return key.replacingOccurrences(of: "_", with: " ")
        }
    }

    static func reviewRepairBadge(for check: ClimbReviewCheck, polish: Bool) -> String? {
        guard let target = check.repairOf else { return nil }
        return polish ? "Próba naprawy #\(target)" : "Repair of #\(target)"
    }

    static func reviewCheckDetailNote(for check: ClimbReviewCheck, polish: Bool) -> String {
        let reviewerName = check.reviewer.isEmpty
            ? (polish ? "przeciwnego modelu" : "opposite model")
            : authorDisplayName(check.reviewer)
        if check.isApprovedThenGuardRejected {
            if check.isReproduced {
                return polish
                    ? "Recenzent zaakceptował zmianę, ale niezależna kontrola hosta odtworzyła błąd na publicznych przykładach i odrzuciła kandydata."
                    : "The reviewer approved, but the host guard independently reproduced a failure on public catalog cases and rejected the candidate."
            }
            return polish
                ? "Recenzent zaakceptował zmianę, ale kontrola hosta nadal ją odrzuciła."
                : "The reviewer approved, but the host guard still rejected the change."
        }
        if check.normalizedVerdict == "veto" && check.isReproduced {
            return polish
                ? "Mac odtworzył błąd. Ten test obowiązuje obu autorów."
                : "The Mac reproduced this failure. Both authors must pass this check."
        }
        if check.isUnconfirmedVeto {
            return polish
                ? "Mac nie potwierdził weta na publicznych przykładach. Weto nadal blokuje zmianę do ręcznej oceny."
                : "Host could not confirm a failure on public cases — the objection still blocks this candidate, without adding a regression case or granting a repair slot."
        }
        if check.isRepairAttempt {
            let target = check.repairOf ?? 0
            if check.isKept {
                return polish
                    ? "Poprawka do #\(target) przeszła testy regresji i ponowną recenzję modelu \(reviewerName)."
                    : "Corrective attempt for #\(target) passed full regression rechecks and fresh review by \(reviewerName)."
            }
            if check.isPending {
                return polish
                    ? "Próba naprawy dla #\(target) czeka na wynik ponownej kontroli i recenzji."
                    : "Corrective attempt for #\(target) is waiting for recheck and review outcome."
            }
            return polish
                ? "Poprawka do #\(target) została odrzucona."
                : "Corrective attempt for #\(target) was not accepted — repairs run within the approved budget with no guarantee of success."
        }
        if check.normalizedEvidence == "passed" && check.isKept {
            return polish
                ? "Zmiana przeszła testy regresji i recenzję modelu \(reviewerName)."
                : "The change passed regression checks and review by \(reviewerName)."
        }
        if check.normalizedVerdict == "unavailable" || check.normalizedEvidence == "unavailable" {
            return polish
                ? "Recenzja lub dowód były niedostępne w tej próbie — zmiana nie jest przyjmowana bez potwierdzenia."
                : "Review or evidence was unavailable for this trial — candidates are not accepted without confirmation."
        }
        return polish
            ? "Wynik sprawdzenia: \(reviewOutcomeLabel(check.outcome, polish: true))."
            : "Check outcome: \(reviewOutcomeLabel(check.outcome, polish: false))."
    }

    static func reviewEvidenceSummary(for snapshot: ClimbSnapshot) -> ClimbReviewEvidenceSummary {
        let checks = snapshot.reviewChecks
        return ClimbReviewEvidenceSummary(
            totalChecks: checks.count,
            reproducedCount: checks.filter(\.isReproduced).count,
            unconfirmedVetoCount: checks.filter(\.isUnconfirmedVeto).count,
            guardRejectedAfterApprovalCount: checks.filter(\.isApprovedThenGuardRejected).count,
            repairCount: checks.filter(\.isRepairAttempt).count,
            repairedKeptCount: checks.filter { $0.isRepairAttempt && $0.isKept }.count,
            uniqueCaseCount: snapshot.reproducedReviewCaseIds.count
        )
    }

    static func reviewEvidenceFootnote(polish: Bool) -> String {
        polish
            ? "Każda poprawka zużywa jedną z zatwierdzonych prób. Osobno pokazujemy ocenę całej przyjętej zmiany."
            : "Each repair uses one approved trial. The review of the full accepted change is shown separately."
    }
}

extension ClimbCrossReview {
    public func summary(polish: Bool) -> String {
        let actor = HillClimbPresentation.authorDisplayName(reviewer)
        switch decision {
        case "approved": return polish ? "\(actor) zatwierdza zmianę" : "\(actor) approved the change"
        case "veto":
            let reason = HillClimbPresentation.vetoCodeLabel(vetoCode, polish: polish)
            let text = polish ? "\(actor) odrzuca zmianę" : "\(actor) vetoed the change"
            return text + (reason.map { " · \($0)" } ?? "")
        default: return polish ? "Brak werdyktu" : "No verdict"
        }
    }
}
