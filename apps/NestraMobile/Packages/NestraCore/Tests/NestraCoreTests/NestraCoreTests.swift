import Foundation
import XCTest
import Testing
#if canImport(CoreImage)
import CoreImage
#endif
@testable import NestraCore

final class InMemoryMetadataStore: PairedNodeMetadataStore, @unchecked Sendable {
    private let lock = NSLock()
    private var nodes: [PairedNodeConfig] = []

    func loadNodes() -> [PairedNodeConfig] {
        lock.lock()
        defer { lock.unlock() }
        return nodes
    }

    func saveNodes(_ nodes: [PairedNodeConfig]) {
        lock.lock()
        defer { lock.unlock() }
        self.nodes = nodes
    }
}

private func repoRoot() -> URL {
    // .../apps/NestraMobile/Packages/NestraCore/Tests/NestraCoreTests/NestraCoreTests.swift
    URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent() // NestraCoreTests
        .deletingLastPathComponent() // Tests
        .deletingLastPathComponent() // NestraCore
        .deletingLastPathComponent() // Packages
        .deletingLastPathComponent() // NestraMobile
        .deletingLastPathComponent() // apps
        .deletingLastPathComponent() // repo root
}

final class NestraCoreTests: XCTestCase {
    func testLegacyPairingAndFuturePermissions() throws {
        let decoder = JSONDecoder()
        let old = try decoder.decode(PairedNodeConfig.self, from: Data("""
        {"nodeId":"mac","deviceId":"phone","pairedAt":123,"displayName":"Mac",
         "origin":"https://mac.invalid","scopes":["read"]}
        """.utf8))
        XCTAssertNil(old.role)
        XCTAssertEqual(old.permissionsRevision, 0)
        XCTAssertEqual(old.credentialGeneration, 0)
        XCTAssertEqual(old.roleTitle, "Viewer")
        let legacy = try decoder.decode(NodeInfo.self, from: Data(#"{"node_id":"mac","version":"0.19"}"#.utf8))
        XCTAssertNil(legacy.permissionsRevision)
        XCTAssertNil(legacy.credentialGeneration)
        XCTAssertNil(legacy.scopes)
        let info = try decoder.decode(NodeInfo.self, from: Data("""
        {"node_id":"mac","device_id":"phone","scopes":["read","future_action"],"role":"future",
         "permissions_revision":7,"credential_generation":2}
        """.utf8))
        let updated = old.withUpdatedPermissions(scopes: try XCTUnwrap(info.scopes), role: info.role,
            permissionsRevision: try XCTUnwrap(info.permissionsRevision),
            credentialGeneration: try XCTUnwrap(info.credentialGeneration))
        XCTAssertEqual(info.deviceId, old.deviceId)
        XCTAssertTrue(updated.samePairing(as: old))
        XCTAssertEqual(updated.roleTitle, "Custom")
        XCTAssertTrue(updated.hasScope("read"))
        XCTAssertFalse(updated.hasScope("future_action"))
        XCTAssertFalse(updated.hasScope("decide"))
        XCTAssertEqual(try decoder.decode(PairedNodeConfig.self, from: JSONEncoder().encode(updated)), updated)
    }

    func testApprovalActivityHidesPlanHashAndBranch() {
        XCTAssertEqual(humanizeRunReason("Approved plan 012345abcdef on branch nestra/autopilot-spring"),
                       "Your Mac saved the approved plan.")
    }

    func testRunNoticesDistinguishCheckTimeoutFromMissionLimit() {
        let limit = humanizeRunReason("wall_s exhausted during base RED check")
        XCTAssertTrue(limit.contains("time limit"))
        XCTAssertTrue(limit.contains("original code"))
        XCTAssertTrue(humanizeRunReason("wall_s limit reached (60s/60s)").contains("time limit"))
        let check = humanizeRunReason("base_red_check_timeout")
        XCTAssertTrue(check.contains("timed out"))
        XCTAssertFalse(check.contains("mission"))
        XCTAssertEqual(humanizeRunReason("The pre-check on the original code timed out (criterion:C2)."), check)
        XCTAssertFalse(humanizeRunReason("retries limit reached on M2 (3/3); consider fresh NEGOTIATE brainstorm").contains("NEGOTIATE"))
        XCTAssertFalse(humanizeRunReason("Worker timed out after 60s (rc=124)").contains("rc="))
        XCTAssertTrue(humanizeRunReason("BUDGET_EXHAUSTED").contains("limit"))
        XCTAssertTrue(humanizeRunReason("challenge_fix_required_rc_1").contains("requested changes"))
        XCTAssertEqual(humanizeRunReason("Milestone M2 verified and committed at 012345abcdef"),
                       "The changes passed verification and were saved.")
        XCTAssertEqual(humanizeRunReason("Review tests/test_run.py"), "Review tests/test_run.py")
        XCTAssertFalse(humanizeRunReason("Unexpected revision 012345abcdef").contains("012345abcdef"))
        let stalled = "Stagnation on M2: 2 consecutive CHALLENGE failures with identical code diff (012345abcdef). Offer fresh NEGOTIATE brainstorm."
        XCTAssertEqual(humanizeRunReason(stalled), humanizeRunReason("stagnation"))
        XCTAssertFalse(humanizeRunReason(stalled).contains("NEGOTIATE"))
        XCTAssertTrue(humanizeRunReason("Trailer commit failed clean verification").contains("failed"))
        XCTAssertTrue(humanizeRunReason("Trailer commit 012345abcdef verified cleanly").contains("passed"))
    }

    func testRunChangesRequiresPreviewButAllowsEmptyDiff() throws {
        let decoder = JSONDecoder()
        for available in [true, false] {
            let data = try JSONSerialization.data(withJSONObject: ["available": available, "diff_preview": ""])
            let changes = try decoder.decode(RunChanges.self, from: data)
            XCTAssertEqual(changes.available, available)
            XCTAssertEqual(changes.diffPreview, "")
        }
        for invalid in [#"{"available":true}"#, #"{"diff_preview":""}"#] {
            XCTAssertThrowsError(try decoder.decode(RunChanges.self, from: Data(invalid.utf8)))
        }
    }

    func testRequiredChatAndDecisionContentCannotDecodeAsBlank() throws {
        let decoder = JSONDecoder()
        let message = #"{"message_id":"m","role":"assistant","created_at":"now","content":"**Ready**","model_status":"llm"}"#
        let decision = #"{"question_id":"q","answer":"Proceed","expected_state_seq":1,"idempotency_key":"abc123"}"#
        XCTAssertEqual(try decoder.decode(ChatMessage.self, from: Data(message.utf8)).content, "**Ready**")
        XCTAssertEqual(try decoder.decode(AnsweredQuestionRecord.self, from: Data(decision.utf8)).answer, "Proceed")
        for field in ["**Ready**", "llm"] {
            let blank = message.replacingOccurrences(of: field, with: " ")
            XCTAssertThrowsError(try decoder.decode(ChatMessage.self, from: Data(blank.utf8)))
        }
        let blank = decision.replacingOccurrences(of: "Proceed", with: " ")
        XCTAssertThrowsError(try decoder.decode(AnsweredQuestionRecord.self, from: Data(blank.utf8)))
    }

    func testConsultRequiresEnvelopeAndReadableEntry() throws {
        let entry: [String: Any] = [
            "mode": "consult", "ts": "2026-12-17T14:00:00Z", "author": "Phone",
            "question": "Status?", "reply": "**Running**", "model_status": "llm", "authorized_execution": false
        ]
        func decode(_ entry: [String: Any]?) throws -> ConsultResponse {
            var body: [String: Any] = ["node_id": "mac", "run_key": "run"]
            body["entry"] = entry
            return try JSONDecoder().decode(ConsultResponse.self, from: JSONSerialization.data(withJSONObject: body))
        }
        XCTAssertEqual(try decode(entry).entry.reply, "**Running**")
        XCTAssertThrowsError(try decode(nil))
        for key in entry.keys {
            var invalid = entry
            invalid[key] = nil
            XCTAssertThrowsError(try decode(invalid), "Missing \(key)")
        }
        for key in ["question", "reply", "ts", "author", "model_status"] {
            var invalid = entry
            invalid[key] = "   "
            XCTAssertThrowsError(try decode(invalid), "Blank \(key)")
        }
    }

    func testCommandSummaryAndOptionsSurviveOfflineRoundTrip() throws {
        let data = Data("""
        {"run_key":"k","run_id":"r","status":"WAITING_FOR_OWNER","wall_used_s":127.5,
         "approved_at":"2026-10-12T09:00:00Z","open_question":{"question_id":"q","seq":7,
         "prompt":"Choose a color","options":["Blue","Violet"]}}
        """.utf8)
        let summary = try JSONDecoder().decode(RunSummary.self, from: data)
        let cached = try JSONDecoder().decode(RunSummary.self, from: JSONEncoder().encode(summary))
        XCTAssertEqual(cached.openQuestion?.options, ["Blue", "Violet"])
        XCTAssertEqual(cached.wallUsedS, 127.5)
        XCTAssertEqual(cached.approvedAt, "2026-10-12T09:00:00Z")

        let legacy = Data("""
        {"run_key":"k","run_id":"r","status":"WAITING_FOR_OWNER",
         "open_question":{"question_id":"q","seq":7,"prompt":"Choose a color"}}
        """.utf8)
        let previous = try JSONDecoder().decode(RunSummary.self, from: legacy)
        XCTAssertNil(previous.openQuestion?.options)
        XCTAssertNil(previous.wallUsedS)
        XCTAssertFalse(previous.isExplicitlyReadyForInitialStart)
    }

    func testOriginGuardAndPairingURIValidation() throws {
        XCTAssertEqual(try OriginGuard.normalize("https://mini.tailnet.ts.net:443"), "https://mini.tailnet.ts.net")
        XCTAssertEqual(try OriginGuard.normalize("http://127.0.0.1:8787"), "http://127.0.0.1:8787")

        XCTAssertThrowsError(try OriginGuard.normalize("http://remote.example.com:8787"))
        XCTAssertThrowsError(try OriginGuard.normalize("https://user:pass@mini.ts.net"))
        XCTAssertThrowsError(try OriginGuard.normalize("https://mini.ts.net/api"))

        let future = ISO8601DateFormatter().string(from: Date().addingTimeInterval(300))
        let uri = "nestra://pair?v=1&origin=https%3A%2F%2Fmini.tailnet.ts.net&node=node-abc123&code=PAIR-123456&scopes=read%2Cdecide&exp=\(future)&label=iPhone"
        let parsed = try PairingURIParser.parse(uri)
        XCTAssertEqual(parsed.version, 1)
        XCTAssertEqual(parsed.origin, "https://mini.tailnet.ts.net")
        XCTAssertEqual(parsed.nodeId, "node-abc123")
        XCTAssertEqual(parsed.code, "PAIR-123456")
        XCTAssertEqual(parsed.scopes, ["decide", "read"])

        let inspection = uri.replacingOccurrences(of: "scopes=read", with: "scopes=read%2Ccode_read")
        XCTAssertEqual(try PairingURIParser.parse(inspection).scopes, ["code_read", "decide", "read"])
        XCTAssertThrowsError(try PairingURIParser.parse(inspection.replacingOccurrences(of: "code_read", with: "code_write")))

        // Expired code must fail closed
        let past = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-60))
        let expiredURI = "nestra://pair?v=1&origin=https%3A%2F%2Fmini.tailnet.ts.net&node=node-abc123&code=PAIR-123456&scopes=read&exp=\(past)"
        XCTAssertThrowsError(try PairingURIParser.parse(expiredURI)) { err in
            XCTAssertEqual(err as? NestraError, .expiredPairingCode)
        }

        // Wrong version must fail closed
        XCTAssertThrowsError(try PairingURIParser.parse("nestra://pair?v=2&origin=https%3A%2F%2Fmini.ts.net&node=n&code=123456"))
    }

    func testNotificationDeduplicationIsZeroContent() async {
        let dedup = NotificationDeduplicator()
        let first = await dedup.nextPayloadIfNew(nodeId: "node-1", notificationId: "q1-5")
        XCTAssertNotNil(first)
        XCTAssertEqual(first?.body, "Nestra czeka na decyzję")
        XCTAssertEqual(first?.opaqueNotificationId, "q1-5")

        // Exact duplicate suppressed
        let dup = await dedup.nextPayloadIfNew(nodeId: "node-1", notificationId: "q1-5")
        XCTAssertNil(dup)

        // Different node with same opaque ID still delivered
        let otherNode = await dedup.nextPayloadIfNew(nodeId: "node-2", notificationId: "q1-5")
        XCTAssertNotNil(otherNode)
    }

    func testPythonQRMatrixDecodesWithAppleCoreImage() throws {
        #if canImport(CoreImage)
        let scriptsDir = repoRoot().appendingPathComponent("skill/scripts").path
        let sampleURI = "nestra://pair?v=1&origin=https%3A%2F%2Fnode.tailnet.ts.net&node=node-1234abcd&code=PAIR-998877&scopes=read%2Cdecide&exp=2099-01-01T00%3A00%3A00Z"

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [
            "-c",
            """
            import json, sys
            sys.path.insert(0, sys.argv[1])
            import nestra_qr as nqr
            print(json.dumps(nqr.encode_qr_matrix(sys.argv[2])))
            """,
            scriptsDir,
            sampleURI,
        ]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        try proc.run()
        proc.waitUntilExit()
        XCTAssertEqual(proc.terminationStatus, 0)

        let raw = outPipe.fileHandleForReading.readDataToEndOfFile()
        let matrix = try JSONDecoder().decode([[Int]].self, from: raw)
        let size = matrix.count
        let quiet = 4
        let scale = 6
        let dim = (size + quiet * 2) * scale
        var pixels = [UInt8](repeating: 255, count: dim * dim * 4)
        for r in 0..<size {
            for c in 0..<size where matrix[r][c] == 1 {
                for dy in 0..<scale {
                    for dx in 0..<scale {
                        // CIImage(bitmapData:) is bottom-up, so invert Y to avoid mirroring the QR code.
                        let py = dim - 1 - ((r + quiet) * scale + dy)
                        let px = (c + quiet) * scale + dx
                        let idx = (py * dim + px) * 4
                        pixels[idx] = 0
                        pixels[idx + 1] = 0
                        pixels[idx + 2] = 0
                        pixels[idx + 3] = 255
                    }
                }
            }
        }
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        let data = Data(pixels)
        let ciImage = CIImage(
            bitmapData: data,
            bytesPerRow: dim * 4,
            size: CGSize(width: dim, height: dim),
            format: .RGBA8,
            colorSpace: colorSpace
        )
        let detector = try XCTUnwrap(CIDetector(ofType: CIDetectorTypeQRCode, context: nil, options: [CIDetectorAccuracy: CIDetectorAccuracyHigh]))
        let features = detector.features(in: ciImage).compactMap { $0 as? CIQRCodeFeature }
        XCTAssertEqual(features.first?.messageString, sampleURI, "Apple CoreImage CIDetector must scan Python stdlib QR verbatim!")
        #endif
    }

    func testCrossOriginRedirectIsBlockedAndNeverLeaksBearerToken() async throws {
        let script = """
        import http.server, json, sys
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "https://evil.example/steal")
                self.end_headers()
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        print(json.dumps({"port": srv.server_port}), flush=True)
        srv.serve_forever()
        """
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", script]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        try proc.run()
        defer { proc.terminate() }

        let lineData = outPipe.fileHandleForReading.availableData
        let info = try JSONSerialization.jsonObject(with: lineData) as? [String: Any]
        let port = try XCTUnwrap(info?["port"] as? Int)

        let store = InMemoryTokenStore()
        try store.saveToken("secret-bearer-token", for: "node-redir")
        let client = try NestraAPIClient(nodeId: "node-redir", origin: "http://127.0.0.1:\(port)", tokenStore: store)

        do {
            _ = try await client.fetchHealth()
            XCTFail("Expected cross-origin redirect to be blocked")
        } catch let err as NestraError {
            if case .redirectBlocked(let dest) = err {
                XCTAssertTrue(dest.contains("evil.example"))
            } else {
                XCTFail("Expected .redirectBlocked, got \(err)")
            }
        }
    }
}

@MainActor
struct TurnReadRecoveryTests {
    @Test func transientFailuresRecover() async throws {
        var attempts = 0
        let response = try await NestraCoordinator.recoverTurnRead(delays: [.zero, .zero]) {
            attempts += 1
            if attempts == 1 { throw NestraError.networkFailure("offline") }
            if attempts == 2 { throw NestraError.httpError(503, "busy") }
            let data = Data(#"{"node_id":"mac","turn":{"turn_id":"t","thread_id":"th","created_at":"now","updated_at":"now","status":"completed"},"events":[]}"#.utf8)
            return try JSONDecoder().decode(TurnStatusResponse.self, from: data)
        }
        #expect(attempts == 3)
        #expect(response.turn.status == "completed")
    }

    @Test func boundedRetriesAndPermanentErrors() async throws {
        for (failure, limit) in [(NestraError.requestTimedOut, 3), (.permissionsChanged, 1),
                                 (.unauthorized("revoked"), 1), (.httpError(404, "unknown"), 1),
                                 (.redirectBlocked("redirect"), 1)] {
            var attempts = 0
            do {
                _ = try await NestraCoordinator.recoverTurnRead(delays: [.zero, .zero]) {
                    attempts += 1
                    throw failure
                }
                Issue.record("Expected read failure")
            } catch let error as NestraError {
                #expect(error == failure)
            }
            #expect(attempts == limit)
        }
    }

    @Test func cancelledReadCannotRetry() async throws {
        let attempts = try await Task { @MainActor in
            var count = 0
            do {
                _ = try await NestraCoordinator.recoverTurnRead(delays: [.zero]) {
                    count += 1
                    withUnsafeCurrentTask { $0?.cancel() }
                    throw NestraError.requestTimedOut
                }
                Issue.record("Expected cancellation")
            } catch is CancellationError {}
            return count
        }.value
        #expect(attempts == 1)
    }
}

// Each integration case owns its server, pairing and temporary repository.
// Swift Testing can run them concurrently while the slow model is thinking.
struct NestraLiveTests {
    private func withLiveServer(_ body: (PairingPayload) async throws -> Void) async throws {
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = [repoRoot().appendingPathComponent("tests/nestra_live_contract.py").path, "serve"]
        var environment = ProcessInfo.processInfo.environment
        environment.removeValue(forKey: "NESTRA_CHAT_LLM_DISABLED")
        server.environment = environment
        let input = Pipe(), output = Pipe()
        server.standardInput = input
        server.standardOutput = output
        try server.run()
        defer {
            try? input.fileHandleForWriting.close()
            server.waitUntilExit()
            #expect(server.terminationStatus == 0)
        }

        var uri = Data()
        while let byte = output.fileHandleForReading.readData(ofLength: 1).first, byte != 10 {
            uri.append(byte)
        }
        let payload = try PairingURIParser.parse(String(decoding: uri, as: UTF8.self))
        try await body(payload)
    }

