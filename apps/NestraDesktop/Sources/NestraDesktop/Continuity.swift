import Foundation
import NestraCore

/// Full authorization and identity boundary for local drafts, offline snapshots, and visit markers.
/// Changing host, owner/device, scopes, permissions revision, credential generation, project UID,
/// or thread produces a distinct scope so data never crosses users, revoked sessions, or re-registered projects.
struct DraftScope: Codable, Hashable, Sendable {
    let origin: String
    let nodeId: String
    let owner: String
    let scopes: [String]
    let permissionsRevision: Int
    let credentialGeneration: Int
    let projectId: String
    let projectUid: String
    let threadId: String

    static func make(
        origin: String,
        nodeId: String,
        owner: String,
        scopes: [String],
        permissionsRevision: Int,
        credentialGeneration: Int,
        projectId: String?,
        projectUid: String?,
        threadId: String
    ) -> DraftScope? {
        let cleanOrigin = origin.trimmed
        let cleanNode = nodeId.trimmed
        let cleanOwner = owner.trimmed
        let cleanThread = threadId.trimmed
        guard !cleanOrigin.isEmpty, !cleanNode.isEmpty, !cleanOwner.isEmpty, !cleanThread.isEmpty else {
            return nil
        }
        let cleanProjectId = projectId?.trimmed ?? ""
        let cleanProjectUid = projectUid?.trimmed ?? ""
        // Fail closed: a project-scoped thread without a verified project UID cannot persist or load drafts.
        if !cleanProjectId.isEmpty && cleanProjectUid.isEmpty {
            return nil
        }
        return DraftScope(
            origin: cleanOrigin,
            nodeId: cleanNode,
            owner: cleanOwner,
            scopes: Array(Set(scopes.map(\.trimmed).filter { !$0.isEmpty })).sorted(),
            permissionsRevision: max(0, permissionsRevision),
            credentialGeneration: max(0, credentialGeneration),
            projectId: cleanProjectId,
            projectUid: cleanProjectUid,
            threadId: cleanThread
        )
    }

    var hostKey: String {
        Self.hostKey(origin: origin, nodeId: nodeId)
    }

    var ownerKey: String {
        Self.ownerKey(
            origin: origin,
            nodeId: nodeId,
            owner: owner,
            scopes: scopes,
            permissionsRevision: permissionsRevision,
            credentialGeneration: credentialGeneration
        )
    }

    var storageKey: String {
        [
            origin,
            nodeId,
            owner,
            scopes.joined(separator: ","),
            String(permissionsRevision),
            String(credentialGeneration),
            projectId,
            projectUid,
            threadId,
        ].joined(separator: "\u{0}").digest
    }

    static func hostKey(origin: String, nodeId: String) -> String {
        [origin.trimmed, nodeId.trimmed].joined(separator: "\u{0}").digest
    }

    static func ownerKey(
        origin: String,
        nodeId: String,
        owner: String,
        scopes: [String],
        permissionsRevision: Int,
        credentialGeneration: Int
    ) -> String {
        let normalizedScopes = Array(Set(scopes.map(\.trimmed).filter { !$0.isEmpty })).sorted()
        return [
            origin.trimmed,
            nodeId.trimmed,
            owner.trimmed,
            normalizedScopes.joined(separator: ","),
            String(max(0, permissionsRevision)),
            String(max(0, credentialGeneration)),
        ].joined(separator: "\u{0}").digest
    }
}

struct PersistedDraft: Codable, Equatable, Sendable {
    let scope: DraftScope
    let composition: Composition
    let updatedAt: Date
}

struct OfflineHostSnapshot: Codable, Equatable, Sendable {
    let origin: String
    let nodeId: String
    let displayName: String
    let owner: String
    let scopes: [String]
    let permissionsRevision: Int
    let credentialGeneration: Int
    let savedAt: Date
    let projects: [RegisteredProject]
    let threads: [ChatThread]
    let runs: [RunSummary]
    let activeThreadId: String?
    let messagesByThread: [String: [ChatMessage]]

    var hostKey: String { DraftScope.hostKey(origin: origin, nodeId: nodeId) }
    var ownerKey: String {
        DraftScope.ownerKey(
            origin: origin,
            nodeId: nodeId,
            owner: owner,
            scopes: scopes,
            permissionsRevision: permissionsRevision,
            credentialGeneration: credentialGeneration
        )
    }
}

struct VisitMarker: Codable, Equatable, Sendable {
    let scope: DraftScope
    let lastMessageId: String?
    let lastMessageCount: Int
    let threadUpdatedAt: String
    let runStatuses: [String: String]
    let jobStages: [String: String]
    let visitedAt: Date
}

