import NestraCore
import SwiftUI

struct SharedFoldersRequest: Identifiable, Equatable {
    let id = UUID()
    let node: PairedNodeConfig
    let initialInstruction: SharedFoldersInstruction?
    let polish: Bool
    let sourceMessageID: String?
}

struct SharedFoldersSheet: View {
    let coordinator: NestraCoordinator
    let request: SharedFoldersRequest
    let onChanged: ((SharedFolderPreview) -> Void)?

    var body: some View {
        NavigationStack {
            SharedFoldersView(
                coordinator: coordinator,
                node: request.node,
                initialInstruction: request.initialInstruction,
                polish: request.polish,
                isSheet: true,
                onChanged: onChanged
            )
        }
    }
}

struct SharedFoldersView: View {
    let coordinator: NestraCoordinator
    let node: PairedNodeConfig
    let initialInstruction: SharedFoldersInstruction?
    let polish: Bool
    let isSheet: Bool
    let onChanged: ((SharedFolderPreview) -> Void)?

    @Environment(\.dismiss) private var dismiss
    @FocusState private var customPathFocused: Bool

    private struct PreviewContext: Equatable {
        let preview: SharedFolderPreview
        let action: SharedFolderAction
        let requestTarget: String
        let fromAutoPreview: Bool
    }

    @State private var listState: SharedFoldersListResponse?
    @State private var customPath: String = ""
    @State private var previewContext: PreviewContext?
    @State private var isLoading = false
    @State private var isApplying = false
    @State private var errorState: SharedFoldersErrorPresentation?
    @State private var statusNotice: String?
    @State private var isStalePreview = false
    @State private var missingPrompt: String?
    @State private var requestGeneration = 0
    @State private var activeTask: Task<Void, Never>?
    @State private var didStartInitialLoad = false
    @State private var didDismiss = false

    private var liveNode: PairedNodeConfig? { coordinator.currentNode(for: node) }
    private var nodeStatus: NodeRuntimeStatus? { coordinator.nodeStatuses[node.id] }
    private var isLocked: Bool { nodeStatus?.unauthorized == true }
    private var isOnline: Bool { nodeStatus?.online == true }
    private var canManageSharedFolders: Bool {
        guard let liveNode, !isLocked else { return false }
        return liveNode.canManageSharedFolders
    }
    private var hostUnsupported: Bool {
        nodeStatus?.supportsCapability("shared_folders") == false || errorState?.recovery == .updateMac
    }

    private var navigationTitle: String {
        if let context = previewContext {
            switch context.action {
            case .add:
                return polish ? "Udostępnij katalog" : "Share Folder"
            case .remove:
                return polish ? "Przestań udostępniać" : "Stop Sharing"
            }
        }
        return polish ? "Udostępnione katalogi" : "Shared Folders"
    }