    // The live maps fixture checks exact file contents with a custom command.
    // Verify the mobile refusal, then exercise the separate Mac owner review
    // on this disposable loopback host before the paired client starts the run.
    private static func approveFixture(_ api: NestraAPIClient, _ draft: PlanDraft,
                                       runId: String) async throws -> DraftApprovalResult {
        if draft.executionGate == "ready" {
            return try await api.approveDraft(draft, runId: runId)
        }
        try #require(draft.executionGate == "manual_review_required")
        do {
            _ = try await api.approveDraft(draft, runId: runId)
            Issue.record("Mobile approval must reject custom verification checks")
            throw CancellationError()
        } catch NestraError.manualReviewRequired(let reason) {
            #expect(reason == draft.executionGateReason)
        }
        let origin = api.approvedOrigin
        try #require(URL(string: origin)?.host == "127.0.0.1")
        let (data, _) = try await URLSession.shared.data(from: URL(string: origin + "/api/csrf")!)
        struct Session: Decodable { let csrf_token: String }
        let csrf = try JSONDecoder().decode(Session.self, from: data).csrf_token
        var request = URLRequest(url: URL(string: origin + "/api/v1/drafts/\(draft.id)/approve")!)
        request.httpMethod = "POST"
        request.setValue(origin, forHTTPHeaderField: "Origin")
        request.setValue(csrf, forHTTPHeaderField: "X-Nestra-CSRF")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode([
            "node_id": draft.nodeId, "plan_sha256": draft.planSha256,
            "base_commit": draft.baseCommit, "run_id": runId
        ])
        let (result, response) = try await URLSession.shared.data(for: request)
        try #require((response as? HTTPURLResponse)?.statusCode == 201)
        let approval = try JSONDecoder().decode(DraftApprovalResult.self, from: result)
        try #require(approval.approved && approval.runId == runId && !approval.runKey.isEmpty)
        return approval
    }

    @Test func testSlowLLMRequestsSurviveHostThinkingWhilePollsStayFast() async throws {
        try await withLiveServer { payload in
            let tokens = InMemoryTokenStore()
            let node = try await NestraAPIClient.completePairing(payload: payload, deviceLabel: "Phone", tokenStore: tokens)
            let api = try NestraAPIClient(nodeId: node.id, origin: node.origin, tokenStore: tokens)
            let draft = try await api.createPlanDraft(projectId: "maps", vision: "Save offline maps")
            let run = try await Self.approveFixture(api, draft, runId: "slow-test")
            let idea = try await api.createIdea(projectId: "maps", text: "Store tiles offline")
            let thread = try await api.createChatThread(title: "Routes", projectId: "maps")
            let planThread = try await api.createChatThread(title: "Plan", projectId: "maps")
            _ = try await api.sendChatMessage(threadId: planThread.id, message: "Cache the route, slow plan")

            let start = ContinuousClock.now
            // Check each elapsed time independently. One slow request must not mask
            // another fixture accidentally returning inside the old 20-second limit.
            @Sendable func delayed<T>(_ seconds: Int, _ request: () async throws -> T) async rethrows -> T {
                let began = ContinuousClock.now
                let result = try await request()
                #expect(ContinuousClock.now - began >= .seconds(seconds))
                return result
            }
            async let consult = delayed(36) {
                try await api.sendConsult(runKey: run.runKey, message: "slow response")
            }
            async let chat = delayed(25) {
                try await api.sendChatMessage(threadId: thread.id, message: "Cache the route, slow response")
            }
            async let vision = delayed(25) {
                try await api.createPlanDraft(projectId: "maps", vision: "Save offline maps, slow response")
            }
            async let plan = api.createPlanFromChatThread(threadId: planThread.id, projectId: "maps")
            async let ideas = api.exploreIdeas(projectId: "maps", ideaIds: [idea.idea.id], question: "slow response")

            #expect(api.session.configuration.timeoutIntervalForRequest == 20)
            #expect(api.llmSession.configuration.timeoutIntervalForRequest == 90)
            var requests: [URLRequest] = []
            while requests.count < 5 && ContinuousClock.now < start + .seconds(5) {
                try await Task.sleep(for: .milliseconds(50))
                requests = await api.llmSession.allTasks.compactMap(\.originalRequest)
            }
            #expect(requests.map(\.timeoutInterval) == Array(repeating: 90, count: 5))
            let polled = try await api.fetchRuns()
            #expect(polled.map(\.runKey) == [run.runKey])
            #expect(ContinuousClock.now - start < .seconds(20))
            let replies = try await (consult, chat, vision, plan, ideas)
            #expect(replies.0.modelStatus == "llm")
            #expect(replies.0.reply == "Maps are ready.")
            #expect(replies.1.map(\.role) == [.user, .assistant])
            #expect(replies.1.last?.content == "Choose a map format.")
            let history = try await api.listChatMessages(threadId: thread.id)
            #expect(history == replies.1)
            #expect(replies.2.plannerStatus == "llm")
            #expect(replies.3.plannerStatus == "llm")
            #expect(replies.4.exchange.reply == "Try a local tile pack.")
        }
    }

    @Test func testLivePermissionSyncDowngradeAndRevocation() async throws {
        try await withLiveServer { payload in
            try await Self.verifyPermissionSync(payload)
        }
    }

    @MainActor
    private static func verifyPermissionSync(_ payload: PairingPayload) async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let cache = OfflineSummaryCache(directory: directory)
        let tokens = InMemoryTokenStore()
        let metadata = InMemoryMetadataStore()
        let coordinator = NestraCoordinator(tokenStore: tokens, metadataStore: metadata, biometricGate: MockBiometricGate(), cache: cache)
        let original = try await coordinator.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
        let credential = try #require(try tokens.loadToken(for: original.id))
        let api = try coordinator.client(for: original)
        #expect(!original.hasScope("code_read"))

        // Only the test's loopback Mac session can edit the paired phone's role.
        let (data, _) = try await URLSession.shared.data(from: URL(string: "\(original.origin)/api/csrf")!)
        struct Session: Decodable { let csrf_token: String }
        let csrf = try JSONDecoder().decode(Session.self, from: data).csrf_token
        func changeRole(_ role: String?) async throws {
            let action = role == nil ? "revoke" : "scopes"
            let path = "/api/v1/devices/\(original.deviceId)/\(action)"
            var request = URLRequest(url: URL(string: original.origin + path)!)
            request.httpMethod = "POST"
            request.setValue(original.origin, forHTTPHeaderField: "Origin")
            request.setValue(csrf, forHTTPHeaderField: "X-Nestra-CSRF")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(role.map { ["role": $0] } ?? [:])
            let (_, response) = try await URLSession.shared.data(for: request)
            try #require((response as? HTTPURLResponse)?.statusCode == 200)
        }

        try await changeRole("owner")
        await coordinator.refreshNode(original)
        let owner = try #require(coordinator.nodes.first)
        #expect(owner.roleTitle == "Owner")
        #expect(owner.hasScope("code_read"))
        #expect(owner.permissionsRevision > original.permissionsRevision)
        #expect(owner.pairedAt == original.pairedAt)
        #expect(metadata.loadNodes() == [owner])
        #expect(try tokens.loadToken(for: owner.id) == credential)

        let draft = try await api.createPlanDraft(projectId: "maps", vision: "Save offline maps")
        let run = try await Self.approveFixture(api, draft, runId: "permission-sync")
        _ = try await api.startRun(runKey: run.runKey)
        let deadline = ContinuousClock.now + .seconds(15)
        while try await api.fetchRunDetail(runKey: run.runKey).status != "WAITING_FOR_OWNER" {
            guard ContinuousClock.now < deadline else { throw CancellationError() }
            try await Task.sleep(for: .milliseconds(100))
        }
        await coordinator.refreshAll()
        #expect(!coordinator.inboxItems.isEmpty)
        #expect(coordinator.draftsByNode[owner.id]?.isEmpty == false)

        let thread = try await api.createChatThread(title: "Inspect code", projectId: "maps")
        #if os(macOS)
        let endpoint = try #require(URL(string: owner.origin)?.port)
        let local = try await NestraAPIClient.localOwner(port: endpoint)
        let workspace = try await local.fetchWorkspace(threadId: thread.id)
        #expect(workspace.projectUid == thread.projectUid)
        #expect(workspace.nodeId == owner.nodeId)
        let newChat = try await local.createChatThread(title: "From Mac", projectId: "maps")
        let mobileWorkspace = try await api.fetchWorkspace(threadId: newChat.id)
        #expect(mobileWorkspace.projectUid == workspace.projectUid)
        #endif
        let submitted = try await api.submitTurn(threadId: thread.id, message: "Cache the route",
                                                  clientTurnId: UUID().uuidString)
        try #require(submitted.turn.codeReadEnabled)

        // The first event establishes that this exact stream is already listening.
        var events = api.streamEvents(runKey: run.runKey).makeAsyncIterator()
        let first = try await events.next()
        try #require(first != nil)
        try await changeRole("advisor")
        do {
            while try await events.next() != nil {}
            Issue.record("Expected a permission-change control frame")
        } catch NestraError.permissionsChanged {}
        #expect(coordinator.nodes.first?.roleTitle == "Advisor")
        #expect(coordinator.nodes.first?.hasScope("code_read") == false)
        #expect(coordinator.inboxItems.isEmpty)

        do {
            _ = try await coordinator.listChatMessages(on: owner, threadId: thread.id)
            Issue.record("An advisor cannot read a code-backed thread")
        } catch NestraError.forbidden {}
        do {
            var protected = api.streamTurnEvents(threadId: thread.id, turnId: submitted.turn.id).makeAsyncIterator()
            _ = try await protected.next()
            Issue.record("The turn stream must map HTTP 403 to forbidden")
        } catch NestraError.forbidden {}
        #expect(coordinator.nodeStatuses[owner.id]?.online == true)
        #expect(coordinator.nodeStatuses[owner.id]?.unauthorized == false)

        try await changeRole("viewer")
        do {
            _ = try await api.createChatThread()
            Issue.record("Viewer must not create chat threads")
        } catch NestraError.forbidden {}
        let viewer = try #require(coordinator.nodes.first)
        #expect(viewer.roleTitle == "Viewer")
        #expect(viewer.permissionsRevision > owner.permissionsRevision)
        #expect(viewer.pairedAt == owner.pairedAt)
        #expect(metadata.loadNodes() == [viewer])
        #expect(coordinator.nodeStatuses[viewer.id]?.online == true)
        #expect(coordinator.nodeStatuses[viewer.id]?.unauthorized == false)
        #expect(coordinator.nodeStatuses[viewer.id]?.errorMessage?.contains("permission") == true)
        #expect(coordinator.draftsByNode[viewer.id] == nil)
        #expect(coordinator.inboxItems.isEmpty)
        #expect(!coordinator.runs.isEmpty)
        #expect(await cache.load(nodeId: viewer.id)?.inbox.isEmpty == true)
        await coordinator.refreshDrafts(for: owner)
        #expect(coordinator.draftsByNode[viewer.id] == nil)

        try await changeRole("owner")
        await coordinator.refreshNode(original)
        let live = try #require(coordinator.nodes.first)
        _ = try await coordinator.captureIdea(on: live, projectId: "maps", text: "Cache regions")
        #expect(!coordinator.ideasByProject.isEmpty)
        #expect(!coordinator.inboxItems.isEmpty)
        #expect(coordinator.draftsByNode[live.id]?.isEmpty == false)
        try await changeRole(nil)
        await coordinator.refreshAll()
        #expect(coordinator.nodeStatuses[live.id]?.unauthorized == true)
        #expect(coordinator.nodeStatuses[live.id]?.usingOfflineCache == false)
        #expect(coordinator.runs.isEmpty && coordinator.inboxItems.isEmpty)
        #expect(coordinator.ideasByProject.isEmpty && coordinator.draftsByNode.isEmpty)
        #expect(coordinator.projectsByNode.isEmpty)
        #expect(await cache.load(nodeId: live.id) == nil)
    }

    @Test func testArchivingQueuedDecisionClearsWaitingNoticeAndOfflineInbox() async throws {
        try await withLiveServer { payload in
            try await Self.verifyQueuedArchive(payload)
        }
    }

    @MainActor
    private static func verifyQueuedArchive(_ payload: PairingPayload) async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let cache = OfflineSummaryCache(directory: directory)
        let biometrics = MockBiometricGate()
        let coordinator = NestraCoordinator(
            tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(),
            biometricGate: biometrics, cache: cache
        )
        let node = try await coordinator.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
        let api = try coordinator.client(for: node)
        let draft = try await api.createPlanDraft(projectId: "maps", vision: "Save offline maps")
        let run = try await Self.approveFixture(api, draft, runId: "queued-archive")
        _ = try await api.startRun(runKey: run.runKey)
        let deadline = ContinuousClock.now + .seconds(15)
        while try await api.fetchRunDetail(runKey: run.runKey).status != "WAITING_FOR_OWNER" {
            guard ContinuousClock.now < deadline else { throw CancellationError() }
            try await Task.sleep(for: .milliseconds(100))
        }
        await coordinator.refreshNode(node)
        let item = try #require(coordinator.inboxItems.first)
        _ = try await coordinator.submitDecision(item: item, answer: "MBTiles", resume: false)
        #expect(coordinator.pendingDecisionCount == 1)
        let before = await cache.load(nodeId: node.id)
        #expect(before?.inbox.map(\.runKey) == [run.runKey])
        try await coordinator.authorization.change(to: .strict)
        let priorCalls = biometrics.callCount
        biometrics.setApproved(false)
        do {
            try await coordinator.archiveRun(node: node, runKey: run.runKey)
            Issue.record("Archive must wait for device authentication")
        } catch NestraError.biometricsFailed {}
        #expect(biometrics.callCount == priorCalls + 1)
        #expect(coordinator.pendingDecisionCount == 1)
        #expect(coordinator.runs.map(\.run.runKey) == [run.runKey])
        let stillVisible = try await api.fetchRuns()
        #expect(stillVisible.map(\.runKey) == [run.runKey])

