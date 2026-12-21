import Foundation

/// One step per meaningful host event. Transport heartbeats update participants in place.
/// No inferred completions or percentages when reconnecting mid-turn.
public struct TurnTimeline: Equatable, Sendable {
    public struct Step: Equatable, Identifiable, Sendable {
        public let id: Int
        public let title: String
        public fileprivate(set) var waiting: [String] = []
        public fileprivate(set) var responded: [String] = []
        fileprivate let key: String
    }

    public private(set) var steps: [Step] = []
    public init() {}

    /// Revision details belong in the final reply. Keep changing suffixes out of the live timeline.
    public static func planningActivity(_ line: String, polish: Bool? = nil) -> String? {
        let phases = [
            (pl: "Planuję na zapisanej wersji", en: "Planning on saved revision"),
            (pl: "Sprawdzam wpływ zmian", en: "Checking impact of changes"),
            (pl: "Aktualizuję część planu", en: "Updating affected steps"),
            (pl: "Ponownie sprawdzam plan", en: "Reviewing updated plan")
        ]
        for phase in phases {
            let isPolish = line.hasPrefix(phase.pl)
            if isPolish || line.hasPrefix(phase.en) {
                return (polish ?? isPolish) ? phase.pl : phase.en
            }
        }
        return nil
    }

    /// Legacy hosts mix generic model and transport updates with concrete tool events.
    public static func isHeartbeat(_ text: String) -> Bool {
        let label = text.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(.punctuationCharacters))
            .lowercased()
        switch label {
        case "", "thinking", "analizuję", "analyzing", "nestra is thinking",
             "working", "praca w toku", "preparing a progress update",
             "getting started", "zaczynam pracę", "preparing a reply", "przygotowuję odpowiedź",
             "receiving response", "odbieranie odpowiedzi", "connected", "połączono",
             "tool activity", "praca z narzędziem", "received result", "odebrano wynik":
            return true
        default:
            return false
        }
    }

    public mutating func receive(_ text: String, polish: Bool) {
        let line = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !line.isEmpty else { return }
        if let title = Self.planningActivity(line, polish: polish) {
            append(title, title)
            return
        }
        let parts = line.components(separatedBy: "·").map { $0.trimmingCharacters(in: .whitespaces) }
        if parts.count == 2, ["Astra", "Neon", "Nestra"].contains(parts[0]), Self.isHeartbeat(parts[1]) {
            // A heartbeat can update an existing phase, never invent a new one.
            guard !steps.isEmpty,
                  ["Connected", "Połączono", "Received result", "Odebrano wynik",
                   "Receiving response", "Odbieranie odpowiedzi"].contains(parts[1]) else { return }
            let i = steps.count - 1
            let name = parts[0]
            if ["Odebrano wynik", "Received result"].contains(parts[1]) {
                steps[i].waiting.removeAll { $0 == name }
                if !steps[i].responded.contains(name) { steps[i].responded.append(name) }
            } else if !steps[i].waiting.contains(name) {
                steps[i].responded.removeAll { $0 == name }
                steps[i].waiting.append(name)
            }
            return
        }
        guard !parts.contains(where: Self.isHeartbeat) else { return }
        let phases = [
            ("NEGOTIATE R0:", "Zbieram propozycje", "Gathering proposals"),
            ("NEGOTIATE R1:", "Porównuję podejścia", "Comparing approaches"),
            ("Tworzę wspólny plan", "Układam wspólny plan", "Drafting a joint plan"),
            ("Drafting a joint plan", "Układam wspólny plan", "Drafting a joint plan"),
            ("NEGOTIATE R2:", "Sprawdzam gotowy plan", "Checking the plan")
        ]
        if let phase = phases.first(where: { line.hasPrefix($0.0) }) {
            append(phase.2, polish ? phase.1 : phase.2)
        } else {
            append(line, String(line.prefix(160)))
        }
    }

    private mutating func append(_ key: String, _ title: String) {
        guard steps.last?.key != key else { return }
        steps.append(Step(id: (steps.last?.id ?? 0) + 1, title: title, key: key))
        if steps.count > 6 { steps.removeFirst() }
    }
}
