#if os(macOS)
import Darwin
import Foundation

/// A one-request directory selection. Never part of a saved draft or bookmark.
public struct ComputerFolder: Equatable, Sendable {
    public enum Access: String, Sendable { case read, edit }
    public let path: String
    public let device: dev_t
    public let inode: ino_t
    public var access: Access = .read

    public init(directory: URL) throws {
        guard directory.isFileURL,
              let resolved = directory.withUnsafeFileSystemRepresentation({ realpath($0, nil) }) else {
            throw CocoaError(.fileReadNoSuchFile)
        }
        defer { free(resolved) }
        var info = stat()
        guard let path = String(validatingCString: resolved), path.hasPrefix("/"), path != "/",
              !path.lowercased().split(separator: "/").contains(where: {
                  $0.hasPrefix(".") || ["library", "keychains", "system", "node_modules", "deriveddata"].contains($0)
              }),
              lstat(resolved, &info) == 0, info.st_mode & S_IFMT == S_IFDIR else {
            throw CocoaError(.fileReadUnsupportedScheme)
        }
        self.path = path
        device = info.st_dev
        inode = info.st_ino
    }

    public var stillMatches: Bool {
        guard let current = try? Self(directory: URL(fileURLWithPath: path, isDirectory: true)) else { return false }
        return current.path.utf8.elementsEqual(path.utf8) && current.device == device && current.inode == inode
    }
}
#endif
