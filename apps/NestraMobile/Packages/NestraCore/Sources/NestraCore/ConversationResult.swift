import Foundation

/// A finished run is not proof of an installable product or a deployment.
public struct ConversationResult: Equatable, Sendable {
    public enum Kind: Sendable { case preview, changes, report, unavailable }
    public let images: [String]
    public let kind: Kind
    public let fileCount: Int?
    public let limited: Bool
    public let dirty: Bool

    public init(images: [String], changes: RunChanges?, canReadCode: Bool) {
        var seen = Set<String>()
        self.images = images.filter {
            $0.lowercased().hasSuffix(".png") && !$0.contains("/") && !$0.contains("\\") && seen.insert($0).inserted
        }
        let visible = canReadCode && changes?.available == true ? changes : nil
        fileCount = visible?.files.count
        limited = visible?.diffTruncated == true
        dirty = visible?.dirtyFiles.isEmpty == false
        if !self.images.isEmpty { kind = .preview }
        else if let visible {
            kind = visible.files.isEmpty && visible.diffPreview.isEmpty && !dirty ? .report : .changes
        } else { kind = .unavailable }
    }
}
