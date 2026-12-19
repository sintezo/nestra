import Foundation

public enum ProjectSetupTone: Equatable, Sendable {
    case ready
    case info
    case warning
}

public struct ProjectSetupGitPresentation: Equatable, Sendable {
    public let badgeTitle: String
    public let summary: String
    public let untrackedWarningTitle: String?
    public let untrackedWarningBody: String?
    public let tone: ProjectSetupTone

    public init(
        badgeTitle: String,
        summary: String,
        untrackedWarningTitle: String? = nil,
        untrackedWarningBody: String? = nil,
        tone: ProjectSetupTone
    ) {
        self.badgeTitle = badgeTitle
        self.summary = summary
        self.untrackedWarningTitle = untrackedWarningTitle
        self.untrackedWarningBody = untrackedWarningBody
        self.tone = tone
    }
}

public enum ProjectSetupErrorRecovery: Equatable, Sendable {
    case retry
    case refreshPreview
    case editInput
    case none
}

public struct ProjectSetupErrorPresentation: Equatable, Sendable {
    public let message: String
    public let recovery: ProjectSetupErrorRecovery

    public init(message: String, recovery: ProjectSetupErrorRecovery) {
        self.message = message
        self.recovery = recovery
    }
}

public enum ProjectSetupPresentation {
    public static func preferPolish(
        threadLanguage: String?,
        messageContent: String? = nil,
        preferredLanguages: [String] = Locale.preferredLanguages
    ) -> Bool {
        if let lang = threadLanguage?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !lang.isEmpty {
            if lang.hasPrefix("pl") { return true }
            if lang.hasPrefix("en") { return false }
        }
        if let content = messageContent?.lowercased(), !content.isEmpty {
            let polishChars = CharacterSet(charactersIn: "ąćęłńóśźż")
            if content.rangeOfCharacter(from: polishChars) != nil { return true }
            for token in ["projekt", "folderze", "utworz", "zaloz", "podlacz"] where content.contains(token) {
                return true
            }
        }
        return preferredLanguages.first?.lowercased().hasPrefix("pl") == true
    }

    public static func gitPresentation(for preview: ProjectSetupPreview, polish: Bool) -> ProjectSetupGitPresentation {
        let warningTitle = polish
            ? "Istniejące pliki pozostaną poza Gitem"
            : "Existing files remain outside Git"
        let warningBody = polish
            ? "Nestra utworzy tylko pusty lokalny commit początkowy i nigdy nie doda ani nie zacommituje istniejących plików automatycznie."
            : "Nestra creates an empty local initial commit only and never stages or commits existing files automatically."

        if preview.alreadyRegistered {
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Już dodany" : "Already registered",
                summary: polish
                    ? "Ten projekt jest już dodany na tym Macu. Zatwierdzenie otworzy dla niego nowy czat bez zmian w repozytorium."
                    : "This project is already registered on your Mac. Confirming opens a clean new chat without changing the repository.",
                untrackedWarningTitle: preview.gitState.leavesExistingFilesOutsideGit ? warningTitle : nil,
                untrackedWarningBody: preview.gitState.leavesExistingFilesOutsideGit ? warningBody : nil,
                tone: .ready
            )
        }