struct VisitChange: Equatable, Sendable {
    let previousVisitAt: Date
    let newMessageCount: Int
    let newAssistantCount: Int
    let firstNewMessageId: String?
    let completedRuns: [RunSummary]
    let attentionRuns: [RunSummary]
    let updatedJobs: [WorkspaceJob]
    let restoredDraft: Bool

    var isEmpty: Bool {
        newMessageCount == 0 && completedRuns.isEmpty && attentionRuns.isEmpty && updatedJobs.isEmpty && !restoredDraft
    }

    var summaryItems: [String] {
        var items: [String] = []
        if newAssistantCount > 0 {
            items.append(newAssistantCount == 1 ? "1 new reply" : "\(newAssistantCount) new replies")
        } else if newMessageCount > 0 {
            items.append(newMessageCount == 1 ? "1 new message" : "\(newMessageCount) new messages")
        }
        if completedRuns.count == 1, let run = completedRuns.first {
            items.append("Completed: \(run.goal)")
        } else if completedRuns.count > 1 {
            items.append("\(completedRuns.count) tasks completed")
        }
        if attentionRuns.count == 1, let run = attentionRuns.first {
            let prefix = run.openQuestion != nil ? "Question waiting" : "Needs attention"
            items.append("\(prefix): \(run.goal)")
        } else if attentionRuns.count > 1 {
            items.append("\(attentionRuns.count) tasks need attention")
        }
        if updatedJobs.count == 1, let job = updatedJobs.first {
            items.append(job.stageTitle)
        } else if updatedJobs.count > 1 {
            items.append("\(updatedJobs.count) plans updated")
        }
        if restoredDraft {
            items.append("Unsent draft restored")
        }
        return items
    }

    static func compute(
        previous: VisitMarker?,
        messages: [ChatMessage],
        linkedRuns: [RunSummary],
        jobs: [WorkspaceJob],
        restoredDraft: Bool
    ) -> VisitChange? {
        guard let previous else {
            guard restoredDraft else { return nil }
            return VisitChange(
                previousVisitAt: Date(),
                newMessageCount: 0,
                newAssistantCount: 0,
                firstNewMessageId: nil,
                completedRuns: [],
                attentionRuns: [],
                updatedJobs: [],
                restoredDraft: true
            )
        }

        let newMessages: [ChatMessage]
        if let lastId = previous.lastMessageId,
           let idx = messages.lastIndex(where: { $0.id == lastId }) {
            let nextIndex = messages.index(after: idx)
            newMessages = nextIndex < messages.endIndex ? Array(messages[nextIndex...]) : []
        } else if previous.lastMessageId == nil {
            newMessages = messages
        } else if messages.count > previous.lastMessageCount {
            newMessages = Array(messages.suffix(messages.count - previous.lastMessageCount))
        } else {
            newMessages = []
        }

        let completedStatuses: Set<String> = ["COMPLETED", "DONE", "VERIFIED"]
        let attentionStatuses: Set<String> = ["WAITING_FOR_OWNER", "BLOCKED", "STALLED"]
        var completedRuns: [RunSummary] = []
        var attentionRuns: [RunSummary] = []
        for run in linkedRuns {
            let current = run.status.uppercased()
            let prior = previous.runStatuses[run.runKey]?.uppercased()
            if completedStatuses.contains(current) && prior != current {
                completedRuns.append(run)
            } else if (run.openQuestion != nil || attentionStatuses.contains(current)) && prior != current {
                attentionRuns.append(run)
            }
        }

        let updatedJobs = jobs.filter { job in
            let prior = previous.jobStages[job.id]
            return prior != job.stage && ["draft", "reviewed", "approved", "failed"].contains(job.stage)
        }

        let change = VisitChange(
            previousVisitAt: previous.visitedAt,
            newMessageCount: newMessages.count,
            newAssistantCount: newMessages.filter { $0.role == .assistant }.count,
            firstNewMessageId: newMessages.first?.id,
            completedRuns: completedRuns,
            attentionRuns: attentionRuns,
            updatedJobs: updatedJobs,
            restoredDraft: restoredDraft
        )
        return change.isEmpty ? nil : change
    }
}

/// Persisted strictly as digests and opaque identifiers so raw message text never touches UserDefaults.
struct UnconfirmedSubmission: Codable, Equatable, Sendable {
    let clientTurnId: String
    let kind: String
    let messageDigest: String
    let draftDigest: String?
    let priorLastMessageId: String?
    let priorMessageCount: Int
    let createdAt: Date
    var folderDigest: String? = nil

    func matches(_ draft: Composition, folder: ComputerFolder?, selection: MacSelection? = nil) -> Bool {
        draftDigest == draft.digest && (kind == "control") == (selection != nil)
            && folderDigest == (selection?.fingerprint ?? folder?.fingerprint)
    }
}

