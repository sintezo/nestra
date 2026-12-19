import Foundation

public enum SharedFoldersTone: Equatable, Sendable {
    case ready
    case info
    case warning
}

public enum SharedFoldersErrorRecovery: Equatable, Sendable {
    case retry
    case refreshPreview
    case editInput
    case updateMac
    case none
}

public struct SharedFoldersErrorPresentation: Equatable, Sendable {
    public let message: String
    public let recovery: SharedFoldersErrorRecovery

    public init(message: String, recovery: SharedFoldersErrorRecovery) {
        self.message = message
        self.recovery = recovery
    }
}

public struct SharedFoldersPreviewPresentation: Equatable, Sendable {
    public let badgeTitle: String
    public let summary: String
    public let globalNote: String
    public let impactNote: String
    public let lastShareWarningTitle: String?
    public let lastShareWarningBody: String?
    public let unavailableWarningTitle: String?
    public let unavailableWarningBody: String?
    public let confirmButtonTitle: String
    public let tone: SharedFoldersTone

    public init(
        badgeTitle: String,
        summary: String,
        globalNote: String,
        impactNote: String,
        lastShareWarningTitle: String? = nil,
        lastShareWarningBody: String? = nil,
        unavailableWarningTitle: String? = nil,
        unavailableWarningBody: String? = nil,
        confirmButtonTitle: String,
        tone: SharedFoldersTone
    ) {
        self.badgeTitle = badgeTitle
        self.summary = summary
        self.globalNote = globalNote
        self.impactNote = impactNote
        self.lastShareWarningTitle = lastShareWarningTitle
        self.lastShareWarningBody = lastShareWarningBody
        self.unavailableWarningTitle = unavailableWarningTitle
        self.unavailableWarningBody = unavailableWarningBody
        self.confirmButtonTitle = confirmButtonTitle
        self.tone = tone
    }
}