        switch preview.gitState {
        case .new:
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Nowy folder" : "New folder",
                summary: polish
                    ? "Mac utworzy ten folder i zainicjuje lokalne repozytorium Git z pustym pierwszym commitem."
                    : "Your Mac will create this folder and initialize a local Git repository with an empty initial commit.",
                tone: .info
            )
        case .empty:
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Pusty folder" : "Empty folder",
                summary: polish
                    ? "Mac zainicjuje lokalne repozytorium Git w tym pustym folderze z pustym pierwszym commitem."
                    : "Your Mac will initialize a local Git repository in this empty folder with an empty initial commit.",
                tone: .info
            )
        case .untracked:
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Istniejące pliki" : "Existing files",
                summary: polish
                    ? "Mac zainicjuje lokalne repozytorium Git z pustym pierwszym commitem i zostawi obecne pliki nietknięte."
                    : "Your Mac will initialize a local Git repository with an empty initial commit and leave current files untouched.",
                untrackedWarningTitle: warningTitle,
                untrackedWarningBody: warningBody,
                tone: .warning
            )
        case .unborn:
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Git bez commitów" : "Git without commits",
                summary: polish
                    ? "To repozytorium Git nie ma jeszcze żadnego commitu. Mac utworzy pusty pierwszy commit i zostawi obecne pliki poza Gitem."
                    : "This Git repository has no commits yet. Your Mac will create an empty initial commit and leave current files outside Git.",
                untrackedWarningTitle: warningTitle,
                untrackedWarningBody: warningBody,
                tone: .warning
            )
        case .ready:
            return ProjectSetupGitPresentation(
                badgeTitle: polish ? "Gotowa historia Git" : "Existing Git history",
                summary: polish
                    ? "Mac użyje istniejącej historii Git tego projektu bez tworzenia nowego commitu."
                    : "Your Mac will use this project’s existing Git history without creating a new commit.",
                tone: .ready
            )
        }
    }

    public static func confirmButtonTitle(
        for preview: ProjectSetupPreview,
        mode: ProjectSetupMode,
        polish: Bool
    ) -> String {
        if preview.alreadyRegistered {
            return polish ? "Otwórz projekt z Face ID" : "Open Project with Face ID"
        }
        switch mode {
        case .create:
            return polish ? "Utwórz projekt z Face ID" : "Create Project with Face ID"
        case .existing:
            return polish ? "Dodaj projekt z Face ID" : "Add Project with Face ID"
        }
    }

    public static func reopenButtonTitle(for instruction: ProjectSetupInstruction, polish: Bool) -> String {
        switch instruction.mode {
        case .create:
            if !instruction.name.isEmpty {
                return polish
                    ? "Sprawdź projekt „\(instruction.name)”"
                    : "Review project “\(instruction.name)”"
            }
            return polish ? "Skonfiguruj nowy projekt" : "Set up new project"
        case .existing:
            if !instruction.folder.isEmpty {
                return polish
                    ? "Sprawdź folder „\(instruction.folder)”"
                    : "Review folder “\(instruction.folder)”"
            }
            return polish ? "Wybierz istniejący projekt" : "Choose existing project"
        }
    }

    public static func missingFieldsPrompt(for instruction: ProjectSetupInstruction, polish: Bool) -> String? {
        guard !instruction.canAutoPreview else { return nil }
        switch instruction.mode {
        case .create:
            if instruction.folder.isEmpty && !instruction.name.isEmpty {
                return polish
                    ? "Wybierz folder nadrzędny na Macu dla projektu „\(instruction.name)”."
                    : "Choose a parent folder on your Mac for “\(instruction.name)”."
            }
            if !instruction.folder.isEmpty && instruction.name.isEmpty {
                return polish
                    ? "Wpisz nazwę nowego projektu w folderze \(instruction.folder)."
                    : "Enter a name for the new project inside \(instruction.folder)."
            }
            return polish
                ? "Wybierz folder na Macu i wpisz nazwę nowego projektu."
                : "Choose a folder on your Mac and enter a name for the new project."
        case .existing:
            return polish
                ? "Wybierz istniejący folder na Macu, który chcesz podłączyć."
                : "Choose an existing folder on your Mac to connect."
        }
    }

    public static func breadcrumbs(for logicalFolder: String) -> [(title: String, folder: String)] {
        let trimmed = logicalFolder.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        let parts = trimmed.split(separator: "/").map(String.init)
        var result: [(String, String)] = []
        var running = ""
        for part in parts {
            running = running.isEmpty ? part : "\(running)/\(part)"
            result.append((part, running))
        }
        return result
    }

    public static func parentFolder(of logicalFolder: String) -> String {
        let trimmed = logicalFolder.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let slash = trimmed.lastIndex(of: "/") else { return "" }
        return String(trimmed[..<slash])
    }

    public static func errorPresentation(_ error: Error, polish: Bool) -> ProjectSetupErrorPresentation? {
        if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
            return nil
        }
        if (error as? URLError)?.code == .timedOut {
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Upłynął czas oczekiwania na odpowiedź Maca. Spróbuj ponownie."
                    : "Your Mac took too long to respond. Try again.",
                recovery: .retry
            )
        }
        guard let nestraError = error as? NestraError else {
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Nie udało się dokończyć konfiguracji projektu. Spróbuj ponownie."
                    : "Couldn’t complete project setup. Try again.",
                recovery: .retry
            )
        }

        switch nestraError {
        case .httpError(400, let code) where code.lowercased() == "invalid_name":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Podaj prostą nazwę projektu bez ukośników i niedozwolonych znaków."
                    : "Enter a simple project name without slashes or restricted characters.",
                recovery: .editInput
            )
        case .httpError(400, let code) where code.lowercased() == "invalid_folder":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Wybrany folder jest poza dozwolonymi katalogami projektów na Macu."
                    : "That folder isn’t inside the allowed project roots on your Mac.",
                recovery: .editInput
            )
        case .httpError(400, _):
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Sprawdź wybrany folder oraz nazwę projektu i spróbuj ponownie."
                    : "Check the selected folder and project name and try again.",
                recovery: .editInput
            )
        case .forbidden:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "To urządzenie nie ma pełnych uprawnień właściciela potrzebnych do zakładania projektów na tym Macu."
                    : "This device doesn’t have the owner permissions required to set up projects on this Mac.",
                recovery: .none
            )
        case .httpError(404, let code) where code.lowercased() == "folder_not_found":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Nie znaleziono tego folderu na Macu. Odśwież listę i wybierz inny folder."
                    : "That folder wasn’t found on your Mac. Refresh the list and pick another folder.",
                recovery: .retry
            )
        case .httpError(404, _):
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Zaktualizuj Nestrę na Macu, aby zakładać i dodawać projekty z telefonu."
                    : "Update Nestra on your Mac to set up projects from your phone.",
                recovery: .none
            )
        case .httpError(409, let code) where code.lowercased() == "folder_exists":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Folder o tej nazwie już istnieje. Wybierz inną nazwę albo podłącz istniejący folder."
                    : "A folder with that name already exists. Choose a different name or connect the existing folder.",
                recovery: .editInput
            )
        case .httpError(409, let code) where code.lowercased() == "project_conflict":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Projekt o tej nazwie lub identyfikatorze jest już powiązany z innym folderem na Macu."
                    : "A project with that name or ID is already registered for a different folder on your Mac.",
                recovery: .editInput
            )
        case .httpError(409, let code) where code.lowercased() == "stale_preview":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Stan folderu zmienił się przed zatwierdzeniem. Odśwież podgląd, aby sprawdzić aktualny stan."
                    : "The folder changed before confirmation. Refresh the preview to review the latest state.",
                recovery: .refreshPreview
            )
        case .httpError(409, let code) where code.lowercased() == "unsafe_repository":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Mac zablokował ten folder ze względów bezpieczeństwa (niezaufane repozytorium lub dowiązanie)."
                    : "Your Mac blocked this folder for safety (unsafe repository or symlink).",
                recovery: .editInput
            )
        case .httpError(409, _):
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Stan projektu na Macu się zmienił. Odśwież podgląd i spróbuj ponownie."
                    : "The project state changed on your Mac. Refresh the preview and try again.",
                recovery: .refreshPreview
            )
        case .httpError(503, let code) where code.lowercased() == "git_unavailable":
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Git jest chwilowo niedostępny na Twoim Macu. Sprawdź instalację Git i spróbuj ponownie."
                    : "Git is unavailable on your Mac right now. Check your Git installation and try again.",
                recovery: .retry
            )
        case .biometricsUnavailable:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Włącz Face ID lub Touch ID na tym urządzeniu, aby zatwierdzić projekt."
                    : "Enable Face ID or Touch ID on this device to confirm project setup.",
                recovery: .retry
            )
        case .biometricsFailed:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Weryfikacja biometryczna nie została ukończona. Spróbuj ponownie, gdy będziesz gotowy."
                    : "Biometric verification didn’t finish. Try again when ready.",
                recovery: .retry
            )
        case .unauthorized, .missingToken:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Sesja z tym Maciem wygasła. Sparuj urządzenie ponownie."
                    : "Your session with this Mac expired. Pair this device again.",
                recovery: .none
            )
        case .permissionsChanged:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Mac zaktualizował uprawnienia tego urządzenia."
                    : "Your Mac updated this device’s permissions.",
                recovery: .none
            )
        case .networkFailure:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Nie udało się połączyć z Maciem. Sprawdź połączenie i spróbuj ponownie."
                    : "Couldn’t reach your Mac. Check the connection and try again.",
                recovery: .retry
            )
        case .requestTimedOut, .httpError(408, _), .httpError(504, _):
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Upłynął czas oczekiwania na odpowiedź Maca. Spróbuj ponownie."
                    : "Your Mac took too long to respond. Try again.",
                recovery: .retry
            )
        case .nodeMismatch, .redirectBlocked, .decodingFailed:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Mac zwrócił nieoczekiwaną odpowiedź. Odśwież i spróbuj ponownie."
                    : "Your Mac sent an unexpected response. Refresh and try again.",
                recovery: .retry
            )
        default:
            return ProjectSetupErrorPresentation(
                message: polish
                    ? "Nie udało się dokończyć konfiguracji projektu. Spróbuj ponownie."
                    : "Couldn’t complete project setup. Try again.",
                recovery: .retry
            )
        }
    }
}
