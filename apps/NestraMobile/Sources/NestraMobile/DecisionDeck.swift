import NestraCore
import SwiftUI

struct SeamResolveView: View {
    let coordinator: NestraCoordinator
    let item: FederatedInboxItem

    var body: some View {
        if let node = coordinator.currentNode(for: item.node), node.hasScope("decide"),
           coordinator.nodeStatuses[node.id]?.unauthorized != true {
            DecisionReview(coordinator: coordinator, item: FederatedInboxItem(
                node: node, item: item.item, deliveryState: item.deliveryState
            ))
            .id(node)
        } else {
            ContentUnavailableView("Approval access required", systemImage: "lock")
        }
    }
}

private struct DecisionReview: View {
    let coordinator: NestraCoordinator
    let item: FederatedInboxItem
    @Environment(\.demoPreview) private var preview
    @Environment(\.dismiss) private var dismiss
    @State private var seamPosition: CGFloat = 0.68
    @State private var answer = ""
    @State private var writing = false
    @State private var custom = false
    @State private var submitting = false
    @State private var failure: String?
    @FocusState private var editing: Bool

    private var question: OpenQuestion { item.item.openQuestion }
    private var options: [String] { (question.options ?? []).filter { !$0.isEmpty } }
    private var pair: (a: SeamOptionEvidence, b: SeamOptionEvidence)? {
        guard let comparison = item.item.seamComparison, comparison.hasDualOptions,
              comparison.questionId == question.questionId else { return nil }
        let eligible = comparison.options.filter { options.isEmpty || options.contains($0.option) }
        guard let a = eligible.first(where: { $0.reviewer == "neon" }) ?? eligible.first else { return nil }
        let others = eligible.filter { $0.reviewer != a.reviewer && $0.option != a.option }
        guard let b = others.first(where: { $0.reviewer == "astra" }) ?? others.first else { return nil }
        return (a, b)
    }