public enum SharedFoldersPresentation {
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
            for token in ["udostepni", "katalog", "folder", "przestan", "dodaj"] where content.contains(token) {
                return true
            }
        }
        return preferredLanguages.first?.lowercased().hasPrefix("pl") == true
    }

    public static func overviewSubtitle(polish: Bool) -> String {
        polish
            ? "Wybierz, gdzie można tworzyć i dodawać projekty. Lista jest wspólna dla urządzeń z uprawnieniami właściciela na tym Macu. Wyłączenie udostępniania zachowuje pliki i projekty."
            : "Choose where to add or create projects. All devices with owner access to this Mac share this list. Stopping sharing keeps your files and existing projects intact."
    }

    public static func unsupportedHostMessage(polish: Bool) -> String {
        polish
            ? "Zaktualizuj Nestrę na Macu, aby zarządzać udostępnionymi katalogami z telefonu."
            : "Update Nestra on your Mac to manage shared folders from your phone."
    }

    public static func previewPresentation(
        for preview: SharedFolderPreview,
        polish: Bool
    ) -> SharedFoldersPreviewPresentation {
        let globalNote = polish
            ? "Zmiana obejmie wszystkie urządzenia z uprawnieniami właściciela na tym Macu."
            : "This change applies to all devices with owner access to this Mac."

        let unavailableTitle = !preview.available
            ? (polish ? "Katalog jest obecnie niedostępny na Macu" : "Folder is currently unavailable on your Mac")
            : nil
        let unavailableBody = !preview.available
            ? (polish
                ? "Ten katalog nie jest teraz dostępny na dysku Maca (na przykład odłączony dysk zewnętrzny)."
                : "This folder isn’t currently reachable on your Mac (for example, an unmounted drive).")
            : nil

        switch preview.action {
        case .add:
            return SharedFoldersPreviewPresentation(
                badgeTitle: polish ? "Udostępnij katalog" : "Share folder",
                summary: polish
                    ? "Ten katalog pojawi się na liście przy dodawaniu projektu."
                    : "This folder will appear in the project picker.",
                globalNote: globalNote,
                impactNote: polish
                    ? "Jako projekty można otwierać lub tworzyć wyłącznie podfoldery wewnątrz tego katalogu."
                    : "Only subfolders inside this folder can be opened or created as projects.",
                unavailableWarningTitle: unavailableTitle,
                unavailableWarningBody: unavailableBody,
                confirmButtonTitle: polish ? "Udostępnij katalog • Face ID" : "Share Folder with Face ID",
                tone: preview.available ? .info : .warning
            )
        case .remove:
            let lastTitle = preview.removesLastFolder
                ? (polish ? "To ostatni udostępniony katalog" : "This is your last shared folder")
                : nil
            let lastBody = preview.removesLastFolder
                ? (polish
                    ? "Aby znów dodawać projekty z telefonu, trzeba będzie udostępnić co najmniej jeden katalog."
                    : "You’ll need to share a folder again before you can add or create projects from your phone.")
                : nil

            return SharedFoldersPreviewPresentation(
                badgeTitle: polish ? "Przestań udostępniać" : "Stop sharing",
                summary: polish
                    ? "Ten katalog zniknie z listy przy dodawaniu projektu."
                    : "This folder will no longer appear when browsing or creating new projects.",
                globalNote: globalNote,
                impactNote: polish
                    ? "Pliki na Macu pozostaną bez zmian. Nadal masz dostęp do wcześniej dodanych projektów."
                    : "No files on your Mac will be deleted, and existing registered projects will stay connected.",
                lastShareWarningTitle: lastTitle,
                lastShareWarningBody: lastBody,
                unavailableWarningTitle: unavailableTitle,
                unavailableWarningBody: unavailableBody,
                confirmButtonTitle: polish ? "Wyłącz udostępnianie • Face ID" : "Stop Sharing with Face ID",
                tone: .warning
            )
        }
    }

    public static func appliedNotice(for preview: SharedFolderPreview, polish: Bool) -> String {
        switch preview.action {
        case .add:
            return polish
                ? "Udostępniono katalog „\(preview.name)”. Jego podfoldery są już widoczne przy dodawaniu projektu."
                : "Shared “\(preview.name)”. Its subfolders are now available when adding a project."
        case .remove:
            return polish
                ? "Przestano udostępniać katalog „\(preview.name)”. Pliki i istniejące projekty na Macu pozostały nietknięte."
                : "Stopped sharing “\(preview.name)”. Your files and existing projects on your Mac weren’t touched."
        }
    }

    public static func reopenButtonTitle(for instruction: SharedFoldersInstruction, polish: Bool) -> String {
        switch instruction.action {
        case .list:
            return polish ? "Otwórz udostępnione katalogi" : "Open shared folders"
        case .add:
            if !instruction.target.isEmpty {
                return polish
                    ? "Sprawdź udostępnienie „\(instruction.target)”"
                    : "Review sharing “\(instruction.target)”"
            }
            return polish ? "Dodaj udostępniony katalog" : "Share a Mac folder"
        case .remove:
            if !instruction.target.isEmpty {
                return polish
                    ? "Przestań udostępniać „\(instruction.target)”…"
                    : "Stop sharing “\(instruction.target)”…"
            }
            return polish ? "Zarządzaj udostępnionymi katalogami" : "Manage shared folders"
        }
    }

    public static func missingTargetPrompt(for instruction: SharedFoldersInstruction, polish: Bool) -> String? {
        guard instruction.previewAction != nil, instruction.target.isEmpty else { return nil }
        switch instruction.action {
        case .add:
            return polish
                ? "Wybierz proponowany katalog poniżej albo wpisz ścieżkę istniejącego folderu na Macu."
                : "Choose a suggested folder below or enter the path to an existing folder on your Mac."
        case .remove:
            return polish
                ? "Wybierz udostępniony katalog poniżej, aby przestać go udostępniać."
                : "Choose an active shared folder below to stop sharing it."
        case .list:
            return nil
        }
    }

    public static func errorPresentation(_ error: Error, polish: Bool) -> SharedFoldersErrorPresentation? {
        if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
            return nil
        }
        if (error as? URLError)?.code == .timedOut {
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Upłynął czas oczekiwania na odpowiedź Maca. Spróbuj ponownie."
                    : "Your Mac took too long to respond. Try again.",
                recovery: .retry
            )
        }
        guard let nestraError = error as? NestraError else {
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Nie udało się zaktualizować udostępnionych katalogów. Spróbuj ponownie."
                    : "Couldn’t update shared folders. Try again.",
                recovery: .retry
            )
        }

        switch nestraError {
        case .httpError(400, let code) where code.lowercased() == "invalid_folder":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Podaj istniejący folder w katalogu domowym (np. ~/Work) albo na dysku zewnętrznym (np. /Volumes/SSD/Work)."
                    : "Enter an existing folder in your home folder (for example ~/Work) or on an external drive (for example /Volumes/SSD/Work).",
                recovery: .editInput
            )
        case .httpError(400, _):
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Sprawdź podany katalog i spróbuj ponownie."
                    : "Check the folder you entered and try again.",
                recovery: .editInput
            )
        case .httpError(403, let code) where code.lowercased() == "restricted_folder",
             .forbidden(let code) where code.lowercased() == "restricted_folder":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Mac chroni ten katalog i nie pozwala go udostępnić. Wybierz dedykowany folder na projekty."
                    : "Your Mac protects this folder and won’t share it. Choose a dedicated folder for your projects.",
                recovery: .editInput
            )
        case .forbidden:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "To urządzenie nie ma pełnych uprawnień właściciela potrzebnych do zarządzania udostępnionymi katalogami na tym Macu."
                    : "This device doesn’t have the owner permissions required to manage shared folders on this Mac.",
                recovery: .none
            )
        case .httpError(404, let code) where code.lowercased() == "folder_not_found":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Nie znaleziono tego katalogu na Macu. Sprawdź nazwę lub ścieżkę i spróbuj ponownie."
                    : "That folder wasn’t found on your Mac. Check the name or path and try again.",
                recovery: .editInput
            )
        case .httpError(404, _):
            return SharedFoldersErrorPresentation(
                message: unsupportedHostMessage(polish: polish),
                recovery: .updateMac
            )
        case .httpError(409, let code) where code.lowercased() == "folder_unavailable":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Ten katalog jest teraz niedostępny na Macu. Sprawdź, czy dysk jest podłączony, i spróbuj ponownie."
                    : "This folder isn’t available on your Mac right now. Make sure the drive is connected and try again.",
                recovery: .retry
            )
        case .httpError(409, let code) where code.lowercased() == "unsafe_repository":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Mac zablokował ten katalog ze względów bezpieczeństwa. Wybierz inny folder."
                    : "Your Mac blocked this folder for safety. Choose another folder.",
                recovery: .editInput
            )
        case .httpError(409, let code) where code.lowercased() == "already_shared":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Ten katalog jest już udostępniony na tym Macu."
                    : "This folder is already shared on this Mac.",
                recovery: .retry
            )
        case .httpError(409, let code) where code.lowercased() == "not_shared":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Ten katalog nie jest obecnie na liście udostępnionych."
                    : "This folder isn’t currently shared.",
                recovery: .retry
            )
        case .httpError(409, let code) where code.lowercased() == "folder_conflict":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Katalog o tej samej nazwie jest już udostępniony z innej lokalizacji na tym Macu."
                    : "Another shared folder on this Mac already uses that name.",
                recovery: .editInput
            )
        case .httpError(409, let code) where code.lowercased() == "too_many_folders":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Osiągnięto limit udostępnionych katalogów na tym Macu. Przestań udostępniać jeden z nich, zanim dodasz kolejny."
                    : "You’ve reached the shared folder limit on this Mac. Stop sharing one before adding another.",
                recovery: .none
            )
        case .httpError(409, let code) where code.lowercased() == "stale_preview":
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Lista udostępnionych katalogów zmieniła się przed zatwierdzeniem. Odśwież podgląd, aby sprawdzić aktualny stan."
                    : "Your Mac’s shared folders changed before confirmation. Refresh the preview to check the latest state.",
                recovery: .refreshPreview
            )
        case .httpError(409, _):
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Stan katalogów na Macu się zmienił. Odśwież podgląd i spróbuj ponownie."
                    : "The folder state changed on your Mac. Refresh and try again.",
                recovery: .refreshPreview
            )
        case .biometricsUnavailable:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Włącz Face ID lub Touch ID na tym urządzeniu, aby zatwierdzić zmianę."
                    : "Enable Face ID or Touch ID on this device to confirm this change.",
                recovery: .retry
            )
        case .biometricsFailed:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Weryfikacja biometryczna nie została ukończona. Spróbuj ponownie, gdy będziesz gotowy."
                    : "Biometric verification didn’t finish. Try again when ready.",
                recovery: .retry
            )
        case .unauthorized, .missingToken:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Sesja z tym Maciem wygasła. Sparuj urządzenie ponownie."
                    : "Your session with this Mac expired. Pair this device again.",
                recovery: .none
            )
        case .permissionsChanged:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Mac zaktualizował uprawnienia tego urządzenia."
                    : "Your Mac updated this device’s permissions.",
                recovery: .none
            )
        case .networkFailure:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Nie udało się połączyć z Maciem. Sprawdź połączenie i spróbuj ponownie."
                    : "Couldn’t reach your Mac. Check the connection and try again.",
                recovery: .retry
            )
        case .requestTimedOut, .httpError(408, _), .httpError(504, _):
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Upłynął czas oczekiwania na odpowiedź Maca. Spróbuj ponownie."
                    : "Your Mac took too long to respond. Try again.",
                recovery: .retry
            )
        case .nodeMismatch, .redirectBlocked, .decodingFailed:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Mac zwrócił nieoczekiwaną odpowiedź. Odśwież i spróbuj ponownie."
                    : "Your Mac sent an unexpected response. Refresh and try again.",
                recovery: .retry
            )
        default:
            return SharedFoldersErrorPresentation(
                message: polish
                    ? "Nie udało się zaktualizować udostępnionych katalogów. Spróbuj ponownie."
                    : "Couldn’t update shared folders. Try again.",
                recovery: .retry
            )
        }
    }
}