        biometrics.setApproved(true)
        let result = try await coordinator.archiveRun(node: node, runKey: run.runKey)
        #expect(biometrics.callCount == priorCalls + 2)
        #expect(result.archived == true)
        #expect(result.runKey == run.runKey)
        #expect(coordinator.runs.isEmpty)
        let visible = try await api.fetchRuns()
        #expect(visible.isEmpty)
        #expect(coordinator.pendingDecisionCount == 0)
        #expect(coordinator.recentlyCommittedDecisions.isEmpty)
        #expect(coordinator.inboxItems.isEmpty)
        let after = await cache.load(nodeId: node.id)
        #expect(after?.runs.count == 0)
        #expect(after?.inbox.count == 0)
        let live = try await api.fetchInbox()
        #expect(live.isEmpty)
    }

    @Test func testFullAPIClientContractAgainstRealLiveNestraServer() async throws {
        try await withLiveServer(verifyLiveContract)
    }

    private func verifyLiveContract(_ payload: PairingPayload) async throws {
        let tokens = InMemoryTokenStore()
        let node = try await NestraAPIClient.completePairing(payload: payload, deviceLabel: "Phone", tokenStore: tokens)
        let api = try NestraAPIClient(nodeId: node.nodeId, origin: node.origin, tokenStore: tokens)
        let health = try await api.fetchHealth()
        #expect(health.ok)
        #expect(health.nodeId == payload.nodeId)
        let projects = try await api.fetchProjects()
        #expect(projects.map(\.projectId) == ["maps"])
        let project = try #require(projects.first)
        #expect(project.name == "Route Maps")
        let projectUID = try #require(project.projectUid)

        let registration = try await api.registerPushToken(String(repeating: "ab", count: 32), environment: "sandbox")
        #expect(registration.registered)
        #expect(registration.environment == "sandbox")
        let push = try await api.fetchPushStatus()
        #expect(push == registration)
        let removed = try await api.unregisterPushToken()
        #expect(!removed.registered)
        let unregistered = try await api.fetchPushStatus()
        #expect(unregistered == removed)

        let captured = try await api.createIdea(projectId: project.id, text: "Store tiles offline")
        #expect(captured.created)
        let ideas = try await api.fetchIdeas(projectId: project.id)
        #expect(ideas.projectUid == projectUID)
        #expect(ideas.ideas.map(\.id) == [captured.idea.id])
        #expect(ideas.ideas.first?.text == "Store tiles offline")
        let exploration = try await api.exploreIdeas(projectId: project.id, ideaIds: [captured.idea.id])
        #expect(exploration.exchange.reply == "Try a local tile pack.")
        #expect(!exploration.exchange.authorizedExecution)
        let candidate = try await api.updateIdeaState(projectId: project.id, ideaId: captured.idea.id,
                                                     state: "candidate", candidateVersion: "v1")
        #expect(candidate.candidateVersion == "v1")
        let settings = try await api.setIdeaCaptureMuted(projectId: project.id, muted: true)
        #expect(settings.ideaCaptureMuted)
        let vision = try await api.createPlanDraft(projectId: project.id, vision: "Save offline maps",
                                                   sourceIdeaIds: [candidate.id])
        #expect(vision.plannerStatus == "llm")
        let candidates = try await api.fetchIdeas(projectId: project.id, state: "candidate")
        #expect(candidates.ideaCaptureMuted)
        #expect(candidates.ideas.first?.linkedDraftIds == [vision.id])

        let thread = try await api.createChatThread(title: "Routes", projectId: project.id)
        #expect(thread.projectUid == projectUID)

        let messages = try await api.sendChatMessage(threadId: thread.id, message: "Cache the route")
        #expect(messages.map(\.role) == [.user, .assistant])
        #expect(messages.map(\.content) == ["Cache the route", "Choose a map format."])
        let stored = try await api.listChatMessages(threadId: thread.id)
        #expect(stored == messages)
        let draft = try await api.createPlanFromChatThread(threadId: thread.id, projectId: project.id)
        #expect(draft.goal == "Save offline maps")
        #expect(draft.plannerStatus == "llm")
        #expect(draft.baseCommit == project.headSha)
        #expect(!draft.approved)
        let threads = try await api.listChatThreads()
        #expect(threads.map(\.id) == [thread.id])
        #expect(threads.first?.linkedDraftIds == [draft.id])
        let drafts = try await api.listDrafts()
        #expect(Set(drafts.map(\.id)) == [vision.id, draft.id])
        let beforeApproval = try await api.fetchRuns()
        #expect(beforeApproval.isEmpty)

        // Wait for observed runner transitions, including process exit before resuming.
        func waitForRun(_ key: String, status: String, image: String? = nil) async throws -> RunDetail {
            let deadline = ContinuousClock.now + .seconds(15)
            while true {
                let detail = try await api.fetchRunDetail(runKey: key)
                if detail.status == status, image.map({ detail.evidence.images.contains($0) }) ?? true {
                    return detail
                }
                if ContinuousClock.now >= deadline {
                    Issue.record("Expected \(status), saw \(detail.status) for \(key): \(detail.reason ?? "")")
                    throw CancellationError()
                }
                try await Task.sleep(for: .milliseconds(100))
            }
        }

        let approval = try await Self.approveFixture(api, draft, runId: "offline")
        let key = approval.runKey
        let runs = try await api.fetchRuns()
        #expect(runs.map(\.runKey) == [key])
        #expect(runs.first?.status == "READY")
        let started = try await api.startRun(runKey: key)
        #expect(started.started == true)
        let waiting = try await waitForRun(key, status: "WAITING_FOR_OWNER")
        #expect(!waiting.isRunning)
        let report = try await api.fetchInterventionPatterns()
        #expect(report.nodeId == node.nodeId)
        #expect(report.ownerDecisions.first?.category == "owner_decision")
        #expect(report.ownerDecisions.first?.automatable == false)
        let filtered = try await api.fetchInterventionPatterns(projectId: project.id, projectUid: projectUID)
        #expect(filtered.delegatableFriction.first?.whyNeeded == "Missing SDK")
        #expect(filtered.delegatableFriction.first?.suggestedAutomation != nil)
        let other = try await api.fetchInterventionPatterns(projectId: project.id, projectUid: "different")
        #expect(other.delegatableFriction.isEmpty)
        #expect(other.recent?.isEmpty == true)
        #expect(filtered.projectUid == projectUID)
        #expect(filtered.recent?.first?.status == "waiting")
        #expect(filtered.recent?.last?.session == "1")
        let pattern = try #require(filtered.delegatableFriction.first)
        for expected in [true, false] {
            let saved = try await api.proposeInterventionIdea(
                projectId: project.id, projectUid: projectUID, fingerprint: pattern.fingerprint)
            #expect(saved == expected)
        }
        let inbox = try await api.fetchInbox()
        #expect(inbox.map(\.runKey) == [key])
        let question = try #require(inbox.first?.openQuestion)
        #expect(question.prompt == "Which map format?")

        // The model reads the open question from the live snapshot. Both entry fields
        // must survive the POST envelope and the independent history read.
        let consult = try await api.sendConsult(runKey: key, message: "What do I need to decide?")
        #expect(consult.question == "What do I need to decide?")
        #expect(consult.reply == "Which map format?")
        #expect(consult.modelStatus == "llm")
        #expect(!consult.authorizedExecution)
        let history = try await api.fetchChatHistory(runKey: key)
        #expect(history == [consult])

        let answer = try await api.submitDecisionAnswer(runKey: key, questionId: question.questionId,
                                                        answer: "MBTiles", expectedStateSeq: question.seq, resume: false)
        #expect(answer.deliveryState == .queued)
        let resumed = try await api.resumeRun(runKey: key)
        #expect(resumed.started == true)
        let completed = try await waitForRun(key, status: "COMPLETED")
        #expect(completed.milestonesDone == 1)
        #expect(!completed.hasLiveActivity)
        let emptyInbox = try await api.fetchInbox()
        #expect(emptyInbox.isEmpty)
        let changes = try await api.fetchRunChanges(runKey: key)
        #expect(changes.available)
        #expect(changes.baseSha == draft.baseCommit)
        #expect(changes.files.map(\.path) == ["format.txt"])
        #expect(changes.diffPreview.contains("+MBTiles"))

        let snapshot = Task {
            try await api.streamEvents(runKey: key).first { $0.event == "snapshot" }
        }
        let timeout = Task {
            try await Task.sleep(for: .seconds(5))
            snapshot.cancel()
        }
        defer { timeout.cancel() }
        let event = try await snapshot.value
        #expect(event?.id != nil)
        #expect(event?.data.contains(key) == true)

        // A separate run stays active until stopped, exercising the real SIGINT path.
        let second = try await Self.approveFixture(api, vision, runId: "stop-test")
        let launch = try await api.startRun(runKey: second.runKey)
        #expect(launch.started == true)
        let active = try await waitForRun(second.runKey, status: "RUNNING", image: "map.png")
        #expect(active.hasLiveActivity)
        do {
            try await api.archiveRun(runKey: second.runKey)
            Issue.record("An active run cannot be archived")
        } catch let error as NestraError {
            #expect(error == .httpError(409, "run_is_running"))
        }
        let streaming = Task {
            try await api.streamEvents(runKey: second.runKey).first {
                $0.liveActivityUpdate(nodeId: node.nodeId, runKey: second.runKey)?.liveActivity.last?.phase == "testing"
            }
        }
        let streamTimeout = Task {
            try await Task.sleep(for: .seconds(5))
            streaming.cancel()
        }
        defer { streamTimeout.cancel() }
        let frame = try await streaming.value
        let pulse = try #require(frame?.liveActivityUpdate(nodeId: node.nodeId, runKey: second.runKey))
        #expect(pulse.isRunning)
        #expect(pulse.liveActivity.last?.actor == "Astra")
        #expect(pulse.liveActivity.last?.summary == "Running tests")
        #expect(frame?.liveActivityUpdate(nodeId: node.nodeId, runKey: key) == nil)
        #expect(frame?.liveActivityUpdate(nodeId: "other", runKey: second.runKey) == nil)
        #expect(frame?.shouldTriggerDetailRefresh == false)
        let refreshed = try await api.fetchRunDetail(runKey: second.runKey)
        #expect(refreshed.liveActivity == pulse.liveActivity)
        #expect((try JSONDecoder().decode(RunDetail.self, from: JSONEncoder().encode(refreshed)).liveActivity == pulse.liveActivity))
        let fallback = try await api.sendConsult(runKey: second.runKey, message: "How is it going?")
        #expect(fallback.modelStatus == "model_unavailable")
        #expect(fallback.reply.contains("0 of 1"))
        for marker in ["**", "`", "RUNNING"] {
            #expect(!fallback.reply.contains(marker), "\(fallback.reply)")
        }
        let png = try await api.fetchEvidencePNG(runKey: second.runKey, filename: "map.png")
        #expect(png.count > 32)
        let stopped = try await api.stopRun(runKey: second.runKey)
        #expect(stopped.stopped == true)
        let interrupted = try await waitForRun(second.runKey, status: "INTERRUPTED")
        #expect(!interrupted.isRunning)
        #expect(interrupted.liveActivity.isEmpty)
    }

    @MainActor
    @Test func testLiveEndToEndAgainstRealNestraUIServer() async throws {
        let scriptsDir = repoRoot().appendingPathComponent("skill/scripts").path
        let harness = #"""
        import json, os, shutil, subprocess, sys, tempfile, threading
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import nestra_qr as nqr, nestra_run as nr, nestra_ui as ui

        tmp = Path(tempfile.mkdtemp(prefix="nestra-swift-e2e-"))
        repo = tmp / "demo_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
        (repo / "README.md").write_text("# Swift E2E\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

        plan_file = tmp / "plan.json"
        plan_file.write_text(json.dumps({
            "schema_version": "0.6",
            "goal": "Swift E2E Mobile Verification",
            "criteria": [{"id": "C1", "text": "choice.txt exists", "check": ["python3", "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('choice.txt').is_file() else 1)"]}],
            "limits": {"wall_s": 120, "sessions": 4, "retries": 4, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Wait for phone decision", "task": "Ask owner", "covers": ["C1"], "risk": []}],
        }), encoding="utf-8")

        runs_root = tmp / "runs"
        auth_dir = tmp / "auth"
        os.environ["NESTRA_AUTH_DIR"] = str(auth_dir)
        app = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_file), run_id="mobile-e2e")
        st_dir = Path(app["state_dir"])
        (st_dir / "evidence").mkdir(parents=True, exist_ok=True)
        (st_dir / "evidence" / "living_eyes_desktop.png").write_bytes(ui.PWA_ICON_PNG)

        w = tmp / "worker.py"
        w.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "p = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer:' not in p:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-mob', 'prompt': 'Ship mobile build?', 'options': ['Ship it', 'Hold']}), encoding='utf-8')\n"
            "else:\n"
            "    Path('choice.txt').write_text('shipped\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc, _ = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w)], push_notifier=lambda: None)
        assert rc == nr.EXIT_WAITING, rc

        srv, url = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
        srv.worker_argv = [sys.executable, str(w)]
        srv.project_registry.register(project_id="demo-proj", repo_path=repo, label="Demo Mobile Project")
        ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"], label="iPhone Test")
        origin = f"http://127.0.0.1:{srv.server_port}"
        pair_uri = nqr.build_pairing_uri(origin=origin, node_id=srv.node_id, code=ch["code"], scopes=ch["scopes"], expires_at=ch["expires_at"], label="iPhone Test")

        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        print(json.dumps({
            "origin": origin,
            "node_id": srv.node_id,
            "pair_uri": pair_uri,
            "run_key": app["run_key"],
            "auth_dir": str(auth_dir),
            "state_dir": str(st_dir),
            "worker": str(w),
            "tmp": str(tmp),
        }), flush=True)

        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "commit_decision":
                rc2, _ = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w)], push_notifier=lambda: None)
                # Simulate one detail response lagging behind the updated inbox.
                live_detail = ui.get_run_detail
                def delayed_detail(root, key):
                    result = live_detail(root, key)
                    result["answered_questions"] = {}
                    result["committed_answers_by_idem"] = {}
                    return result
                ui.get_run_detail = delayed_detail
                print(json.dumps({"rc": rc2}), flush=True)
            elif cmd == "publish_confirmation":
                ui.get_run_detail = live_detail
                print(json.dumps({"ready": True}), flush=True)
            elif cmd.startswith("revoke:"):
                dev_id = cmd.split(":", 1)[1]
                srv.device_store.revoke_device(dev_id)
                print(json.dumps({"revoked": True}), flush=True)
            elif cmd == "quit":
                break
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", harness, scriptsDir]
        proc.environment = ProcessInfo.processInfo.environment.merging(["NESTRA_CHAT_LLM_DISABLED": "1"]) { _, test in test }
        let outPipe = Pipe()
        let inPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardInput = inPipe
        try proc.run()
        defer {
            try? inPipe.fileHandleForWriting.close()
            proc.waitUntilExit()
            #expect(proc.terminationStatus == 0)
        }

        func readLineJSON() throws -> [String: Any] {
            var buf = Data()
            while true {
                let chunk = outPipe.fileHandleForReading.readData(ofLength: 1)
                if chunk.isEmpty { break }
                if chunk[0] == 0x0A { break }
                buf.append(chunk)
            }
            return try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        }

        let boot = try readLineJSON()
        let pairURI = try #require(boot["pair_uri"] as? String)
        let runKey = try #require(boot["run_key"] as? String)

        let tokenStore = InMemoryTokenStore()
        let metaStore = InMemoryMetadataStore()
        let biometrics = MockBiometricGate()
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent("nestra-cache-\(UUID().uuidString)")
        defer {
            if FileManager.default.fileExists(atPath: cacheDir.path) {
                try? FileManager.default.removeItem(at: cacheDir)
            }
        }
        let cache = OfflineSummaryCache(directory: cacheDir)

        let coord = NestraCoordinator(
            tokenStore: tokenStore,
            metadataStore: metaStore,
            biometricGate: biometrics,
            cache: cache
        )

        // 1) Parse versioned QR URI & pair after confirmation
        let payload = try PairingURIParser.parse(pairURI)
        let paired: PairedNodeConfig
        do {
            paired = try await coord.confirmAndCompletePairing(payload: payload, deviceLabel: "iPhone E2E")
        } catch {
            Issue.record("confirmAndCompletePairing failed: \(error)")
            return
        }
        #expect(paired.nodeId == payload.nodeId)
        #expect(coord.runs.count == 1)
        #expect(coord.inboxItems.count == 1)
        #expect(coord.inboxItems[0].deliveryState == .open)
        #expect(coord.inboxItems[0].item.openQuestion.options == ["Ship it", "Hold"])
        #expect(coord.runs.first?.run.wallUsedS != nil)
        #expect(coord.projectsByNode[paired.nodeId]?.first?.projectId == "demo-proj")

        // 2) Verify offline cache saved read-only summary with ZERO bearer tokens on disk
        #expect(coord.nodeStatuses[paired.nodeId]?.online == true, "Node error: \(coord.nodeStatuses[paired.nodeId]?.errorMessage ?? "none")")
        let cachedFile = cacheDir.appendingPathComponent("\(paired.nodeId).json")
        let cachedText = try String(contentsOf: cachedFile, encoding: .utf8)
        let storedToken = try #require(try tokenStore.loadToken(for: paired.nodeId))
        #expect(!cachedText.contains(storedToken), "Offline cache must NEVER contain Bearer tokens!")

        // 3) Verify Living Eyes PNG fetch & Run Detail & Changes
        let api = try coord.client(for: paired)
        let detail = try await api.fetchRunDetail(runKey: runKey)
        #expect(detail.runId == "mobile-e2e")
        #expect(detail.evidence.images == ["living_eyes_desktop.png"])
        let pngData = try await api.fetchEvidencePNG(runKey: runKey, filename: "living_eyes_desktop.png")
        #expect(pngData.count > 32)
        let changes = try await api.fetchRunChanges(runKey: runKey)
        #expect(changes.available)

        // 4) Verify SSE live stream delivers journal events with monotonic cursor IDs
        // A journal frame may precede the pipeline projection. Return as soon as both arrive.
        let sseTask = Task {
            var frames: [SSEEvent] = []
            for try await ev in api.streamEvents(runKey: runKey) {
                frames.append(ev)
                if frames.contains(where: { $0.event == "pipeline" }) &&
                    frames.contains(where: { $0.shouldTriggerDetailRefresh }) { break }
            }
            return frames
        }
        let streamDeadline = Task {
            try await Task.sleep(for: .seconds(api.session.configuration.timeoutIntervalForRequest))
            sseTask.cancel()
        }
        defer { streamDeadline.cancel() }
        let receivedSSE = try await sseTask.value
        streamDeadline.cancel()
        #expect(!receivedSSE.isEmpty, "SSE stream must emit initial journal events")
        #expect(receivedSSE.first?.id != nil)
        #expect(receivedSSE.contains { $0.shouldTriggerDetailRefresh })
        let card = try #require(detail.pipeline)
        let frame = try #require(receivedSSE.first { $0.event == "pipeline" })
        #expect(!frame.shouldTriggerDetailRefresh)
        #expect(frame.pipelineUpdate(nodeId: paired.nodeId, runKey: runKey)?.pipelineId == card.pipelineId)
        #expect(receivedSSE.allSatisfy { $0.event == "pipeline" || $0.shouldTriggerDetailRefresh })

        // 5) Consult (`chat` scope) & Plan Draft (`Vision -> Plan`)
        let consult = try await api.sendConsult(runKey: runKey, message: "What is the current status?")
        #expect(consult.question == "What is the current status?")
        #expect(!consult.reply.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        let history = try await api.fetchChatHistory(runKey: runKey)
        #expect(history == [consult])
        #expect(consult.reply.contains("Ship mobile build?"))
        #expect(!detail.hasLiveActivity, "An active event stream does not mean work is running")
        #expect(!consult.authorizedExecution)
        #expect(consult.modelStatus == "model_unavailable")

        let draft = try await api.createPlanDraft(projectId: "demo-proj", vision: "Add health badge. Verify badge rendering.")
        #expect(draft.nodeId == paired.nodeId)
        #expect(!draft.approved)

        biometrics.setApproved(false)
        // 6) Biometric gate MUST block mutations when rejected (zero network call!)
        do {
            _ = try await coord.submitDecision(item: coord.inboxItems[0], answer: "Ship it", resume: false)
            Issue.record("Biometrics rejection must block decision submission")
        } catch let err as NestraError {
            if case .biometricsFailed = err {} else { Issue.record("Expected .biometricsFailed, got \(err)") }
        }
        #expect(biometrics.callCount == 2) // Pairing and the rejected answer

        // 7) Biometrics approved -> submit decision -> explicitly `queued (202)` -> runner commits -> inbox clears!
        biometrics.setApproved(true)
        let ansRes = try await coord.submitDecision(item: coord.inboxItems[0], answer: "Ship it", resume: false)
        #expect(ansRes.deliveryState == .queued)
        #expect(coord.pendingDecisionCount == 1)
        #expect(coord.recentlyCommittedDecisions.isEmpty)
        #expect(coord.inboxItems.first?.deliveryState == .queued)

        // Approve draft with biometrics enabled
        let draftApproval = try await coord.approveDraft(node: paired, draft: draft, runId: "from-mobile-1", startImmediately: false)
        #expect(draftApproval.approved)

        // Runner commits the queued decision -> inbox clears AND coordinator explicitly surfaces committed confirmation!
        inPipe.fileHandleForWriting.write(Data("commit_decision\n".utf8))
        let commitReply = try readLineJSON()
        #expect(commitReply["rc"] as? Int == 0)
        await coord.refreshAll()
        #expect(coord.inboxItems.isEmpty)
        #expect(coord.pendingDecisionCount == 1)
        #expect(coord.recentlyCommittedDecisions.isEmpty, "A missing question alone cannot confirm delivery")
        inPipe.fileHandleForWriting.write(Data("publish_confirmation\n".utf8))
        #expect((try readLineJSON()["ready"] as? Bool == true))
        await coord.refreshAll()
        #expect(coord.inboxItems.isEmpty, "Committed decision must clear Decision Inbox")
        #expect(coord.pendingDecisionCount == 0)
        #expect(coord.recentlyCommittedDecisions.count == 1, "Runner commit must be explicitly visible!")
        #expect(coord.recentlyCommittedDecisions.first?.questionId == "q-mob")
        #expect(coord.recentlyCommittedDecisions.first?.answer == "Ship it")
        #expect(coord.recentlyCommittedDecisions.first?.wasSuperseded == false)

        // Completed runs acknowledge resume without launching, and stop without signalling.
        let finished = try await api.fetchRunDetail(runKey: runKey)
        #expect(!finished.hasLiveActivity)
        #expect(finished.status == "COMPLETED")
        let resume = try await api.resumeRun(runKey: runKey)
        #expect(resume.noop == true)
        #expect(resume.runKey == runKey)
        let beforeOrganization = biometrics.callCount
        biometrics.setApproved(false)
        let stop = try await coord.triggerRunAction(node: paired, runKey: runKey, action: "stop")
        #expect(stop.stopped == false)
        let before = try await api.fetchRuns()
        #expect(before.contains { $0.runKey == runKey })
        let priorSnapshot = await cache.load(nodeId: paired.id)
        let archived = try await coord.archiveRun(node: paired, runKey: runKey)
        #expect(biometrics.callCount == beforeOrganization)
        #expect(archived.archived == true)
        let remaining = before.filter { $0.runKey != runKey }.map(\.runKey)
        #expect(remaining == [draftApproval.runKey])
        #expect(coord.runs.map(\.run.runKey) == remaining)
        try await cache.save(#require(priorSnapshot), generation: 1)
        let cached = await cache.load(nodeId: paired.id)
        #expect(cached?.runs.map(\.runKey) == remaining)
        let live = try await api.fetchRuns()
        #expect(live.map(\.runKey) == remaining)

        // 8) Revoke device -> next request MUST fail with `.unauthorized` (401)
        inPipe.fileHandleForWriting.write(Data("revoke:\(paired.deviceId)\n".utf8))
        _ = try readLineJSON()
        do {
            _ = try await api.fetchHealth()
            Issue.record("Revoked token must fail with 401 unauthorized")
        } catch let err as NestraError {
            if case .unauthorized = err {} else { Issue.record("Expected .unauthorized, got \(err)") }
        }
        await coord.refreshNode(paired)
        #expect(coord.nodeStatuses[paired.id]?.unauthorized == true)
        #expect(coord.nodeStatuses[paired.id]?.usingOfflineCache == false)
        #expect(coord.runs.isEmpty)
        #expect(coord.inboxItems.isEmpty)
        #expect(coord.recentlyCommittedDecisions.isEmpty)
        #expect(coord.projectsByNode[paired.id] == nil)
        #expect(coord.draftsByNode[paired.id] == nil)
        #expect(await cache.load(nodeId: paired.id) == nil)
    }

    @MainActor
    @Test func testCompetingDecisionShowsAuthoritativeRunnerAnswerNotSupersededSubmission() async throws {
        let scriptsDir = repoRoot().appendingPathComponent("skill/scripts").path
        let harness = #"""
        import json, shutil, subprocess, sys, tempfile, threading
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import nestra_qr as nqr, nestra_run as nr, nestra_ui as ui

        tmp = Path(tempfile.mkdtemp(prefix="nestra-compete-"))
        repo = tmp / "r"; repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
        pf = tmp / "plan.json"
        pf.write_text(json.dumps({
            "schema_version": "0.6", "goal": "Competing answers",
            "criteria": [{"id": "C1", "text": "out.txt exists", "check": ["python3", "-c", "import pathlib, sys; sys.exit(0 if pathlib.Path('out.txt').is_file() else 1)"]}],
            "limits": {"wall_s": 120, "sessions": 4, "retries": 4, "session_s": 60},
            "permissions": {"allowed_scope": ["worktree"]},
            "milestones": [{"id": "M1", "title": "Ask", "task": "Ask", "covers": ["C1"], "risk": []}],
        }), encoding="utf-8")
        runs_root = tmp / "runs"; auth_dir = tmp / "auth"
        app = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(pf), run_id="compete-1")
        st_dir = Path(app["state_dir"])
        w = tmp / "w.py"
        w.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "p = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer: Later question' in p:\n"
            "    Path('out.txt').write_text('done\\n', encoding='utf-8')\n"
            "elif 'Owner answer: Hold' in p:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q1', 'prompt': 'Second reused q1?'}), encoding='utf-8')\n"
            "else:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q1', 'prompt': 'Hold or Ship?'}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        rc, out = nr.execute_run(state_dir=st_dir, is_resume=False, worker_argv=[sys.executable, str(w)], push_notifier=lambda: None)
        assert rc == nr.EXIT_WAITING
        # Competing device queues "Hold" FIRST for seq1!
        nr.enqueue_owner_decision(st_dir, question_id="q1", answer="Hold", expected_state_seq=out["open_question"]["seq"], idempotency_key="idem-winner-hold")
        srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
        ch = srv.device_store.create_pairing_challenge(scopes=["read", "decide"], label="Phone")
        origin = f"http://127.0.0.1:{srv.server_port}"
        pair_uri = nqr.build_pairing_uri(origin=origin, node_id=srv.node_id, code=ch["code"], scopes=ch["scopes"], expires_at=ch["expires_at"], label="Phone")
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        print(json.dumps({"pair_uri": pair_uri}), flush=True)
        for line in sys.stdin:
            if line.strip() == "commit":
                # Commit "Hold" for first q1 -> opens reused q1 (higher seq) -> commit "Later question" for second q1!
                rc2, out2 = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w)], push_notifier=lambda: None)
                assert rc2 == nr.EXIT_WAITING, rc2
                nr.enqueue_owner_decision(st_dir, question_id="q1", answer="Later question", expected_state_seq=out2["open_question"]["seq"], idempotency_key="idem-later-q1")
                rc3, _ = nr.execute_run(state_dir=st_dir, is_resume=True, worker_argv=[sys.executable, str(w)], push_notifier=lambda: None)
                print(json.dumps({"rc": rc3}), flush=True)
            elif line.strip() == "quit":
                break
        srv.shutdown(); srv.server_close(); shutil.rmtree(tmp, ignore_errors=True)
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", harness, scriptsDir]
        proc.environment = ProcessInfo.processInfo.environment.merging(["NESTRA_CHAT_LLM_DISABLED": "1"]) { _, test in test }
        let outPipe = Pipe(); let inPipe = Pipe()
        proc.standardOutput = outPipe; proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("quit\n".utf8))
                proc.terminate()
            }
        }
        func readJSON() throws -> [String: Any] {
            var buf = Data()
            while true {
                let b = outPipe.fileHandleForReading.readData(ofLength: 1)
                if b.isEmpty || b[0] == 0x0A { break }
                buf.append(b)
            }
            return try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        }
        let boot = try readJSON()
        let payload = try PairingURIParser.parse(try #require(boot["pair_uri"] as? String))
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let coord = NestraCoordinator(tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(), biometricGate: MockBiometricGate(shouldApprove: true),
                                      cache: OfflineSummaryCache(directory: cacheDir))
        _ = try await coord.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
        // Mobile submits competing answer "Ship it"
        let item = try #require(coord.inboxItems.first)
        _ = try await coord.submitDecision(item: item, answer: "Ship it", resume: false)

        // Runner commits "Hold" (the first queued decision)
        inPipe.fileHandleForWriting.write(Data("commit\n".utf8))
        let commitOut = try readJSON()
        #expect(commitOut["rc"] as? Int == 0)
        await coord.refreshAll()

        let committed = try #require(coord.recentlyCommittedDecisions.first)
        #expect(coord.pendingDecisionCount == 0)
        #expect(committed.answer == "Hold", "Must display runner's authoritative committed answer, NEVER the superseded mobile answer!")
        #expect(committed.wasSuperseded, "Must explicitly flag that mobile's submission was superseded!")
    }
}

