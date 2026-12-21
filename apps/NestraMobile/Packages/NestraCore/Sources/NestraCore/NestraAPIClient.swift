import Foundation

/// Per-node authenticated `/api/v1` client bound strictly to one approved origin and node_id.
public final class NestraAPIClient: Sendable {
    public let nodeId: String
    public let approvedOrigin: String
    private let recovery = HostReadRecovery()
    var recoveryGeneration: Int { recovery.generation }
    private let tokenStore: any SecretTokenStore
    let session: URLSession
    private let redirectDelegate: StrictRedirectDelegate
    let llmSession: URLSession
    private let llmRedirectDelegate: StrictRedirectDelegate
    private let decoder: JSONDecoder
    private let accessChanged: (@Sendable (NestraError) async -> Void)?

    public init(
        nodeId: String,
        origin: String,
        tokenStore: any SecretTokenStore,
        allowHTTPLoopback: Bool = true,
        accessChanged: (@Sendable (NestraError) async -> Void)? = nil
    ) throws {
        let norm = try OriginGuard.normalize(origin, allowHTTPLoopback: allowHTTPLoopback)
        self.nodeId = nodeId
        self.accessChanged = accessChanged
        self.approvedOrigin = norm
        self.tokenStore = tokenStore
        let (sess, del) = EphemeralSessionFactory.makeSession(approvedOrigin: norm)
        self.session = sess
        self.redirectDelegate = del
        (llmSession, llmRedirectDelegate) = EphemeralSessionFactory.makeSession(approvedOrigin: norm, timeoutSeconds: 90)
        self.decoder = JSONDecoder()
    }

    deinit {
        session.finishTasksAndInvalidate()
        llmSession.finishTasksAndInvalidate()
    }

    // MARK: - Unauthenticated Pairing Completion (single-use code in RAM only)

    public static func completePairing(
        payload: PairingPayload,
        deviceLabel: String,
        tokenStore: any SecretTokenStore,
        allowHTTPLoopback: Bool = true
    ) async throws -> PairedNodeConfig {
        if payload.isExpired {
            throw NestraError.expiredPairingCode
        }
        let origin = try OriginGuard.normalize(payload.origin, allowHTTPLoopback: allowHTTPLoopback)
        let (session, delegate) = EphemeralSessionFactory.makeSession(approvedOrigin: origin, timeoutSeconds: 15)
        defer { session.finishTasksAndInvalidate() }

        guard let url = URL(string: "\(origin)/api/v1/pair/complete") else {
            throw NestraError.invalidOrigin(origin)
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let body: [String: String] = [
            "code": payload.code,
            "label": deviceLabel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? payload.label : deviceLabel,
        ]
        req.httpBody = try JSONSerialization.data(withJSONObject: body)

        let (data, response) = try await perform(req, session: session, delegate: delegate)
        guard response.statusCode == 200 else {
            throw mapHTTPError(status: response.statusCode, data: data)
        }
        let decoded = try JSONDecoder().decode(PairCompleteResponse.self, from: data)
        guard decoded.ok, [decoded.token, decoded.deviceId, decoded.nodeId].allSatisfy({
            !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }) else {
            throw NestraError.decodingFailed("Incomplete pairing response")
        }
        if !payload.nodeId.isEmpty && decoded.nodeId != payload.nodeId {
            throw NestraError.nodeMismatch(expected: payload.nodeId, actual: decoded.nodeId)
        }
        try tokenStore.saveToken(decoded.token, for: decoded.nodeId)
        let hostDisplay = (decoded.hostname ?? "").isEmpty ? decoded.label : (decoded.hostname ?? decoded.label)
        return PairedNodeConfig(
            nodeId: decoded.nodeId,
            origin: origin,
            displayName: hostDisplay,
            deviceId: decoded.deviceId,
            scopes: decoded.scopes
        )
    }

    // MARK: - Authenticated Read Endpoints (`read` scope)

    public func fetchNodeInfo() async throws -> NodeInfo {
        let data = try await sendJSON(method: "GET", path: "/api/v1/node")
        let info = try decode(NodeInfo.self, from: data)
        if let id = info.nodeId { try assertNodeMatches(id) }
        return info
    }

    public func fetchHealth() async throws -> NodeHealth {
        let data = try await sendJSON(method: "GET", path: "/api/v1/health")
        let health = try decode(NodeHealth.self, from: data)
        try assertNodeMatches(health.nodeId)
        guard health.ok else { throw NestraError.decodingFailed("Mac reported unhealthy") }
        return health
    }

    public func fetchProjects() async throws -> [RegisteredProject] {
        struct Wrapper: Codable {
            let node_id: String
            let projects: [RegisteredProject]
        }
        let data = try await sendJSON(method: "GET", path: "/api/v1/projects")
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        return wrapped.projects
    }

    public func fetchRuns() async throws -> [RunSummary] {
        struct Wrapper: Codable {
            let node_id: String
            let runs: [RunSummary]
        }
        let data = try await sendJSON(method: "GET", path: "/api/v1/runs")
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        for run in wrapped.runs { try assertNodeMatches(run.nodeId ?? "") }
        return wrapped.runs
    }

    public func fetchRunDetail(runKey: String) async throws -> RunDetail {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "GET", path: "/api/v1/runs/\(safeKey)")
        let detail = try decode(RunDetail.self, from: data)
        try assertNodeMatches(detail.nodeId ?? "")
        try assertRunMatches(detail.runKey, expected: runKey)
        return detail
    }

