import SwiftUI

/// The host can only order built-in facts. Reject the entire hint if any part is unfamiliar.
public struct RunPresentation: Codable, Equatable, Sendable {
    public enum Section: String, Codable, Sendable {
        case progress, sessions, duration, milestones
    }

    private enum Key: String, CodingKey {
        case schema, sections, unsupported

        init?(stringValue: String) {
            self = Self(rawValue: stringValue) ?? .unsupported
        }
    }

    public let sections: [Section]

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Key.self)
        guard !c.allKeys.contains(.unsupported),
              try c.decode(Int.self, forKey: .schema) == 1 else {
            throw DecodingError.dataCorruptedError(forKey: .schema, in: c, debugDescription: "Unsupported run presentation")
        }
        var items = try c.nestedUnkeyedContainer(forKey: .sections)
        var order: [Section] = []
        while !items.isAtEnd {
            let item = try items.decode(Section.self)
            guard !order.contains(item) else {
                throw DecodingError.dataCorruptedError(in: items, debugDescription: "Repeated run section")
            }
            order.append(item)
        }
        guard !order.isEmpty else {
            throw DecodingError.dataCorruptedError(in: items, debugDescription: "Empty run presentation")
        }
        sections = order
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: Key.self)
        try c.encode(1, forKey: .schema)
        try c.encode(sections, forKey: .sections)
    }
}

/// View-local state. The first successful detail pins even an old host's empty layout.
/// Polls, retries and actions continue to update the values displayed in that layout.
public struct RunCardVisit: Sendable {
    private var pinned: [RunPresentation.Section]?
    public var sections: [RunPresentation.Section] { pinned ?? [] }

    public init() {}

    public mutating func receive(_ detail: RunDetail) {
        if pinned == nil { pinned = detail.presentation?.sections ?? [] }
    }
}

/// A result in a transcript needs no access to the underlying task's files or commands.
public struct RunCardValues: Equatable, Sendable {
    public let sections: [RunPresentation.Section]
    let done, total: Int
    let sessions, duration: String
    let milestone: String?

    public init(_ detail: RunDetail) {
        sections = detail.presentation?.sections ?? []
        done = detail.milestonesDone
        total = detail.milestonesTotal
        sessions = detail.sessionsLimit > 0 ? "\(detail.sessionsUsed) / \(detail.sessionsLimit)" : "\(detail.sessionsUsed)"
        let used = Self.seconds(detail.wallUsedS)
        duration = detail.wallLimitS > 0 ? "\(used) / \(Self.seconds(detail.wallLimitS))" : used
        milestone = (detail.milestones.first { $0.status != "DONE" } ?? detail.milestones.last)?.title
    }

    private static func seconds(_ value: Double) -> String {
        guard let seconds = Int(exactly: value.rounded(.towardZero)), seconds >= 0 else { return "—" }
        return "\(seconds) s"
    }
}

public struct RunCardSections<Milestones: View>: View {
    private let sections: [RunPresentation.Section]
    private let values: RunCardValues
    private let polish: Bool
    private let milestones: Milestones

    public init(_ sections: [RunPresentation.Section], values: RunCardValues, polish: Bool = false,
                @ViewBuilder milestones: () -> Milestones) {
        self.sections = sections
        self.values = values
        self.polish = polish
        self.milestones = milestones()
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(sections, id: \.self) { section in
                switch section {
                case .progress:
                    if values.total > 0 {
                        VStack(spacing: 5) {
                            row(polish ? "Postęp" : "Progress", symbol: "chart.bar", value: "\(values.done) / \(values.total)")
                            ProgressView(value: Double(min(max(0, values.done), values.total)), total: Double(values.total))
                                .controlSize(.small).accessibilityHidden(true)
                        }
                        .accessibilityElement(children: .combine)
                        .accessibilityIdentifier("run-card-progress")
                    }
                case .sessions:
                    row(polish ? "Sesje" : "Sessions", symbol: "rectangle.stack", value: values.sessions)
                        .accessibilityIdentifier("run-card-sessions")
                case .duration:
                    row(polish ? "Czas" : "Duration", symbol: "clock", value: values.duration)
                        .accessibilityIdentifier("run-card-duration")
                case .milestones:
                    milestones
                }
            }
        }
    }

    private func row(_ title: String, symbol: String, value: String) -> some View {
        HStack {
            Label(title, systemImage: symbol).foregroundStyle(.secondary)
            Spacer(minLength: 8)
            Text(value).monospacedDigit().fontWeight(.medium)
        }
        .font(.subheadline)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
        .accessibilityValue(value)
    }
}

public struct RunResultSections: View {
    @State private var sections: [RunPresentation.Section]
    private let values: RunCardValues
    private let polish: Bool

    public init(_ values: RunCardValues, polish: Bool = false) {
        _sections = State(initialValue: values.sections)
        self.values = values
        self.polish = polish
    }

    public var body: some View {
        if !sections.isEmpty {
            RunCardSections(sections, values: values, polish: polish) {
                if let title = values.milestone {
                    Label(title, systemImage: "flag").font(.subheadline).lineLimit(2)
                }
            }
        }
    }
}