extension NestraCoreTests {
    // Keep this wall-clock check separate from concurrent server startup on MainActor.
    @MainActor
    func testSlowHostDoesNotBlockHealthyHostPublishing() async throws {
        let script = #"""
        import http.server, json, sys, threading, time

        class FastH(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/v1/health":
                    body = {"ok": True, "version": "0.10.0-rc.1", "node_id": "node-fast"}
                elif self.path == "/api/v1/runs":
                    body = {"node_id": "node-fast", "runs": [
                        {"node_id": "node-fast", "run_key": "r1", "host_name": "fast", "run_id": "alpha", "status": "RUNNING", "is_running": True, "goal": "g1", "milestones_done": 1, "milestones_total": 2, "sessions_used": 1, "sessions_limit": 4},
                        {"node_id": "node-fast", "run_key": "r2", "host_name": "fast", "run_id": "beta", "status": "COMPLETED", "is_running": False, "goal": "g2", "milestones_done": 2, "milestones_total": 2, "sessions_used": 2, "sessions_limit": 4},
                    ]}
                elif self.path == "/api/v1/inbox":
                    body = {"node_id": "node-fast", "items": []}
                else:
                    body = {"node_id": "node-fast", "projects": []}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def log_message(self, *a): pass

        class SlowH(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(2.5)
                if self.path == "/api/v1/health":
                    body = {"ok": True, "version": "0.10.0-rc.1", "node_id": "node-slow"}
                elif self.path == "/api/v1/runs":
                    body = {"node_id": "node-slow", "runs": []}
                elif self.path == "/api/v1/inbox":
                    body = {"node_id": "node-slow", "items": []}
                else:
                    body = {"node_id": "node-slow", "projects": []}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def log_message(self, *a): pass

        s1 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FastH)
        s2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowH)
        threading.Thread(target=s1.serve_forever, daemon=True).start()
        threading.Thread(target=s2.serve_forever, daemon=True).start()
        print(json.dumps({"fast": s1.server_port, "slow": s2.server_port}), flush=True)
        sys.stdin.readline()
        s1.shutdown(); s2.shutdown()
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", script]
        let outPipe = Pipe()
        let inPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("q\n".utf8))
                proc.terminate()
            }
        }

        var buf = Data()
        while true {
            let b = outPipe.fileHandleForReading.readData(ofLength: 1)
            if b.isEmpty || b[0] == 0x0A { break }
            buf.append(b)
        }
        let ports = try XCTUnwrap(JSONSerialization.jsonObject(with: buf) as? [String: Int])
        let fastPort = try XCTUnwrap(ports["fast"])
        let slowPort = try XCTUnwrap(ports["slow"])

        let tokenStore = InMemoryTokenStore()
        try tokenStore.saveToken("tok-fast", for: "node-fast")
        try tokenStore.saveToken("tok-slow", for: "node-slow")
        let metaStore = InMemoryMetadataStore()
        metaStore.saveNodes([
            PairedNodeConfig(nodeId: "node-fast", origin: "http://127.0.0.1:\(fastPort)", displayName: "Fast", deviceId: "d1", scopes: ["read"]),
            PairedNodeConfig(nodeId: "node-slow", origin: "http://127.0.0.1:\(slowPort)", displayName: "Slow", deviceId: "d2", scopes: ["read"]),
        ])
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let coord = NestraCoordinator(tokenStore: tokenStore, metadataStore: metaStore, biometricGate: MockBiometricGate(),
                                      cache: OfflineSummaryCache(directory: cacheDir))

        let refreshTask = Task { await coord.refreshAll() }
        // Fast host MUST publish both runs well before the 2.5s slow host finishes!
        try await Task.sleep(nanoseconds: 500_000_000)
        XCTAssertEqual(coord.runs.count, 2, "Healthy fast host runs must appear immediately while slow host is still pending!")
        _ = await refreshTask.value

        // Independent per-node foreground polling: slow host MUST NOT delay fast host's subsequent poll cadence!
        let pollStart = Date()
        let firstUpdated = coord.nodeStatuses["node-fast"]?.lastUpdated
        let pollTask = Task {
            await coord.runIndependentForegroundPolling(intervalSeconds: 0.35)
        }
        try await Task.sleep(nanoseconds: 1_200_000_000)
        pollTask.cancel()
        let secondUpdated = coord.nodeStatuses["node-fast"]?.lastUpdated
        XCTAssertNotNil(firstUpdated)
        XCTAssertNotNil(secondUpdated)
        XCTAssertGreaterThan(secondUpdated!.timeIntervalSince(firstUpdated!), 0.25, "Fast host must keep refreshing independently while slow host takes 2.5s!")
        XCTAssertLessThan(Date().timeIntervalSince(pollStart), 2.0)
    }

    func testMorningDigestDecodingAndStaleEvidenceGuard() throws {
        func makeDetailJSON(isRunning: Bool, status: String, runId: String, digestJSON: String?) -> Data {
            let dig = digestJSON ?? "null"
            return Data("""
            {
              "run_key": "rk1",
              "host_name": "mini",
              "run_id": "\(runId)",
              "status": "\(status)",
              "persisted_status": "\(status)",
              "is_running": \(isRunning ? "true" : "false"),
              "goal": "Ship cleanly",
              "milestones": [],
              "milestones_done": 1,
              "milestones_total": 2,
              "sessions_used": 1,
              "sessions_limit": 4,
              "wall_used_s": 12.5,
              "wall_limit_s": 600.0,
              "evidence": {"images": [], "challenges": [], "worker_logs": [], "has_final_report": false, "has_digest": true},
              "journal": [],
              "digest": \(dig),
              "pending_answers": [],
              "answered_questions": {},
              "committed_answers_by_idem": {}
            }
            """.utf8)
        }

        let validDigest = """
        {"run_id": "demo-run", "status": "BLOCKED", "branch": "nestra/autopilot-demo-run", "milestone": "M2", "blockers": ["CHALLENGE unavailable"], "next_decision": "Check reviewer availability and resume."}
        """
        let dec = JSONDecoder()

        for status in ["STOPPED", "PAUSED", "COMPLETED", "BLOCKED", "READY", "RUNNING"] {
            for running in [true, false] {
                let data = makeDetailJSON(isRunning: running, status: status, runId: "test", digestJSON: nil)
                let detail = try dec.decode(RunDetail.self, from: data)
                XCTAssertEqual(detail.hasLiveActivity, running && status == "RUNNING")
                XCTAssertTrue(detail.liveActivity.isEmpty)
                let summary = try dec.decode(RunSummary.self, from: data)
                XCTAssertEqual(summary.hasLiveActivity, detail.hasLiveActivity)
            }
        }

        // 1) Matching stopped run -> validMorningDigest is visible
        let dOk = try dec.decode(RunDetail.self, from: makeDetailJSON(isRunning: false, status: "BLOCKED", runId: "demo-run", digestJSON: validDigest))
        XCTAssertEqual(dOk.validMorningDigest?.nextDecision, "Check reviewer availability and resume.")
        XCTAssertEqual(dOk.validMorningDigest?.blockers, ["CHALLENGE unavailable"])

        // 2) Active running run -> stale digest MUST be hidden
        let dRunning = try dec.decode(RunDetail.self, from: makeDetailJSON(isRunning: true, status: "BLOCKED", runId: "demo-run", digestJSON: validDigest))
        XCTAssertNil(dRunning.validMorningDigest)

        // 3) Status mismatch (e.g. resumed & completed while old BLOCKED digest lingers) -> MUST be hidden
        let dStatusMismatch = try dec.decode(RunDetail.self, from: makeDetailJSON(isRunning: false, status: "COMPLETED", runId: "demo-run", digestJSON: validDigest))
        XCTAssertNil(dStatusMismatch.validMorningDigest)

        // 4) Run ID mismatch -> MUST be hidden
        let dRunMismatch = try dec.decode(RunDetail.self, from: makeDetailJSON(isRunning: false, status: "BLOCKED", runId: "other-run", digestJSON: validDigest))
        XCTAssertNil(dRunMismatch.validMorningDigest)

        // 5) Malformed optional digest payloads MUST NOT break RunDetail decoding
        for malformed in [
            #"{"run_id": "demo-run", "status": "BLOCKED", "blockers": [null], "next_decision": "Resume"}"#,
            #"{"run_id": "demo-run", "status": "BLOCKED", "blockers": "not-an-array", "next_decision": "Resume"}"#,
            #"{"run_id": "demo-run", "status": "BLOCKED", "blockers": [], "next_decision": 12345}"#,
            #""not-an-object""#
        ] {
            let decoded = try dec.decode(RunDetail.self, from: makeDetailJSON(isRunning: false, status: "BLOCKED", runId: "demo-run", digestJSON: malformed))
            XCTAssertEqual(decoded.runId, "demo-run")
            XCTAssertNil(decoded.digest)
            XCTAssertNil(decoded.validMorningDigest)
        }
    }
}

