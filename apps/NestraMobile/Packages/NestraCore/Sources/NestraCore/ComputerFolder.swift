#if os(macOS)
import Darwin
import Foundation

/// An in-memory directory selection. Never part of a saved draft or bookmark.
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

public struct ComputerApp: Equatable, Sendable {
    public let pid: Int32
    public let bundle: String
    public let name: String

    public init(pid: Int32, bundle: String, name: String) {
        self.pid = pid
        self.bundle = bundle
        self.name = name
    }
}

public enum ComputerControl: Sendable {
    case status
    case decide(id: String, allow: Bool)
    case undo
}

public struct ComputerStatus: Decodable, Sendable {
    public struct Pending: Decodable, Equatable, Sendable {
        public let id: String
        public let title: String
        public let detail: String
        public let expiresIn: Int

        enum CodingKeys: String, CodingKey {
            case id, title, detail
            case expiresIn = "expires_in"
        }
    }

    public let pending: Pending?
    public let undo: Bool
}
#endif