    var body: some View {
        Group {
            if liveNode == nil || isLocked {
                ContentUnavailableView(
                    polish ? "Brak dostępu do Maca" : "Mac access unavailable",
                    systemImage: "lock",
                    description: Text(
                        polish
                            ? "Sparuj to urządzenie ponownie, aby zarządzać udostępnionymi katalogami."
                            : "Pair this device with your Mac again to manage shared folders."
                    )
                )
            } else if !canManageSharedFolders {
                ContentUnavailableView(
                    polish ? "Wymagane uprawnienia właściciela" : "Owner access required",
                    systemImage: "lock.shield",
                    description: Text(
                        polish
                            ? "Zarządzanie udostępnionymi katalogami wymaga pełnych uprawnień właściciela na tym Macu."
                            : "Managing shared folders requires full owner permissions on this Mac."
                    )
                )
            } else if hostUnsupported {
                unsupportedHostView
            } else if let context = previewContext {
                previewContent(context)
            } else {
                manageContent
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(NestraTheme.canvas.ignoresSafeArea())
        .navigationTitle(navigationTitle)
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(!isSheet && (previewContext != nil || isApplying))
        .toolbar {
            if let context = previewContext {
                ToolbarItem(placement: .cancellationAction) {
                    Button(polish ? "Anuluj" : "Cancel") {
                        cancelPreview(context)
                    }
                    .disabled(isApplying)
                    .accessibilityIdentifier("shared-folders-cancel-button")
                }
            } else if isSheet {
                ToolbarItem(placement: .confirmationAction) {
                    Button(polish ? "Gotowe" : "Done") {
                        cancelAndDismiss()
                    }
                    .disabled(isApplying)
                    .accessibilityIdentifier("shared-folders-done-button")
                }
            }
        }
        .interactiveDismissDisabled(isApplying)
        .onDisappear {
            didDismiss = true
            if !isApplying {
                activeTask?.cancel()
                activeTask = nil
            }
        }
        .task {
            guard !didStartInitialLoad else { return }
            didStartInitialLoad = true
            startInitialFlow()
        }
    }

    // MARK: - Old Host Fallback

    private var unsupportedHostView: some View {
        VStack(spacing: 16) {
            ContentUnavailableView(
                polish ? "Wymagana aktualizacja Maca" : "Mac update required",
                systemImage: "arrow.triangle.2.circlepath.circle",
                description: Text(SharedFoldersPresentation.unsupportedHostMessage(polish: polish))
            )
            Button {
                recheckHostSupport()
            } label: {
                Label(polish ? "Sprawdź ponownie" : "Check Again", systemImage: "arrow.clockwise")
                    .frame(maxWidth: 260)
            }
            .buttonStyle(NestraSecondaryButtonStyle())
            .disabled(isLoading)
            .accessibilityIdentifier("shared-folders-recheck-host-button")
        }
        .padding(16)
    }

    // MARK: - Stage A: Manage Shared Folders

    private var manageContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                overviewCard

                if let missingPrompt {
                    infoBanner(missingPrompt)
                }

                if let statusNotice {
                    successBanner(statusNotice)
                }

                if let errorState {
                    errorBanner(errorState)
                }

                if isLoading && listState == nil {
                    loadingCard(polish ? "Ładowanie udostępnionych katalogów…" : "Loading shared folders…")
                } else if let list = listState {
                    if isLoading {
                        HStack(spacing: 10) {
                            ProgressView().controlSize(.small)
                            Text(polish ? "Sprawdzanie katalogu na Macu…" : "Checking folder on your Mac…")
                                .font(.footnote)
                                .foregroundStyle(NestraTheme.muted)
                        }
                        .padding(.horizontal, 4)
                    }

                    activeFoldersSection(list.folders)

                    if !list.suggestions.isEmpty {
                        suggestionsSection(list.suggestions)
                    }

                    customFolderSection(customAllowed: list.customAllowed)
                } else if errorState != nil {
                    Button {
                        loadList()
                    } label: {
                        Label(polish ? "Spróbuj ponownie" : "Try Again", systemImage: "arrow.clockwise")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraSecondaryButtonStyle())
                    .accessibilityIdentifier("shared-folders-retry-button")
                }
            }
            .frame(maxWidth: 680)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    private var overviewCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "desktopcomputer")
                    .foregroundStyle(NestraTheme.cyan)
                    .accessibilityHidden(true)
                Text(liveNode?.displayName ?? node.displayName)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(NestraTheme.ink)
                Spacer(minLength: 0)
                if !isOnline {
                    Text(polish ? "Offline" : "Offline")
                        .font(NestraTheme.Typography.label)
                        .foregroundStyle(NestraTheme.amber)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(NestraTheme.amber.opacity(0.12), in: Capsule())
                }
            }

            Text(SharedFoldersPresentation.overviewSubtitle(polish: polish))
                .font(.footnote)
                .foregroundStyle(NestraTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .nestraCard(padding: 14, radius: 16)
    }

    private func activeFoldersSection(_ folders: [SharedFolderEntry]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(polish ? "Udostępnione katalogi" : "Active shared folders")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(NestraTheme.muted)
                Spacer()
                Button {
                    loadList()
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                        .frame(minWidth: 32, minHeight: 32)
                }
                .disabled(isLoading)
                .accessibilityLabel(polish ? "Odśwież katalogi" : "Refresh folders")
                .accessibilityIdentifier("shared-folders-refresh-button")
            }
            .padding(.horizontal, 4)

            if folders.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(
                        polish
                            ? "Żaden katalog nie jest obecnie udostępniony."
                            : "No folders are currently shared."
                    )
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(NestraTheme.ink)
                    Text(
                        polish
                            ? "Istniejące projekty na Macu pozostają dostępne. Wybierz proponowany katalog lub dodaj własny, aby przeglądać i tworzyć nowe projekty."
                            : "Existing projects on your Mac stay connected. Pick a suggested folder or add one below to browse and create new projects."
                    )
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .nestraCard(padding: 14, radius: 16)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(folders.enumerated()), id: \.element.id) { index, folder in
                        HStack(spacing: 12) {
                            Image(systemName: "folder.fill")
                                .foregroundStyle(folder.available ? NestraTheme.cyan : NestraTheme.amber)
                                .accessibilityHidden(true)

                            VStack(alignment: .leading, spacing: 3) {
                                HStack(spacing: 6) {
                                    Text(folder.name)
                                        .font(.body.weight(.medium))
                                        .foregroundStyle(NestraTheme.ink)
                                    if !folder.available {
                                        Text(polish ? "Niedostępny" : "Unavailable")
                                            .font(NestraTheme.Typography.label)
                                            .foregroundStyle(NestraTheme.amber)
                                            .padding(.horizontal, 7)
                                            .padding(.vertical, 2)
                                            .background(NestraTheme.amber.opacity(0.12), in: Capsule())
                                    }
                                }
                                Text(folder.location)
                                    .font(NestraTheme.Typography.code)
                                    .foregroundStyle(NestraTheme.muted)
                                    .lineLimit(2)
                            }
                            .accessibilityElement(children: .combine)
                            .accessibilityIdentifier("shared-folder-active-\(folder.name)")

                            Spacer(minLength: 8)

                            Button {
                                customPathFocused = false
                                requestPreview(action: .remove, target: folder.name, fromAutoPreview: false)
                            } label: {
                                Text(polish ? "Przestań" : "Stop")
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(NestraTheme.amber)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .frame(minHeight: 36)
                                    .background(NestraTheme.amber.opacity(0.12), in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(isLoading || !isOnline)
                            .accessibilityLabel(
                                polish
                                    ? "Przestań udostępniać \(folder.name)"
                                    : "Stop sharing \(folder.name)"
                            )
                            .accessibilityIdentifier("shared-folder-remove-\(folder.name)")
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                        .frame(minHeight: 56)

                        if index < folders.count - 1 {
                            Divider().padding(.leading, 44)
                        }
                    }
                }
                .nestraCard(padding: 4, radius: 16)
            }
        }
    }

    private func suggestionsSection(_ suggestions: [SharedFolderEntry]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(polish ? "Proponowane katalogi" : "Suggested folders")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
                .padding(.horizontal, 4)

            VStack(spacing: 0) {
                ForEach(Array(suggestions.enumerated()), id: \.element.id) { index, suggestion in
                    Button {
                        customPathFocused = false
                        requestPreview(action: .add, target: suggestion.location, fromAutoPreview: false)
                    } label: {
                        HStack(spacing: 12) {
                            Image(systemName: "folder.badge.plus")
                                .foregroundStyle(suggestion.available ? NestraTheme.cyan : NestraTheme.muted)
                                .accessibilityHidden(true)

                            VStack(alignment: .leading, spacing: 3) {
                                Text(suggestion.name)
                                    .font(.body.weight(.medium))
                                    .foregroundStyle(suggestion.available ? NestraTheme.ink : NestraTheme.muted)
                                Text(suggestion.location)
                                    .font(NestraTheme.Typography.code)
                                    .foregroundStyle(NestraTheme.muted)
                                    .lineLimit(2)
                            }

                            Spacer(minLength: 8)

                            if suggestion.available {
                                Text(polish ? "Dodaj" : "Add")
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(NestraTheme.cyan)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .background(NestraTheme.cyan.opacity(0.10), in: Capsule())
                            } else {
                                Text(polish ? "Niedostępny" : "Unavailable")
                                    .font(NestraTheme.Typography.label)
                                    .foregroundStyle(NestraTheme.amber)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 4)
                                    .background(NestraTheme.amber.opacity(0.12), in: Capsule())
                            }
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                        .frame(minHeight: 56)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(isLoading || !suggestion.available || !isOnline)
                    .accessibilityLabel(
                        polish
                            ? "Dodaj \(suggestion.name), \(suggestion.location)"
                            : "Add \(suggestion.name), \(suggestion.location)"
                    )
                    .accessibilityIdentifier("shared-folder-suggestion-\(suggestion.name)")

                    if index < suggestions.count - 1 {
                        Divider().padding(.leading, 44)
                    }
                }
            }
            .nestraCard(padding: 4, radius: 16)
        }
    }

    @ViewBuilder
    private func customFolderSection(customAllowed: Bool) -> some View {
        if customAllowed {
            let trimmed = customPath.trimmingCharacters(in: .whitespacesAndNewlines)
            VStack(alignment: .leading, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Label(
                        polish ? "Dodaj inny katalog" : "Add another folder",
                        systemImage: "folder.badge.plus"
                    )
                    .font(.headline)
                    .foregroundStyle(NestraTheme.ink)
                    Text(
                        polish
                            ? "Wpisz istniejący katalog na Macu, np. ~/Work, Work, ~/Work/Clients lub /Volumes/SSD/Work."
                            : "Enter an existing folder on your Mac, such as ~/Work, Work, ~/Work/Clients, or /Volumes/SSD/Work."
                    )
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                }

                TextField(
                    polish ? "np. ~/Work lub /Volumes/SSD/Work" : "e.g. ~/Work or /Volumes/SSD/Work",
                    text: $customPath
                )
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.continue)
                .focused($customPathFocused)
                .onSubmit {
                    guard !trimmed.isEmpty, !isLoading, isOnline else { return }
                    customPathFocused = false
                    requestPreview(action: .add, target: trimmed, fromAutoPreview: false)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 11)
                .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .accessibilityIdentifier("shared-folders-custom-path-field")

                Button {
                    customPathFocused = false
                    requestPreview(action: .add, target: trimmed, fromAutoPreview: false)
                } label: {
                    Label(
                        polish ? "Sprawdź katalog" : "Review Folder",
                        systemImage: "doc.text.magnifyingglass"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle())
                .disabled(trimmed.isEmpty || isLoading || !isOnline)
                .accessibilityIdentifier("shared-folders-preview-custom")
            }
            .nestraCard()
        } else {
            Label(
                polish
                    ? "Ten Mac pozwala udostępniać wyłącznie katalogi z listy propozycji."
                    : "This Mac only allows sharing folders from the suggestions list above.",
                systemImage: "info.circle"
            )
            .font(.footnote)
            .foregroundStyle(NestraTheme.muted)
            .frame(maxWidth: .infinity, alignment: .leading)
            .nestraCard(padding: 14, radius: 16)
            .accessibilityIdentifier("shared-folders-custom-disabled-note")
        }
    }

    // MARK: - Stage B: Review & Confirm Preview

    private func previewContent(_ context: PreviewContext) -> some View {
        let preview = context.preview
        let info = SharedFoldersPresentation.previewPresentation(for: preview, polish: polish)
        let badgeTint = tint(for: info.tone)

        return ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Image(systemName: preview.action == .add ? "folder.badge.plus" : "folder.badge.minus")
                                .imageScale(.small)
                                .accessibilityHidden(true)
                            Text(info.badgeTitle)
                        }
                        .font(NestraTheme.Typography.label)
                        .foregroundStyle(badgeTint)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(badgeTint.opacity(0.12), in: Capsule())

                        Spacer(minLength: 8)

                        Text(liveNode?.displayName ?? node.displayName)
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.muted)
                    }

                    Text(preview.name)
                        .font(NestraTheme.Typography.title)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)

                    VStack(alignment: .leading, spacing: 8) {
                        LabeledContent(polish ? "Nazwa" : "Name") {
                            Text(preview.name)
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(NestraTheme.ink)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(polish ? "Nazwa" : "Name")
                        .accessibilityValue(preview.name)
                        .accessibilityIdentifier("shared-folders-preview-name")

                        LabeledContent(polish ? "Lokalizacja" : "Location") {
                            Text(preview.location)
                                .font(NestraTheme.Typography.code)
                                .foregroundStyle(NestraTheme.ink)
                                .multilineTextAlignment(.trailing)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(polish ? "Lokalizacja" : "Location")
                        .accessibilityValue(preview.location)
                        .accessibilityIdentifier("shared-folders-preview-location")
                    }
                    .font(.subheadline)

                    Divider()

                    VStack(alignment: .leading, spacing: 10) {
                        Text(info.summary)
                            .font(.subheadline)
                            .foregroundStyle(NestraTheme.ink)
                            .fixedSize(horizontal: false, vertical: true)

                        Label(info.globalNote, systemImage: "ipad.and.iphone")
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.muted)
                            .fixedSize(horizontal: false, vertical: true)

                        Label(
                            info.impactNote,
                            systemImage: preview.action == .add ? "folder" : "checkmark.shield"
                        )
                        .font(.footnote)
                        .foregroundStyle(NestraTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .nestraCard()

                if let warnTitle = info.lastShareWarningTitle, let warnBody = info.lastShareWarningBody {
                    warningCard(title: warnTitle, body: warnBody, identifier: "shared-folders-last-share-warning")
                }

                if let unavailTitle = info.unavailableWarningTitle, let unavailBody = info.unavailableWarningBody {
                    warningCard(title: unavailTitle, body: unavailBody, identifier: "shared-folders-unavailable-warning")
                }

                if let errorState {
                    errorBanner(errorState)
                }

                if isApplying || isLoading {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text(
                            isApplying
                                ? (polish ? "Zapisywanie ustawień na Macu…" : "Updating shared folders on your Mac…")
                                : (polish ? "Odświeżanie podglądu…" : "Refreshing preview…")
                        )
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.muted)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                }

                if !isOnline {
                    Text(
                        polish
                            ? "Połącz się ponownie z Maciem, aby zatwierdzić tę zmianę."
                            : "Reconnect to your Mac to confirm this change."
                    )
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.amber)
                }

                Button {
                    applyPreview(context)
                } label: {
                    Label(info.confirmButtonTitle, systemImage: "faceid")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle(tint: preview.action == .remove ? NestraTheme.amber : nil))
                .disabled(isApplying || isLoading || isStalePreview || !isOnline || !canManageSharedFolders)
                .accessibilityIdentifier("shared-folders-confirm-button")

                if context.fromAutoPreview {
                    Button {
                        browseAllFromPreview()
                    } label: {
                        Text(polish ? "Pokaż wszystkie udostępnione katalogi" : "Browse all shared folders")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraSecondaryButtonStyle())
                    .disabled(isApplying || isLoading)
                    .accessibilityIdentifier("shared-folders-browse-all-button")
                }
            }
            .frame(maxWidth: 680)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
    }

    // MARK: - Helpers

    private func tint(for tone: SharedFoldersTone) -> Color {
        switch tone {
        case .ready: NestraTheme.emerald
        case .info: NestraTheme.cyan
        case .warning: NestraTheme.amber
        }
    }

    private func loadingCard(_ message: String) -> some View {
        HStack(spacing: 12) {
            ProgressView()
            Text(message)
                .font(.subheadline)
                .foregroundStyle(NestraTheme.muted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .nestraCard()
    }

    private func infoBanner(_ message: String) -> some View {
        Label(message, systemImage: "info.circle.fill")
            .font(.footnote.weight(.medium))
            .foregroundStyle(NestraTheme.cyan)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(NestraTheme.cyan.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func successBanner(_ message: String) -> some View {
        Label(message, systemImage: "checkmark.circle.fill")
            .font(.footnote.weight(.medium))
            .foregroundStyle(NestraTheme.emerald)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .background(NestraTheme.emerald.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .accessibilityIdentifier("shared-folders-status-banner")
    }

    private func warningCard(title: String, body: String, identifier: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(title, systemImage: "exclamationmark.triangle.fill")
                .font(.subheadline.bold())
                .foregroundStyle(NestraTheme.amber)
            Text(body)
                .font(.footnote)
                .foregroundStyle(NestraTheme.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(
            NestraTheme.amber.opacity(0.12),
            in: RoundedRectangle(cornerRadius: 16, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(NestraTheme.amber.opacity(0.32), lineWidth: 1)
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier(identifier)
    }

    private func errorBanner(_ state: SharedFoldersErrorPresentation) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(state.message, systemImage: "exclamationmark.triangle.fill")
                .font(.footnote.weight(.medium))
                .foregroundStyle(NestraTheme.amber)
                .fixedSize(horizontal: false, vertical: true)
            if state.recovery == .refreshPreview, let context = previewContext {
                Button {
                    requestPreview(
                        action: context.action,
                        target: context.requestTarget,
                        fromAutoPreview: context.fromAutoPreview
                    )
                } label: {
                    Label(polish ? "Odśwież podgląd" : "Refresh Preview", systemImage: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                }
                .disabled(isLoading || isApplying)
                .accessibilityIdentifier("shared-folders-refresh-preview-button")
            } else if state.recovery == .retry, previewContext == nil, listState != nil {
                Button {
                    loadList()
                } label: {
                    Label(polish ? "Odśwież listę" : "Refresh List", systemImage: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                }
                .disabled(isLoading)
                .accessibilityIdentifier("shared-folders-retry-inline-button")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(NestraTheme.amber.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityIdentifier("shared-folders-error-banner")
    }

    // MARK: - Actions

    private func startInitialFlow() {
        guard canManageSharedFolders, !hostUnsupported else { return }
        if let instruction = initialInstruction {
            if let action = instruction.previewAction, instruction.canAutoPreview {
                if action == .add {
                    customPath = instruction.target
                }
                requestPreview(
                    action: action,
                    target: instruction.target,
                    fromAutoPreview: true,
                    loadListOnFailure: true
                )
            } else {
                missingPrompt = SharedFoldersPresentation.missingTargetPrompt(for: instruction, polish: polish)
                loadList()
            }
        } else {
            loadList()
        }
    }

    private func recheckHostSupport() {
        guard !isApplying, let live = liveNode else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isLoading = true
        errorState = nil

        activeTask = Task {
            _ = await coordinator.refreshNode(live)
            guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
            isLoading = false
            if nodeStatus?.supportsCapability("shared_folders") != false {
                startInitialFlow()
            }
        }
    }

    private func cancelAndDismiss() {
        guard !isApplying else { return }
        didDismiss = true
        requestGeneration += 1
        activeTask?.cancel()
        activeTask = nil
        dismiss()
    }

    private func cancelPreview(_ context: PreviewContext) {
        guard !isApplying else { return }
        if context.fromAutoPreview && isSheet {
            cancelAndDismiss()
            return
        }
        requestGeneration += 1
        activeTask?.cancel()
        activeTask = nil
        isLoading = false
        previewContext = nil
        errorState = nil
        isStalePreview = false
        if listState == nil {
            loadList()
        }
    }

    private func browseAllFromPreview() {
        guard !isApplying else { return }
        requestGeneration += 1
        activeTask?.cancel()
        activeTask = nil
        previewContext = nil
        errorState = nil
        isStalePreview = false
        loadList()
    }

    private func loadList(notice: SharedFoldersErrorPresentation? = nil) {
        guard !isApplying, let live = liveNode, canManageSharedFolders else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isLoading = true
        errorState = notice

        activeTask = Task {
            do {
                let response = try await coordinator.listSharedFolders(on: live)
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                listState = response
                isLoading = false
            } catch {
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                isLoading = false
                errorState = SharedFoldersPresentation.errorPresentation(error, polish: polish)
            }
        }
    }

    private func requestPreview(
        action: SharedFolderAction,
        target: String,
        fromAutoPreview: Bool,
        loadListOnFailure: Bool = false
    ) {
        guard !isApplying, let live = liveNode, canManageSharedFolders else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isLoading = true
        errorState = nil
        statusNotice = nil
        isStalePreview = false

        activeTask = Task {
            do {
                let preview = try await coordinator.previewSharedFolderChange(
                    on: live,
                    action: action,
                    target: target
                )
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                previewContext = PreviewContext(
                    preview: preview,
                    action: action,
                    requestTarget: target,
                    fromAutoPreview: fromAutoPreview
                )
                missingPrompt = nil
                isLoading = false
            } catch {
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                isLoading = false
                let presented = SharedFoldersPresentation.errorPresentation(error, polish: polish)
                errorState = presented
                if loadListOnFailure && listState == nil && presented?.recovery != .updateMac {
                    loadList(notice: presented)
                }
            }
        }
    }

    private func applyPreview(_ context: PreviewContext) {
        guard !isApplying, !isLoading, !isStalePreview, let live = liveNode, canManageSharedFolders else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isApplying = true
        errorState = nil

        activeTask = Task {
            do {
                let updated = try await coordinator.applySharedFolderChange(
                    on: live,
                    preview: context.preview,
                    polish: polish
                )
                guard !didDismiss, generation == requestGeneration else { return }
                isApplying = false
                listState = updated
                onChanged?(context.preview)
                NestraHaptics.success()
                if context.fromAutoPreview && isSheet {
                    dismiss()
                } else {
                    previewContext = nil
                    isStalePreview = false
                    if context.action == .add {
                        customPath = ""
                    }
                    statusNotice = SharedFoldersPresentation.appliedNotice(for: context.preview, polish: polish)
                }
            } catch {
                guard !didDismiss, generation == requestGeneration else { return }
                isApplying = false
                NestraHaptics.warning()
                let presented = SharedFoldersPresentation.errorPresentation(error, polish: polish)
                errorState = presented
                if presented?.recovery == .refreshPreview {
                    isStalePreview = true
                }
            }
        }
    }
}
