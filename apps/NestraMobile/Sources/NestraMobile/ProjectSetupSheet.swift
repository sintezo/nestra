import NestraCore
import SwiftUI

struct ProjectSetupRequest: Identifiable, Equatable {
    let id = UUID()
    let node: PairedNodeConfig
    let initialInstruction: ProjectSetupInstruction?
    let polish: Bool
    let sourceMessageID: String?
}

struct ProjectSetupSheet: View {
    let coordinator: NestraCoordinator
    let request: ProjectSetupRequest
    let onComplete: (PairedNodeConfig, ProjectSetupApplyResponse) -> Void

    @Environment(\.dismiss) private var dismiss
    @FocusState private var focusedField: Field?

    private enum Field: Hashable {
        case newName
        case existingLabel
    }

    private struct PreviewContext: Equatable {
        let preview: ProjectSetupPreview
        let mode: ProjectSetupMode
        let requestFolder: String
        let requestName: String
    }

    @State private var browseState: ProjectSetupBrowseResponse?
    @State private var currentFolder: String = ""
    @State private var newFolderName: String = ""
    @State private var existingLabel: String = ""
    @State private var previewContext: PreviewContext?
    @State private var isLoading = false
    @State private var isApplying = false
    @State private var errorState: ProjectSetupErrorPresentation?
    @State private var isStalePreview = false
    @State private var missingPrompt: String?
    @State private var requestGeneration = 0
    @State private var activeTask: Task<Void, Never>?
    @State private var didStartInitialLoad = false
    @State private var didDismiss = false
    @State private var showingSharedFolders = false
    @State private var sharedFoldersChanged = false

    private var polish: Bool { request.polish }
    private var liveNode: PairedNodeConfig? { coordinator.currentNode(for: request.node) }
    private var isLocked: Bool { coordinator.nodeStatuses[request.node.id]?.unauthorized == true }
    private var isOnline: Bool { coordinator.nodeStatuses[request.node.id]?.online == true }
    private var canSetupProjects: Bool {
        guard let liveNode, !isLocked else { return false }
        return liveNode.canSetupProjects
    }

    private var navigationTitle: String {
        if previewContext != nil {
            return polish ? "Podgląd projektu" : "Project Preview"
        }
        return polish ? "Nowy projekt" : "New Project"
    }