extension NestraLiveTests {
    @MainActor
    @Test func testPlanToRunRecoveryPartialStartRetryAndProjectIsolation() async throws {
        let scriptsDir = repoRoot().appendingPathComponent("skill/scripts").path
        let harness = #"""
        import http.server, json, shutil, subprocess, sys, tempfile, threading, urllib.request, urllib.error
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import nestra_qr as nqr, nestra_ui as ui

        tmp = Path(tempfile.mkdtemp(prefix="nestra-p2r-"))
        def mkrepo(name):
            r = tmp / name; r.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=str(r), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(r), check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(r), check=True)
            (r / "README.md").write_text(f"# {name}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(r), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(r), check=True, capture_output=True)
            return r

        repo_a = mkrepo("repo_a")
        repo_b = mkrepo("repo_b")
        w = tmp / "w.py"
        w.write_text("from pathlib import Path\nPath('tests').mkdir(exist_ok=True)\nPath('tests/test_m1_ok.py').write_text('import unittest\\nclass T(unittest.TestCase):\\n    def test_a(self): self.assertTrue(True)\\n')\n", encoding="utf-8")

        runs_root = tmp / "runs"; auth_dir = tmp / "auth"
        srv, _ = ui.start_ui_server(runs_root=runs_root, auth_dir=auth_dir, host="127.0.0.1", port=0)
        srv.worker_argv = [sys.executable, str(w)]
        srv.project_registry.register(project_id="proj-a", repo_path=repo_a, label="Project A")
        srv.project_registry.register(project_id="proj-b", repo_path=repo_b, label="Project B")
        ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"], label="Phone")
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

        # Thin reverse proxy that can fail /start ONCE to test partial-success approve-then-retry-start!
        fail_next_start = [True]
        backend_port = srv.server_port

        class Proxy(http.server.BaseHTTPRequestHandler):
            def _forward(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else None
                if self.command == "POST" and self.path.endswith("/start") and fail_next_start[0]:
                    fail_next_start[0] = False
                    raw = json.dumps({"error": "injected_start_failure"}).encode()
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                req = urllib.request.Request(f"http://127.0.0.1:{backend_port}{self.path}", data=body, method=self.command)
                for k in ("Authorization", "Content-Type", "Accept"):
                    v = self.headers.get(k)
                    if v: req.add_header(k, v)
                req.add_header("Origin", f"http://127.0.0.1:{backend_port}")
                req.add_header("Host", f"127.0.0.1:{backend_port}")
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        raw = resp.read()
                        self.send_response(resp.status)
                        self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as e:
                    raw = e.read()
                    self.send_response(e.code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
            def do_GET(self): self._forward()
            def do_POST(self): self._forward()
            def log_message(self, *a): pass

        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{proxy.server_port}"
        pair_uri = nqr.build_pairing_uri(origin=origin, node_id=srv.node_id, code=ch["code"], scopes=ch["scopes"], expires_at=ch["expires_at"], label="Phone")
        print(json.dumps({"pair_uri": pair_uri}), flush=True)
        sys.stdin.readline()
        proxy.shutdown(); srv.shutdown(); srv.server_close(); shutil.rmtree(tmp, ignore_errors=True)
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", harness, scriptsDir]
        proc.environment = ProcessInfo.processInfo.environment.merging(["NESTRA_CHAT_LLM_DISABLED": "1"]) { _, test in test }
        let outPipe = Pipe(); let inPipe = Pipe()
        proc.standardOutput = outPipe; proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("q\n".utf8))
                proc.terminate()
            }
        }
        var buf = Data()
        while true {
            let b = outPipe.fileHandleForReading.readData(ofLength: 1)
            if b.isEmpty || b[0] == 0x0A { break }
            buf.append(b)
        }
        let boot = try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        let payload = try PairingURIParser.parse(try #require(boot["pair_uri"] as? String))

        let tokenStore = InMemoryTokenStore()
        let metaStore = InMemoryMetadataStore()
        let biometrics = MockBiometricGate(shouldApprove: true)
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let coord1 = NestraCoordinator(tokenStore: tokenStore, metadataStore: metaStore, biometricGate: biometrics,
                                      cache: OfflineSummaryCache(directory: cacheDir))
        let paired = try await coord1.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
        let api = try coord1.client(for: paired)

        // Create drafts across two distinct projects -> verify strict project isolation
        let draftA = try await api.createPlanDraft(projectId: "proj-a", vision: "Build feature alpha cleanly.")
        let draftB = try await api.createPlanDraft(projectId: "proj-b", vision: "Build feature beta cleanly.")
        await coord1.refreshDrafts(for: paired)
        #expect(coord1.drafts(for: paired.nodeId, projectId: "proj-a").map(\.draftId) == [draftA.draftId])
        #expect(coord1.drafts(for: paired.nodeId, projectId: "proj-b").map(\.draftId) == [draftB.draftId])

        // Partial success: approve succeeds (201), start fails (500 injected) -> runKey preserved, NO re-approval!
        let outcome = try await coord1.approveAndStartDraft(node: paired, draft: draftA, runId: "p2r-alpha", startImmediately: true)
        #expect(outcome.approval.approved)
        #expect(outcome.needsManualRetryStart)
        #expect(!outcome.approval.runKey.isEmpty)

        // Simulate COLD APP RESTART (brand-new coordinator sharing only Keychain + metadata!)
        let coord2 = NestraCoordinator(tokenStore: tokenStore, metadataStore: metaStore, biometricGate: biometrics,
                                      cache: OfflineSummaryCache(directory: cacheDir))
        await coord2.refreshAll()
        let recoveredA = try #require(coord2.drafts(for: paired.nodeId, projectId: "proj-a").first(where: { $0.draftId == draftA.draftId }))
        #expect(recoveredA.approved)
        #expect(recoveredA.approvedRunKey == outcome.approval.runKey)
        #expect(coord2.lifecyclePhase(for: recoveredA) == .approvedReady(runKey: outcome.approval.runKey))
        #expect(coord2.federatedRun(nodeId: paired.nodeId, runKey: outcome.approval.runKey) != nil, "Open Run must resolve immediately after restart")

        try await coord2.authorization.change(to: .strict)
        // Strict must block Retry Start on denial
        biometrics.setApproved(false)
        do {
            _ = try await coord2.retryStartApprovedDraft(node: paired, draft: recoveredA)
            Issue.record("Expected biometric failure to block Retry Start")
        } catch let err as NestraError {
            if case .biometricsFailed = err {} else { Issue.record("Expected .biometricsFailed, got \(err)") }
        }

        // Standard starts this already-approved run without repeating verification.
        biometrics.setApproved(true)
        try await coord2.authorization.change(to: .standard)
        biometrics.setApproved(false)
        let priorCalls = biometrics.callCount
        let startRes = try await coord2.retryStartApprovedDraft(node: paired, draft: recoveredA)
        #expect(biometrics.callCount == priorCalls)
        #expect(startRes.ok)
        // Wait briefly for worker to run/complete and verify Retry Start is refused when no longer READY
        try await Task.sleep(nanoseconds: 700_000_000)
        await coord2.refreshAll()
        do {
            _ = try await coord2.retryStartApprovedDraft(node: paired, draft: recoveredA)
            Issue.record("Retry Start must fail closed once run is no longer READY")
        } catch let err as NestraError {
            if case .httpError(409, let msg) = err {
                #expect(msg == "run_not_ready_for_retry_start")
            } else {
                Issue.record("Expected 409 run_not_ready_for_retry_start, got \(err)")
            }
        }
    }

    @MainActor
    @Test func testHardenedPlanToRunGuardsOutOfOrderRefreshAndStrictProjectIsolation() async throws {
        // Controlled Python mock host testing all 6 adversarial state/race invariants:
        // 1) 201 approve -> 500 start -> 503 drafts still records approval locally (never regresses to .draft)
        // 2) Retry Start rejects: BLOCKED+persisted READY, missing is_running/sessions_used,
        //    mismatched detail.run_key, mid-FaceID transition READY->BLOCKED, and 200 noop COMPLETED
        // 3) Out-of-order slow READY refresh cannot regress newer RUNNING lifecycle
        // 4) Empty project selection returns [] and foreign-node drafts are excluded
        let serverCode = #"""
        import http.server, json, sys, threading, time

        state = {
            "mode": "approve_500_drafts_503",
            "detail_override": None,
            "detail_seq": [],
            "detail_delay_on_call": 0,
            "detail_gate_on_call": 0,
            "detail_calls": 0,
            "start_response": None,
            "runs_calls": 0,
            "start_posts": 0,
            "approve_posts": 0,
            "node_id": "node-primary",
        }
        lock = threading.Lock()
        detail_entered = threading.Event()
        detail_release = threading.Event()

        def base_draft(did="d-1", pid="proj-a", nid="node-primary", approved=False, rk=None):
            return {
                "draft_id": did, "version": 1, "immutable": True, "node_id": nid,
                "project_id": pid, "base_commit": "abc123def456", "plan_sha256": "deadbeef1234",
                "suggested_run_id": "r-1", "planner_status": "ok", "goal": f"Goal {did}",
                "milestones": [], "criteria": [], "secrets": [],
                "approved": approved, "approved_run_key": rk,
            }

        def base_run(rk="rk-1", status="READY", persisted="READY", running=False, sessions=0):
            return {
                "node_id": "node-primary", "run_key": rk, "host_name": "mini", "run_id": "r-1",
                "status": status, "persisted_status": persisted, "is_running": running,
                "goal": "Goal d-1", "milestones_done": 0, "milestones_total": 1,
                "sessions_used": sessions, "sessions_limit": 4,
            }

        def base_detail(rk="rk-1", nid="node-primary", status="READY", persisted="READY", running=False, sessions=0, omit=()):
            d = {
                "node_id": nid, "run_key": rk, "host_name": "mini", "run_id": "r-1",
                "status": status, "persisted_status": persisted, "is_running": running,
                "goal": "Goal d-1", "milestones": [], "milestones_done": 0, "milestones_total": 1,
                "sessions_used": sessions, "sessions_limit": 4, "wall_used_s": 0.0, "wall_limit_s": 300.0,
                "evidence": {"images": [], "challenges": [], "worker_logs": [], "has_final_report": False, "has_digest": False},
                "journal": [], "pending_answers": [], "answered_questions": {}, "committed_answers_by_idem": {},
            }
            for k in omit:
                d.pop(k, None)
            return d

        class H(http.server.BaseHTTPRequestHandler):
            def _send(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if self.path == "/__control":
                    with lock:
                        for k, v in body.items():
                            state[k] = v
                        if body.get("reset_detail_gate"):
                            detail_entered.clear()
                            detail_release.clear()
                        if body.get("release_detail_gate"):
                            detail_release.set()
                    return self._send(200, {"ok": True, "start_posts": state["start_posts"], "approve_posts": state["approve_posts"]})
                if self.path.endswith("/approve"):
                    with lock:
                        state["approve_posts"] += 1
                    return self._send(201, {"approved": True, "run_key": "rk-1", "run_id": "r-1", "branch": "nestra/r-1"})
                if self.path.endswith("/actions/start"):
                    with lock:
                        state["start_posts"] += 1
                        sr = state["start_response"]
                    if sr is not None:
                        return self._send(sr["code"], sr["body"])
                    return self._send(500, {"error": "injected_start_500"})
                return self._send(404, {"error": "not_found"})

            def do_GET(self):
                if self.path == "/__wait_detail_gate":
                    ok = detail_entered.wait(timeout=5.0)
                    return self._send(200, {"entered": ok})
                if self.path == "/__stats":
                    with lock:
                        return self._send(200, {"start_posts": state["start_posts"], "approve_posts": state["approve_posts"]})
                if self.path == "/api/v1/node":
                    with lock:
                        mode = state["mode"]
                    if mode == "delayed_owner":
                        detail_entered.set()
                        detail_release.wait(timeout=5.0)
                        return self._send(200, {"node_id":"node-primary", "device_id":"dev-primary",
                            "scopes":["read","chat","decide","code_read"], "role":"owner", "permissions_revision":1})
                    if mode in ("viewer", "wrong_device", "wrong_node"):
                        return self._send(200, {"node_id":"other" if mode == "wrong_node" else "node-primary",
                            "device_id":"other" if mode == "wrong_device" else "dev-primary",
                            "scopes":["read"], "role":"viewer", "permissions_revision":2})
                    return self._send(404, {"error":"not_found"})
                if self.path == "/api/v1/health":
                    with lock:
                        mode = state["mode"]
                    if mode == "offline_all":
                        return self._send(503, {"error": "node_temporarily_offline"})
                    return self._send(200, {"ok": True, "version": "0.10.0-test", "node_id": "node-primary"})
                if self.path == "/api/v1/inbox":
                    return self._send(200, {"node_id": "node-primary", "items": []})
                if self.path == "/api/v1/projects":
                    return self._send(200, {"node_id": "node-primary", "projects": [{"project_id": "proj-a", "name": "A", "has_plan": False}]})
                if self.path == "/api/v1/drafts":
                    with lock:
                        mode = state["mode"]
                    if mode == "approve_500_drafts_503":
                        return self._send(503, {"error": "drafts_temporarily_unavailable"})
                    if mode == "foreign_drafts":
                        return self._send(200, {"node_id": "node-primary", "drafts": [
                            base_draft("d-1", "proj-a", "node-primary", True, "rk-1"),
                            base_draft("d-foreign", "proj-a", "node-other", False, None),
                            base_draft("d-b", "proj-b", "node-primary", False, None),
                        ]})
                    return self._send(200, {"node_id": "node-primary", "drafts": [base_draft("d-1", "proj-a", "node-primary", True, "rk-1")]})
                if self.path == "/api/v1/runs":
                    with lock:
                        mode = state["mode"]
                        state["runs_calls"] += 1
                        call_no = state["runs_calls"]
                    if mode == "summary_running":
                        return self._send(200, {"node_id": "node-primary", "runs": [base_run("rk-1", "RUNNING", "RUNNING", True, 1)]})
                    if mode == "ooo_refresh":
                        if call_no == 1:
                            detail_entered.set()
                            detail_release.wait(timeout=10.0)
                            return self._send(200, {"node_id": "node-primary", "runs": [base_run("rk-1", "READY", "READY", False, 0)]})
                        return self._send(200, {"node_id": "node-primary", "runs": [base_run("rk-1", "RUNNING", "RUNNING", True, 1)]})
                    return self._send(200, {"node_id": "node-primary", "runs": [base_run("rk-1", "READY", "READY", False, 0)]})
                if self.path == "/api/v1/runs/rk-1":
                    with lock:
                        state["detail_calls"] += 1
                        dc = state["detail_calls"]
                        delay_on = state["detail_delay_on_call"]
                        gate_on = state["detail_gate_on_call"]
                        if state["detail_seq"]:
                            d = state["detail_seq"].pop(0)
                        elif state["detail_override"] is not None:
                            d = state["detail_override"]
                        else:
                            d = base_detail()
                    if gate_on and dc == gate_on:
                        detail_entered.set()
                        detail_release.wait(timeout=5.0)
                    elif delay_on and dc == delay_on:
                        time.sleep(0.28)
                    return self._send(200, d)
                return self._send(404, {"error": "not_found"})

            def log_message(self, *a): pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(json.dumps({"origin": f"http://127.0.0.1:{srv.server_port}"}), flush=True)
        sys.stdin.readline()
        srv.shutdown(); srv.server_close()
        """#

        final class CallbackBiometricGate: BiometricAuthorizer, @unchecked Sendable {
            var onAuthorize: (@Sendable () -> Void)?
            func authorize(reason: String) async throws {
                onAuthorize?()
            }
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", serverCode]
        let outPipe = Pipe(); let inPipe = Pipe()
        proc.standardOutput = outPipe; proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("q\n".utf8))
                proc.terminate()
            }
        }
        var buf = Data()
        while true {
            let b = outPipe.fileHandleForReading.readData(ofLength: 1)
            if b.isEmpty || b[0] == 0x0A { break }
            buf.append(b)
        }
        let boot = try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        let origin = try #require(boot["origin"] as? String)

        func postControl(_ body: [String: Any]) async throws {
            var req = URLRequest(url: URL(string: "\(origin)/__control")!)
            req.httpMethod = "POST"
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
            _ = try await URLSession.shared.data(for: req)
        }
        func fetchStartPosts() async throws -> Int {
            let (data, _) = try await URLSession.shared.data(from: URL(string: "\(origin)/__stats")!)
            struct Stats: Decodable { let start_posts: Int }
            return try JSONDecoder().decode(Stats.self, from: data).start_posts
        }

        let tokenStore = InMemoryTokenStore()
        try tokenStore.saveToken("tok-primary", for: "node-primary")
        let node = PairedNodeConfig(
            nodeId: "node-primary",
            origin: origin,
            displayName: "Primary",
            deviceId: "dev-primary",
            scopes: ["read", "chat", "decide"]
        )
        let meta = InMemoryMetadataStore()
        meta.saveNodes([node])
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent("nestra-cache-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let bioGate = CallbackBiometricGate()
        let coord = NestraCoordinator(tokenStore: tokenStore, metadataStore: meta, biometricGate: bioGate, cache: OfflineSummaryCache(directory: cacheDir))

        let unapprovedDraft = PlanDraft(
            draftId: "d-1", version: 1, immutable: true, nodeId: "node-primary", projectId: "proj-a",
            baseCommit: "abc123def456", planSha256: "deadbeef1234", suggestedRunId: "r-1",
            plannerStatus: "ok", goal: "Goal d-1", milestones: [], criteria: [],
            permissions: nil, limits: nil, secrets: [], createdAt: nil,
            approved: false, approvedRunKey: nil
        )

        // 1) P1 #1: 201 approve -> 500 start -> 503 drafts MUST record approval immediately & never stay .draft!
        let outcome = try await coord.approveAndStartDraft(node: node, draft: unapprovedDraft, runId: "r-1", startImmediately: true)
        #expect(outcome.approval.approved)
        #expect(outcome.needsManualRetryStart)
        #expect(coord.unavailableDraftNodes.contains(node.id))
        let cachedAfter503 = try #require(coord.drafts(for: "node-primary", projectId: "proj-a").first(where: { $0.draftId == "d-1" }))
        #expect(cachedAfter503.approved, "Approval must survive 503 /drafts refresh failure")
        #expect(cachedAfter503.approvedRunKey == "rk-1")
        #expect(coord.lifecyclePhase(for: cachedAfter503) == .approvedReady(runKey: "rk-1"))
        // Even passing the OLD unapprovedDraft struct must resolve via coordinator's authoritative ledger!
        #expect(coord.lifecyclePhase(for: unapprovedDraft) == .approvedReady(runKey: "rk-1"))

        let postsAfterApprove = try await fetchStartPosts()
        #expect(postsAfterApprove == 1)

        // 2) P1 #2: Retry Start MUST reject contradictory/missing/mismatched/mid-FaceID-changed states with ZERO POSTs!
        let baseDetailDict: [String: Any] = [
            "node_id": "node-primary", "run_key": "rk-1", "host_name": "mini", "run_id": "r-1",
            "status": "READY", "persisted_status": "READY", "is_running": false, "goal": "Goal d-1",
            "milestones": [], "milestones_done": 0, "milestones_total": 1,
            "sessions_used": 0, "sessions_limit": 4, "wall_used_s": 0.0, "wall_limit_s": 300.0,
            "evidence": ["images": [], "challenges": [], "worker_logs": [], "has_final_report": false, "has_digest": false],
            "journal": [], "pending_answers": [], "answered_questions": [:], "committed_answers_by_idem": [:]
        ]

        // 2a) BLOCKED + persisted READY
        var blockedPersistedReady = baseDetailDict
        blockedPersistedReady["status"] = "BLOCKED"
        try await postControl(["mode": "normal", "detail_override": blockedPersistedReady])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject BLOCKED + persisted READY")
        } catch NestraError.httpError(409, _) {}

        // 2b) Missing is_running
        var missingRunning = baseDetailDict
        missingRunning.removeValue(forKey: "is_running")
        try await postControl(["detail_override": missingRunning])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject missing is_running")
        } catch NestraError.httpError(409, _) {}

        // 2c) Missing sessions_used
        var missingSessions = baseDetailDict
        missingSessions.removeValue(forKey: "sessions_used")
        try await postControl(["detail_override": missingSessions])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject missing sessions_used")
        } catch NestraError.httpError(409, _) {}

        // 2d) Mismatched detail.run_key
        var wrongRunKey = baseDetailDict
        wrongRunKey["run_key"] = "rk-other"
        try await postControl(["detail_override": wrongRunKey])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject mismatched run_key")
        } catch NestraError.httpError(409, let msg) {
            #expect(msg == "run_identity_mismatch")
        }

        try await coord.authorization.change(to: .strict)
        // 2e) Transition READY -> BLOCKED DURING Face ID prompt -> post-biometric revalidation blocks POST!
        try await postControl(["detail_override": NSNull(), "detail_seq": [baseDetailDict, blockedPersistedReady]])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject mid-FaceID READY -> BLOCKED transition")
        } catch NestraError.httpError(409, let msg) {
            #expect(msg == "run_not_ready_for_retry_start")
        }

        // 2e-2) Explicitly empty persisted_status "" MUST be rejected
        var emptyPersisted = baseDetailDict
        emptyPersisted["persisted_status"] = ""
        try await postControl(["mode": "normal", "detail_override": emptyPersisted, "detail_seq": []])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject explicitly empty persisted_status")
        } catch NestraError.httpError(409, let msg) {
            #expect(msg == "run_not_ready_for_retry_start")
        }

        // 2e-3) Contradictory fresh run summary (RUNNING, sessions=1) while detail says READY MUST be rejected!
        try await postControl(["mode": "summary_running", "detail_override": baseDetailDict, "detail_seq": []])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject contradictory RUNNING run summary even when detail says READY")
        } catch NestraError.httpError(409, let msg) {
            #expect(msg == "run_not_ready_for_retry_start")
        }

        // 2e-4) Concurrent refresh publishes RUNNING while post-auth detail (gated READY) is suspended -> MUST block POST!
        try await postControl([
            "mode": "normal", "detail_override": baseDetailDict, "detail_seq": [],
            "detail_calls": 0, "detail_delay_on_call": 0, "detail_gate_on_call": 2, "reset_detail_gate": true
        ])
        let concurrentRefreshTask = Task { @MainActor in
            _ = try? await URLSession.shared.data(from: URL(string: "\(origin)/__wait_detail_gate")!)
            try? await postControl(["mode": "summary_running"])
            _ = await coord.refreshNode(node)
            try? await postControl(["release_detail_gate": true])
        }
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject retry when concurrent refresh publishes RUNNING during suspended post-auth detail fetch")
        } catch NestraError.httpError(409, let msg) {
            #expect(msg == "run_not_ready_for_retry_start")
        }
        await concurrentRefreshTask.value
        try await postControl(["mode": "normal", "detail_gate_on_call": 0, "detail_delay_on_call": 0])

        // Confirm ZERO additional /actions/start POSTs across all eight rejected attempts!
        let postsAfterRejects = try await fetchStartPosts()
        #expect(postsAfterRejects == 1, "Rejected retries must NEVER hit POST /actions/start")

        // 2f) Backend returns 200 { ok: true, noop: true, status: "COMPLETED" } -> must NOT report success!
        try await postControl([
            "detail_override": baseDetailDict,
            "detail_seq": [],
            "start_response": ["code": 200, "body": ["ok": true, "noop": true, "status": "COMPLETED", "run_key": "rk-1"]]
        ])
        do {
            _ = try await coord.retryStartApprovedDraft(node: node, draft: cachedAfter503)
            Issue.record("Must reject 200 noop COMPLETED as non-started")
        } catch NestraError.httpError(409, _) {}

        // 3) P2 #1: Out-of-order delayed READY refresh MUST NOT regress newer RUNNING lifecycle OR offline cache!
        try await postControl(["mode": "ooo_refresh", "runs_calls": 0, "reset_detail_gate": true])
        let slowTask = Task { @MainActor in
            _ = await coord.refreshNode(node)
        }
        // Wait for the first /runs request, even if its preliminary calls take longer on CI.
        let (runsGate, _) = try await URLSession.shared.data(from: URL(string: "\(origin)/__wait_detail_gate")!)
        try #require(try JSONDecoder().decode([String: Bool].self, from: runsGate)["entered"] == true)
        _ = await coord.refreshNode(node)
        #expect(coord.lifecyclePhase(for: cachedAfter503) == .started(runKey: "rk-1", status: "RUNNING"))
        try await postControl(["release_detail_gate": true])
        await slowTask.value
        #expect(coord.lifecyclePhase(for: cachedAfter503) == .started(runKey: "rk-1", status: "RUNNING"), "Delayed READY response must NEVER overwrite newer RUNNING state")

        // Next refresh goes offline -> OfflineSummaryCache MUST still restore RUNNING, NEVER stale READY!
        try await postControl(["mode": "offline_all"])
        _ = await coord.refreshNode(node)
        #expect(coord.nodeStatuses["node-primary"]?.usingOfflineCache == true)
        #expect(coord.lifecyclePhase(for: cachedAfter503) == .started(runKey: "rk-1", status: "RUNNING"), "Offline recovery must NEVER regress to stale READY snapshot")

        // 4) P2 #2: Strict project isolation (nil/empty returns []) & foreign-node drafts excluded!
        try await postControl(["mode": "foreign_drafts"])
        await coord.refreshDrafts(for: node)
        #expect(coord.drafts(for: "node-primary", projectId: nil).isEmpty, "Nil project must not expose drafts")
        #expect(coord.drafts(for: "node-primary", projectId: "").isEmpty, "Empty project must not expose drafts")
        #expect(coord.drafts(for: "node-primary", projectId: "proj-a").map(\.draftId) == ["d-1"], "Foreign-node draft must be excluded")

        // Identity checks must precede permission writes. Gate an older poll until the
        // new viewer state has reached both memory and the persistent metadata store.
        for mode in ["wrong_device", "wrong_node"] {
            try await postControl(["mode": mode])
            await coord.refreshNode(node)
            #expect(coord.nodes == [node])
            #expect(meta.loadNodes() == [node])
        }
        try await postControl(["mode": "delayed_owner", "reset_detail_gate": true])
        let oldPoll = Task { await coord.refreshNode(node) }
        let (gate, _) = try await URLSession.shared.data(from: URL(string: "\(origin)/__wait_detail_gate")!)
        try #require(try JSONDecoder().decode([String: Bool].self, from: gate)["entered"] == true)
        try await postControl(["mode": "viewer"])
        await coord.refreshAll()
        try await postControl(["release_detail_gate": true])
        _ = await oldPoll.value
        #expect(coord.nodes.first?.permissionsRevision == 2)
        #expect(coord.nodes.first?.scopes == ["read"])
        #expect(meta.loadNodes() == coord.nodes)
        #expect(coord.draftsByNode[node.id] == nil)
        #expect(coord.nodeStatuses[node.id]?.online == true)
    }

    @MainActor
    @Test func testIdeaHiveLiveEndToEndWithRealServerAndBiometricGates() async throws {
        let scriptsDir = repoRoot().appendingPathComponent("skill/scripts").path
        let harness = #"""
        import json, shutil, subprocess, sys, tempfile, threading
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import nestra_qr as nqr, nestra_ui as ui

        tmp = Path(tempfile.mkdtemp(prefix="nestra-hive-swift-"))
        repo = tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
        (repo / "README.md").write_text("# Hive Swift Demo\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

        srv, url = ui.start_ui_server(runs_root=tmp / "runs", auth_dir=tmp / "auth", host="127.0.0.1", port=0)
        srv.project_registry.register(project_id="hive-app", repo_path=repo, label="Hive App")
        ch = srv.device_store.create_pairing_challenge(scopes=["read", "chat", "decide"], label="Phone")
        pair_uri = nqr.build_pairing_uri(origin=url, node_id=srv.node_id, code=ch["code"], scopes=ch["scopes"], expires_at=ch["expires_at"], label="Phone")
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        print(json.dumps({"pair_uri": pair_uri}), flush=True)
        sys.stdin.readline()
        srv.shutdown(); srv.server_close(); shutil.rmtree(tmp, ignore_errors=True)
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", harness, scriptsDir]
        proc.environment = ProcessInfo.processInfo.environment.merging(["NESTRA_CHAT_LLM_DISABLED": "1"]) { _, test in test }
        let outPipe = Pipe(); let inPipe = Pipe()
        proc.standardOutput = outPipe; proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("q\n".utf8))
                proc.terminate()
            }
        }
        var buf = Data()
        while true {
            let b = outPipe.fileHandleForReading.readData(ofLength: 1)
            if b.isEmpty || b[0] == 0x0A { break }
            buf.append(b)
        }
        let boot = try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        let payload = try PairingURIParser.parse(try #require(boot["pair_uri"] as? String))

        let biometrics = MockBiometricGate()
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let coord = NestraCoordinator(tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(), biometricGate: biometrics,
                                      cache: OfflineSummaryCache(directory: cacheDir))
        let paired = try await coord.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")

        // 1) Quick 3-second capture (`chat` scope) works with 0 runs and requires NO Face ID!
        let created1 = try await coord.captureIdea(on: paired, projectId: "hive-app", text: "Unify retry handling across adapters", kind: "hypothesis", why: "Seen in 3 modules")
        #expect(created1.created)
        #expect(created1.idea.state == "captured")
        let created2 = try await coord.captureIdea(on: paired, projectId: "hive-app", text: "Add quiet digest link", kind: "idea")
        #expect(created2.created)

        // 2) Multi-select Project Explore works with 0 runs & returns authorizedExecution == false!
        let ex = try await coord.exploreIdeas(on: paired, projectId: "hive-app", ideaIds: [created1.idea.id, created2.idea.id])
        #expect(!ex.authorizedExecution)
        #expect(ex.ideaIds == [created1.idea.id, created2.idea.id])

        try await coord.authorization.change(to: .strict)
        biometrics.setApproved(false)
        // 3) Strict blocks organization changes when verification fails.
        do {
            _ = try await coord.setIdeaState(on: paired, projectId: "hive-app", ideaId: created1.idea.id, state: "candidate", candidateVersion: "v0.12")
            Issue.record("Expected biometric denial to block candidate marking")
        } catch NestraError.biometricsFailed {}
        do {
            _ = try await coord.setIdeaCaptureMuted(on: paired, projectId: "hive-app", muted: true)
            Issue.record("Expected biometric denial to block mute toggle")
        } catch NestraError.biometricsFailed {}

        // 4) Standard keeps organization available without an identity prompt.
        biometrics.setApproved(true)
        try await coord.authorization.change(to: .standard)
        let priorCalls = biometrics.callCount
        biometrics.setApproved(false)
        let cand = try await coord.setIdeaState(on: paired, projectId: "hive-app", ideaId: created1.idea.id, state: "candidate", candidateVersion: "v0.12", candidateNote: "Worth exploring")
        #expect(cand.state == "candidate")
        #expect(cand.candidateVersion == "v0.12")

        let muteRes = try await coord.setIdeaCaptureMuted(on: paired, projectId: "hive-app", muted: true)
        #expect(muteRes.ideaCaptureMuted)
        #expect(biometrics.callCount == priorCalls)
        #expect(coord.isIdeaCaptureMuted(nodeId: paired.nodeId, projectId: "hive-app"))

        let api = try coord.client(for: paired)
        let draft = try await api.createPlanDraft(projectId: "hive-app", vision: "Build unified retry layer", sourceIdeaIds: [created1.idea.id])
        #expect(!draft.approved)
        let refreshed = try await coord.refreshIdeas(for: paired, projectId: "hive-app", state: "candidate")
        #expect(refreshed.first?.linkedDraftIds == [draft.draftId])
        #expect(coord.runs.isEmpty, "Idea Hive capture/explore/candidate/draft must NEVER auto-start runs")
    }

