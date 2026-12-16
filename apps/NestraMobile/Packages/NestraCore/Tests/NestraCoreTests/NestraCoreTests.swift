import Foundation
import XCTest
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

final class NestraCoreTests: XCTestCase {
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

    @MainActor
    func testLiveEndToEndAgainstRealNestraUIServer() async throws {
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
        app = ui.approve_via_cockpit(runs_root=runs_root, repo_path=str(repo), plan_path=str(plan_file), run_id="mobile-e2e")
        st_dir = Path(app["state_dir"])
        (st_dir / "evidence").mkdir(parents=True, exist_ok=True)
        (st_dir / "evidence" / "living_eyes_desktop.png").write_bytes(ui.PWA_ICON_PNG)

        w = tmp / "worker.py"
        w.write_text(
            "import json, os\nfrom pathlib import Path\n"
            "p = Path(os.environ['NESTRA_PROMPT_FILE']).read_text(encoding='utf-8')\n"
            "if 'Owner answer:' not in p:\n"
            "    Path(os.environ['NESTRA_QUESTION_OUT_FILE']).write_text(json.dumps({'question_id': 'q-mob', 'prompt': 'Ship mobile build?'}), encoding='utf-8')\n"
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
                print(json.dumps({"rc": rc2}), flush=True)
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
        let outPipe = Pipe()
        let inPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardInput = inPipe
        try proc.run()
        defer {
            if proc.isRunning {
                try? inPipe.fileHandleForWriting.write(contentsOf: Data("quit\n".utf8))
                proc.terminate()
            }
        }

        func readLineJSON() throws -> [String: Any] {
            var buf = Data()
            while true {
                let chunk = outPipe.fileHandleForReading.readData(ofLength: 1)
                if chunk.isEmpty { break }
                if chunk[0] == 0x0A { break }
                buf.append(chunk)
            }
            return try XCTUnwrap(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        }

        let boot = try readLineJSON()
        let pairURI = try XCTUnwrap(boot["pair_uri"] as? String)
        let runKey = try XCTUnwrap(boot["run_key"] as? String)

        let tokenStore = InMemoryTokenStore()
        let metaStore = InMemoryMetadataStore()
        let biometrics = MockBiometricGate(shouldApprove: false)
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
            XCTFail("confirmAndCompletePairing failed: \(error)")
            return
        }
        XCTAssertEqual(paired.nodeId, payload.nodeId)
        XCTAssertEqual(coord.runs.count, 1)
        XCTAssertEqual(coord.inboxItems.count, 1)
        XCTAssertEqual(coord.inboxItems[0].deliveryState, .open)
        XCTAssertEqual(coord.projectsByNode[paired.nodeId]?.first?.projectId, "demo-proj")

        // 2) Verify offline cache saved read-only summary with ZERO bearer tokens on disk
        XCTAssertTrue(coord.nodeStatuses[paired.nodeId]?.online == true, "Node error: \(coord.nodeStatuses[paired.nodeId]?.errorMessage ?? "none")")
        let cachedFile = cacheDir.appendingPathComponent("\(paired.nodeId).json")
        let cachedText = try String(contentsOf: cachedFile, encoding: .utf8)
        let storedToken = try XCTUnwrap(try tokenStore.loadToken(for: paired.nodeId))
        XCTAssertFalse(cachedText.contains(storedToken), "Offline cache must NEVER contain Bearer tokens!")

        // 3) Verify Living Eyes PNG fetch & Run Detail & Changes
        let api = try coord.client(for: paired)
        let detail = try await api.fetchRunDetail(runKey: runKey)
        XCTAssertEqual(detail.runId, "mobile-e2e")
        XCTAssertEqual(detail.evidence.images, ["living_eyes_desktop.png"])
        let pngData = try await api.fetchEvidencePNG(runKey: runKey, filename: "living_eyes_desktop.png")
        XCTAssertGreaterThan(pngData.count, 32)
        let changes = try await api.fetchRunChanges(runKey: runKey)
        XCTAssertTrue(changes.available)

        // 4) Verify SSE live stream delivers journal events with monotonic cursor IDs
        var receivedSSE: [SSEEvent] = []
        let sseTask = Task {
            for try await ev in api.streamEvents(runKey: runKey) {
                receivedSSE.append(ev)
                if receivedSSE.count >= 2 { break }
            }
        }
        try await Task.sleep(nanoseconds: 700_000_000)
        sseTask.cancel()
        XCTAssertFalse(receivedSSE.isEmpty, "SSE stream must emit initial journal events")
        XCTAssertNotNil(receivedSSE.first?.id)
        XCTAssertTrue(receivedSSE.allSatisfy { $0.shouldTriggerDetailRefresh }, "Server snapshot/activity events must trigger live refresh!")

        // 5) Consult (`chat` scope) & Plan Draft (`Vision -> Plan`)
        let consult = try await api.sendConsult(runKey: runKey, message: "What is the current status?")
        XCTAssertFalse(consult.authorizedExecution)
        XCTAssertEqual(consult.modelStatus, "model_unavailable")

        let draft = try await api.createPlanDraft(projectId: "demo-proj", vision: "Add health badge. Verify badge rendering.")
        XCTAssertEqual(draft.nodeId, paired.nodeId)
        XCTAssertFalse(draft.approved)

        // 6) Biometric gate MUST block mutations when rejected (zero network call!)
        do {
            _ = try await coord.submitDecision(item: coord.inboxItems[0], answer: "Ship it", resume: false)
            XCTFail("Biometrics rejection must block decision submission")
        } catch let err as NestraError {
            if case .biometricsFailed = err {} else { XCTFail("Expected .biometricsFailed, got \(err)") }
        }
        XCTAssertEqual(biometrics.callCount, 1)

        // 7) Biometrics approved -> submit decision -> explicitly `queued (202)` -> runner commits -> inbox clears!
        biometrics.setApproved(true)
        let ansRes = try await coord.submitDecision(item: coord.inboxItems[0], answer: "Ship it", resume: false)
        XCTAssertEqual(ansRes.deliveryState, .queued)
        XCTAssertEqual(coord.inboxItems.first?.deliveryState, .queued)

        // Approve draft with biometrics enabled
        let draftApproval = try await coord.approveDraft(node: paired, draft: draft, runId: "from-mobile-1", startImmediately: false)
        XCTAssertTrue(draftApproval.approved)

        // Runner commits the queued decision -> inbox clears AND coordinator explicitly surfaces committed confirmation!
        inPipe.fileHandleForWriting.write(Data("commit_decision\n".utf8))
        let commitReply = try readLineJSON()
        XCTAssertEqual(commitReply["rc"] as? Int, 0)
        await coord.refreshAll()
        XCTAssertTrue(coord.inboxItems.isEmpty, "Committed decision must clear Decision Inbox")
        XCTAssertEqual(coord.recentlyCommittedDecisions.count, 1, "Runner commit must be explicitly visible!")
        XCTAssertEqual(coord.recentlyCommittedDecisions.first?.questionId, "q-mob")
        XCTAssertEqual(coord.recentlyCommittedDecisions.first?.answer, "Ship it")
        XCTAssertEqual(coord.recentlyCommittedDecisions.first?.wasSuperseded, false)

        // 8) Revoke device -> next request MUST fail with `.unauthorized` (401)
        inPipe.fileHandleForWriting.write(Data("revoke:\(paired.deviceId)\n".utf8))
        _ = try readLineJSON()
        do {
            _ = try await api.fetchHealth()
            XCTFail("Revoked token must fail with 401 unauthorized")
        } catch let err as NestraError {
            if case .unauthorized = err {} else { XCTFail("Expected .unauthorized, got \(err)") }
        }
    }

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
        let coord = NestraCoordinator(tokenStore: tokenStore, metadataStore: metaStore, biometricGate: MockBiometricGate())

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

    @MainActor
    func testCompetingDecisionShowsAuthoritativeRunnerAnswerNotSupersededSubmission() async throws {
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
            return try XCTUnwrap(JSONSerialization.jsonObject(with: buf) as? [String: Any])
        }
        let boot = try readJSON()
        let payload = try PairingURIParser.parse(try XCTUnwrap(boot["pair_uri"] as? String))
        let coord = NestraCoordinator(tokenStore: InMemoryTokenStore(), metadataStore: InMemoryMetadataStore(), biometricGate: MockBiometricGate(shouldApprove: true))
        _ = try await coord.confirmAndCompletePairing(payload: payload, deviceLabel: "Phone")
        // Mobile submits competing answer "Ship it"
        let item = try XCTUnwrap(coord.inboxItems.first)
        _ = try await coord.submitDecision(item: item, answer: "Ship it", resume: false)

        // Runner commits "Hold" (the first queued decision)
        inPipe.fileHandleForWriting.write(Data("commit\n".utf8))
        let commitOut = try readJSON()
        XCTAssertEqual(commitOut["rc"] as? Int, 0)
        await coord.refreshAll()

        let committed = try XCTUnwrap(coord.recentlyCommittedDecisions.first)
        XCTAssertEqual(committed.answer, "Hold", "Must display runner's authoritative committed answer, NEVER the superseded mobile answer!")
        XCTAssertTrue(committed.wasSuperseded, "Must explicitly flag that mobile's submission was superseded!")
    }
}
