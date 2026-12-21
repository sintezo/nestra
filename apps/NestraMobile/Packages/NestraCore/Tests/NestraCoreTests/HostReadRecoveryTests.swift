import Foundation
import Testing
@testable import NestraCore

@MainActor
struct HostReadRecoveryTests {
    @Test func retryAfterIsBoundedAndCancellable() async throws {
        #expect(HostReadRecovery.retryDelay("3") == .seconds(3))
        #expect(HostReadRecovery.retryDelay("0") == .milliseconds(300))
        #expect(HostReadRecovery.retryDelay("999999") == .seconds(10))
        #expect(HostReadRecovery.retryDelay("invalid") == nil)
        #expect(HostReadRecovery.retryDelay("Thu, 01 Jan 1970 00:00:02 GMT",
                                            now: Date(timeIntervalSince1970: 0)) == .seconds(2))
        let recovery = HostReadRecovery()
        let response = try #require(HTTPURLResponse(url: URL(string: "https://example.invalid")!,
                                                   statusCode: 503, httpVersion: nil,
                                                   headerFields: ["Retry-After": "9"]))
        #expect(recovery.observe(response))
        let waiting = Task { try await recovery.waitForRead() }
        waiting.cancel()
        await #expect(throws: CancellationError.self) { try await waiting.value }
    }

    @Test func existingReceiptRemembersOriginalAutoRoute() throws {
        let saved = Data(#"{"mode":"auto","request":{"threadID":"t","projectID":"p","content":"Review changes","intent":"challenge"},"id":"original"}"#.utf8)
        let receipt = try JSONDecoder().decode(ConversationMemory.Receipt.self, from: saved)
        #expect(receipt.matches(threadID: "t", projectID: "p", content: "Review changes", context: nil,
                                mode: .auto, intent: nil))
        #expect(receipt.request.intent == "challenge")
        #expect(!receipt.matches(threadID: "t", projectID: "p", content: "Review changes", context: nil,
                                 mode: .plan, intent: nil))
        #expect(!receipt.matches(threadID: "t", projectID: "p", content: "Edited", context: nil,
                                 mode: .auto, intent: nil))
    }

    #if os(macOS)
    @Test func restartDuringSnapshotAndLostWriteResponses() async throws {
        let id = UUID().uuidString
        let host = Process()
        host.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        host.arguments = ["-c", Self.simulatedHost, id]
        let output = Pipe()
        host.standardOutput = output
        try host.run()
        defer { if host.isRunning { host.terminate() } }
        let port = try #require(Int(String(decoding: output.fileHandleForReading.availableData, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)))
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(id)
        defer { try? FileManager.default.removeItem(at: root) }
        let node = PairedNodeConfig(nodeId: id, origin: "http://127.0.0.1:\(port)", displayName: "Studio",
                                    deviceId: "phone", scopes: ["read", "chat", "decide"])
        let store = InMemoryMetadataStore()
        store.saveNodes([node])
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("test-only", for: id)
        let gate = MockBiometricGate()
        let coordinator = NestraCoordinator(tokenStore: tokens, metadataStore: store, biometricGate: gate,
                                             cache: OfflineSummaryCache(directory: root))
        let first = await coordinator.refreshNode(node)
        #expect(first.count == 1)
        #expect(coordinator.nodeStatuses[id]?.version == "0.46")
        #expect(coordinator.nodeStatuses[id]?.supportsHillClimb == false)
        let draft = try #require(coordinator.draftsByNode[id]?.first)
        let place = try #require(ConversationMemory.Place(project: "p", uid: "uid", thread: "t"))
        let memory = ConversationMemory(node: node, root: root)
        try memory.save("still editing", at: place)

        // The second /node succeeds on the old host. /runs returns Retry-After,
        // then drops a connection, then succeeds on the new host.
        let start = ContinuousClock.now
        let alerts = await coordinator.refreshNode(node)
        #expect(start.duration(to: .now) >= .seconds(1))
        #expect(alerts.isEmpty)
        let updated = try #require(coordinator.nodeStatuses[id])
        #expect(updated.online && !updated.unauthorized && updated.version == "0.47")
        #expect(updated.supportsHillClimb == true)
        #expect(coordinator.draftsByNode[id]?.first == draft)

        // The host committed the turn and lost its response. Reconcile by GET only.
        do {
            _ = try await coordinator.submitTurn(on: node, threadId: "t", message: "one", clientTurnId: "c")
            Issue.record("Expected a lost reply")
        } catch NestraError.networkFailure {}
        await coordinator.refreshNode(node)
        #expect(coordinator.nodeStatuses[id]?.recoveryGeneration != updated.recoveryGeneration)
        let turn = try await coordinator.fetchTurn(on: node, threadId: "t", turnId: "accepted")
        #expect(turn.turn.clientTurnId == "c")
        do {
            _ = try await coordinator.approveAndStartDraft(node: node, draft: draft, runId: "r")
            Issue.record("Expected activation to interrupt approval")
        } catch NestraError.httpError(503, _) {}
        #expect(gate.callCount == 1)
        let afterRollback = await coordinator.refreshNode(node)
        #expect(afterRollback.isEmpty)
        #expect(coordinator.nodeStatuses[id]?.online == true)
        #expect(coordinator.nodeStatuses[id]?.capabilities == nil)
        #expect(coordinator.nodes == [node])
        #expect(coordinator.draftsByNode[id]?.first == draft)
        let restored = ConversationMemory(node: try #require(store.loadNodes().first), root: root)
        #expect(restored.restore(String.self, at: place) == "still editing")
        // A same-origin redirect must not turn a single decision into two requests.
        do {
            _ = try await coordinator.client(for: node).submitDecisionAnswer(
                runKey: "run", questionId: "q", answer: "yes", expectedStateSeq: 1
            )
            Issue.record("Expected blocked redirect")
        } catch NestraError.redirectBlocked {}
        let (data, _) = try await URLSession.shared.data(from: URL(string: node.origin + "/writes")!)
        #expect(try JSONDecoder().decode([String].self, from: data) == [
            "/api/v1/chat/threads/t/turns", "/api/v1/drafts/d/approve", "/api/v1/runs/run/questions/q/answer"
        ])
    }

    @Test func controlRequiresNativeOwnerEvenForLoopbackPairing() async throws {
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("test", for: "mac")
        let client = try NestraAPIClient(nodeId: "mac", origin: "http://127.0.0.1:9", tokenStore: tokens)
        #expect(!client.isLocalOwner)
        for action in [ComputerControl.status, .decide(id: "a", allow: true), .decide(id: "a", allow: false), .undo] {
            await #expect(throws: NestraError.actionUnavailable) {
                try await client.computerControl(threadId: "t", turnId: "id", action: action)
            }
        }
        let app = ComputerApp(pid: 123, bundle: "dev.fixture", name: "Test")
        await #expect(throws: NestraError.actionUnavailable) {
            try await client.submitControlTurn(threadId: "t", message: "test", clientTurnId: "id", folder: nil, app: app)
        }
    }

    @Test func computerTurnPostsOnlyTheSelectedFolderAndNeverReplaysOnDisconnect() async throws {
        let host = Process()
        host.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        host.arguments = ["-c", Self.simulatedHost, "mac"]
        let output = Pipe()
        host.standardOutput = output
        try host.run()
        defer { if host.isRunning { host.terminate() } }
        let port = try #require(Int(String(decoding: output.fileHandleForReading.availableData, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)))
        let api = try await NestraAPIClient.localOwner(port: port)
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: root) }
        var folder = try ComputerFolder(directory: root)
        folder.access = .edit
        #expect(api.isLocalOwner)
        await #expect(throws: NestraError.actionUnavailable) {
            try await api.submitControlTurn(threadId: "t", message: "test", clientTurnId: "id", folder: nil, app: nil)
        }
        await #expect(throws: NestraError.actionUnavailable) {
            try await api.computerControl(threadId: "t", turnId: "id", action: .decide(id: "", allow: true))
        }
        await #expect(throws: NestraError.actionUnavailable) {
            try await api.submitComputerTurn(threadId: "t", message: "edit", clientTurnId: "", folder: folder)
        }
        do {
            _ = try await api.submitComputerTurn(threadId: "t", message: "edit", clientTurnId: "same", folder: folder)
            Issue.record("Expected a lost reply")
        } catch NestraError.networkFailure {}
        let url = try #require(URL(string: api.approvedOrigin + "/computer"))
        let (data, _) = try await URLSession.shared.data(from: url)
        let expected: [String: Any] = ["message": "edit", "intent": "solo", "client_turn_id": "same",
            "computer": ["path": folder.path, "access": "edit", "device": folder.device, "inode": folder.inode] as [String: Any]]
        let posts = try #require(JSONSerialization.jsonObject(with: data) as? NSArray)
        #expect(posts == [["/api/v1/chat/threads/t/turns", expected] as [Any]] as NSArray)
        let retry = try await api.submitComputerTurn(threadId: "t", message: "edit", clientTurnId: "same", folder: folder)
        #expect(retry.reused && retry.turn.clientTurnId == "same")
        _ = try await api.submitControlTurn(threadId: "t", message: "edit", clientTurnId: "same", folder: folder, app: nil)
        let (after, _) = try await URLSession.shared.data(from: url)
        let requests = try #require(JSONSerialization.jsonObject(with: after) as? NSArray)
        var controlled = expected
        controlled["computer"] = ["access": "control", "folder": expected["computer"]!]
        #expect(requests.count == 3)
        #expect(requests.lastObject as? NSArray == ["/api/v1/chat/threads/t/turns", controlled] as NSArray)
    }

    private static let simulatedHost = #"""
    import http.server, json, sys
    node = sys.argv[1]
    writes = []
    computer = []
    runs = 0

    class Host(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def reply(self, body, status=200):
            self.send_response(status)
            if status == 503: self.send_header("Retry-After", "1")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("X-Nestra-CSRF") == "local":
                computer.append([self.path, json.loads(data)])
                if len(computer) == 1: return
                return self.reply(dict(node_id=node, reused=True, turn=dict(thread_id="t", turn_id="accepted",
                    client_turn_id="same", status="completed", created_at="now", updated_at="now")), 202)
            writes.append(self.path)
            if self.path.endswith("/turns"): return
            if self.path.endswith("/answer"):
                self.send_response(307)
                self.send_header("Location", "/redirected")
                return self.end_headers()
            self.reply({"error":"restarting"}, 503)

        def do_GET(self):
            global runs
            if self.path == "/writes": return self.reply(writes)
            if self.path == "/computer": return self.reply(computer)
            if self.path == "/api/csrf": return self.reply(dict(csrf_token="local"))
            body = dict(node_id=node)
            if self.path == "/api/v1/node":
                body.update(is_loopback_owner=True)
                if len(writes) >= 2:
                    body.update(version="0.46", host_update={"state":"rolled_back","version":"0.47","enabled":True})
                elif runs < 2:
                    body.update(version="0.46", capabilities=["chat"])
                else:
                    body.update(version="0.47", capabilities=["chat","hill_climb","future"],
                                host_update={"state":"current","version":"0.47","enabled":True})
            elif self.path == "/api/v1/runs":
                runs += 1
                if runs == 2: return self.reply({"error":"restarting"}, 503)
                if runs == 3: return
                body.update(runs=[])
            elif self.path == "/api/v1/projects":
                body.update(projects=[dict(project_id="p", project_uid="uid", name="Project", has_plan=False)])
            elif self.path == "/api/v1/inbox":
                body.update(items=[dict(node_id=node, run_key="run", run_id="r",
                                       open_question=dict(question_id="q", prompt="Proceed?", seq=1))])
            elif self.path == "/api/v1/drafts":
                body.update(drafts=[dict(node_id=node, draft_id="d", project_id="p", version=1, immutable=True,
                    base_commit="abc123", plan_sha256="hash", planner_status="ok", goal="test", approved=False,
                    milestones=[], criteria=[], secrets=[])])
            elif self.path == "/api/v1/chat/threads/t/turns/accepted" and writes:
                body.update(turn=dict(thread_id="t", turn_id="accepted", client_turn_id="c", status="completed",
                                      created_at="now", updated_at="now"), events=[])
            else: return self.reply({}, 404)
            self.reply(body)

    with http.server.HTTPServer(("127.0.0.1", 0), Host) as server:
        print(server.server_port, flush=True)
        server.serve_forever()
    """#
    #endif
}
