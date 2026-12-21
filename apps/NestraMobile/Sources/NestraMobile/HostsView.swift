import NestraCore
import SwiftUI

struct ClusterButton: View {
    @Environment(\.demoPreview) private var preview
    let coordinator: NestraCoordinator
    @State private var presented = false

    var body: some View {
        let online = coordinator.nodes.filter { coordinator.nodeStatuses[$0.id]?.online == true }.count
        let connected = online == coordinator.nodes.count
        Button { if preview == nil { presented = true } } label: {
            HStack(spacing: 7) {
                Circle().fill(connected ? NestraTheme.emerald : NestraTheme.amber).frame(width: 8, height: 8)
                Image(systemName: "desktopcomputer").font(.subheadline.weight(.semibold))
            }
            .foregroundStyle(NestraTheme.ink)
        }
        .accessibilityLabel("Mac hosts, \(online) of \(coordinator.nodes.count) online")
        .sheet(isPresented: $presented) {
            HostsView(coordinator: coordinator)
        }
    }
}

private struct HostsView: View {
    @EnvironmentObject private var appDelegate: NestraAppDelegate
    let coordinator: NestraCoordinator
    @Environment(\.dismiss) private var dismiss
    @State private var pairing: PairingEntry?
    @State private var removing: PairedNodeConfig?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let failure = coordinator.lastError {
                        Text(failure).font(.footnote).foregroundStyle(NestraTheme.rose)
                    }
                    ForEach(coordinator.nodes) { node in
                        hostCard(node)
                    }
                    Button { pairing = .scan } label: {
                        Label("Scan Mac QR", systemImage: "qrcode.viewfinder").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraPrimaryButtonStyle())
                    Button("Enter code manually") { pairing = .manual }
                        .frame(minHeight: 44)
                    NavigationLink {
                        PerformanceExportView(polish: SharedFoldersPresentation.preferPolish(threadLanguage: nil))
                    } label: {
                        HStack(spacing: 12) {
                            Image(systemName: "waveform.path.ecg")
                                .foregroundStyle(NestraTheme.cyan)
                                .accessibilityHidden(true)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Offline Performance Export")
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(NestraTheme.ink)
                                Text("Export physical Release JSONL observations for nestra_app_perf.py")
                                    .font(.footnote)
                                    .foregroundStyle(NestraTheme.muted)
                                    .multilineTextAlignment(.leading)
                            }
                            Spacer(minLength: 8)
                            Image(systemName: "chevron.right")
                                .font(.caption.bold())
                                .foregroundStyle(NestraTheme.muted)
                                .accessibilityHidden(true)
                        }
                        .nestraCard()
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("hosts-perf-export-button")
                    AuthorizationSettings(coordinator.authorization, polish: SharedFoldersPresentation.preferPolish(threadLanguage: nil))
                        .nestraCard()
                    Label("Pairing stays in Keychain. Notifications hide project details.",
                          systemImage: "lock.shield")
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.muted)
                }
                .padding()
            }
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle("Hosts & Pairing")
            .toolbar { Button("Done") { dismiss() } }
            .refreshable {
                await coordinator.refreshAndNotify()
                await appDelegate.enableNotifications(for: coordinator)
            }
            .fullScreenCover(item: $pairing) { entry in
                PairingFlowSheet(coordinator: coordinator, scanFirst: entry == .scan)
            }
            .alert("Unpair this Mac?", isPresented: Binding(
                get: { removing != nil }, set: { if !$0 { removing = nil } }
            ), presenting: removing) { node in
                Button("Unpair", role: .destructive) {
                    coordinator.lastError = nil
                    Task { await coordinator.removeNode(node) }
                }
                Button("Cancel", role: .cancel) {}
            } message: { node in
                Text("You’ll need a new code to reconnect to \(node.displayName).")
            }
        }
    }

    @ViewBuilder private func pushStatus(_ node: PairedNodeConfig) -> some View {
        let status = coordinator.pushStatuses[node.id]
        switch appDelegate.registration {
        case .denied:
            Link(destination: URL(string: UIApplication.openSettingsURLString)!) {
                Label("Notifications off · Open Settings", systemImage: "bell.slash")
            }
        case .failed:
            Label("Local only · Pull to retry push", systemImage: "bell.slash")
        case _ where coordinator.nodeStatuses[node.id]?.online != true:
            Label("Reconnect to check push notifications", systemImage: "wifi.slash")
        case .ready where status?.active == true:
            Label("Push Active", systemImage: "bell.badge.fill").foregroundStyle(NestraTheme.emerald)
        case _ where status?.apnsConfigured == false:
            Label("On this device · Set up background push on Mac", systemImage: "bell")
        case .pending:
            Label("Connecting to Apple…", systemImage: "bell")
        default:
            Label("Push unconfirmed · Pull to retry", systemImage: "bell.slash")
        }
    }

    private func hostCard(_ node: PairedNodeConfig) -> some View {
        let status = coordinator.nodeStatuses[node.id]
        let online = status?.online == true
        let locked = status?.unauthorized == true
        let polish = SharedFoldersPresentation.preferPolish(threadLanguage: nil)
        return VStack(alignment: .leading, spacing: 14) {
            HStack {
                Image(systemName: "desktopcomputer").foregroundStyle(NestraTheme.cyan)
                Text(node.displayName).font(.headline)
                Spacer()
                Text(locked ? "Locked" : online ? "Online" : status?.errorMessage == nil ? "Connecting" : "Offline")
                    .font(NestraTheme.Typography.label)
                    .foregroundStyle(online ? NestraTheme.emerald : NestraTheme.amber)
            }
            if let date = status?.lastUpdated {
                Text("Last update \(date.formatted(date: .abbreviated, time: .shortened))")
                    .font(.footnote).foregroundStyle(NestraTheme.muted)
            }
            if locked {
                Label("Access revoked. Pair this device with your Mac again.", systemImage: "lock.fill")
                    .foregroundStyle(NestraTheme.amber)
            } else {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Permissions granted by your Mac").font(.footnote).foregroundStyle(NestraTheme.muted)
                    Text(node.roleTitle).font(.headline)
                    ForEach(node.scopes.filter(node.hasScope), id: \.self) { scope in
                        Label(pairingAccess([scope]), systemImage: "checkmark")
                    }
                    if online, let message = status?.errorMessage {
                        Text(message).font(.footnote).foregroundStyle(NestraTheme.amber)
                    }
                    Button("Refresh permissions", systemImage: "arrow.clockwise") {
                        Task {
                            let notes = await coordinator.refreshNode(node)
                            await LocalNotificationBridge.postZeroContent(notes)
                        }
                    }
                    .frame(minHeight: 44)
                }
                pushStatus(node)
                    .font(.footnote.weight(.medium))
                    .task(id: node) { _ = try? await coordinator.fetchPushStatus(on: node) }
                Divider()
                NavigationLink {
                    SharedFoldersView(
                        coordinator: coordinator,
                        node: node,
                        initialInstruction: nil,
                        polish: polish,
                        isSheet: false,
                        onChanged: nil
                    )
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: "folder.badge.gearshape")
                            .foregroundStyle(NestraTheme.cyan)
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(polish ? "Udostępnione katalogi" : "Shared Folders")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(NestraTheme.ink)
                            Text(
                                status?.supportsCapability("shared_folders") == false
                                    ? SharedFoldersPresentation.unsupportedHostMessage(polish: polish)
                                    : (polish
                                        ? "Zarządzaj katalogami Maca dostępnymi dla projektów"
                                        : "Manage Mac folders available for projects")
                            )
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.muted)
                            .multilineTextAlignment(.leading)
                        }
                        Spacer(minLength: 8)
                        Image(systemName: "chevron.right")
                            .font(.caption.bold())
                            .foregroundStyle(NestraTheme.muted)
                            .accessibilityHidden(true)
                    }
                    .padding(.vertical, 6)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("host-shared-folders-\(node.id)")
            }
            Divider()
            DisclosureGroup("Diagnostics") {
                VStack(alignment: .leading, spacing: 8) {
                    Text(node.origin)
                    Text("Mac ID: \(node.nodeId)")
                    if !locked { Text("Access: \(node.scopes.joined(separator: ", "))") }
                    if let version = status?.version { Text("Version: \(version)") }
                    ForEach(coordinator.draftsByNode[node.id] ?? []) { plan in
                        Text("\(plan.goal) · \(plan.draftId)")
                        Text("Base commit · \(plan.baseCommit)")
                        Text("Plan fingerprint · \(plan.planSha256)")
                    }
                    ForEach(coordinator.runs.filter { $0.node.id == node.id }) { item in
                        Text("\(item.run.runId) · \(item.run.runKey)")
                    }
                }
                .font(NestraTheme.Typography.code)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 8)
            }
            Button("Unpair Mac", role: .destructive) { removing = node }
                .frame(minHeight: 44)
        }
        .font(.subheadline)
        .nestraCard()
    }
}