    var body: some View {
        NavigationStack {
            Group {
                if liveNode == nil || isLocked {
                    ContentUnavailableView(
                        polish ? "Brak dostępu do Maca" : "Mac access unavailable",
                        systemImage: "lock",
                        description: Text(
                            polish
                                ? "Sparuj to urządzenie ponownie, aby dodawać projekty."
                                : "Pair this device with your Mac again to set up projects."
                        )
                    )
                } else if !canSetupProjects {
                    ContentUnavailableView(
                        polish ? "Wymagane uprawnienia właściciela" : "Owner access required",
                        systemImage: "lock.shield",
                        description: Text(
                            polish
                                ? "Dodawanie projektów wymaga pełnych uprawnień (odczyt, kod, czat i decyzje) na tym Macu."
                                : "Setting up projects requires full owner permissions (read, code inspection, chat, and approvals) on this Mac."
                        )
                    )
                } else if let context = previewContext {
                    previewContent(context)
                } else {
                    browseContent
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(NestraTheme.canvas.ignoresSafeArea())
            .navigationTitle(navigationTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(polish ? "Anuluj" : "Cancel") {
                        cancelAndDismiss()
                    }
                    .disabled(isApplying)
                    .accessibilityIdentifier("project-setup-cancel-button")
                }
            }
        }
        .interactiveDismissDisabled(isApplying)
        .sheet(isPresented: $showingSharedFolders, onDismiss: {
            if sharedFoldersChanged {
                sharedFoldersChanged = false
                loadFolder(currentFolder)
            }
        }) {
            if let target = liveNode {
                SharedFoldersSheet(
                    coordinator: coordinator,
                    request: SharedFoldersRequest(
                        node: target,
                        initialInstruction: nil,
                        polish: polish,
                        sourceMessageID: nil
                    ),
                    onChanged: { _ in sharedFoldersChanged = true }
                )
            }
        }
        .onChange(of: coordinator.nodes) { _, _ in
            if liveNode == nil || isLocked {
                showingSharedFolders = false
            }
        }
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

    // MARK: - Stage A: Browse & Configure

    private var browseContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                hostAndBreadcrumbs

                if let missingPrompt {
                    infoBanner(missingPrompt)
                }

                if let errorState {
                    errorBanner(errorState)
                }

                if isLoading && browseState == nil {
                    loadingCard(polish ? "Ładowanie folderów z Maca…" : "Loading folders from your Mac…")
                } else if let browse = browseState {
                    if isLoading {
                        HStack(spacing: 10) {
                            ProgressView().controlSize(.small)
                            Text(polish ? "Sprawdzanie folderu na Macu…" : "Checking folder on your Mac…")
                                .font(.footnote)
                                .foregroundStyle(NestraTheme.muted)
                        }
                        .padding(.horizontal, 4)
                    }

                    if browse.canSelect {
                        existingFolderCard(folder: browse.folder)
                    }

                    if browse.canCreate {
                        createProjectCard(parentFolder: browse.folder)
                    }

                    foldersSection(browse)
                } else if errorState != nil {
                    Button {
                        loadFolder(currentFolder)
                    } label: {
                        Label(polish ? "Spróbuj ponownie" : "Try Again", systemImage: "arrow.clockwise")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NestraSecondaryButtonStyle())
                    .accessibilityIdentifier("project-setup-retry-button")
                }
            }
            .frame(maxWidth: 680)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .scrollDismissesKeyboard(.interactively)
    }