/// Private file-backed continuity store (`0o700` directories, `0o600` files, symlink-checked).
/// Keeps drafts, offline snapshots, and visit checkpoints out of UserDefaults and strictly scoped.
final class ContinuityStore: @unchecked Sendable {
    let root: URL
    private let lock = NSLock()
    private let encoder: JSONEncoder
    private let decoder: JSONDecoder

    init(directory: URL) {
        self.root = directory.standardizedFileURL
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .iso8601
        self.encoder = enc
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .iso8601
        self.decoder = dec
    }

    static func defaultDirectory(for defaults: UserDefaults) -> URL {
        let fm = FileManager.default
        if defaults === UserDefaults.standard {
            let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
            return base.appendingPathComponent("dev.nestra.desktop/continuity", isDirectory: true)
        }
        let key = "continuity.test.dir"
        let folder = defaults.string(forKey: key) ?? {
            let id = "nestra-desktop-" + UUID().uuidString.lowercased()
            defaults.set(id, forKey: key)
            return id
        }()
        return fm.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent(folder, isDirectory: true)
    }

    // MARK: - Drafts

    func saveDraft(_ composition: Composition, for scope: DraftScope) {
        lock.lock()
        defer { lock.unlock() }
        let file = draftURL(for: scope)
        if composition.isEmpty {
            try? FileManager.default.removeItem(at: file)
            return
        }
        let record = PersistedDraft(scope: scope, composition: composition, updatedAt: Date())
        writeProtected(record, to: file)
    }

    func loadDraft(for scope: DraftScope) -> Composition? {
        lock.lock()
        defer { lock.unlock() }
        guard let record: PersistedDraft = readProtected(PersistedDraft.self, from: draftURL(for: scope)),
              record.scope == scope,
              !record.composition.isEmpty else {
            return nil
        }
        return record.composition
    }

    func hasDraft(for scope: DraftScope) -> Bool {
        loadDraft(for: scope) != nil
    }

    func deleteDraft(for scope: DraftScope) {
        lock.lock()
        defer { lock.unlock() }
        try? FileManager.default.removeItem(at: draftURL(for: scope))
    }

    // MARK: - Offline Snapshots

    func saveSnapshot(_ snapshot: OfflineHostSnapshot) {
        lock.lock()
        defer { lock.unlock() }
        let boundedMessages = Dictionary(
            uniqueKeysWithValues: snapshot.messagesByThread.prefix(24).map { ($0.key, Array($0.value.suffix(80))) }
        )
        let bounded = OfflineHostSnapshot(
            origin: snapshot.origin,
            nodeId: snapshot.nodeId,
            displayName: snapshot.displayName,
            owner: snapshot.owner,
            scopes: Array(Set(snapshot.scopes)).sorted(),
            permissionsRevision: snapshot.permissionsRevision,
            credentialGeneration: snapshot.credentialGeneration,
            savedAt: snapshot.savedAt,
            projects: snapshot.projects,
            threads: snapshot.threads,
            runs: snapshot.runs,
            activeThreadId: snapshot.activeThreadId,
            messagesByThread: boundedMessages
        )
        writeProtected(bounded, to: snapshotURL(hostKey: bounded.hostKey, ownerKey: bounded.ownerKey))
    }

    func loadSnapshot(
        origin: String,
        nodeId: String,
        owner: String,
        scopes: [String],
        permissionsRevision: Int,
        credentialGeneration: Int
    ) -> OfflineHostSnapshot? {
        lock.lock()
        defer { lock.unlock() }
        let hostKey = DraftScope.hostKey(origin: origin, nodeId: nodeId)
        let ownerKey = DraftScope.ownerKey(
            origin: origin,
            nodeId: nodeId,
            owner: owner,
            scopes: scopes,
            permissionsRevision: permissionsRevision,
            credentialGeneration: credentialGeneration
        )
        guard let snapshot: OfflineHostSnapshot = readProtected(
            OfflineHostSnapshot.self,
            from: snapshotURL(hostKey: hostKey, ownerKey: ownerKey)
        ),
        snapshot.origin == origin.trimmed,
        snapshot.nodeId == nodeId.trimmed,
        snapshot.owner == owner.trimmed,
        snapshot.ownerKey == ownerKey else {
            return nil
        }
        return snapshot
    }