    public func fetchClimbSnapshot(runKey: String) async throws -> ClimbSnapshot {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "GET", path: "/api/v1/runs/\(safeKey)/climb")
        let response = try decode(ClimbSnapshotResponse.self, from: data)
        try assertNodeMatches(response.nodeId)
        try assertRunMatches(response.runKey, expected: runKey)
        return response.climb
    }

    public func fetchInterventionPatterns(
        projectId: String? = nil, projectUid: String? = nil
    ) async throws -> InterventionPatternSummary {
        var path = "/api/v1/interventions/patterns"
        var query = URLComponents()
        var items: [URLQueryItem] = []
        if let projectId { items.append(URLQueryItem(name: "project_id", value: projectId)) }
        if let projectUid { items.append(URLQueryItem(name: "project_uid", value: projectUid)) }
        if !items.isEmpty {
            query.queryItems = items
            path += "?" + (query.percentEncodedQuery ?? "")
        }
        let data = try await sendJSON(method: "GET", path: path)
        let summary = try decode(InterventionPatternSummary.self, from: data)
        try assertNodeMatches(summary.nodeId)
        if let uid = summary.projectUid, let projectUid, uid != projectUid {
            throw NestraError.decodingFailed("Project registration changed.")
        }
        return summary
    }

    /// The separate path prevents older hosts from interpreting a single save as a bulk proposal.
    public func proposeInterventionIdea(projectId: String, projectUid: String, fingerprint: String) async throws -> Bool {
        struct Result: Decodable {
            let node_id: String
            let project_id: String
            let project_uid: String
            let created: Int
        }
        let body = try JSONSerialization.data(withJSONObject: [
            "project_id": projectId, "project_uid": projectUid, "fingerprint": fingerprint
        ])
        let data = try await sendJSON(method: "POST", path: "/api/v1/interventions/propose-one", body: body)
        let result = try decode(Result.self, from: data)
        try assertNodeMatches(result.node_id)
        guard result.project_id == projectId, result.project_uid == projectUid, (0...1).contains(result.created) else {
            throw NestraError.decodingFailed("Unexpected intervention result.")
        }
        return result.created == 1
    }

    public func fetchRunChanges(runKey: String) async throws -> RunChanges {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "GET", path: "/api/v1/runs/\(safeKey)/changes")
        return try decode(RunChanges.self, from: data)
    }

    /// Fetch Living Eyes PNG strictly verifying PNG magic bytes (`\x89PNG\r\n\x1a\n`).
    public func fetchEvidencePNG(runKey: String, filename: String) async throws -> Data {
        let safeKey = try encodePathSegment(runKey)
        let safeFile = try encodePathSegment(filename)
        let data = try await sendRaw(method: "GET", path: "/api/v1/runs/\(safeKey)/evidence/\(safeFile)", accept: "image/png")
        let pngMagic: [UInt8] = [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]
        guard data.count >= 8, Array(data.prefix(8)) == pngMagic else {
            throw NestraError.invalidImagePayload
        }
        return data
    }

    public func fetchInbox() async throws -> [InboxItem] {
        struct Wrapper: Codable {
            let node_id: String
            let items: [InboxItem]
        }
        let data = try await sendJSON(method: "GET", path: "/api/v1/inbox")
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        for item in wrapped.items { try assertNodeMatches(item.nodeId) }
        return wrapped.items
    }

    // MARK: - Chat & Drafts (`chat` scope)

    public func listChatThreads() async throws -> [ChatThread] {
        struct Response: Decodable { let node_id: String; let threads: [ChatThread] }
        let data = try await sendJSON(method: "GET", path: "/api/v1/chat/threads")
        let response = try decode(Response.self, from: data)
        try assertNodeMatches(response.node_id)
        return response.threads
    }

    public func createChatThread(title: String = "", projectId: String? = nil) async throws -> ChatThread {
        struct Response: Decodable { let node_id: String; let thread: ChatThread }
        var fields = ["title": title]
        fields["project_id"] = projectId
        let body = try JSONSerialization.data(withJSONObject: fields)
        let data = try await sendJSON(method: "POST", path: "/api/v1/chat/threads", body: body, expectedStatuses: [201])
        let response = try decode(Response.self, from: data)
        try assertNodeMatches(response.node_id)
        guard response.thread.projectId == projectId else { throw NestraError.decodingFailed("Wrong chat project") }
        return response.thread
    }

    public func listChatMessages(threadId: String) async throws -> [ChatMessage] {
        struct Response: Decodable { let node_id: String; let thread_id: String; let messages: [ChatMessage] }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/messages"
        let data = try await sendJSON(method: "GET", path: path)
        let response = try decode(Response.self, from: data)
        try assertNodeMatches(response.node_id)
        guard response.thread_id == threadId else { throw NestraError.decodingFailed("Wrong chat thread") }
        return response.messages
    }

    /// The server commits both halves of a turn together. Never synthesize a reply on failure.
    public func sendChatMessage(threadId: String, message: String) async throws -> [ChatMessage] {
        struct Response: Decodable { let node_id: String; let thread: ChatThread; let messages: [ChatMessage] }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/messages"
        let body = try JSONSerialization.data(withJSONObject: ["message": message])
        let data = try await sendJSON(method: "POST", path: path, body: body, timeoutSeconds: 90)
        let response = try decode(Response.self, from: data)
        try assertNodeMatches(response.node_id)
        guard response.thread.id == threadId, response.messages.map(\.role) == [.user, .assistant] else {
            throw NestraError.decodingFailed("Invalid chat turn")
        }
        return response.messages
    }

    public func createPlanFromChatThread(threadId: String, projectId: String) async throws -> PlanDraft {
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/plan"
        let body = try JSONSerialization.data(withJSONObject: ["project_id": projectId])
        let data = try await sendJSON(method: "POST", path: path, body: body, expectedStatuses: [201], timeoutSeconds: 90)
        let draft = try decode(PlanDraft.self, from: data)
        try assertNodeMatches(draft.nodeId)
        guard draft.projectId == projectId, !draft.approved, draft.immutable else {
            throw NestraError.decodingFailed("Unexpected chat draft")
        }
        return draft
    }

    /// Submit a durable host-side agent turn (`202 Accepted`) with idempotent `clientTurnId`.
    public func submitTurn(
        threadId: String,
        message: String,
        clientTurnId: String,
        context: TurnContext? = nil,
        intent: String? = nil,
        projectId: String? = nil,
        actionId: String? = nil
    ) async throws -> TurnSubmitResponse {
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/turns"
        var payload: [String: Any] = ["message": message, "client_turn_id": clientTurnId]
        if let actionId, !actionId.isEmpty { payload["action_id"] = actionId }
        if let intent, !intent.isEmpty { payload["intent"] = intent }
        if let projectId, !projectId.isEmpty { payload["project_id"] = projectId }
        if let context {
            var ctxObj: [String: Any] = [:]
            if let rk = context.runKey { ctxObj["run_key"] = rk }
            if let rid = context.runId { ctxObj["run_id"] = rid }
            if let title = context.title { ctxObj["title"] = title }
            if let ids = context.ideaIds, !ids.isEmpty { ctxObj["idea_ids"] = ids }
            if !ctxObj.isEmpty { payload["context"] = ctxObj }
        }
        return try await postTurn(path: path, body: JSONSerialization.data(withJSONObject: payload))
    }

    private func postTurn(path: String, body: Data) async throws -> TurnSubmitResponse {
        let data = try await sendJSON(method: "POST", path: path, body: body, expectedStatuses: [202], timeoutSeconds: 20)
        let res = try decode(TurnSubmitResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        return res
    }

    public func fetchTurn(threadId: String, turnId: String) async throws -> TurnStatusResponse {
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/turns/\(try encodePathSegment(turnId))"
        let data = try await sendJSON(method: "GET", path: path)
        let res = try decode(TurnStatusResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        return res
    }

    public func cancelTurn(threadId: String, turnId: String) async throws -> DurableTurn {
        struct Response: Decodable { let node_id: String; let turn: DurableTurn }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/turns/\(try encodePathSegment(turnId))/cancel"
        let body = try JSONSerialization.data(withJSONObject: [String: Any]())
        let data = try await sendJSON(method: "POST", path: path, body: body, timeoutSeconds: 15)
        let res = try decode(Response.self, from: data)
        try assertNodeMatches(res.node_id)
        return res.turn
    }

    public func streamTurnEvents(
        threadId: String,
        turnId: String,
        afterSeq: Int = 0
    ) -> AsyncThrowingStream<TurnEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let tSeg = try encodePathSegment(threadId)
                    let uSeg = try encodePathSegment(turnId)
                    let path = "/api/v1/chat/threads/\(tSeg)/turns/\(uSeg)/stream?after_seq=\(max(0, afterSeq))"
                    var req = try makeAuthenticatedRequest(method: "GET", path: path, accept: "text/event-stream")
                    req.timeoutInterval = 300
                    if afterSeq > 0 {
                        req.setValue(String(afterSeq), forHTTPHeaderField: "Last-Event-ID")
                    }
                    try await recovery.waitForRead()
                    let (bytes, rawResponse) = try await llmSession.bytes(for: req)
                    guard let http = rawResponse as? HTTPURLResponse else {
                        throw NestraError.networkFailure("Non-HTTP SSE response")
                    }
                    if let blocked = llmRedirectDelegate.consumeBlockedDestination() {
                        throw NestraError.redirectBlocked(blocked)
                    }
                    guard http.statusCode == 200 else {
                        recovery.observe(http)
                        throw Self.mapHTTPError(status: http.statusCode, data: Data())
                    }
                    var dataLines: [String] = []
                    var lineBytes: [UInt8] = []
                    // Read raw bytes because Foundation's `bytes.lines` drops empty SSE delimiter lines.
                    for try await byte in bytes {
                        if Task.isCancelled { break }
                        if byte == 0x0A {
                            if lineBytes.last == 0x0D { lineBytes.removeLast() }
                            let line = String(decoding: lineBytes, as: UTF8.self)
                            lineBytes.removeAll(keepingCapacity: true)
                            if line.isEmpty {
                                if !dataLines.isEmpty {
                                    let raw = dataLines.joined(separator: "\n")
                                    dataLines.removeAll(keepingCapacity: true)
                                    if let jsonData = raw.data(using: .utf8),
                                       let ev = try? decoder.decode(TurnEvent.self, from: jsonData) {
                                        continuation.yield(ev)
                                        if ev.event == "completed" || ev.event == "failed" || ev.event == "cancelled" {
                                            break
                                        }
                                    }
                                }
                                continue
                            }
                            try Self.checkStreamAccess(line)
                            if line.hasPrefix(":") { continue }
                            if line.hasPrefix("data:") {
                                let val = line.dropFirst(5)
                                dataLines.append(val.hasPrefix(" ") ? String(val.dropFirst()) : String(val))
                            }
                        } else {
                            lineBytes.append(byte)
                        }
                    }
                    continuation.finish()
                } catch is CancellationError {
                    continuation.finish()
                } catch let urlErr as URLError where urlErr.code == .cancelled {
                    continuation.finish()
                } catch {
                    await reportAccessChange(error)
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    @discardableResult
    public func registerPushToken(_ deviceToken: String, environment: String) async throws -> PushStatus {
        let body = try JSONSerialization.data(withJSONObject: ["device_token": deviceToken, "environment": environment])
        let data = try await sendJSON(method: "POST", path: "/api/v1/push/register", body: body, timeoutSeconds: 5)
        let status = try decode(PushStatus.self, from: data)
        guard status.registered, status.environment == environment else {
            throw NestraError.decodingFailed("Unconfirmed push registration")
        }
        return status
    }

    @discardableResult
    public func unregisterPushToken() async throws -> PushStatus {
        let data = try await sendJSON(method: "DELETE", path: "/api/v1/push/unregister", timeoutSeconds: 5)
        let status = try decode(PushStatus.self, from: data)
        guard !status.registered else { throw NestraError.decodingFailed("Unconfirmed push removal") }
        return status
    }

    public func fetchPushStatus() async throws -> PushStatus {
        let data = try await sendJSON(method: "GET", path: "/api/v1/push/status", timeoutSeconds: 5)
        return try decode(PushStatus.self, from: data)
    }

    public func fetchChatHistory(runKey: String) async throws -> [ConsultMessage] {
        struct Wrapper: Codable {
            let node_id: String
            let run_key: String
            let messages: [ConsultMessage]
        }
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "GET", path: "/api/v1/runs/\(safeKey)/chat")
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        try assertRunMatches(wrapped.run_key, expected: runKey)
        return wrapped.messages
    }

    public func sendConsult(runKey: String, message: String) async throws -> ConsultMessage {
        let safeKey = try encodePathSegment(runKey)
        let body = try JSONSerialization.data(withJSONObject: ["message": message])
        let data = try await sendJSON(method: "POST", path: "/api/v1/runs/\(safeKey)/chat/consult", body: body, timeoutSeconds: 90)
        let response = try decode(ConsultResponse.self, from: data)
        try assertNodeMatches(response.node_id)
        try assertRunMatches(response.run_key, expected: runKey)
        return response.entry
    }

    public func listDrafts() async throws -> [PlanDraft] {
        struct Wrapper: Codable {
            let node_id: String
            let drafts: [PlanDraft]
        }
        let data = try await sendJSON(method: "GET", path: "/api/v1/drafts")
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        return wrapped.drafts.filter { $0.nodeId == nodeId }
    }

    public func createPlanDraft(
        projectId: String,
        vision: String,
        secrets: [String] = [],
        sourceIdeaIds: [String] = []
    ) async throws -> PlanDraft {
        var payload: [String: Any] = [
            "project_id": projectId,
            "vision": vision,
        ]
        if !secrets.isEmpty {
            payload["secrets"] = secrets
        }
        if !sourceIdeaIds.isEmpty {
            payload["source_idea_ids"] = sourceIdeaIds
        }
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(method: "POST", path: "/api/v1/drafts", body: body, expectedStatuses: [200, 201], timeoutSeconds: 90)
        let draft = try decode(PlanDraft.self, from: data)
        try assertNodeMatches(draft.nodeId)
        guard draft.projectId == projectId, !draft.approved, draft.immutable else {
            throw NestraError.decodingFailed("Unexpected plan draft")
        }
        return draft
    }

    // MARK: - Idea Hive (`read` / `chat` / `decide` scopes)

    public func fetchIdeas(
        projectId: String,
        source: String = "all",
        state: String = "active",
        recurringOnly: Bool = false,
        includeStale: Bool = false
    ) async throws -> IdeaListResponse {
        let safeProject = try encodePathSegment(projectId)
        var query = URLComponents()
        query.queryItems = [
            URLQueryItem(name: "source", value: source),
            URLQueryItem(name: "state", value: state),
            URLQueryItem(name: "recurring", value: recurringOnly ? "1" : "0"),
            URLQueryItem(name: "include_stale", value: includeStale ? "1" : "0")
        ]
        let q = query.percentEncodedQuery ?? ""
        let data = try await sendJSON(method: "GET", path: "/api/v1/projects/\(safeProject)/ideas?\(q)")
        let res = try decode(IdeaListResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        guard res.projectId == projectId, res.ideas.allSatisfy({ $0.projectUid == res.projectUid }) else {
            throw NestraError.decodingFailed("Unexpected project response")
        }
        return res
    }

    public func createIdea(
        projectId: String,
        text: String,
        kind: String = "idea",
        why: String = ""
    ) async throws -> IdeaCreateResponse {
        let safeProject = try encodePathSegment(projectId)
        var payload: [String: Any] = ["text": text, "kind": kind]
        let cleanWhy = why.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanWhy.isEmpty {
            payload["why"] = cleanWhy
        }
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/projects/\(safeProject)/ideas",
            body: body,
            expectedStatuses: [200, 201]
        )
        let res = try decode(IdeaCreateResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        return res
    }

    public func exploreIdeas(
        projectId: String,
        ideaIds: [String],
        question: String = ""
    ) async throws -> IdeaExploreResponse {
        let safeProject = try encodePathSegment(projectId)
        var payload: [String: Any] = ["idea_ids": ideaIds]
        let cleanQ = question.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanQ.isEmpty {
            payload["question"] = cleanQ
        }
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/projects/\(safeProject)/ideas/explore",
            body: body,
            timeoutSeconds: 90
        )
        let res = try decode(IdeaExploreResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        guard res.projectId == projectId, res.exchange.ideaIds == ideaIds else {
            throw NestraError.decodingFailed("Unexpected project response")
        }
        return res
    }

    public func updateIdeaState(
        projectId: String,
        ideaId: String,
        state: String,
        candidateVersion: String? = nil,
        candidateNote: String? = nil
    ) async throws -> ProjectIdea {
        struct Wrapper: Codable {
            let node_id: String
            let project_id: String
            let project_uid: String
            let idea: ProjectIdea
        }
        let safeProject = try encodePathSegment(projectId)
        let safeIdea = try encodePathSegment(ideaId)
        var payload: [String: Any] = ["state": state]
        if let candidateVersion {
            payload["candidate_version"] = candidateVersion
        }
        if let candidateNote {
            payload["candidate_note"] = candidateNote
        }
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/projects/\(safeProject)/ideas/\(safeIdea)/state",
            body: body,
            expectedStatuses: [200]
        )
        let wrapped = try decode(Wrapper.self, from: data)
        try assertNodeMatches(wrapped.node_id)
        guard wrapped.project_id == projectId, wrapped.project_uid == wrapped.idea.projectUid,
              wrapped.idea.id == ideaId, wrapped.idea.state == state else {
            throw NestraError.decodingFailed("Unexpected idea update")
        }
        return wrapped.idea
    }

    public func setIdeaCaptureMuted(
        projectId: String,
        muted: Bool
    ) async throws -> IdeaSettingsResponse {
        let safeProject = try encodePathSegment(projectId)
        let body = try JSONSerialization.data(withJSONObject: ["idea_capture_muted": muted])
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/projects/\(safeProject)/ideas/settings",
            body: body,
            expectedStatuses: [200]
        )
        let res = try decode(IdeaSettingsResponse.self, from: data)
        try assertNodeMatches(res.nodeId)
        guard res.projectId == projectId, res.ideaCaptureMuted == muted else {
            throw NestraError.decodingFailed("Unexpected project response")
        }
        return res
    }

    // MARK: - Explicit Mutations (`decide` scope — apply the device authorization policy first)

    public func approveDraft(_ draft: PlanDraft, runId: String) async throws -> DraftApprovalResult {
        try assertNodeMatches(draft.nodeId)
        let safeDraft = try encodePathSegment(draft.draftId)
        let payload: [String: String] = [
            "node_id": draft.nodeId,
            "base_commit": draft.baseCommit,
            "plan_sha256": draft.planSha256,
            "run_id": runId,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/drafts/\(safeDraft)/approve",
            body: body,
            expectedStatuses: [200, 201]
        )
        let result = try decode(DraftApprovalResult.self, from: data)
        guard result.approved, result.runId == runId,
              !result.runKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw NestraError.decodingFailed("Unexpected approval response")
        }
        return result
    }

    public func submitDecisionAnswer(
        runKey: String,
        questionId: String,
        answer: String,
        expectedStateSeq: Int,
        idempotencyKey: String = UUID().uuidString.lowercased(),
        resume: Bool = true
    ) async throws -> DecisionAnswerResponse {
        let safeKey = try encodePathSegment(runKey)
        let safeQ = try encodePathSegment(questionId)
        let payload: [String: Any] = [
            "answer": answer,
            "expected_state_seq": expectedStateSeq,
            "idempotency_key": idempotencyKey,
            "resume": resume,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/runs/\(safeKey)/questions/\(safeQ)/answer",
            body: body,
            expectedStatuses: [200, 202]
        )
        let result = try decode(DecisionAnswerResponse.self, from: data)
        try assertRunMatches(result.runKey, expected: runKey)
        guard result.ok, result.queued == true, result.questionId == questionId,
              result.idempotencyKey == idempotencyKey else {
            throw NestraError.decodingFailed("Unconfirmed decision")
        }
        return result
    }

    public func startRun(runKey: String) async throws -> RunActionResult {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "POST", path: "/api/v1/runs/\(safeKey)/actions/start", body: Data("{}".utf8), expectedStatuses: [200, 202])
        return try decodeLaunch(data, runKey: runKey)
    }

    public func resumeRun(runKey: String) async throws -> RunActionResult {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "POST", path: "/api/v1/runs/\(safeKey)/actions/resume", body: Data("{}".utf8), expectedStatuses: [200, 202])
        return try decodeLaunch(data, runKey: runKey)
    }

    @discardableResult
    public func archiveRun(runKey: String) async throws -> RunActionResult {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(
            method: "POST", path: "/api/v1/runs/\(safeKey)/actions/archive", body: Data("{}".utf8)
        )
        let result = try decode(RunActionResult.self, from: data)
        try assertNodeMatches(result.nodeId ?? "")
        try assertRunMatches(result.runKey, expected: runKey)
        guard result.ok, result.archived == true else { throw NestraError.decodingFailed("Unconfirmed archive") }
        return result
    }

    public func stopRun(runKey: String) async throws -> RunActionResult {
        let safeKey = try encodePathSegment(runKey)
        let data = try await sendJSON(method: "POST", path: "/api/v1/runs/\(safeKey)/actions/stop", body: Data("{}".utf8), expectedStatuses: [200, 202])
        // Stop responses omit run_key, even when the process has already exited.
        let result = try decode(RunActionResult.self, from: data)
        guard result.ok, result.stopped != nil else { throw NestraError.decodingFailed("Unconfirmed stop") }
        return result
    }

    /// Explicit hill-climbing owner control (`decide` scope). Apply the device authorization policy first.
    @discardableResult
    public func performClimbAction(
        runKey: String,
        action: ClimbOwnerAction,
        seq: Int
    ) async throws -> ClimbActionResponse {
        guard seq >= 0 else {
            throw NestraError.httpError(400, "invalid_seq")
        }
        let safeKey = try encodePathSegment(runKey)
        let payload: [String: Any] = [
            "action": action.rawValue,
            "seq": seq,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/runs/\(safeKey)/actions/climb",
            body: body,
            expectedStatuses: [200]
        )
        let result = try decode(ClimbActionResponse.self, from: data)
        if let resNodeId = result.nodeId, !resNodeId.isEmpty {
            try assertNodeMatches(resNodeId)
        }
        if let resRunKey = result.runKey, !resRunKey.isEmpty {
            try assertRunMatches(resRunKey, expected: runKey)
        }
        guard result.ok else {
            throw NestraError.decodingFailed("Unconfirmed climb action")
        }
        return result
    }

    // MARK: - Project Setup (`read` + `code_read` + `chat` + `decide` scopes)

    public func browseProjectFolders(folder: String = "") async throws -> ProjectSetupBrowseResponse {
        let payload: [String: String] = ["folder": folder]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/project-setup/browse",
            body: body,
            expectedStatuses: [200]
        )
        let response = try decode(ProjectSetupBrowseResponse.self, from: data)
        try assertNodeMatches(response.nodeId)
        return response
    }

    public func previewProjectSetup(
        mode: ProjectSetupMode,
        folder: String,
        name: String = ""
    ) async throws -> ProjectSetupPreview {
        let payload: [String: String] = [
            "mode": mode.rawValue,
            "folder": folder,
            "name": name,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/project-setup/preview",
            body: body,
            expectedStatuses: [200]
        )
        let preview = try decode(ProjectSetupPreview.self, from: data)
        try assertNodeMatches(preview.nodeId)
        return preview
    }

    /// Apply a previewed project setup ticket. Callers MUST gate with `BiometricAuthorizer` first!
    public func applyProjectSetup(ticket: String) async throws -> ProjectSetupApplyResponse {
        let cleanTicket = ticket.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTicket.isEmpty else {
            throw NestraError.httpError(400, "invalid_ticket")
        }
        let body = try JSONSerialization.data(withJSONObject: ["ticket": cleanTicket])
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/project-setup/apply",
            body: body,
            expectedStatuses: [200]
        )
        let result = try decode(ProjectSetupApplyResponse.self, from: data)
        try assertNodeMatches(result.nodeId)
        guard let uid = result.project.projectUid,
              !uid.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let head = result.project.headSha,
              !head.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw NestraError.decodingFailed("Project setup response missing project UID or HEAD commit")
        }
        return result
    }

    // MARK: - Shared Folders (`read` + `code_read` + `chat` + `decide` scopes)

    public func listSharedFolders() async throws -> SharedFoldersListResponse {
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/shared-folders/list",
            body: Data("{}".utf8),
            expectedStatuses: [200]
        )
        let response = try decode(SharedFoldersListResponse.self, from: data)
        try assertNodeMatches(response.nodeId)
        return response
    }

    public func browseSharedFolders(
        location: String = "",
        offset: Int = 0
    ) async throws -> SharedFolderBrowseResponse {
        let cleanLocation = location.trimmingCharacters(in: .whitespacesAndNewlines)
        guard isValidSharedFolderBrowseLocation(cleanLocation, allowEmpty: true), offset >= 0 else {
            throw NestraError.httpError(400, "invalid_folder")
        }
        let payload: [String: Any] = [
            "location": cleanLocation,
            "offset": offset,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/shared-folders/browse",
            body: body,
            expectedStatuses: [200]
        )
        let response = try decode(SharedFolderBrowseResponse.self, from: data)
        try assertNodeMatches(response.nodeId)
        guard response.location == cleanLocation else {
            throw NestraError.decodingFailed("Shared folder browse location mismatch")
        }
        if let nextOffset = response.nextOffset, nextOffset <= offset {
            throw NestraError.decodingFailed("Shared folder browse pagination did not advance")
        }
        return response
    }

    public func previewSharedFolderChange(
        action: SharedFolderAction,
        target: String
    ) async throws -> SharedFolderPreview {
        let cleanTarget = target.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTarget.isEmpty else {
            throw NestraError.httpError(400, "invalid_folder")
        }
        let payload: [String: String] = [
            "action": action.rawValue,
            "target": cleanTarget,
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/shared-folders/preview",
            body: body,
            expectedStatuses: [200]
        )
        let preview = try decode(SharedFolderPreview.self, from: data)
        try assertNodeMatches(preview.nodeId)
        guard preview.action == action else {
            throw NestraError.decodingFailed("Shared folder preview action mismatch")
        }
        return preview
    }

    /// Apply a previewed shared-folder change ticket. Callers MUST gate with `BiometricAuthorizer` first!
    public func applySharedFolderChange(ticket: String) async throws -> SharedFoldersListResponse {
        let cleanTicket = ticket.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTicket.isEmpty else {
            throw NestraError.httpError(400, "invalid_ticket")
        }
        let body = try JSONSerialization.data(withJSONObject: ["ticket": cleanTicket])
        let data = try await sendJSON(
            method: "POST",
            path: "/api/v1/shared-folders/apply",
            body: body,
            expectedStatuses: [200]
        )
        let response = try decode(SharedFoldersListResponse.self, from: data)
        try assertNodeMatches(response.nodeId)
        return response
    }

    // MARK: - Authenticated SSE Streaming (`Last-Event-ID` replay, NEVER token in URL!)

    public func streamEvents(runKey: String, lastEventId: String? = nil) -> AsyncThrowingStream<SSEEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let safeKey = try encodePathSegment(runKey)
                    let req = try makeAuthenticatedRequest(
                        method: "GET",
                        path: "/api/v1/runs/\(safeKey)/events",
                        accept: "text/event-stream",
                        lastEventId: lastEventId
                    )
                    try await recovery.waitForRead()
                    let (bytes, rawResponse) = try await session.bytes(for: req)
                    guard let http = rawResponse as? HTTPURLResponse else {
                        throw NestraError.networkFailure("Invalid SSE response")
                    }
                    if let blocked = redirectDelegate.consumeBlockedDestination() {
                        throw NestraError.redirectBlocked(blocked)
                    }
                    guard http.statusCode == 200 else {
                        recovery.observe(http)
                        throw Self.mapHTTPError(status: http.statusCode, data: Data())
                    }

                    var curId: String?
                    var curEvent = "message"
                    var curData: [String] = []
                    var lineBytes: [UInt8] = []

                    // Read raw bytes instead of `bytes.lines` because Foundation's AsyncLineSequence skips empty lines!
                    for try await byte in bytes {
                        if Task.isCancelled { break }
                        if byte == 0x0A {
                            if lineBytes.last == 0x0D { lineBytes.removeLast() }
                            let line = String(decoding: lineBytes, as: UTF8.self)
                            lineBytes.removeAll(keepingCapacity: true)
                            if line.isEmpty {
                                if !curData.isEmpty {
                                    continuation.yield(
                                        SSEEvent(id: curId, event: curEvent, data: curData.joined(separator: "\n"))
                                    )
                                    curId = nil
                                    curEvent = "message"
                                    curData = []
                                }
                                continue
                            }
                            try Self.checkStreamAccess(line)
                            if line.hasPrefix(":") { continue }
                            if line.hasPrefix("id:") {
                                curId = String(line.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                            } else if line.hasPrefix("event:") {
                                curEvent = String(line.dropFirst(6)).trimmingCharacters(in: .whitespaces)
                            } else if line.hasPrefix("data:") {
                                curData.append(String(line.dropFirst(5)).trimmingCharacters(in: .whitespaces))
                            }
                        } else {
                            lineBytes.append(byte)
                        }
                    }
                    if !curData.isEmpty {
                        continuation.yield(SSEEvent(id: curId, event: curEvent, data: curData.joined(separator: "\n")))
                    }
                    continuation.finish()
                } catch {
                    await reportAccessChange(error)
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    // MARK: - Internal Helpers

    private func decodeLaunch(_ data: Data, runKey: String) throws -> RunActionResult {
        let result = try decode(RunActionResult.self, from: data)
        guard result.ok, result.started == true || (result.noop == true && result.status == "COMPLETED") else {
            throw NestraError.decodingFailed("Unconfirmed launch")
        }
        try assertRunMatches(result.runKey, expected: runKey)
        return result
    }

    private func assertRunMatches(_ actual: String?, expected: String) throws {
        guard actual == expected else { throw NestraError.httpError(409, "run_identity_mismatch") }
    }

    private func assertNodeMatches(_ actual: String) throws {
        if actual != nodeId {
            throw NestraError.nodeMismatch(expected: nodeId, actual: actual)
        }
    }

    private func encodePathSegment(_ segment: String) throws -> String {
        guard !segment.isEmpty, !segment.contains("/"), !segment.contains("\\"), segment != "..", segment != "." else {
            throw NestraError.httpError(400, "Invalid path segment")
        }
        guard let encoded = segment.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else {
            throw NestraError.httpError(400, "Unable to encode path segment")
        }
        return encoded
    }

    private func makeAuthenticatedRequest(
        method: String,
        path: String,
        body: Data? = nil,
        accept: String = "application/json",
        lastEventId: String? = nil
    ) throws -> URLRequest {
        guard let token = try tokenStore.loadToken(for: nodeId), !token.isEmpty else {
            throw NestraError.missingToken(nodeId)
        }
        guard let url = URL(string: "\(approvedOrigin)\(path)"),
              OriginGuard.matchesApprovedOrigin(url, approvedOrigin: approvedOrigin) else {
            throw NestraError.invalidOrigin(approvedOrigin)
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        #if os(macOS)
        if tokenStore is LoopbackSession {
            req.setValue(token, forHTTPHeaderField: "X-Nestra-CSRF")
        } else {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        #else
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        #endif
        req.setValue(approvedOrigin, forHTTPHeaderField: "Origin")
        req.setValue(accept, forHTTPHeaderField: "Accept")
        if let lastEventId, !lastEventId.isEmpty {
            req.setValue(lastEventId, forHTTPHeaderField: "Last-Event-ID")
        }
        if let body {
            req.httpBody = body
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    private func sendJSON(
        method: String,
        path: String,
        body: Data? = nil,
        expectedStatuses: Set<Int> = [200],
        timeoutSeconds: TimeInterval = 20
    ) async throws -> Data {
        try await sendRaw(method: method, path: path, body: body, accept: "application/json",
                          expectedStatuses: expectedStatuses, timeoutSeconds: timeoutSeconds)
    }

    /// Control frames have no journal sequence or TurnEvent payload.
    private static func checkStreamAccess(_ line: String) throws {
        guard line.hasPrefix("event:") else { return }
        switch line.dropFirst(6).trimmingCharacters(in: .whitespaces) {
        case "permissions_changed": throw NestraError.permissionsChanged
        case "revoked": throw NestraError.unauthorized("device_revoked")
        default: break
        }
    }

    private func reportAccessChange(_ error: Error) async {
        guard let error = error as? NestraError else { return }
        switch error {
        case .unauthorized, .forbidden, .permissionsChanged, .missingToken:
            await accessChanged?(error)
        default: break
        }
    }

    private func sendRaw(
        method: String,
        path: String,
        body: Data? = nil,
        accept: String,
        expectedStatuses: Set<Int> = [200],
        timeoutSeconds: TimeInterval = 20
    ) async throws -> Data {
        var req: URLRequest
        do {
            req = try makeAuthenticatedRequest(method: method, path: path, body: body, accept: accept)
        } catch {
            await reportAccessChange(error)
            throw error
        }
        req.timeoutInterval = timeoutSeconds
        let longRequest = timeoutSeconds > 20
        let (data, response) = try await Self.perform(
            req, session: longRequest ? llmSession : session,
            delegate: longRequest ? llmRedirectDelegate : redirectDelegate, recovery: recovery
        )
        guard expectedStatuses.contains(response.statusCode) else {
            let error = Self.mapHTTPError(status: response.statusCode, data: data)
            await reportAccessChange(error)
            throw error
        }
        return data
    }

    private static func perform(
        _ request: URLRequest,
        session: URLSession,
        delegate: StrictRedirectDelegate,
        recovery: HostReadRecovery = HostReadRecovery()
    ) async throws -> (Data, HTTPURLResponse) {
        let isIdempotentGet = (request.httpMethod ?? "GET").uppercased() == "GET"
        var attempt = 0
        while true {
            attempt += 1
            if isIdempotentGet { try await recovery.waitForRead() }
            let data: Data
            let rawResponse: URLResponse
            do {
                (data, rawResponse) = try await session.data(for: request)
            } catch is CancellationError {
                throw CancellationError()
            } catch let urlErr as URLError {
                if let blocked = delegate.consumeBlockedDestination() {
                    throw NestraError.redirectBlocked(blocked)
                }
                if urlErr.code == .cancelled {
                    throw CancellationError()
                }
                // A restart can drop the response after a write committed. Signal a
                // read-only resync even if normal polling never sees an offline host.
                let dropped = urlErr.code == .networkConnectionLost || urlErr.code == .cannotConnectToHost
                if !isIdempotentGet || dropped { recovery.interrupted() }
                if isIdempotentGet && attempt < 3 && dropped {
                    try await Task.sleep(for: attempt == 1 ? .milliseconds(300) : .seconds(1))
                    continue
                }
                if urlErr.code == .timedOut { throw NestraError.requestTimedOut }
                throw NestraError.networkFailure(urlErr.localizedDescription)
            } catch {
                if let blocked = delegate.consumeBlockedDestination() {
                    throw NestraError.redirectBlocked(blocked)
                }
                throw NestraError.networkFailure(error.localizedDescription)
            }
            if let blocked = delegate.consumeBlockedDestination() {
                throw NestraError.redirectBlocked(blocked)
            }
            guard let http = rawResponse as? HTTPURLResponse else {
                throw NestraError.networkFailure("Non-HTTP response")
            }
            if (300...399).contains(http.statusCode), let loc = http.value(forHTTPHeaderField: "Location") {
                throw NestraError.redirectBlocked(loc)
            }
            if recovery.observe(http), isIdempotentGet, attempt < 3 { continue }
            return (data, http)
        }
    }

    private static func mapHTTPError(status: Int, data: Data) -> NestraError {
        var errMsg = HTTPURLResponse.localizedString(forStatusCode: status)
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let code = obj["error"] as? String {
            if status == 409, code == "action_already_consumed" || code == "action_already_consumed_or_expired" {
                return .actionUnavailable
            }
            if status == 409, code == "stale_climb" {
                return .staleClimb
            }
            if status == 403, code == "manual_review_required_on_mac" {
                return .manualReviewRequired(obj["reason"] as? String ?? "")
            }
            if status == 403, code == "restricted_folder" {
                return .httpError(403, code)
            }
            errMsg = code
        }
        if status == 401 { return .unauthorized(errMsg) }
        if status == 403 { return .forbidden(errMsg) }
        return .httpError(status, errMsg)
    }

    private func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw NestraError.decodingFailed(error.localizedDescription)
        }
    }
}

#if os(macOS)
private struct LoopbackSession: SecretTokenStore {
    let nodeId: String
    let csrf: String
    func loadToken(for nodeId: String) throws -> String? { self.nodeId == nodeId ? csrf : nil }
    func saveToken(_ token: String, for nodeId: String) throws { throw NestraError.forbidden("loopback") }
    func deleteToken(for nodeId: String) throws {}
}

extension NestraAPIClient {
    /// Keep the local-only request separate so a project, context or action can never accompany it.
    public func submitComputerTurn(threadId: String, message: String, clientTurnId: String,
                                   folder: ComputerFolder) async throws -> TurnSubmitResponse {
        try await postComputer(threadId, message, clientTurnId, selection: folderPayload(folder))
    }

    public var isLocalOwner: Bool { tokenStore is LoopbackSession }
    public var hostGeneration: Int { recoveryGeneration }

    public func submitControlTurn(threadId: String, message: String, clientTurnId: String,
                                  folder: ComputerFolder?, app: ComputerApp?) async throws -> TurnSubmitResponse {
        guard folder != nil || app != nil else { throw NestraError.actionUnavailable }
        var selection: [String: Any] = ["access": "control"]
        if let folder {
            guard folder.stillMatches else { throw NestraError.actionUnavailable }
            selection["folder"] = folderPayload(folder)
        }
        if let app {
            guard app.pid > 0, !app.bundle.isEmpty, !app.name.isEmpty else { throw NestraError.actionUnavailable }
            selection["app"] = ["pid": app.pid, "bundle": app.bundle, "name": app.name] as [String: Any]
        }
        return try await postComputer(threadId, message, clientTurnId, selection: selection)
    }

    private func folderPayload(_ folder: ComputerFolder) -> [String: Any] {
        ["path": folder.path, "access": folder.access.rawValue, "device": folder.device, "inode": folder.inode]
    }

    private func postComputer(_ threadId: String, _ message: String, _ clientTurnId: String,
                              selection: [String: Any]) async throws -> TurnSubmitResponse {
        guard isLocalOwner, !clientTurnId.isEmpty else { throw NestraError.actionUnavailable }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/turns"
        let body = try JSONSerialization.data(withJSONObject: [
            "message": message, "client_turn_id": clientTurnId, "intent": "solo", "computer": selection
        ])
        let result = try await postTurn(path: path, body: body)
        guard result.turn.threadId == threadId, result.turn.clientTurnId == clientTurnId else {
            throw NestraError.decodingFailed("Unexpected computer request receipt")
        }
        return result
    }

    public func computerControl(threadId: String, turnId: String,
                                action: ComputerControl) async throws -> ComputerStatus {
        guard isLocalOwner else { throw NestraError.actionUnavailable }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(threadId))/turns/\(try encodePathSegment(turnId))/control"
        let fields: [String: Any]
        switch action {
        case .status: fields = [:]
        case let .decide(id, allow):
            guard !id.isEmpty else { throw NestraError.actionUnavailable }
            fields = ["id": id, "allow": allow]
        case .undo: fields = ["undo": true]
        }
        let body = try JSONSerialization.data(withJSONObject: fields)
        let data = try await sendJSON(method: "POST", path: path, body: body, timeoutSeconds: 8)
        return try decode(ComputerStatus.self, from: data)
    }

    /// Only a literal localhost address can use the native Mac owner session.
    public static func localOwner(port: Int = 8787) async throws -> NestraAPIClient {
        guard (1...65535).contains(port) else { throw NestraError.invalidOrigin("port") }
        let origin = "http://127.0.0.1:\(port)"
        let (session, delegate) = EphemeralSessionFactory.makeSession(approvedOrigin: origin)
        defer { session.finishTasksAndInvalidate() }
        func read(_ path: String) async throws -> Data {
            var req = URLRequest(url: URL(string: origin + path)!)
            req.setValue(origin, forHTTPHeaderField: "Origin")
            let (data, response) = try await perform(req, session: session, delegate: delegate)
            guard response.statusCode == 200 else { throw NestraError.unauthorized("local host") }
            return data
        }
        struct LocalNode: Decodable { let node_id: String; let is_loopback_owner: Bool }
        struct Token: Decodable { let csrf_token: String }
        let node = try JSONDecoder().decode(LocalNode.self, from: await read("/api/v1/node"))
        let csrf = try JSONDecoder().decode(Token.self, from: await read("/api/csrf")).csrf_token
        guard node.is_loopback_owner, !node.node_id.isEmpty, !csrf.isEmpty else { throw NestraError.unauthorized("local host") }
        return try NestraAPIClient(nodeId: node.node_id, origin: origin, tokenStore: LoopbackSession(nodeId: node.node_id, csrf: csrf))
    }
}
#endif

extension NestraAPIClient {
    private func workspaceRequest(_ thread: String, _ body: Data? = nil) async throws -> ConversationWorkspace {
        let path = "/api/v1/chat/threads/\(try encodePathSegment(thread))/workspace"
        let data = try await sendJSON(method: body == nil ? "GET" : "POST", path: path, body: body, expectedStatuses: [200, 202])
        let result = try decode(ConversationWorkspace.self, from: data)
        try assertNodeMatches(result.nodeId)
        guard result.threadId == thread else { throw NestraError.decodingFailed("Unexpected workspace") }
        return result
    }

    public func fetchWorkspace(threadId: String) async throws -> ConversationWorkspace {
        try await workspaceRequest(threadId)
    }

    public func workspaceAction(threadId: String, action: String, requestId: String, job: WorkspaceJob? = nil,
                                runKey: String? = nil, goal: String? = nil, scope: [String] = [],
                                wallSeconds: Int = 7200, sessions: Int = 20, sessionSeconds: Int = 600,
                                retries: Int = 2) async throws -> ConversationWorkspace {
        var fields: [String: Any] = ["request_id": requestId, "action": action]
        if let job {
            fields["job_id"] = job.id
            fields["expected_sha256"] = job.sha256
        }
        if let runKey { fields["run_key"] = runKey }
        if let goal {
            fields["goal"] = goal
            fields["scope"] = scope
            fields["wall_s"] = wallSeconds
            fields["sessions"] = sessions
            fields["session_s"] = sessionSeconds
            fields["retries"] = retries
        }
        return try await workspaceRequest(threadId, JSONSerialization.data(withJSONObject: fields))
    }
}

#if os(macOS)
public struct GitLibrarySetup: Codable, Equatable, Sendable {
    public var repo = "~/.nestra/tools.git"
    public var host = ""
    public var library = "personal"
    public var peers: [String] = []
    public var existing = false
    public var folder = ""
    public var remote = ""
    public var visibility = "private"
    public init() {}
}

public struct LibraryReview: Decodable, Sendable {
    public let preview, approval: String?
    public let decision: String?
}

extension NestraAPIClient {
    public func libraryChoice(in workspace: ConversationWorkspace, setup: GitLibrarySetup? = nil,
                              decision: String? = nil, approval: String? = nil) async throws -> LibraryReview {
        guard tokenStore is LoopbackSession, workspace.nodeId == nodeId,
              (setup == nil) != (decision == nil) else { throw NestraError.forbidden("local_owner_required") }
        var body: [String: Any] = ["node_id": nodeId, "project_uid": workspace.projectUid, "action": "library"]
        if let setup {
            body["settings"] = try JSONSerialization.jsonObject(with: JSONEncoder().encode(setup))
        } else if let decision {
            body["settings"] = ["decision": decision]
        }
        if let approval { body["approval"] = approval }
        let path = "/api/v1/chat/threads/\(try encodePathSegment(workspace.threadId))/workspace"
        let data = try await sendJSON(method: "POST", path: path, body: JSONSerialization.data(withJSONObject: body))
        return try decode(LibraryReview.self, from: data)
    }
}
#endif
