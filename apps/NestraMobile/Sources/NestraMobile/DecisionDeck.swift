import NestraCore
import SwiftUI

struct DecisionDeck: View {
    let coordinator: NestraCoordinator
    @State private var selectedID: String?
    @State private var answers: [String: String] = [:]
    @State private var custom: Set<String> = []
    @State private var submitting: String?
    @State private var failure: (id: String, message: String)?
    @FocusState private var editing: Bool

    var body: some View {
        let items = coordinator.inboxItems
        if let current = items.first(where: { $0.id == selectedID })
            ?? items.first(where: { $0.deliveryState == .open }) ?? items.first {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Label(current.deliveryState == .queued ? "Answer sent" : "Decision needed",
                          systemImage: current.deliveryState == .queued ? "paperplane.fill" : "hand.raised.fill")
                        .font(.subheadline.bold())
                    Spacer()
                    if items.count > 1, let index = items.firstIndex(of: current) {
                        Button {
                            editing = false
                            selectedID = items[(index + 1) % items.count].id
                        } label: {
                            HStack {
                                Text("\(index + 1) of \(items.count)")
                                Image(systemName: "chevron.right")
                            }
                            .font(NestraTheme.Typography.label)
                            .frame(minHeight: 44)
                        }
                        .accessibilityLabel("Next decision, showing \(index + 1) of \(items.count)")
                        .disabled(submitting != nil)
                    }
                }
                .foregroundStyle(NestraTheme.amber)

                VStack(alignment: .leading, spacing: 6) {
                    if let project = coordinator.federatedRun(nodeId: current.node.id, runKey: current.item.runKey) {
                        NavigationLink {
                            ProjectDetailView(coordinator: coordinator, item: project)
                        } label: {
                            Text("\(current.node.displayName) · \(project.missionTitle) ↗")
                                .lineLimit(2)
                        }
                    } else {
                        Text(current.node.displayName)
                    }
                    Text(current.item.openQuestion.prompt)
                        .font(NestraTheme.Typography.title)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .font(.footnote.weight(.medium))
                .foregroundStyle(NestraTheme.muted)

                if current.deliveryState == .queued {
                    Label("Waiting for your Mac to confirm.", systemImage: "clock")
                        .foregroundStyle(NestraTheme.amber)
                } else if coordinator.nodeStatuses[current.node.id]?.online != true {
                    Label("Reconnect to your Mac to answer.", systemImage: "wifi.slash")
                } else if !current.node.hasScope("decide") {
                    Label("Ask the Mac owner for approval access.", systemImage: "lock")
                } else {
                    choices(current)
                        .id(current.id)
                }
            }
            .padding(18)
            .background {
                let shape = RoundedRectangle(cornerRadius: 24, style: .continuous)
                shape.fill(NestraTheme.surface)
                    .overlay(shape.fill(LinearGradient(colors: [NestraTheme.amber.opacity(0.13), .clear],
                                                       startPoint: .topLeading, endPoint: .center)))
                    .overlay(shape.strokeBorder(NestraTheme.amber.opacity(0.76), lineWidth: 1.4))
            }
            .onChange(of: items.map(\.id)) { _, ids in
                answers = answers.filter { ids.contains($0.key) }
                custom.formIntersection(ids)
            }
        }
    }

    private func choices(_ current: FederatedInboxItem) -> some View {
        let id = current.id
        let options = (current.item.openQuestion.options ?? []).filter { !$0.isEmpty }
        let answer = Binding(get: { answers[id] ?? "" }, set: { answers[id] = $0 })
        let text = answer.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines)
        return VStack(spacing: 10) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let selected = !custom.contains(id) && option == answer.wrappedValue
                Button {
                    editing = false
                    custom.remove(id)
                    answer.wrappedValue = option
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selected ? NestraTheme.amber : NestraTheme.muted)
                        Text(option)
                            .font(.subheadline.weight(.semibold))
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .frame(minHeight: 48)
                    .background(selected ? NestraTheme.amber.opacity(0.14) : NestraTheme.secondarySurface,
                                in: RoundedRectangle(cornerRadius: 14))
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
            if options.isEmpty || custom.contains(id) {
                TextField("Write your answer", text: answer, axis: .vertical)
                    .focused($editing)
                    .lineLimit(2...6)
                    .padding(12)
                    .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14))
            } else {
                Button("Write another answer") {
                    custom.insert(id)
                    answer.wrappedValue = ""
                    editing = true
                }
                .font(.subheadline.weight(.medium))
                .frame(minHeight: 44)
            }
            if text.unicodeScalars.count > 2000 {
                Text("Shorten your answer to 2,000 characters.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if failure?.id == id {
                Text(failure?.message ?? "").font(.footnote).foregroundStyle(NestraTheme.rose)
            }
            Button {
                editing = false
                Task { await submit(current, text) }
            } label: {
                if submitting == id {
                    ProgressView().frame(maxWidth: .infinity)
                } else {
                    Label("Confirm & Resume with Face ID", systemImage: "faceid")
                        .frame(maxWidth: .infinity)
                }
            }
            .buttonStyle(NestraPrimaryButtonStyle(tint: NestraTheme.amber))
            .disabled(text.isEmpty || text.unicodeScalars.count > 2000)
        }
        .disabled(submitting != nil)
        .sensoryFeedback(.selection, trigger: custom.contains(id) ? "" : options.first(where: { $0 == text }) ?? "")
    }

    private func submit(_ item: FederatedInboxItem, _ text: String) async {
        guard submitting == nil, !text.isEmpty, coordinator.inboxItems.contains(item),
              item.deliveryState == .open, coordinator.nodeStatuses[item.node.id]?.online == true else { return }
        submitting = item.id
        failure = nil
        defer { submitting = nil }
        do {
            let response = try await coordinator.submitDecision(item: item, answer: text, resume: true)
            answers.removeValue(forKey: item.id)
            custom.remove(item.id)
            selectedID = nil
            if response.deliveryState == .committed { NestraHaptics.success() }
        } catch {
            failure = (item.id, mobileMessage(error))
            NestraHaptics.warning()
        }
    }
}

struct DecisionHistory: View {
    let coordinator: NestraCoordinator
    @State private var expanded = false

    var body: some View {
        let records = coordinator.recentlyCommittedDecisions
        if !records.isEmpty {
            VStack(alignment: .leading, spacing: 12) {
                Text("Recent decisions").font(.headline)
                ForEach(records.prefix(expanded ? records.count : 1)) { record in
                    Divider()
                    HStack {
                        Text(coordinator.federatedRun(nodeId: record.nodeId, runKey: record.runKey)?.missionTitle
                             ?? record.nodeName).lineLimit(2)
                        Spacer()
                        StatusPill(status: record.wasSuperseded ? "SUPERSEDED" : "COMMITTED")
                    }
                    .font(.subheadline.bold())
                    if record.wasSuperseded {
                        Text("Your Mac saved another answer.").foregroundStyle(NestraTheme.amber)
                    }
                    Text(record.answer)
                    Text("\(record.nodeName) · \(record.committedAt.formatted(date: .abbreviated, time: .shortened))")
                        .foregroundStyle(NestraTheme.muted)
                }
                if records.count > 1 {
                    Button(expanded ? "Show less" : "Show all decisions") { expanded.toggle() }
                }
            }
            .font(.footnote)
            .nestraCard()
        }
    }
}