func pairingAccess(_ permissions: [String]) -> String {
    permissions.map {
        switch $0 {
        case "read": "View projects"
        case "code_read": "Inspect project code (read-only)"
        case "chat": "Consult and plan"
        case "decide": "Approve decisions"
        case "admin": "Manage Mac access"
        default: $0
        }
    }.joined(separator: " · ")
}

extension NestraCoordinator {
    func refreshAndNotify() async {
        let notes = await refreshAll()
        await LocalNotificationBridge.postZeroContent(notes)
    }
}

func mobileMessage(_ error: Error) -> String? {
    if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled { return nil }
    if (error as? URLError)?.code == .timedOut { return NestraError.requestTimedOut.localizedDescription }
    return switch error as? NestraError {
    case .biometricsUnavailable: "Enable Face ID or Touch ID on this device to continue."
    case .biometricsFailed: "Verification didn’t finish. Try again when ready."
    case .unauthorized, .missingToken: "Pair this device with your Mac again."
    case .permissionsChanged: "Your Mac updated this device’s permissions."
    case .manualReviewRequired, .actionUnavailable, .staleClimb: error.localizedDescription
    case .httpError(403, "restricted_folder"): "Your Mac protects that folder and won’t share it."
    case .forbidden: "Your Mac hasn’t granted this device permission for that action."
    case .invalidOrigin, .invalidPairingURI: "Check the Mac address and pairing code."
    case .expiredPairingCode: "This code has expired. Get a fresh code on your Mac."
    case .nodeMismatch, .redirectBlocked: "Couldn’t verify this Mac. Check the pairing details."
    case .decodingFailed: "Your Mac sent an incomplete or unexpected response. Refresh to check the latest state."
    case .networkFailure: "Couldn’t reach your Mac. Check the connection and refresh."
    case .requestTimedOut, .httpError(408, _), .httpError(504, _): NestraError.requestTimedOut.localizedDescription
    case .httpError(503, "model_unavailable"): "The model on your Mac didn’t respond. Check that it’s available and try again."
    case .httpError(409, "active_turn_in_progress"): "This thread already has a reply in progress. Pull down to reconnect."
    case .httpError(409, "run_is_running"): "This mission is running. Stop it before archiving."
    case .httpError(409, "runner_pid_unknown"): "This mission is running in a terminal. Stop it on your Mac."
    case .httpError(409, "already_running"): "This mission is already running. Refresh to see its progress."
    case .httpError(400, "no_open_question"): "This question has closed. Refresh to see the latest decision."
    case .httpError(409, _): "The project changed. Refresh and review it before trying again."
    case .httpError(400, _): "Check your entry and try again."
    default: "Couldn’t confirm the result. Check your Mac and refresh."
    }
}