    /// Used only on cold offline relaunch for the local loopback Mac before `/api/v1/node` can supply `nodeId`.
    /// Strictly requires matching loopback `origin` and OS `owner` identity.
    func loadLatestLocalSnapshot(origin: String, owner: String) -> OfflineHostSnapshot? {
        lock.lock()
        defer { lock.unlock() }
        let dir = subdir("snapshots")
        guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
            return nil
        }
        let cleanOrigin = origin.trimmed
        let cleanOwner = owner.trimmed
        var newest: OfflineHostSnapshot?
        for file in files where file.pathExtension == "json" {
            guard let snap: OfflineHostSnapshot = readProtected(OfflineHostSnapshot.self, from: file),
                  snap.origin == cleanOrigin,
                  snap.owner == cleanOwner else { continue }
            if newest == nil || snap.savedAt > newest!.savedAt {
                newest = snap
            }
        }
        return newest
    }

    // MARK: - Visit Markers

    func saveVisit(_ marker: VisitMarker) {
        lock.lock()
        defer { lock.unlock() }
        writeProtected(marker, to: visitURL(for: marker.scope))
    }

    func loadVisit(for scope: DraftScope) -> VisitMarker? {
        lock.lock()
        defer { lock.unlock() }
        guard let marker: VisitMarker = readProtected(VisitMarker.self, from: visitURL(for: scope)),
              marker.scope == scope else {
            return nil
        }
        return marker
    }

    // MARK: - Isolation & Purge

    func purgeHost(origin: String, nodeId: String) {
        lock.lock()
        defer { lock.unlock() }
        let prefix = String(DraftScope.hostKey(origin: origin, nodeId: nodeId).prefix(16)) + "-"
        for folder in ["drafts", "snapshots", "visits"] {
            let dir = subdir(folder)
            guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
                continue
            }
            for file in files where file.lastPathComponent.hasPrefix(prefix) {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }

    func purgeStaleOwnerEntries(origin: String, nodeId: String, owner: String, keepingOwnerKey: String) {
        lock.lock()
        defer { lock.unlock() }
        let hostPrefix = String(DraftScope.hostKey(origin: origin, nodeId: nodeId).prefix(16)) + "-"
        let cleanOwner = owner.trimmed
        for folder in ["drafts", "snapshots", "visits"] {
            let dir = subdir(folder)
            guard let files = try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else {
                continue
            }
            for file in files where file.lastPathComponent.hasPrefix(hostPrefix) {
                switch folder {
                case "drafts":
                    if let record: PersistedDraft = readProtected(PersistedDraft.self, from: file),
                       record.scope.owner == cleanOwner, record.scope.ownerKey != keepingOwnerKey {
                        try? FileManager.default.removeItem(at: file)
                    }
                case "snapshots":
                    if let snap: OfflineHostSnapshot = readProtected(OfflineHostSnapshot.self, from: file),
                       snap.owner == cleanOwner, snap.ownerKey != keepingOwnerKey {
                        try? FileManager.default.removeItem(at: file)
                    }
                case "visits":
                    if let visit: VisitMarker = readProtected(VisitMarker.self, from: file),
                       visit.scope.owner == cleanOwner, visit.scope.ownerKey != keepingOwnerKey {
                        try? FileManager.default.removeItem(at: file)
                    }
                default: break
                }
            }
        }
    }

    // MARK: - Protected File Helpers

    private func subdir(_ name: String) -> URL {
        root.appendingPathComponent(name, isDirectory: true)
    }

    private func draftURL(for scope: DraftScope) -> URL {
        let prefix = String(scope.hostKey.prefix(16))
        return subdir("drafts").appendingPathComponent("\(prefix)-\(scope.storageKey).json", isDirectory: false)
    }

    private func snapshotURL(hostKey: String, ownerKey: String) -> URL {
        let prefix = String(hostKey.prefix(16))
        return subdir("snapshots").appendingPathComponent("\(prefix)-\(ownerKey).json", isDirectory: false)
    }

    private func visitURL(for scope: DraftScope) -> URL {
        let prefix = String(scope.hostKey.prefix(16))
        return subdir("visits").appendingPathComponent("\(prefix)-\(scope.storageKey).json", isDirectory: false)
    }

    private func ensurePrivateDirectory(_ dir: URL) -> Bool {
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: root.path)
            try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path)
            let resolvedRoot = root.resolvingSymlinksInPath().standardizedFileURL.path
            let resolvedDir = dir.resolvingSymlinksInPath().standardizedFileURL.path
            return resolvedDir == resolvedRoot || resolvedDir.hasPrefix(resolvedRoot + "/")
        } catch {
            return false
        }
    }

    private func writeProtected<T: Encodable>(_ value: T, to file: URL) {
        let dir = file.deletingLastPathComponent()
        guard ensurePrivateDirectory(dir) else { return }
        if FileManager.default.fileExists(atPath: file.path),
           (try? file.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true {
            return
        }
        guard let data = try? encoder.encode(value) else { return }
        do {
            try data.write(to: file, options: [.atomic])
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        } catch {
            try? FileManager.default.removeItem(at: file)
        }
    }

    private func readProtected<T: Decodable>(_ type: T.Type, from file: URL) -> T? {
        guard FileManager.default.fileExists(atPath: file.path),
              (try? file.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == false,
              let data = try? Data(contentsOf: file) else {
            return nil
        }
        return try? decoder.decode(type, from: data)
    }
}