    private var hostAndBreadcrumbs: some View {
        let crumbs = ProjectSetupPresentation.breadcrumbs(for: currentFolder)
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "desktopcomputer")
                    .foregroundStyle(NestraTheme.cyan)
                    .accessibilityHidden(true)
                Text(liveNode?.displayName ?? request.node.displayName)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(NestraTheme.ink)
                Spacer(minLength: 0)
                if !currentFolder.isEmpty {
                    Button {
                        loadFolder(ProjectSetupPresentation.parentFolder(of: currentFolder))
                    } label: {
                        Label(polish ? "W górę" : "Up", systemImage: "arrow.up.left")
                            .font(.footnote.weight(.semibold))
                    }
                    .disabled(isLoading)
                    .accessibilityIdentifier("project-setup-up-button")
                }
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    breadcrumbButton(
                        title: polish ? "Katalogi" : "Roots",
                        target: "",
                        active: crumbs.isEmpty
                    )
                    ForEach(Array(crumbs.enumerated()), id: \.element.folder) { index, crumb in
                        Image(systemName: "chevron.right")
                            .font(.caption2.bold())
                            .foregroundStyle(NestraTheme.muted)
                            .accessibilityHidden(true)
                        breadcrumbButton(
                            title: crumb.title,
                            target: crumb.folder,
                            active: index == crumbs.count - 1
                        )
                    }
                }
            }
        }
        .nestraCard(padding: 14, radius: 16)
    }

    private func breadcrumbButton(title: String, target: String, active: Bool) -> some View {
        Button {
            guard !active else { return }
            loadFolder(target)
        } label: {
            Text(title)
                .font(.footnote.weight(active ? .semibold : .medium))
                .foregroundStyle(active ? NestraTheme.ink : NestraTheme.cyan)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    active ? NestraTheme.secondarySurface : NestraTheme.cyan.opacity(0.10),
                    in: Capsule()
                )
        }
        .buttonStyle(.plain)
        .disabled(isLoading || active)
    }

    private func createProjectCard(parentFolder: String) -> some View {
        let trimmed = newFolderName.trimmingCharacters(in: .whitespacesAndNewlines)
        return VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Label(
                    polish ? "Utwórz nowy projekt tutaj" : "Create a new project here",
                    systemImage: "folder.badge.plus"
                )
                .font(.headline)
                .foregroundStyle(NestraTheme.ink)
                Text(
                    polish
                        ? "Nowy folder w \(parentFolder)"
                        : "Creates a new folder inside \(parentFolder)"
                )
                .font(.footnote)
                .foregroundStyle(NestraTheme.muted)
            }

            TextField(
                polish ? "Nazwa projektu (np. Faktury)" : "Project name (e.g. Invoices)",
                text: $newFolderName
            )
            .textInputAutocapitalization(.words)
            .autocorrectionDisabled()
            .submitLabel(.continue)
            .focused($focusedField, equals: .newName)
            .onSubmit {
                guard !trimmed.isEmpty, !isLoading else { return }
                requestPreview(mode: .create, folder: parentFolder, name: trimmed)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 11)
            .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .accessibilityIdentifier("project-setup-name-field")

            Button {
                focusedField = nil
                requestPreview(mode: .create, folder: parentFolder, name: trimmed)
            } label: {
                Label(
                    polish ? "Podgląd nowego projektu" : "Preview New Project",
                    systemImage: "doc.text.magnifyingglass"
                )
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(trimmed.isEmpty || isLoading)
            .accessibilityIdentifier("project-setup-preview-create")
        }
        .nestraCard()
    }

    private func existingFolderCard(folder: String) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Label(
                    polish ? "Podłącz ten istniejący folder" : "Use this existing folder",
                    systemImage: "checkmark.circle"
                )
                .font(.headline)
                .foregroundStyle(NestraTheme.ink)
                Text(folder)
                    .font(NestraTheme.Typography.code)
                    .foregroundStyle(NestraTheme.cyan)
                    .fixedSize(horizontal: false, vertical: true)
            }

            TextField(
                polish ? "Opcjonalna nazwa wyświetlana" : "Optional display name",
                text: $existingLabel
            )
            .textInputAutocapitalization(.words)
            .autocorrectionDisabled()
            .submitLabel(.continue)
            .focused($focusedField, equals: .existingLabel)
            .onSubmit {
                guard !isLoading else { return }
                let label = existingLabel.trimmingCharacters(in: .whitespacesAndNewlines)
                requestPreview(mode: .existing, folder: folder, name: label)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 11)
            .background(NestraTheme.secondarySurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .accessibilityIdentifier("project-setup-label-field")

            Button {
                focusedField = nil
                let label = existingLabel.trimmingCharacters(in: .whitespacesAndNewlines)
                requestPreview(mode: .existing, folder: folder, name: label)
            } label: {
                Label(
                    polish ? "Podgląd istniejącego folderu" : "Preview Existing Folder",
                    systemImage: "folder.badge.gearshape"
                )
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(NestraPrimaryButtonStyle())
            .disabled(isLoading)
            .accessibilityIdentifier("project-setup-preview-existing")
        }
        .nestraCard()
    }

    private func foldersSection(_ browse: ProjectSetupBrowseResponse) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(
                    browse.folder.isEmpty
                        ? (polish ? "Dostępne katalogi na Macu" : "Mac project roots")
                        : (polish ? "Podfoldery" : "Subfolders")
                )
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(NestraTheme.muted)
                Spacer()
                Button {
                    loadFolder(browse.folder)
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                        .frame(minWidth: 32, minHeight: 32)
                }
                .disabled(isLoading)
                .accessibilityLabel(polish ? "Odśwież foldery" : "Refresh folders")
            }
            .padding(.horizontal, 4)

            if browse.folders.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text(
                        browse.folder.isEmpty
                            ? (polish
                                ? "Na Macu nie skonfigurowano jeszcze katalogów projektów."
                                : "No project roots are configured on your Mac yet.")
                            : (polish
                                ? "Ten folder nie ma podfolderów."
                                : "This folder has no subfolders.")
                    )
                    .font(.subheadline)
                    .foregroundStyle(NestraTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .nestraCard(padding: 14, radius: 16)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(browse.folders.enumerated()), id: \.element.id) { index, item in
                        Button {
                            focusedField = nil
                            loadFolder(item.folder)
                        } label: {
                            HStack(spacing: 12) {
                                Image(systemName: "folder.fill")
                                    .foregroundStyle(NestraTheme.cyan)
                                    .accessibilityHidden(true)
                                Text(item.name)
                                    .font(.body.weight(.medium))
                                    .foregroundStyle(NestraTheme.ink)
                                    .multilineTextAlignment(.leading)
                                Spacer(minLength: 8)
                                Image(systemName: "chevron.right")
                                    .font(.caption.bold())
                                    .foregroundStyle(NestraTheme.muted)
                                    .accessibilityHidden(true)
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 12)
                            .frame(minHeight: 48)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(isLoading)
                        .accessibilityLabel(item.name)
                        .accessibilityIdentifier("project-setup-folder-\(item.folder)")

                        if index < browse.folders.count - 1 {
                            Divider().padding(.leading, 44)
                        }
                    }
                }
                .nestraCard(padding: 4, radius: 16)
            }

            if browse.truncated {
                Text(
                    polish
                        ? "Wyświetlono część folderów w tej lokalizacji."
                        : "Showing the first folders in this location."
                )
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
                .padding(.horizontal, 4)
            }

            if browse.folder.isEmpty {
                Button {
                    focusedField = nil
                    showingSharedFolders = true
                } label: {
                    Label(
                        polish ? "Zarządzaj udostępnionymi katalogami" : "Manage Shared Folders",
                        systemImage: "folder.badge.gearshape"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .disabled(isLoading || isApplying || !canSetupProjects)
                .accessibilityIdentifier("project-setup-manage-shared-folders")
            }
        }
    }

    // MARK: - Stage B: Review & Confirm Preview

    private func previewContent(_ context: PreviewContext) -> some View {
        let preview = context.preview
        let git = ProjectSetupPresentation.gitPresentation(for: preview, polish: polish)
        let badgeTint = tint(for: git.tone)

        return ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Image(systemName: symbol(for: git.tone))
                                .imageScale(.small)
                                .accessibilityHidden(true)
                            Text(git.badgeTitle)
                        }
                        .font(NestraTheme.Typography.label)
                        .foregroundStyle(badgeTint)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(badgeTint.opacity(0.12), in: Capsule())

                        Spacer(minLength: 8)

                        Text(liveNode?.displayName ?? request.node.displayName)
                            .font(.footnote)
                            .foregroundStyle(NestraTheme.muted)
                    }

                    Text(preview.label)
                        .font(NestraTheme.Typography.title)
                        .foregroundStyle(NestraTheme.ink)
                        .fixedSize(horizontal: false, vertical: true)

                    VStack(alignment: .leading, spacing: 8) {
                        LabeledContent("Folder") {
                            Text(preview.folder)
                                .font(NestraTheme.Typography.code)
                                .foregroundStyle(NestraTheme.ink)
                                .multilineTextAlignment(.trailing)
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("Folder")
                        .accessibilityValue(preview.folder)
                        .accessibilityIdentifier("project-setup-preview-folder")
                        LabeledContent(polish ? "Identyfikator" : "Project ID") {
                            Text(preview.projectId)
                                .font(NestraTheme.Typography.code)
                                .foregroundStyle(NestraTheme.muted)
                        }
                    }
                    .font(.subheadline)

                    Divider()

                    Text(git.summary)
                        .font(.subheadline)
                        .foregroundStyle(NestraTheme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .nestraCard()

                if let warnTitle = git.untrackedWarningTitle, let warnBody = git.untrackedWarningBody {
                    VStack(alignment: .leading, spacing: 8) {
                        Label(warnTitle, systemImage: "exclamationmark.triangle.fill")
                            .font(.subheadline.bold())
                            .foregroundStyle(NestraTheme.amber)
                        Text(warnBody)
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
                    .accessibilityIdentifier("project-setup-untracked-warning")
                }

                if let errorState {
                    errorBanner(errorState)
                }

                if isApplying || isLoading {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text(
                            isApplying
                                ? (polish ? "Zatwierdzanie projektu na Macu…" : "Setting up project on your Mac…")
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
                            ? "Połącz się ponownie z Maciem, aby zatwierdzić projekt."
                            : "Reconnect to your Mac to confirm project setup."
                    )
                    .font(.footnote)
                    .foregroundStyle(NestraTheme.amber)
                }

                Button {
                    applyPreview(context)
                } label: {
                    Label(
                        ProjectSetupPresentation.confirmButtonTitle(
                            for: preview,
                            mode: context.mode,
                            polish: polish
                        ),
                        systemImage: "lock.shield"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraPrimaryButtonStyle())
                .disabled(isApplying || isLoading || isStalePreview || !isOnline || !canSetupProjects)
                .accessibilityIdentifier("project-setup-confirm-button")

                Button {
                    returnToBrowser(from: context)
                } label: {
                    Text(polish ? "Zmień folder lub nazwę" : "Change folder or name")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(NestraSecondaryButtonStyle())
                .disabled(isApplying || isLoading)
                .accessibilityIdentifier("project-setup-edit-button")

                Text(
                    polish
                        ? "Po zatwierdzeniu otworzy się czysty czat dla tego projektu. Żadna misja nie zostanie uruchomiona."
                        : "Opens a clean new chat for this project on confirmation. No mission will be started."
                )
                .font(.caption)
                .foregroundStyle(NestraTheme.muted)
                .frame(maxWidth: .infinity, alignment: .center)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 8)
            }
            .frame(maxWidth: 680)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
    }

    // MARK: - Helpers

    private func tint(for tone: ProjectSetupTone) -> Color {
        switch tone {
        case .ready: NestraTheme.emerald
        case .info: NestraTheme.cyan
        case .warning: NestraTheme.amber
        }
    }

    private func symbol(for tone: ProjectSetupTone) -> String {
        switch tone {
        case .ready: "checkmark.circle.fill"
        case .info: "folder.badge.plus"
        case .warning: "exclamationmark.triangle.fill"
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

    private func errorBanner(_ state: ProjectSetupErrorPresentation) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(state.message, systemImage: "exclamationmark.triangle.fill")
                .font(.footnote.weight(.medium))
                .foregroundStyle(NestraTheme.amber)
                .fixedSize(horizontal: false, vertical: true)
            if state.recovery == .refreshPreview, let context = previewContext {
                Button {
                    requestPreview(mode: context.mode, folder: context.requestFolder, name: context.requestName)
                } label: {
                    Label(polish ? "Odśwież podgląd" : "Refresh Preview", systemImage: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                }
                .disabled(isLoading || isApplying)
                .accessibilityIdentifier("project-setup-refresh-preview-button")
            } else if state.recovery == .retry, previewContext == nil, browseState != nil {
                Button {
                    loadFolder(currentFolder)
                } label: {
                    Label(polish ? "Spróbuj ponownie" : "Try Again", systemImage: "arrow.clockwise")
                        .font(.footnote.weight(.semibold))
                }
                .disabled(isLoading)
                .accessibilityIdentifier("project-setup-retry-inline-button")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(NestraTheme.amber.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityIdentifier("project-setup-error-banner")
    }

    // MARK: - Actions

    private func startInitialFlow() {
        guard canSetupProjects else { return }
        if let instruction = request.initialInstruction {
            switch instruction.mode {
            case .create:
                newFolderName = instruction.name
                currentFolder = instruction.folder
            case .existing:
                existingLabel = instruction.name
                currentFolder = instruction.folder
            }
            if instruction.canAutoPreview {
                requestPreview(
                    mode: instruction.mode,
                    folder: instruction.folder,
                    name: instruction.name,
                    loadBrowseOnFailure: true
                )
            } else {
                missingPrompt = ProjectSetupPresentation.missingFieldsPrompt(for: instruction, polish: polish)
                loadFolder(instruction.folder)
            }
        } else {
            loadFolder("")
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

    private func returnToBrowser(from context: PreviewContext) {
        guard !isApplying else { return }
        requestGeneration += 1
        activeTask?.cancel()
        activeTask = nil
        previewContext = nil
        errorState = nil
        isStalePreview = false
        switch context.mode {
        case .create:
            newFolderName = context.requestName
            loadFolder(context.requestFolder)
        case .existing:
            existingLabel = context.requestName
            loadFolder(context.requestFolder)
        }
    }

    private func loadFolder(_ folder: String, notice: ProjectSetupErrorPresentation? = nil) {
        guard !isApplying, let node = liveNode, canSetupProjects else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        if currentFolder != folder {
            existingLabel = ""
            missingPrompt = nil
        }
        if browseState?.folder != folder { browseState = nil }
        currentFolder = folder
        isLoading = true
        errorState = notice

        activeTask = Task {
            do {
                let response = try await coordinator.browseProjectFolders(on: node, folder: folder)
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                browseState = response
                currentFolder = response.folder
                isLoading = false
            } catch {
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                isLoading = false
                errorState = ProjectSetupPresentation.errorPresentation(error, polish: polish)
                guard !folder.isEmpty else { return }
                switch error {
                case NestraError.httpError(400, "invalid_folder"),
                     NestraError.httpError(404, "folder_not_found"):
                    loadFolder("", notice: errorState)
                default:
                    break
                }
            }
        }
    }

    private func requestPreview(
        mode: ProjectSetupMode,
        folder: String,
        name: String,
        loadBrowseOnFailure: Bool = false
    ) {
        guard !isApplying, let node = liveNode, canSetupProjects else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isLoading = true
        errorState = nil
        isStalePreview = false

        activeTask = Task {
            do {
                let preview = try await coordinator.previewProjectSetup(
                    on: node,
                    mode: mode,
                    folder: folder,
                    name: name
                )
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                previewContext = PreviewContext(
                    preview: preview,
                    mode: mode,
                    requestFolder: folder,
                    requestName: name
                )
                missingPrompt = nil
                isLoading = false
            } catch {
                guard !Task.isCancelled, !didDismiss, generation == requestGeneration else { return }
                isLoading = false
                let presentedError = ProjectSetupPresentation.errorPresentation(error, polish: polish)
                errorState = presentedError
                if loadBrowseOnFailure && browseState == nil {
                    let fallbackFolder = mode == .create
                        ? folder
                        : ProjectSetupPresentation.parentFolder(of: folder)
                    loadFolder(fallbackFolder, notice: presentedError)
                }
            }
        }
    }

    private func applyPreview(_ context: PreviewContext) {
        guard !isApplying, !isLoading, !isStalePreview, let node = liveNode, canSetupProjects else { return }
        activeTask?.cancel()
        requestGeneration += 1
        let generation = requestGeneration
        isApplying = true
        errorState = nil

        activeTask = Task {
            do {
                let result = try await coordinator.applyProjectSetup(
                    on: node,
                    preview: context.preview,
                    polish: polish
                )
                guard !didDismiss, generation == requestGeneration else { return }
                isApplying = false
                guard let currentHost = coordinator.currentNode(for: node),
                      coordinator.nodeStatuses[currentHost.id]?.unauthorized != true else {
                    dismiss()
                    return
                }
                NestraHaptics.success()
                onComplete(currentHost, result)
                dismiss()
            } catch {
                guard !didDismiss, generation == requestGeneration else { return }
                isApplying = false
                NestraHaptics.warning()
                let presented = ProjectSetupPresentation.errorPresentation(error, polish: polish)
                errorState = presented
                if presented?.recovery == .refreshPreview {
                    isStalePreview = true
                }
            }
        }
    }
}
