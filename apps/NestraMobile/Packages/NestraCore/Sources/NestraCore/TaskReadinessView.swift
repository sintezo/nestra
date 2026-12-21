import SwiftUI

/// The host refreshes this advisory report without changing the plan's approval digest.
public struct TaskReadinessView: View {
    private struct Detail: Decodable {
        struct Report: Decodable {
            struct Blocker: Decodable {
                struct Prep: Decodable {
                    let estimate_s, limit_s: Int
                    let acceptance: String
                }
                let key, state, first_task, evidence, unblock: String
                let tasks, dependents: [String]
                let preparation: Prep?
            }
            struct TaskRow: Decodable {
                let id: String
                let states, needs: [String]
                let predictions: [String: [String]]
            }
            let tasks: [TaskRow]
            let can_start: Bool
            let blockers: [Blocker]
        }
        let readiness: Report
    }

    private let job: WorkspaceJob
    private let request: () -> Void
    private let pl: Bool
    @State private var confirm = false

    public init(job: WorkspaceJob, polish: Bool = Locale.preferredLanguages.first?.hasPrefix("pl") == true,
                assess: @escaping () -> Void) {
        self.job = job
        self.pl = polish
        self.request = assess
    }

    private func stateLabel(_ state: String) -> String {
        switch state {
        case "ready": pl ? "Gotowe" : "Ready"
        case "missing_tool": pl ? "Brak narzędzia" : "Tool missing"
        case "missing_access": pl ? "Brak dostępu" : "Access required"
        case "owner_action": pl ? "Potrzebna Twoja pomoc" : "Your help is needed"
        default: pl ? "Do sprawdzenia" : "Unverified"
        }
    }

    private func title(_ report: Detail.Report) -> String {
        if let stop = report.blockers.first {
            if report.can_start {
                return pl ? "Możesz zacząć. Przygotuj się przed \(stop.first_task)" : "Start now. Prepare before \(stop.first_task)"
            }
            return pl ? "Przed startem · \(report.blockers.count)" : "Before starting · \(report.blockers.count)"
        }
        return pl ? "Mac potwierdził dostępne wymagania" : "Known prerequisites available"
    }

    public var body: some View {
        if let fallback = job.readiness {
            VStack(alignment: .leading, spacing: 9) {
                if let r = try? JSONDecoder().decode(Detail.self, from: Data(job.details.utf8)).readiness {
                    DisclosureGroup {
                        VStack(alignment: .leading, spacing: 12) {
                            ForEach(r.blockers, id: \.key) { b in
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(stateLabel(b.state) + " · " + b.key).fontWeight(.semibold)
                                    Text((pl ? "Przed " : "Before ") + b.first_task + " · " + b.tasks.joined(separator: ", "))
                                    Text(b.evidence + " · " + b.unblock)
                                    if !b.dependents.isEmpty {
                                        Text((pl ? "Zależą od tego " : "Also affects ") + b.dependents.joined(separator: ", "))
                                    }
                                    if let prep = b.preparation {
                                        Text(pl ? "Osobna zgoda · ok. \(prep.estimate_s) s · limit \(prep.limit_s) s" :
                                                  "Separate approval · about \(prep.estimate_s) s · limit \(prep.limit_s) s")
                                        Text(prep.acceptance)
                                    }
                                }
                            }
                            Divider()
                            ForEach(r.tasks, id: \.id) { task in
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(task.id + " · " + task.states.map(stateLabel).joined(separator: ", ")).bold()
                                    Text(task.needs.joined(separator: ", ")).foregroundStyle(.secondary)
                                    ForEach(task.predictions.keys.sorted(), id: \.self) { actor in
                                        let list = task.predictions[actor] ?? []
                                        Text(actor.capitalized + " · " + (list.isEmpty ? (pl ? "brak dodatkowych wymagań" : "no additional needs") : list.joined(separator: ", ")))
                                    }
                                }
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 8)
                    } label: {
                        Label(title(r), systemImage: r.blockers.isEmpty ? "checkmark.circle" : "checklist")
                            .fontWeight(.medium)
                    }
                } else {
                    Text(fallback)
                }
                if job.assessed == true {
                    Label(pl ? "Ocena Astry i Neona" : "Assessed by Astra and Neon", systemImage: "person.2")
                        .foregroundStyle(.secondary)
                } else if job.stage == "assessing" {
                    ProgressView(pl ? "Trwa ocena zadań" : "Assessing tasks")
                } else if ["reviewed", "draft"].contains(job.stage) {
                    #if os(macOS)
                    if confirm {
                        VStack(alignment: .leading, spacing: 10) {
                            Text(pl ? "Wysłać plan do obu modeli?" : "Send the plan to both models?").fontWeight(.semibold)
                            Text(pl ? "Każdy model otrzyma cel, plan i testy. Do 240 s na model. Ocena nie uruchamia projektu."
                                 : "Both receive the goal, blueprint and checks. Up to 240 s each. This will leave the project stopped.")
                            HStack {
                                Button(pl ? "Anuluj" : "Cancel") { confirm = false }
                                Button(pl ? "Oceń zadania · 2 wywołania" : "Assess tasks · 2 calls") { confirm = false; request() }
                            }
                        }.padding(12).background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 10))
                    } else {
                        Button(pl ? "Sprawdź z Astrą i Neonem · 2 wywołania" : "Ask Astra and Neon · 2 calls") { confirm = true }
                    }
                    #else
                    Button(pl ? "Sprawdź z Astrą i Neonem · 2 wywołania" : "Ask Astra and Neon · 2 calls") { confirm = true }
                        .confirmationDialog(pl ? "Wysłać plan do obu modeli?" : "Send the plan to both models?",
                                            isPresented: $confirm, titleVisibility: .visible) {
                            Button(pl ? "Oceń zadania" : "Assess tasks", action: request)
                        } message: {
                            Text(pl ? "Każdy model otrzyma cel, plan i testy. Do 240 s na model. Ocena nie uruchamia projektu."
                                 : "Both receive the goal, blueprint and checks. Up to 240 s each. This will leave the project stopped.")
                        }
                    #endif
                }
            }.font(.callout).fixedSize(horizontal: false, vertical: true)
        }
    }
}
