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

public struct SharedFolderBrowseBreadcrumb: Equatable, Hashable, Identifiable, Sendable {
    public var id: String { location }
    public let title: String
    public let location: String

    public init(title: String, location: String) {
        self.title = title
        self.location = location
    }
}

public struct SharedFolderBrowseShareStatus: Equatable, Sendable {
    public let canShare: Bool
    public let showsDisabledButton: Bool
    public let buttonTitle: String
    public let message: String
    public let tone: SharedFoldersTone

    public init(
        canShare: Bool,
        showsDisabledButton: Bool,
        buttonTitle: String,
        message: String,
        tone: SharedFoldersTone
    ) {
        self.canShare = canShare
        self.showsDisabledButton = showsDisabledButton
        self.buttonTitle = buttonTitle
        self.message = message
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
            for token in ["udostepni", "katalog", "foldery", "folderu", "folderow", "przestan", "dodaj", "pokaz", "przegladaj", "macu"]
                where content.contains(token) {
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

    public static func browseUnsupportedMessage(polish: Bool) -> String {
        polish
            ? "Zaktualizuj Nestrę na Macu, aby przeglądać foldery z telefonu. Nadal możesz wybrać propozycję lub wpisać ścieżkę ręcznie."
            : "Update Nestra on your Mac to browse folders from your phone. You can still choose a suggestion or enter a path manually."
    }

    public static func browseDisabledByPolicyMessage(polish: Bool) -> String {
        polish
            ? "Ten Mac pozwala udostępniać wyłącznie katalogi z listy propozycji. Przeglądanie pozostałych folderów jest wyłączone."
            : "This Mac only allows sharing folders from the suggestions list above. Remote folder browsing is disabled."
    }

    public static func browseNavigationTitle(for location: String, polish: Bool) -> String {
        switch location {
        case "":
            return polish ? "Foldery na Macu" : "Mac Folders"
        case "~":
            return polish ? "Katalog domowy" : "Home"
        case "/Volumes":
            return polish ? "Dyski" : "Drives"
        default:
            if let last = location.split(separator: "/").last, !last.isEmpty {
                return String(last)
            }
            return polish ? "Foldery na Macu" : "Mac Folders"
        }
    }

    public static func browseEntryTitle(_ entry: SharedFolderBrowseEntry, polish: Bool) -> String {
        switch entry.location {
        case "~":
            return polish ? "Katalog domowy" : "Home"
        case "/Volumes":
            return polish ? "Dyski" : "Drives"
        default:
            return entry.name
        }
    }

    public static func browseEntrySubtitle(_ entry: SharedFolderBrowseEntry) -> String? {
        switch entry.location {
        case "~", "/Volumes":
            return entry.location
        default:
            return nil
        }
    }

    public static func browseEntrySymbol(_ entry: SharedFolderBrowseEntry) -> String {
        if entry.location == "~" { return "house.fill" }
        if entry.location == "/Volumes" { return "externaldrive.fill" }
        if isVolumeRoot(entry.location) { return "externaldrive" }
        return "folder.fill"
    }

    public static func isVolumeRoot(_ location: String) -> Bool {
        guard location.hasPrefix("/Volumes/") else { return false }
        let rest = location.dropFirst("/Volumes/".count)
        return !rest.isEmpty && !rest.contains("/")
    }

    public static func browseParentLocation(of location: String) -> String? {
        guard !location.isEmpty else { return nil }
        if location == "~" || location == "/Volumes" {
            return ""
        }
        guard let slash = location.lastIndex(of: "/") else { return "" }
        let prefix = String(location[..<slash])
        if prefix.isEmpty { return "" }
        return prefix
    }

    public static func browseBreadcrumbs(for location: String, polish: Bool) -> [SharedFolderBrowseBreadcrumb] {
        var result = [
            SharedFolderBrowseBreadcrumb(
                title: polish ? "Miejsca" : "Locations",
                location: ""
            )
        ]
        guard !location.isEmpty else { return result }

        if location == "~" || location.hasPrefix("~/") {
            result.append(SharedFolderBrowseBreadcrumb(
                title: polish ? "Katalog domowy" : "Home",
                location: "~"
            ))
            if location.hasPrefix("~/") {
                var running = "~"
                for segment in location.dropFirst(2).split(separator: "/") {
                    running += "/\(segment)"
                    result.append(SharedFolderBrowseBreadcrumb(title: String(segment), location: running))
                }
            }
        } else if location == "/Volumes" || location.hasPrefix("/Volumes/") {
            result.append(SharedFolderBrowseBreadcrumb(
                title: polish ? "Dyski" : "Drives",
                location: "/Volumes"
            ))
            if location.hasPrefix("/Volumes/") {
                var running = "/Volumes"
                for segment in location.dropFirst("/Volumes/".count).split(separator: "/") {
                    running += "/\(segment)"
                    result.append(SharedFolderBrowseBreadcrumb(title: String(segment), location: running))
                }
            }
        }
        return result
    }

    public static func browseShareStatus(
        for response: SharedFolderBrowseResponse,
        polish: Bool
    ) -> SharedFolderBrowseShareStatus {
        let buttonTitle = polish ? "Udostępnij ten katalog" : "Share This Folder"
        if response.canShare {
            return SharedFolderBrowseShareStatus(
                canShare: true,
                showsDisabledButton: false,
                buttonTitle: buttonTitle,
                message: polish
                    ? "Podfoldery tego katalogu pojawią się na liście przy dodawaniu projektów."
                    : "Subfolders inside this folder will appear when adding or creating projects.",
                tone: .info
            )
        }

        if let reason = response.reason?.lowercased() {
            switch reason {
            case "already_shared":
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Ten katalog jest już udostępniony na tym Macu."
                        : "This folder is already shared on this Mac.",
                    tone: .ready
                )
            case "folder_conflict":
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Ten katalog koliduje z innym udostępnionym katalogiem na tym Macu (ta sama nazwa lub folder nadrzędny/podrzędny)."
                        : "This folder conflicts with another shared folder on this Mac (same name, parent, or subfolder).",
                    tone: .warning
                )
            case "too_many_folders":
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Osiągnięto limit udostępnionych katalogów na tym Macu. Przestań udostępniać jeden z nich, zanim dodasz kolejny."
                        : "You’ve reached the shared folder limit on this Mac. Stop sharing one before adding another.",
                    tone: .warning
                )
            case "restricted_folder":
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Mac chroni ten katalog i nie pozwala go udostępnić. Wybierz inny folder."
                        : "Your Mac protects this folder and won’t share it. Choose another folder.",
                    tone: .warning
                )
            case "unsafe_repository":
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Ten katalog jest repozytorium Git lub jest zablokowany ze względów bezpieczeństwa."
                        : "This folder is a Git repository or blocked for safety.",
                    tone: .warning
                )
            default:
                return SharedFolderBrowseShareStatus(
                    canShare: false,
                    showsDisabledButton: true,
                    buttonTitle: buttonTitle,
                    message: polish
                        ? "Tego katalogu nie można teraz udostępnić."
                        : "This folder can’t be shared right now.",
                    tone: .warning
                )
            }
        }

        let guidance: String
        switch response.location {
        case "":
            guidance = polish
                ? "Wybierz Katalog domowy lub Dyski, aby wskazać folder do udostępnienia."
                : "Choose Home or Drives to navigate to a folder you want to share."
        case "~":
            guidance = polish
                ? "Otwórz podfolder w katalogu domowym, który chcesz udostępnić."
                : "Open a subfolder inside Home to share it."
        case "/Volumes":
            guidance = polish
                ? "Wybierz podłączony dysk, a następnie podfolder do udostępnienia."
                : "Choose a mounted drive, then open a subfolder to share it."
        default:
            if isVolumeRoot(response.location) {
                guidance = polish
                    ? "Otwórz podfolder na tym dysku, który chcesz udostępnić."
                    : "Open a subfolder on this drive to share it."
            } else {
                guidance = polish
                    ? "Otwórz podfolder, aby móc go udostępnić."
                    : "Open a subfolder to share it."
            }
        }
        return SharedFolderBrowseShareStatus(
            canShare: false,
            showsDisabledButton: false,
            buttonTitle: buttonTitle,
            message: guidance,
            tone: .info
        )
    }

    public static func browseEmptyMessage(for location: String, polish: Bool) -> String {
        switch location {
        case "":
            return polish
                ? "Brak dostępnych lokalizacji do przeglądania na tym Macu."
                : "No browsable locations are available on this Mac."
        case "/Volumes":
            return polish
                ? "Nie znaleziono podłączonych dysków zewnętrznych."
                : "No mounted external drives were found."
        default:
            return polish
                ? "Ten katalog nie zawiera podfolderów."
                : "This folder has no subfolders."
        }
    }

    public static func browseErrorPresentation(_ error: Error, polish: Bool) -> SharedFoldersErrorPresentation? {
        if let nestraError = error as? NestraError,
           case .httpError(404, let code) = nestraError,
           code.lowercased() != "folder_not_found" {
            return SharedFoldersErrorPresentation(
                message: browseUnsupportedMessage(polish: polish),
                recovery: .updateMac
            )
        }
        return errorPresentation(error, polish: polish)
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
        case .browse:
            return polish ? "Przeglądaj foldery na Macu" : "Browse Mac folders"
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
                ? "Przeglądaj foldery na Macu, wybierz propozycję albo wpisz ścieżkę istniejącego folderu."
                : "Browse folders on your Mac, choose a suggestion, or enter the path to an existing folder."
        case .remove:
            return polish
                ? "Wybierz udostępniony katalog poniżej, aby przestać go udostępniać."
                : "Choose an active shared folder below to stop sharing it."
        case .list, .browse:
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