    @MainActor
    @Test func testIdeaHiveRebindEvictionRemoveNodePurgeAndDelayedRefreshMutationGuard() async throws {
        // Controlled Python mock host reproducing P1 #2 (project rebind & removeNode) and P2 #2 (delayed GET vs capture+mute)
        let serverCode = #"""
        import http.server, json, sys, threading, time

        state = {
            "project_uid": "proj_111111111111",
            "muted": False,
            "ideas": [],
            "delay_next_get": False,
            "delay_next_post": False,
        }
        lock = threading.Lock()

        class H(http.server.BaseHTTPRequestHandler):
            def _send(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if self.path == "/__control":
                    with lock:
                        for k, v in body.items():
                            state[k] = v
                    return self._send(200, {"ok": True})
                if self.path == "/api/v1/projects/app/ideas":
                    with lock:
                        should_delay = state["delay_next_post"]
                        state["delay_next_post"] = False
                        snap_uid = state["project_uid"]
                        idea = {
                            "id": f"idea_0000000{len(state['ideas'])+1}",
                            "project_uid": snap_uid,
                            "kind": body.get("kind", "idea"),
                            "text": body.get("text", ""),
                            "why": body.get("why", ""),
                            "source": {"role": "owner", "run_id": None, "milestone": None, "commit": None},
                            "sources": [],
                            "state": "captured",
                            "candidate_version": None,
                            "candidate_note": "",
                            "linked_draft_ids": [],
                            "occurrences": 1,
                            "created_at": "2026-12-16T10:00:00Z",
                            "updated_at": "2026-12-16T10:00:00Z",
                            "revision": 1,
                        }
                        state["ideas"].insert(0, idea)
                    if should_delay:
                        time.sleep(0.35)
                    return self._send(201, {"node_id": "node-hive", "created": True, "idea": idea})
                if self.path == "/api/v1/projects/app/ideas/settings":
                    with lock:
                        should_delay = state["delay_next_post"]
                        state["delay_next_post"] = False
                        snap_uid = state["project_uid"]
                        state["muted"] = bool(body.get("idea_capture_muted"))
                        snap_muted = state["muted"]
                    if should_delay:
                        time.sleep(0.35)
                    return self._send(200, {
                        "node_id": "node-hive", "project_id": "app",
                        "project_uid": snap_uid, "idea_capture_muted": snap_muted,
                    })
                return self._send(404, {"error": "not_found"})

            def do_GET(self):
                if self.path == "/api/v1/health":
                    return self._send(200, {"ok": True, "version": "0.11.0", "node_id": "node-hive"})
                if self.path == "/api/v1/runs":
                    return self._send(200, {"node_id": "node-hive", "runs": []})
                if self.path == "/api/v1/inbox":
                    return self._send(200, {"node_id": "node-hive", "items": []})
                if self.path == "/api/v1/drafts":
                    return self._send(200, {"node_id": "node-hive", "drafts": []})
                if self.path == "/api/v1/projects":
                    with lock:
                        return self._send(200, {"node_id": "node-hive", "projects": [{
                            "project_id": "app", "project_uid": state["project_uid"],
                            "name": "App", "label": "App", "has_plan": False, "idea_capture_muted": state["muted"],
                        }]})
                if self.path.startswith("/api/v1/projects/app/ideas"):
                    with lock:
                        should_delay = state["delay_next_get"]
                        state["delay_next_get"] = False
                        snap_uid = state["project_uid"]
                        snap_muted = state["muted"]
                        snap_ideas = list(state["ideas"])
                    if should_delay:
                        time.sleep(0.45)
                    return self._send(200, {
                        "node_id": "node-hive", "project_id": "app", "project_uid": snap_uid,
                        "idea_capture_muted": snap_muted, "ideas": snap_ideas,
                    })
                return self._send(404, {"error": "not_found"})

            def log_message(self, *a): pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(json.dumps({"origin": f"http://127.0.0.1:{srv.server_port}"}), flush=True)
        sys.stdin.readline()
        srv.shutdown(); srv.server_close()
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", serverCode]
        let outPipe = Pipe(); let inPipe = Pipe()
        proc.standardOutput = outPipe; proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("q\n".utf8))
                proc.terminate()
            }
        }
        var buf = Data()
        while true {
            let b = outPipe.fileHandleForReading.readData(ofLength: 1)
            if b.isEmpty || b[0] == 0x0A { break }
            buf.append(b)
        }
        let boot = try #require(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        let origin = try #require(boot["origin"] as? String)

        func postControl(_ body: [String: Any]) async throws {
            var req = URLRequest(url: URL(string: "\(origin)/__control")!)
            req.httpMethod = "POST"
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
            _ = try await URLSession.shared.data(for: req)
        }

        let tokenStore = InMemoryTokenStore()
        try tokenStore.saveToken("tok-hive", for: "node-hive")
        let node = PairedNodeConfig(nodeId: "node-hive", origin: origin, displayName: "Hive", deviceId: "dev-h", scopes: ["read", "chat", "decide"])
        let meta = InMemoryMetadataStore()
        meta.saveNodes([node])
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let coord = NestraCoordinator(tokenStore: tokenStore, metadataStore: meta, biometricGate: MockBiometricGate(shouldApprove: true),
                                      cache: OfflineSummaryCache(directory: cacheDir))
        await coord.refreshAll()

        // 1) P2 #2: Delayed GET (returns empty + unmuted) MUST NOT overwrite confirmed captureIdea + setIdeaCaptureMuted!
        try await postControl(["delay_next_get": true])
        let slowGet = Task { @MainActor in
            _ = try? await coord.refreshIdeas(for: node, projectId: "app")
        }
        try await Task.sleep(nanoseconds: 70_000_000)
        _ = try await coord.captureIdea(on: node, projectId: "app", text: "Confirmed capture")
        _ = try await coord.setIdeaCaptureMuted(on: node, projectId: "app", muted: true)
        await slowGet.value
        #expect(coord.ideas(for: "node-hive", projectId: "app").map(\.text) == ["Confirmed capture"], "Delayed GET must not wipe confirmed capture")
        #expect(coord.isIdeaCaptureMuted(nodeId: "node-hive", projectId: "app"), "Delayed GET must not wipe confirmed mute state")

        // 2) P1 #2a: Delayed capture returning old UID after rebind MUST NOT repopulate evicted cache!
        try await postControl(["delay_next_post": true])
        let staleCapture = Task { @MainActor in
            _ = try? await coord.captureIdea(on: node, projectId: "app", text: "Stale old-UID note")
        }
        try await Task.sleep(nanoseconds: 60_000_000)
        try await postControl(["project_uid": "proj_222222222222", "ideas": [], "muted": false])
        _ = await coord.refreshNode(node)
        await staleCapture.value
        #expect(coord.ideas(for: "node-hive", projectId: "app").isEmpty, "Delayed old-UID capture must NOT repopulate after rebind")
        #expect(coord.ideasByProject.isEmpty, "Evicted UID must remain absent from ideasByProject")
        #expect(!coord.isIdeaCaptureMuted(nodeId: "node-hive", projectId: "app"))

        // 3) P1 #2b: Delayed capture & mute returning after removeNode MUST NOT repopulate caches!
        _ = try await coord.captureIdea(on: node, projectId: "app", text: "New repo note")
        #expect(coord.ideas(for: "node-hive", projectId: "app").count == 1)
        try await postControl(["delay_next_post": true])
        let postRemoveMute = Task { @MainActor in
            _ = try? await coord.setIdeaCaptureMuted(on: node, projectId: "app", muted: true)
        }
        try await Task.sleep(nanoseconds: 60_000_000)
        await coord.removeNode(node)
        await postRemoveMute.value
        #expect(coord.ideasByProject.isEmpty, "removeNode must purge and keep ideasByProject empty after delayed POST")
        #expect(coord.ideaCaptureMutedByProject.isEmpty, "removeNode must purge and keep ideaCaptureMutedByProject empty after delayed POST")
    }
}

