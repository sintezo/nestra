import SwiftUI

/// The complete inspection is retained even when a future host adds new fields.
public struct ArchitectTermsView: View {
    private let job: WorkspaceJob
    private let pl: Bool

    public init(job: WorkspaceJob, polish: Bool) {
        self.job = job
        self.pl = polish
    }

    private struct Terms: Decodable {
        struct Budget: Decodable { let wall_s, sessions, session_s, retries: Int }
        struct Experiment: Decodable { let argv: [String]; let timeout_s: Int }
        struct Graph: Decodable { let experiments: [Experiment] }
        let scope: [String]
        let limits: Budget
        let graph: Graph?
        let experiments: [Experiment]?
    }

    private func commands(_ terms: Terms) -> String {
        let limits = terms.limits
        let experiments = terms.graph?.experiments ?? terms.experiments ?? []
        let scope = terms.scope.joined(separator: ", ")
        var lines = [
            (pl ? "Pliki · " : "Files · ") + scope,
            (pl ? "Łącznie" : "Total") + " · \(limits.wall_s) s",
            (pl ? "Sesje" : "Sessions") + " · \(limits.sessions) × \(limits.session_s) s",
            (pl ? "Ponowienia" : "Retries") + " · \(limits.retries)"
        ]
        lines.append("\n" + (pl ? "Eksperymenty" : "Experiments") + " · \(experiments.count)")
        for experiment in experiments {
            // JSON preserves argument boundaries, including spaces, quotes and line breaks.
            if let data = try? JSONEncoder().encode(experiment.argv) {
                lines.append("\(String(decoding: data, as: UTF8.self)) · \(experiment.timeout_s) s")
            }
        }
        return lines.joined(separator: "\n")
    }

    #if os(iOS)
    private func duration(_ seconds: Int) -> String {
        seconds > 0 && seconds.isMultiple(of: 60) ? "\(seconds / 60) min" : "\(seconds) s"
    }

    private func term(_ title: String, _ value: String) -> some View {
        LabeledContent(title) {
            Text(verbatim: value).foregroundStyle(Color.studio(0x605C6D, 0xC6C1D0))
                .multilineTextAlignment(.trailing)
        }
    }

    private func compactTerms(_ terms: Terms) -> some View {
        let limits = terms.limits
        let experiments = terms.graph?.experiments ?? terms.experiments ?? []
        return VStack(alignment: .leading, spacing: 10) {
            term(pl ? "Pliki" : "Files", terms.scope.joined(separator: ", "))
            term(pl ? "Łącznie" : "Total", duration(limits.wall_s))
            term(pl ? "Sesje" : "Sessions", "\(limits.sessions) × " + duration(limits.session_s))
            term(pl ? "Ponowienia" : "Retries", String(limits.retries))
            Divider()
            term(pl ? "Eksperymenty" : "Experiments", String(experiments.count))
            ForEach(experiments.indices, id: \.self) { i in
                let experiment = experiments[i]
                if let data = try? JSONEncoder().encode(experiment.argv) {
                    VStack(alignment: .leading, spacing: 6) {
                        Label(duration(experiment.timeout_s), systemImage: "timer")
                            .font(.caption.weight(.medium)).foregroundStyle(Color.studioAccent)
                        Text(verbatim: String(decoding: data, as: UTF8.self))
                            .font(.system(.footnote, design: .monospaced))
                    }
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.studio(0xF5F2FB, 0x100F14), in: RoundedRectangle(cornerRadius: 9))
                }
            }
        }
        .font(.subheadline).monospacedDigit().textSelection(.enabled)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .ignore).accessibilityLabel(commands(terms))
        .accessibilityIdentifier("architect-commands")
    }
    #endif

    private var inspection: some View {
        Text(verbatim: job.details).font(.system(.footnote, design: .monospaced))
            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let terms = try? JSONDecoder().decode(Terms.self, from: Data(job.details.utf8)),
               terms.graph != nil || terms.experiments != nil {
                #if os(iOS)
                compactTerms(terms)
                #else
                Text(verbatim: commands(terms)).monospacedDigit().textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("architect-commands")
                #endif
                DisclosureGroup(pl ? "Pełny plan i wszystkie testy" : "Full plan and all checks") {
                    inspection
                }
            } else {
                inspection.accessibilityIdentifier("architect-commands")
            }
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}