    private var inspectedOption: SeamOptionEvidence? {
        guard let pair, seamPosition != 0.5 else { return nil }
        return seamPosition > 0.5 ? pair.a : pair.b
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text(item.node.displayName).font(.subheadline).foregroundStyle(NestraTheme.muted)
                Text(question.prompt).font(.system(.title2, design: .serif, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                if let pair {
                    comparison(pair.a, pair.b)
                    if let option = inspectedOption {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(option.option).font(.headline)
                            Text(option.consequence).font(.subheadline).foregroundStyle(NestraTheme.muted)
                        }
                    } else {
                        Text("Choose a side to inspect its impact.").foregroundStyle(NestraTheme.muted)
                    }
                }
                if !coordinator.inboxItems.contains(item) {
                    Label("This decision has changed. Return to Nestra.", systemImage: "arrow.clockwise")
                } else if item.deliveryState == .queued {
                    Label("Waiting for your Mac to confirm.", systemImage: "clock")
                } else if coordinator.nodeStatuses[item.node.id]?.online != true {
                    Label("Reconnect to your Mac to answer.", systemImage: "wifi.slash")
                } else if !item.node.hasScope("decide") {
                    Label("Ask the Mac owner for approval access.", systemImage: "lock")
                } else {
                    if pair == nil {
                        choices
                    } else {
                        DisclosureGroup("Other answers", isExpanded: $custom) { choices.padding(.top, 8) }
                            .font(.subheadline)
                    }
                    approval
                }
                DisclosureGroup("Safe copy · Mac permissions") {
                    Text("Approval sends your answer to \(item.node.displayName) and requests a resume in the mission worktree. The Mac keeps its existing permissions and limits.")
                        .font(.footnote).foregroundStyle(NestraTheme.muted)
                        .padding(.top, 8)
                }
                .font(.subheadline.weight(.medium))
            }
            .disabled(submitting)
            .padding(20).frame(maxWidth: 680).frame(maxWidth: .infinity)
        }
        .background(NestraTheme.canvas.ignoresSafeArea())
        .foregroundStyle(NestraTheme.ink)
        .navigationTitle("Resolve").navigationBarTitleDisplayMode(.inline)
        .scrollDismissesKeyboard(.interactively)
    }

    private func comparison(_ a: SeamOptionEvidence, _ b: SeamOptionEvidence) -> some View {
        VStack(spacing: 12) {
            GeometryReader { geo in
                let size = geo.size
                let x = size.width * seamPosition
                ZStack(alignment: .topLeading) {
                    layer(b, color: NestraTheme.astra, alignment: .trailing)
                    layer(a, color: NestraTheme.neon, alignment: .leading)
                        .mask(alignment: .leading) { Rectangle().frame(width: x) }
                    HStack(spacing: 0) {
                        NestraTheme.neon.frame(width: 2)
                        NestraTheme.astra.frame(width: 2)
                    }
                    .overlay {
                        Image(systemName: "arrow.left.and.right").font(.caption.bold())
                            .frame(width: 28, height: 28).studioThumbCapsule()
                    }
                    .offset(x: x - 2)
                }
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                .contentShape(Rectangle())
                .gesture(DragGesture(minimumDistance: 3).onChanged { value in
                    inspect(value.location.x / max(size.width, 1))
                })
            }
            .aspectRatio(1.5, contentMode: .fit)
            .accessibilityElement(children: .ignore)
            .accessibilityIdentifier("seam-canvas")
            .accessibilityLabel("Compare \(a.option) and \(b.option)")
            .accessibilityValue(inspectedOption?.option ?? "50 / 50")
            .accessibilityAdjustableAction { direction in
                switch direction {
                case .increment: inspect(seamPosition < 0.5 ? 0.5 : 0.96)
                case .decrement: inspect(seamPosition > 0.5 ? 0.5 : 0.04)
                @unknown default: break
                }
            }
            .sensoryFeedback(.selection, trigger: inspectedOption?.id)
            HStack(spacing: 6) {
                control("A · \(a.reviewer.capitalized)", 0.96, seamPosition > 0.5, NestraTheme.neon)
                control("50 / 50", 0.5, seamPosition == 0.5, NestraTheme.muted)
                control("B · \(b.reviewer.capitalized)", 0.04, seamPosition < 0.5, NestraTheme.astra)
            }
        }
    }

    private func inspect(_ fraction: CGFloat) {
        seamPosition = min(0.96, max(0.04, fraction))
        custom = false
        editing = false
        failure = nil
    }

    private func control(_ title: String, _ position: CGFloat, _ active: Bool, _ color: Color) -> some View {
        Button { inspect(position) } label: {
            Text(title).font(.subheadline.weight(.semibold))
                .foregroundStyle(active ? color : NestraTheme.muted)
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(active ? NestraTheme.surface : NestraTheme.secondarySurface, in: Capsule())
                .overlay { Capsule().strokeBorder(active ? color : .clear, lineWidth: 1) }
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(active ? .isSelected : [])
    }

    private func layer(_ option: SeamOptionEvidence, color: Color, alignment: HorizontalAlignment) -> some View {
        StudioEvidence(coordinator: coordinator, node: item.node, runKey: item.item.runKey,
                       filename: option.evidenceRef) {
            VStack(alignment: alignment, spacing: 10) {
                Text(option.reviewer.capitalized).foregroundStyle(color).font(.caption.bold())
                Text(option.option).font(.title3.bold())
                Text(option.summary).font(.subheadline).foregroundStyle(NestraTheme.muted)
            }
            .multilineTextAlignment(alignment == .leading ? .leading : .trailing)
            .frame(maxWidth: .infinity, alignment: alignment == .leading ? .leading : .trailing)
            .padding(20)
        }
    }

    private var choices: some View {
        VStack(spacing: 10) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let selected = !writing && option == answer
                Button {
                    editing = false
                    writing = false
                    answer = option
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selected ? NestraTheme.emerald : NestraTheme.muted)
                        Text(option).multilineTextAlignment(.leading)
                        Spacer()
                    }
                    .frame(minHeight: 32).nestraCard(padding: 12, radius: 14)
                }
                .buttonStyle(.plain).accessibilityAddTraits(selected ? .isSelected : [])
            }
            if options.isEmpty || writing {
                TextField("Write your answer", text: $answer, axis: .vertical)
                    .focused($editing).lineLimit(2...6)
                    .padding(12).background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 14))
            } else {
                Button("Write another answer") {
                    writing = true
                    answer = ""
                    editing = true
                }
                .frame(minHeight: 44)
            }
        }
    }

    private var approval: some View {
        let usingSeam = pair != nil && !custom
        let text = usingSeam ? inspectedOption?.option ?? "" : answer.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = (usingSeam || (!writing && !options.isEmpty)) && !text.isEmpty ? "Approve \(text) · Face ID" : "Approve answer · Face ID"
        return VStack(spacing: 10) {
            if text.unicodeScalars.count > 2000 {
                Text("Shorten your answer to 2,000 characters.").font(.footnote).foregroundStyle(NestraTheme.amber)
            }
            if let failure { Text(failure).font(.footnote).foregroundStyle(NestraTheme.rose) }
            Button {
                editing = false
                Task { await submit(text) }
            } label: {
                if submitting { ProgressView().frame(maxWidth: .infinity) }
                else { Label(title, systemImage: "faceid").frame(maxWidth: .infinity) }
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(preview != nil || text.isEmpty || text.unicodeScalars.count > 2000)
            if item.item.managed {
                Text("Your answer is queued. Resume delivery on your Mac.")
                    .font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            Text("Preview does not approve").font(.footnote).foregroundStyle(NestraTheme.muted)
        }
    }

    private func submit(_ text: String) async {
        guard preview == nil, !submitting, !text.isEmpty, text.unicodeScalars.count <= 2000,
              coordinator.inboxItems.contains(item), item.node.hasScope("decide"),
              item.deliveryState == .open, coordinator.nodeStatuses[item.node.id]?.online == true else { return }
        submitting = true
        failure = nil
        defer { submitting = false }
        do {
            let response = try await coordinator.submitDecision(item: item, answer: text, resume: !item.item.managed)
            if response.deliveryState == .committed { NestraHaptics.success() }
            dismiss()
        } catch {
            failure = mobileMessage(error)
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