extension NestraCoreTests {
    /// Real gateway, pairing, registry and chat store. Only model inference is substituted.
    @MainActor
    private func withChatHosts(_ body: ([PairingPayload]) async throws -> Void) async throws {
        let harness = #"""
        import json, subprocess, sys, tempfile, threading
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import nestra_chat as chat, nestra_qr as qr, nestra_ui as ui

        def model(mode, prompt, timeout):
            if "simulate outage" in prompt:
                return ""
            if mode == "plan" and "planner down" in prompt:
                return ""
            if mode == "plan":
                return json.dumps({"goal":"Offline maps",
                    "criteria":[{"id":"C1","text":"Loads offline","check":["python3","test_map.py"]}],
                    "milestones":[{"id":"M1","task":"Cache tiles","covers":["C1"]}]})
            if "Which format?" in prompt and "Cache tiles" in prompt and "Use a local pack" in prompt:
                return "MBTiles"
            return "Use a local pack"

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "maps"
            subprocess.run(["git","init","-q",str(repo)],check=True)
            subprocess.run(["git","-C",str(repo),"-c","user.name=Test","-c","user.email=test@example.com",
                            "commit","-qm","init","--allow-empty"],check=True)
            hosts, uris = [], []
            for name, scopes in [("studio",["read","chat","decide"]), ("mini",["read"])]:
                root = Path(tmp) / name
                srv, url = ui.start_ui_server(runs_root=root/"runs", auth_dir=root/"auth", host="127.0.0.1", port=0)
                srv.project_registry.register(project_id="maps", repo_path=repo)
                srv.chat_store.llm_adapter = chat.HostLLMAdapter(runner=model)
                ch = srv.device_store.create_pairing_challenge(scopes=scopes, label="Phone")
                uris.append(qr.build_pairing_uri(origin=url, node_id=srv.node_id, code=ch["code"],
                            scopes=ch["scopes"], expires_at=ch["expires_at"], label="Phone"))
                threading.Thread(target=srv.serve_forever, kwargs={"poll_interval":0.05}, daemon=True).start()
                hosts.append(srv)
            print(json.dumps(uris), flush=True)
            sys.stdin.readline()
            for srv in hosts:
                srv.shutdown()
                srv.server_close()
            print(json.dumps([len(s.push_store.list_active_tokens(s.device_store)) for s in hosts]), flush=True)
        """#
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-c", harness, repoRoot().appendingPathComponent("skill/scripts").path]
        let input = Pipe(), output = Pipe()
        server.standardInput = input
        server.standardOutput = output
        try server.run()
        defer { if server.isRunning { server.terminate() } }
        func line() -> Data {
            var data = Data()
            while let byte = output.fileHandleForReading.readData(ofLength: 1).first, byte != 10 { data.append(byte) }
            return data
        }
        let uris = try JSONDecoder().decode([String].self, from: line())
        try await body(uris.map { try PairingURIParser.parse($0) })
        try input.fileHandleForWriting.close()
        let counts = try JSONDecoder().decode([Int].self, from: line())
        XCTAssertEqual(counts, [0, 0], "Unpair must unregister before discarding the credential")
        server.waitUntilExit()
        XCTAssertEqual(server.terminationStatus, 0)
    }

    @MainActor
    func testTransportFailureKeepsOfflineSummariesWithoutLocking() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let coordinator = NestraCoordinator(tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(),
                                            biometricGate: MockBiometricGate(), cache: OfflineSummaryCache(directory: directory))
        try await withChatHosts { payloads in
            _ = try await coordinator.confirmAndCompletePairing(payload: payloads[0], deviceLabel: "Phone")
        }
        let node = try XCTUnwrap(coordinator.nodes.first)
        await coordinator.refreshNode(node)
        let status = try XCTUnwrap(coordinator.nodeStatuses[node.id])
        XCTAssertFalse(status.online)
        XCTAssertFalse(status.unauthorized)
        XCTAssertTrue(status.usingOfflineCache)
        XCTAssertEqual(coordinator.projectsByNode[node.id]?.first?.id, "maps")
    }

    @MainActor
    func testChatThreadsMultiTurnModelUnavailableAndPlanPreview() async throws {
        try await withChatHosts { payloads in
            let gate = MockBiometricGate()
            let coord = NestraCoordinator(tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(),
                                          biometricGate: gate)
            let node = try await coord.confirmAndCompletePairing(payload: payloads[0], deviceLabel: "Phone")
            gate.setApproved(false)
            let initial = try await coord.listChatThreads(on: node)
            XCTAssertTrue(initial.isEmpty)
            let cluster = try await coord.createChatThread(on: node, title: "Cluster")
            XCTAssertNil(cluster.projectId)
            let thread = try await coord.createChatThread(on: node, title: "Tiles", projectId: "maps")
            XCTAssertEqual(thread.projectId, "maps")
            XCTAssertNotNil(thread.projectUid)
            let first = try await coord.sendChatMessage(on: node, threadId: thread.id, message: "Cache tiles")
            XCTAssertEqual(first.map(\.role), [.user, .assistant])
            let next = try await coord.sendChatMessage(on: node, threadId: thread.id, message: "Which format?")
            XCTAssertEqual(next.last?.content, "MBTiles")
            do {
                _ = try await coord.sendChatMessage(on: node, threadId: thread.id, message: "simulate outage")
                XCTFail("Expected model_unavailable")
            } catch let error as NestraError {
                XCTAssertEqual(error, .httpError(503, "model_unavailable"))
            }
            let history = try await coord.listChatMessages(on: node, threadId: thread.id)
            XCTAssertEqual(history, first + next)
            let empty = try await coord.listChatMessages(on: node, threadId: cluster.id)
            XCTAssertTrue(empty.isEmpty)
            let draft = try await coord.createPlanFromChatThread(on: node, threadId: thread.id, projectId: "maps")
            XCTAssertEqual(coord.drafts(for: node.id, projectId: "maps"), [draft])
            XCTAssertEqual(draft.goal, "Offline maps")
            XCTAssertFalse(draft.approved)
            XCTAssertTrue(coord.runs.isEmpty)
            let summary = try await coord.listChatThreads(on: node)
            XCTAssertEqual(summary.first?.linkedDraftIds, [draft.id])
            XCTAssertEqual(summary.first?.messageCount, 4)
            do {
                _ = try await coord.approveDraft(node: node, draft: draft, runId: "test")
                XCTFail("Chat must not bypass biometric approval")
            } catch NestraError.biometricsFailed {}
            _ = try await coord.sendChatMessage(on: node, threadId: cluster.id, message: "Cache tiles")
            let fromCluster = try await coord.createPlanFromChatThread(on: node, threadId: cluster.id, projectId: "maps")
            XCTAssertEqual(fromCluster.projectId, "maps")
            _ = try await coord.sendChatMessage(on: node, threadId: cluster.id, message: "planner down")
            do {
                _ = try await coord.createPlanFromChatThread(on: node, threadId: cluster.id, projectId: "maps")
                XCTFail("No fallback draft when the host model fails")
            } catch let error as NestraError {
                XCTAssertEqual(error, .httpError(503, "model_unavailable"))
            }
            XCTAssertEqual(coord.drafts(for: node.id, projectId: "maps").count, 2)
            gate.setApproved(true)
            let read = try await coord.confirmAndCompletePairing(payload: payloads[1], deviceLabel: "Reader")
            do {
                _ = try await coord.createChatThread(on: read)
                XCTFail("Read-only pairing cannot create threads")
            } catch NestraError.forbidden {}
            let swapped = PairedNodeConfig(nodeId: node.id, origin: read.origin, displayName: node.displayName,
                                           deviceId: node.deviceId, scopes: node.scopes, pairedAt: node.pairedAt)
            XCTAssertThrowsError(try coord.client(for: swapped))
        }
    }

    @MainActor
    func testPushTokenLaunchPairingRotationAndUnregister() async throws {
        try await withChatHosts { payloads in
            let tokens = InMemoryTokenStore(), metadata = InMemoryMetadataStore()
            let coord = NestraCoordinator(tokenStore: tokens, metadataStore: metadata, biometricGate: MockBiometricGate())
            await coord.registerPushToken(String(repeating: "ab", count: 32), environment: "sandbox")
            for payload in payloads {
                let node = try await coord.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
                XCTAssertEqual(coord.pushStatuses[node.id]?.environment, "sandbox")
                XCTAssertEqual(coord.pushStatuses[node.id]?.registered, true)
                XCTAssertEqual(coord.pushStatuses[node.id]?.active, false)
            }
            let first = try XCTUnwrap(coord.nodes.first)
            let removed = try await coord.unregisterPushToken(on: first)
            XCTAssertFalse(removed.registered)
            XCTAssertNil(removed.environment)
            let launched = NestraCoordinator(tokenStore: tokens, metadataStore: metadata, biometricGate: MockBiometricGate())
            await launched.registerPushToken(String(repeating: "cd", count: 32), environment: "production")
            XCTAssertEqual(launched.pushStatuses.count, 2)
            for node in launched.nodes {
                let status = try await launched.fetchPushStatus(on: node)
                XCTAssertEqual(status.environment, "production")
                XCTAssertFalse(status.apnsConfigured)
                await launched.removeNode(node)
                XCTAssertNil(try tokens.loadToken(for: node.id))
                XCTAssertNil(launched.pushStatuses[node.id])
            }
        }
    }

    func testSeamComparisonAndLegacyRunSummaryDecoding() throws {
        let decoder = JSONDecoder()

        // Legacy v0.18 JSON (without consensus_status / seam_comparison / primary_image) must decode cleanly
        let legacyJSON = """
        {
          "run_key": "k1",
          "run_id": "legacy-1",
          "status": "COMPLETED",
          "goal": "Ship v0.18"
        }
        """
        let legacy = try decoder.decode(RunSummary.self, from: Data(legacyJSON.utf8))
        XCTAssertEqual(legacy.consensusStatus, .unverified)
        XCTAssertNil(legacy.primaryImage)
        XCTAssertNil(legacy.seamComparison)

        // v0.19 JSON with authentic dual-model Seam comparison
        let seamJSON = """
        {
          "node_id": "node-1",
          "run_key": "k2",
          "run_id": "checkout-1",
          "status": "WAITING_FOR_OWNER",
          "open_question": {
            "question_id": "q-1",
            "prompt": "Choose checkout layout",
            "seq": 3,
            "options": ["One screen", "Two steps"]
          },
          "consensus_status": "divergent",
          "seam_comparison": {
            "question_id": "q-1",
            "consensus_status": "divergent",
            "options": [
              {
                "option": "One screen",
                "reviewer": "neon",
                "verdict": "PROPOSE",
                "summary": "1 screen · Address + Card",
                "consequence": "2 fewer taps for returning buyers",
                "evidence_ref": "seam_a.png"
              },
              {
                "option": "Two steps",
                "reviewer": "astra",
                "verdict": "PROPOSE",
                "summary": "2 steps · Delivery then Pay",
                "consequence": "Shipping cost clear before payment",
                "evidence_ref": "seam_b.png"
              }
            ]
          }
        }
        """
        let inbox = try decoder.decode(InboxItem.self, from: Data(seamJSON.utf8))
        XCTAssertEqual(inbox.consensusStatus, .divergent)
        let seam = try XCTUnwrap(inbox.seamComparison)
        XCTAssertTrue(seam.hasDualOptions)
        XCTAssertEqual(seam.options.count, 2)
        XCTAssertEqual(seam.options[0].reviewer, "neon")
        XCTAssertEqual(seam.options[0].evidenceRef, "seam_a.png")
        XCTAssertEqual(seam.options[1].reviewer, "astra")

        // Single-reviewer comparison must NOT claim hasDualOptions
        let singleSeam = SeamComparison(
            questionId: "q-1",
            options: [
                SeamOptionEvidence(option: "A", reviewer: "neon", summary: "A", consequence: "C1"),
                SeamOptionEvidence(option: "B", reviewer: "neon", summary: "B", consequence: "C2"),
            ]
        )
        XCTAssertFalse(singleSeam.hasDualOptions)

        // Agreeing reviewers (both recommending option A) must NOT claim hasDualOptions
        let agreeingSeam = SeamComparison(
            questionId: "q-1",
            options: [
                SeamOptionEvidence(option: "A", reviewer: "neon", summary: "A", consequence: "C1"),
                SeamOptionEvidence(option: "A", reviewer: "astra", summary: "A", consequence: "C2"),
            ]
        )
        XCTAssertFalse(agreeingSeam.hasDualOptions)
    }

    @MainActor
    private func withStudioHost(_ test: (NestraCoordinator, PairedNodeConfig) async throws -> Void) async throws {
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-c", #"""
        import http.server, json
        class Host(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def reply(self, status, **fields):
                body = json.dumps(dict(node_id="studio", **fields)).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_GET(self):
                runs = [dict(node_id="studio", run_key=k, run_id=k, goal=k, status="RUNNING", is_running=True)
                        for k in ("alpha", "beta")]
                self.reply(200, runs=runs, projects=[], items=[], drafts=[])
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/actions/start"):
                    return self.reply(403, error="manual_review_required_on_mac", reason="Custom check")
                if body.get("action_id") == "act_consumed":
                    return self.reply(409, error="action_already_consumed", detail="action_already_consumed_or_expired")
                if self.path != "/api/v1/chat/threads/t/turns" or body not in (
                    {
                        "message":"Prepare plan", "client_turn_id":"client", "action_id":"act_1",
                        "intent":"draft_plan", "project_id":"maps"
                    },
                    {
                        "message":"Resume negotiation", "client_turn_id":"client-resume", "action_id":"act_resume",
                        "intent":"resume_negotiate", "project_id":"maps"
                    },
                ):
                    return self.reply(400, error="wrong_action")
                neg_summary = None
                if body["intent"] == "resume_negotiate":
                    neg_summary = dict(
                        consensus="approved", neon_verdict="APPROVE", astra_verdict="APPROVE",
                        vetoes=[], calls_used=6, plan_sha256="sha",
                        stage="r2", resumable=False, resumed=True,
                        diagnostics=[
                            dict(partner="astra", stage="r1", reason="timeout", attempt=1, elapsed_s=60.0, limit_s=60.0),
                            dict(partner="astra", stage="r1", reason="timeout", attempt=2, elapsed_s=60.0, limit_s=60.0),
                        ],
                    )
                self.reply(202, turn=dict(turn_id="turn", thread_id="t", status="completed",
                    created_at="now", updated_at="now", routed_action=body["intent"],
                    negotiate_summary=neg_summary,
                    plan_card=dict(draft_id="d", project_id="maps", plan_sha256="sha", goal="Map",
                                   node_id="studio", approved_run_key="beta", approved=True)),
                    thread=dict(thread_id="t", title="Map", created_at="now", updated_at="now",
                                message_count=2, last_message_preview="Map", linked_draft_ids=["d"], language="en",
                                linked_runs=[dict(draft_id="d", node_id="studio", run_key="beta", linked_at="now")]))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
        print(server.server_port, flush=True)
        server.serve_forever()
        """#]
        let output = Pipe()
        server.standardOutput = output
        try server.run()
        defer { server.terminate() }
        let port = String(decoding: output.fileHandleForReading.availableData, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let node = PairedNodeConfig(nodeId: "studio", origin: "http://127.0.0.1:\(port)",
                                    displayName: "Studio", deviceId: "phone", scopes: ["read", "chat", "decide"])
        let tokens = InMemoryTokenStore(), metadata = InMemoryMetadataStore()
        metadata.saveNodes([node])
        try tokens.saveToken("test", for: node.id)
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let coordinator = NestraCoordinator(tokenStore: tokens, metadataStore: metadata,
                                            cache: OfflineSummaryCache(directory: directory))
        try await test(coordinator, node)
    }

    @MainActor
    func testSubmitSuggestedActionAndLinkedMission() async throws {
        try await withStudioHost { coordinator, node in
            let response = try await coordinator.submitTurn(on: node, threadId: "t", message: "Prepare plan",
                clientTurnId: "client", intent: "draft_plan", projectId: "maps", actionId: "act_1")
            XCTAssertEqual(response.turn.routedAction, "draft_plan")
            XCTAssertEqual(response.turn.planCard?.nodeId, node.id)
            XCTAssertEqual(response.turn.planCard?.approvedRunKey, "beta")
            XCTAssertEqual(response.thread?.language, "en")
            XCTAssertEqual(response.thread?.linkedRuns?.first?.runKey, "beta")
        }
    }

    func testAgentEventsAndPersistedAssistantDetails() throws {
        let data = Data(#"""
        [
          {"seq":1,"event":"negotiate.summary","consensus":"veto","neon_verdict":"VETO",
           "astra_verdict":"APPROVE","vetoes":["Missing test"],"calls_used":7,"plan_sha256":null},
          {"seq":2,"event":"draft.failed","error":"plan_draft_failed","message":"Please retry."},
          {"seq":3,"event":"completed","assistant_message":{
            "message_id":"m","role":"assistant","content":"Review","created_at":"now","model_status":"llm",
            "suggested_actions":[{"id":"act_1","kind":"draft_plan","label":"Prepare plan"}],
            "negotiate_summary":{"consensus":"veto","neon_verdict":"VETO","astra_verdict":"APPROVE",
                                 "vetoes":["Missing test"],"calls_used":7},
            "draft_failed":{"error":"plan_draft_failed","message":"Please retry."},
            "plan_card":{"draft_id":"d","project_id":"maps","goal":"Map","plan_sha256":"sha",
                         "node_id":"studio","approved_run_key":"beta"}
          }}
        ]
        """#.utf8)
        let events = try JSONDecoder().decode([TurnEvent].self, from: data)
        XCTAssertEqual(try JSONDecoder().decode([TurnEvent].self, from: JSONEncoder().encode(events)), events)
        let reply = try XCTUnwrap(events.last?.assistantMessage)
        XCTAssertEqual(reply.suggestedActions?.first?.id, "act_1")
        XCTAssertEqual(events[0].negotiateSummary?.vetoes, ["Missing test"])
        XCTAssertEqual(events[0].negotiateSummary, reply.negotiateSummary)
        XCTAssertEqual(events[1].message, "Please retry.")
        XCTAssertEqual(events[1].draftFailed?.error, "plan_draft_failed")
        XCTAssertEqual(events[1].draftFailed, reply.draftFailed)
        XCTAssertEqual(reply.planCard?.nodeId, "studio")
        XCTAssertEqual(reply.planCard?.approvedRunKey, "beta")
    }

    @MainActor
    func testManualReviewDoesNotInvalidatePairingOrRuns() async throws {
        try await withStudioHost { coordinator, node in
            await coordinator.refreshNode(node)
            do {
                _ = try await coordinator.client(for: node).startRun(runKey: "beta")
                XCTFail("Expected Mac review requirement")
            } catch let error as NestraError {
                XCTAssertEqual(error, .manualReviewRequired("Custom check"))
            }
            XCTAssertNil(coordinator.nodeStatuses[node.id]?.errorMessage)
            XCTAssertEqual(coordinator.runs.count, 2)
        }
    }

    @MainActor
    func testConcurrentMissionsRequireExactNodeAndRunKey() async throws {
        try await withStudioHost { coordinator, node in
            await coordinator.refreshNode(node)
            XCTAssertEqual(coordinator.federatedRun(nodeId: node.id, runKey: "beta")?.run.goal, "beta")
            XCTAssertEqual(coordinator.federatedRun(nodeId: node.id, runKey: "alpha")?.run.goal, "alpha")
            XCTAssertNil(coordinator.federatedRun(nodeId: "other", runKey: "beta"))
            XCTAssertNil(coordinator.federatedRun(nodeId: node.id, runKey: "missing"))
        }
    }

    func testDurableTurnAndPlanCardDecoding() throws {
        let decoder = JSONDecoder()
        let json = """
        {
          "node_id": "node-1",
          "turn": {
            "turn_id": "turn_0123456789abcdef",
            "thread_id": "thread_0123456789abcdef",
            "client_turn_id": "ct-1",
            "status": "running",
            "user_message_id": "msg_1",
            "code_read_enabled": true,
            "created_at": "2026-12-17T14:00:00Z",
            "updated_at": "2026-12-17T14:00:00Z"
          },
          "user_message": {
            "message_id": "msg_1",
            "role": "user",
            "content": "Sprawdź Explore",
            "created_at": "2026-12-17T14:00:00Z",
            "context": {"run_id": "r1", "title": "Explore bug", "idea_ids": ["idea_1"]}
          },
          "reused": false
        }
        """
        let submit = try decoder.decode(TurnSubmitResponse.self, from: Data(json.utf8))
        XCTAssertEqual(submit.turn.turnId, "turn_0123456789abcdef")
        XCTAssertTrue(submit.turn.codeReadEnabled)
        XCTAssertFalse(submit.turn.isTerminal)
        XCTAssertEqual(submit.userMessage?.context?.title, "Explore bug")
        XCTAssertEqual(submit.userMessage?.context?.ideaIds, ["idea_1"])

        let evJSON = """
        {
          "seq": 5,
          "event": "completed",
          "plan_card": {
            "draft_id": "draft_0123456789abcdef",
            "project_id": "demo",
            "goal": "Fix Explore",
            "milestone_count": 3,
            "plan_sha256": "\(String(repeating: "a", count: 64))",
            "execution_gate": "ready",
            "execution_gate_reason": "Approved verification profile",
            "approved": false
          }
        }
        """
        let ev = try decoder.decode(TurnEvent.self, from: Data(evJSON.utf8))
        XCTAssertEqual(ev.seq, 5)
        XCTAssertEqual(ev.planCard?.milestoneCount, 3)
        XCTAssertEqual(ev.planCard?.executionGate, "ready")

        let draftJSON = """
        {
          "draft_id": "draft_0123456789abcdef",
          "version": 1,
          "immutable": true,
          "node_id": "node-1",
          "project_id": "demo",
          "base_commit": "\(String(repeating: "b", count: 40))",
          "plan_sha256": "\(String(repeating: "c", count: 64))",
          "planner_status": "llm",
          "goal": "Manual check review",
          "milestones": [{"id": "M1", "title": "Step", "task": "Run", "covers": ["C1"], "risk": [], "check": ["bash", "-c", "echo hi"]}],
          "criteria": [{"id": "C1", "text": "Passes", "check": ["python3", "-m", "unittest"], "behavioral": true}],
          "secrets": [],
          "approved": false,
          "execution_gate": "manual_review_required",
          "execution_gate_reason": "Custom verification checks require review before auto-run (M1: bash)."
        }
        """
        let draft = try decoder.decode(PlanDraft.self, from: Data(draftJSON.utf8))
        XCTAssertEqual(draft.executionGate, "manual_review_required")
        XCTAssertEqual(draft.milestones.first?.check, ["bash", "-c", "echo hi"])
        let approvedDraft = draft.markingApproved(runKey: "run-1")
        XCTAssertEqual(approvedDraft.executionGate, "manual_review_required")
        XCTAssertEqual(approvedDraft.executionGateReason, draft.executionGateReason)
    }

    @MainActor
    func testConsumedActionUsesHostErrorCodeAndOffersRefresh() async throws {
        try await withStudioHost { coordinator, node in
            do {
                _ = try await coordinator.submitTurn(on: node, threadId: "t", message: "Resume negotiation",
                    clientTurnId: "stale", intent: "resume_negotiate", projectId: "maps", actionId: "act_consumed")
                XCTFail("Expected a consumed action conflict")
            } catch let error as NestraError {
                XCTAssertEqual(error, .actionUnavailable)
                XCTAssertEqual(error.localizedDescription, "This action is no longer available. Refresh to see the latest state.")
            }
        }
    }

    @MainActor
    func testSubmitResumeNegotiateActionSendsActionIdAndIntent() async throws {
        try await withStudioHost { coordinator, node in
            let response = try await coordinator.submitTurn(
                on: node,
                threadId: "t",
                message: "Resume negotiation",
                clientTurnId: "client-resume",
                intent: "resume_negotiate",
                projectId: "maps",
                actionId: "act_resume"
            )
            XCTAssertEqual(response.turn.routedAction, "resume_negotiate")
            XCTAssertEqual(response.turn.negotiateSummary?.consensus, "approved")
            XCTAssertEqual(response.turn.negotiateSummary?.stage, "r2")
            XCTAssertEqual(response.turn.negotiateSummary?.resumable, false)
            XCTAssertEqual(response.turn.negotiateSummary?.wasResumed, true)
            XCTAssertEqual(response.turn.negotiateSummary?.diagnosticEntries.count, 2)
            XCTAssertEqual(response.turn.negotiateSummary?.diagnosticEntries.first?.partner, "astra")
            XCTAssertEqual(response.turn.negotiateSummary?.diagnosticEntries.first?.reason, "timeout")
        }
    }

    func testNegotiateRecoveryEventsAndDiagnosticsOnSuccess() throws {
        let pausedJSON = Data(#"""
        [
          {
            "seq": 1,
            "event": "negotiate.summary",
            "consensus": "single_model",
            "neon_verdict": "ok",
            "astra_verdict": "timeout",
            "vetoes": [],
            "calls_used": 4,
            "plan_sha256": null,
            "stage": "r1",
            "resumable": true,
            "resumed": false,
            "diagnostics": [
              {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 1, "elapsed_s": 60.0, "limit_s": 60.0},
              {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 2, "elapsed_s": 60.0, "limit_s": 60.0}
            ]
          },
          {
            "seq": 2,
            "event": "completed",
            "assistant_message": {
              "message_id": "msg_pause",
              "role": "assistant",
              "content": "Astra timed out twice in Round 1. Your checkpoint is saved.",
              "created_at": "2026-12-18T00:00:00Z",
              "model_status": "llm",
              "negotiate_summary": {
                "consensus": "single_model",
                "neon_verdict": "ok",
                "astra_verdict": "timeout",
                "vetoes": [],
                "calls_used": 4,
                "plan_sha256": null,
                "stage": "r1",
                "resumable": true,
                "resumed": false,
                "diagnostics": [
                  {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 1, "elapsed_s": 60.0, "limit_s": 60.0},
                  {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 2, "elapsed_s": 60.0, "limit_s": 60.0}
                ]
              },
              "suggested_actions": [
                {"id": "act_resume_1", "kind": "resume_negotiate", "label": "raw_untrusted_label"},
                {"id": "act_solo_1", "kind": "draft_plan", "label": "Prepare plan (SOLO)"}
              ]
            }
          },
          {
            "seq": 3,
            "event": "completed",
            "assistant_message": {
              "message_id": "msg_done",
              "role": "assistant",
              "content": "Neon × Astra consensus reached.",
              "created_at": "2026-12-18T00:01:00Z",
              "model_status": "llm",
              "negotiate_summary": {
                "consensus": "approved",
                "neon_verdict": "APPROVE",
                "astra_verdict": "APPROVE",
                "vetoes": [],
                "calls_used": 7,
                "plan_sha256": "abc123def456",
                "stage": "r2",
                "resumable": false,
                "resumed": true,
                "diagnostics": [
                  {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 1, "elapsed_s": 60.0, "limit_s": 60.0},
                  {"partner": "astra", "stage": "r1", "reason": "timeout", "attempt": 2, "elapsed_s": 60.0, "limit_s": 60.0}
                ]
              },
              "plan_card": {
                "draft_id": "draft_0123456789abcdef",
                "project_id": "garden",
                "goal": "Add frost alerts for spring seedlings",
                "milestone_count": 1,
                "plan_sha256": "abc123def456",
                "execution_gate": "ready",
                "approved": false
              }
            }
          }
        ]
        """#.utf8)

        let events = try JSONDecoder().decode([TurnEvent].self, from: pausedJSON)
        XCTAssertEqual(try JSONDecoder().decode([TurnEvent].self, from: JSONEncoder().encode(events)), events)

        let pausedSummary = try XCTUnwrap(events[0].negotiateSummary)
        XCTAssertEqual(pausedSummary, events[1].assistantMessage?.negotiateSummary)
        XCTAssertEqual(pausedSummary.stage, "r1")
        XCTAssertTrue(pausedSummary.isResumable)
        XCTAssertFalse(pausedSummary.wasResumed)
        XCTAssertEqual(pausedSummary.diagnosticEntries.count, 2)
        XCTAssertEqual(pausedSummary.diagnosticEntries[1].attempt, 2)

        let actions = try XCTUnwrap(events[1].assistantMessage?.suggestedActions)
        XCTAssertEqual(actions.map(\.kind), ["resume_negotiate", "draft_plan"])
        XCTAssertEqual(NegotiatePresentation.safeActionLabel(for: actions[0], polish: false), "Resume negotiation")
        XCTAssertEqual(NegotiatePresentation.safeActionLabel(for: actions[0], polish: true), "Dokończ porównanie")
        XCTAssertEqual(NegotiatePresentation.safeActionLabel(for: actions[1], polish: false), "Plan without comparing")

        let resumedSummary = try XCTUnwrap(events[2].assistantMessage?.negotiateSummary)
        XCTAssertEqual(resumedSummary.consensus, "approved")
        XCTAssertTrue(resumedSummary.wasResumed)
        XCTAssertFalse(resumedSummary.isResumable)
        XCTAssertEqual(resumedSummary.diagnosticEntries.count, 2)
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: resumedSummary, polish: false), "Neon × Astra · Approved after resume")
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: resumedSummary, polish: true), "Neon × Astra · Uzgodniono po wznowieniu")
        XCTAssertEqual(NegotiatePresentation.diagnosticsToggleTitle(for: resumedSummary, polish: false), "Prior attempts (2)")
        XCTAssertEqual(NegotiatePresentation.diagnosticsToggleTitle(for: resumedSummary, polish: true), "Wcześniejsze próby (2)")
    }

    func testNegotiateRecoveryBackwardCompatibilityWithOldMessages() throws {
        let oldMessageJSON = Data(#"""
        {
          "message_id": "msg_old",
          "role": "assistant",
          "content": "Legacy summary",
          "created_at": "2026-12-01T10:00:00Z",
          "model_status": "llm",
          "negotiate_summary": {
            "consensus": "single_model",
            "neon_verdict": "ok",
            "astra_verdict": "unavailable",
            "vetoes": [],
            "calls_used": 2
          },
          "suggested_actions": [
            {"id": "act_legacy", "kind": "draft_plan", "label": "Prepare plan (SOLO)"}
          ]
        }
        """#.utf8)

        let msg = try JSONDecoder().decode(ChatMessage.self, from: oldMessageJSON)
        let summary = try XCTUnwrap(msg.negotiateSummary)
        XCTAssertNil(summary.stage)
        XCTAssertNil(summary.resumable)
        XCTAssertNil(summary.resumed)
        XCTAssertFalse(summary.isResumable)
        XCTAssertFalse(summary.wasResumed)
        XCTAssertTrue(summary.diagnosticEntries.isEmpty)
        XCTAssertNil(NegotiatePresentation.diagnosticsToggleTitle(for: summary, polish: false))
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: summary, polish: false), "Neon × Astra · Incomplete consensus")
        XCTAssertEqual(NegotiatePresentation.verdictLabel(summary.neonVerdict, polish: false), "Ready")
        XCTAssertEqual(NegotiatePresentation.verdictLabel(summary.astraVerdict, polish: false), "Unavailable")
        XCTAssertEqual(msg.suggestedActions?.first?.isConsumed, false)

        // Malformed diagnostics or unknown future fields must never break message decoding.
        let futureMessageJSON = Data(#"""
        {
          "message_id": "msg_future",
          "role": "assistant",
          "content": "Future summary",
          "created_at": "2026-12-18T10:00:00Z",
          "model_status": "llm",
          "negotiate_summary": {
            "consensus": "future_state",
            "neon_verdict": "brand_new_code",
            "astra_verdict": "",
            "vetoes": ["brand_new_veto_code"],
            "calls_used": 1,
            "stage": "r9",
            "diagnostics": "unexpected_shape"
          },
          "suggested_actions": [
            {"id": "act_done", "kind": "resume_negotiate", "label": "Resume", "consumed_at": "2026-12-18T10:01:00Z"},
            {"id": "act_unknown", "kind": "future_action", "label": "Do magic"}
          ]
        }
        """#.utf8)
        let futureMsg = try JSONDecoder().decode(ChatMessage.self, from: futureMessageJSON)
        let futureSummary = try XCTUnwrap(futureMsg.negotiateSummary)
        XCTAssertTrue(futureSummary.diagnosticEntries.isEmpty)
        XCTAssertFalse(NegotiatePresentation.headerTitle(for: futureSummary, polish: false).contains("future_state"))
        XCTAssertEqual(NegotiatePresentation.verdictLabel(futureSummary.neonVerdict, polish: false), "Interrupted")
        XCTAssertEqual(NegotiatePresentation.humanizeVeto("brand_new_veto_code", polish: false), "This step was interrupted.")
        XCTAssertNil(NegotiatePresentation.safeActionLabel(for: try XCTUnwrap(futureMsg.suggestedActions?.first), polish: false))
        XCTAssertNil(NegotiatePresentation.safeActionLabel(for: try XCTUnwrap(futureMsg.suggestedActions?.last), polish: false))
    }

    func testNegotiatePresentationNoDuplicativeBannerAndNoRawTechnicalCodes() {
        let summary = NegotiateSummary(
            consensus: "single_model",
            neonVerdict: "ok",
            astraVerdict: "timeout",
            vetoes: ["budget_exhausted", "Astra: partner_unavailable", "Neon: Missing rollback test"],
            callsUsed: 4,
            stage: "r1",
            resumable: true,
            resumed: false,
            diagnostics: []
        )
        let draftFailed = DraftFailureInfo(
            error: "partners_unavailable",
            message: "Astra timed out in Round 1."
        )

        // Negotiation turns suppress duplicative draft.failed banner and keep server reply visible.
        XCTAssertFalse(NegotiatePresentation.shouldShowDraftFailureBanner(summary: summary, draftFailed: draftFailed))
        XCTAssertTrue(NegotiatePresentation.shouldShowAssistantBubble(
            content: "Astra timed out in Round 1.",
            summary: summary,
            draftFailed: draftFailed
        ))

        // Non-negotiation SOLO draft failures still show the banner without duplicating identical bubble text.
        XCTAssertTrue(NegotiatePresentation.shouldShowDraftFailureBanner(summary: nil, draftFailed: draftFailed))
        XCTAssertFalse(NegotiatePresentation.shouldShowAssistantBubble(
            content: "Astra timed out in Round 1.",
            summary: nil,
            draftFailed: draftFailed
        ))
        XCTAssertEqual(
            NegotiatePresentation.safeDraftFailureMessage(DraftFailureInfo(error: "plan_draft_failed", message: "plan_draft_failed"), polish: false),
            "Couldn’t prepare the plan."
        )
        XCTAssertEqual(
            NegotiatePresentation.safeDraftFailureMessage(DraftFailureInfo(error: "model_unavailable", message: "model_unavailable"), polish: true),
            "Model na Macu był chwilowo niedostępny — nie udało się przygotować planu."
        )

        // Every contract reason + partner + stage renders cleanly in EN and PL without raw snake_case codes.
        let reasons = [
            "timeout", "quota", "empty_response", "process_error", "budget_exhausted",
            "unavailable", "invalid_response", "disabled", "recursion_guard",
            "missing_binary", "stale_context",
        ]
        let malformed = NegotiateDiagnostic(partner: "astra", stage: "r1", reason: "timeout",
                                             elapsedS: 1e100, limitS: 1e100)
        XCTAssertTrue(NegotiatePresentation.diagnosticLine(malformed, polish: true).contains("przekroczono limit czasu"))
        let partners = ["astra", "neon", "planner"]
        let stages = ["r0", "r1", "plan", "r2"]

        for (idx, reason) in reasons.enumerated() {
            let diag = NegotiateDiagnostic(
                partner: partners[idx % partners.count],
                stage: stages[idx % stages.count],
                reason: reason,
                attempt: idx + 1,
                elapsedS: idx == 0 ? 0.2 : 15.0,
                limitS: 60.0
            )
            for polish in [false, true] {
                let line = NegotiatePresentation.diagnosticLine(diag, polish: polish)
                XCTAssertFalse(line.contains("_"), "Raw code leaked in diagnostic line: \(line)")
                XCTAssertFalse(line.lowercased().contains("r0"), "Raw stage leaked: \(line)")
                XCTAssertFalse(line.lowercased().contains("r1"), "Raw stage leaked: \(line)")
                XCTAssertFalse(line.lowercased().contains("r2"), "Raw stage leaked: \(line)")
            }
        }

        XCTAssertEqual(NegotiatePresentation.humanizeVeto("budget_exhausted", polish: false), "Negotiation reached its time limit.")
        XCTAssertEqual(NegotiatePresentation.humanizeVeto("Astra: partner_unavailable", polish: false), "Astra: Partner was temporarily unavailable.")
        XCTAssertEqual(NegotiatePresentation.humanizeVeto("Neon: Missing rollback test", polish: false), "Neon: Missing rollback test")
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: summary, polish: false), "Comparison paused")
        XCTAssertEqual(NegotiatePresentation.headerTitle(for: summary, polish: true), "Porównanie wstrzymane")
    }
}
