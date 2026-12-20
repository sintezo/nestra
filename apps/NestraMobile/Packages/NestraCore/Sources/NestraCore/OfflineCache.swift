import Foundation

/// Protected read-only summary cache (zero tokens, zero secrets, explicit timestamps).
/// Uses `.completeFileProtection` on iOS and `0o600` POSIX permissions on macOS.
public actor OfflineSummaryCache {
    private let directory: URL
    private let encoder: JSONEncoder
    private let decoder: JSONDecoder
    private var lastSavedGeneration: [String: Int] = [:]
    private var memoryCache: [String: CachedNodeSnapshot] = [:]
    private var diskPersistedContent: [String: (runs: [RunSummary], inbox: [InboxItem], projects: [RegisteredProject], savedAt: Date)] = [:]

    public init(directory: URL? = nil) {
        if let directory {
            self.directory = directory
        } else {
            let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            self.directory = base.appendingPathComponent("dev.nestra.mobile.snapshots", isDirectory: true)
        }
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        self.encoder = enc
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .iso8601
        self.decoder = dec
    }

    public func save(_ snapshot: CachedNodeSnapshot, generation: Int? = nil) throws {
        if let generation, let last = lastSavedGeneration[snapshot.nodeId], generation < last {
            return
        }
        let file = fileURL(for: snapshot.nodeId)
        func remember() {
            memoryCache[snapshot.nodeId] = snapshot
            if let generation { lastSavedGeneration[snapshot.nodeId] = generation }
        }
        if let previous = diskPersistedContent[snapshot.nodeId],
           previous.runs == snapshot.runs,
           previous.inbox == snapshot.inbox,
           previous.projects == snapshot.projects,
           abs(snapshot.updatedAt.timeIntervalSince(previous.savedAt)) < 60,
           FileManager.default.fileExists(atPath: file.path) {
            remember()
            return
        }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let data = try encoder.encode(snapshot)
        #if os(iOS)
        try data.write(to: file, options: [.atomic, .completeFileProtection])
        #else
        try data.write(to: file, options: [.atomic])
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        #endif
        diskPersistedContent[snapshot.nodeId] = (snapshot.runs, snapshot.inbox, snapshot.projects, snapshot.updatedAt)
        remember()
    }

    public func load(nodeId: String) -> CachedNodeSnapshot? {
        if let cached = memoryCache[nodeId] {
            return cached
        }
        let file = fileURL(for: nodeId)
        guard let data = try? Data(contentsOf: file),
              let decoded = try? decoder.decode(CachedNodeSnapshot.self, from: data) else {
            return nil
        }
        memoryCache[nodeId] = decoded
        diskPersistedContent[nodeId] = (decoded.runs, decoded.inbox, decoded.projects, decoded.updatedAt)
        return decoded
    }

    /// Keep unrelated summaries and their original freshness date. Older polls cannot undo the eviction.
    func removeRun(nodeId: String, runKey: String, generation: Int) {
        guard generation >= lastSavedGeneration[nodeId, default: 0] else { return }
        lastSavedGeneration[nodeId] = generation
        let file = fileURL(for: nodeId)
        guard let old = load(nodeId: nodeId), old.nodeId == nodeId else {
            memoryCache.removeValue(forKey: nodeId)
            diskPersistedContent.removeValue(forKey: nodeId)
            try? FileManager.default.removeItem(at: file)
            return
        }
        let filtered = CachedNodeSnapshot(
            nodeId: nodeId, updatedAt: old.updatedAt,
            runs: old.runs.filter { $0.runKey != runKey },
            inbox: old.inbox.filter { $0.runKey != runKey },
            projects: old.projects
        )
        diskPersistedContent.removeValue(forKey: nodeId)
        do {
            try save(filtered, generation: generation)
        } catch {
            memoryCache.removeValue(forKey: nodeId)
            diskPersistedContent.removeValue(forKey: nodeId)
            try? FileManager.default.removeItem(at: file)
        }
    }

    public func clear(nodeId: String, generation: Int? = nil) {
        if let generation, generation < lastSavedGeneration[nodeId, default: 0] { return }
        lastSavedGeneration[nodeId] = generation
        memoryCache.removeValue(forKey: nodeId)
        diskPersistedContent.removeValue(forKey: nodeId)
        try? FileManager.default.removeItem(at: fileURL(for: nodeId))
    }

    private func fileURL(for nodeId: String) -> URL {
        let safe = nodeId.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return directory.appendingPathComponent("\(safe).json", isDirectory: false)
    }
}

/// Zero-content local notification planner deduplicated strictly by `(node_id, notification_id)`.
public struct ZeroContentNotificationPayload: Equatable, Sendable {
    public let identifier: String
    public let title: String
    public let body: String
    public let opaqueNotificationId: String

    public init(nodeId: String, notificationId: String) {
        self.identifier = "\(nodeId)::\(notificationId)"
        self.title = "Nestra"
        self.body = "Nestra czeka na decyzję"
        self.opaqueNotificationId = notificationId
    }
}

public actor NotificationDeduplicator {
    private var seenKeys: Set<String> = []
    private let maxEntries: Int

    public init(maxEntries: Int = 256) {
        self.maxEntries = max(16, maxEntries)
    }

    /// Returns a neutral zero-content payload ONLY if `(nodeId, notificationId)` has not been emitted yet.
    public func nextPayloadIfNew(nodeId: String, notificationId: String) -> ZeroContentNotificationPayload? {
        let key = "\(nodeId)::\(notificationId)"
        if seenKeys.contains(key) {
            return nil
        }
        if seenKeys.count >= maxEntries {
            seenKeys.removeAll(keepingCapacity: true)
        }
        seenKeys.insert(key)
        return ZeroContentNotificationPayload(nodeId: nodeId, notificationId: notificationId)
    }
}
