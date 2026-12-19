import Foundation
import XCTest
@testable import NestraCore

final class ProjectSetupTests: XCTestCase {
    func testProjectSetupModelsDecodeAndRejectPhysicalOrTraversalPaths() throws {
        let decoder = JSONDecoder()

        let rootsJSON = Data(#"""
        {
          "node_id": "mac-1",
          "folder": "",
          "folders": [
            {"name": "Projects", "folder": "Projects"},
            {"name": "Work", "folder": "Work"}
          ],
          "can_select": false,
          "can_create": false,
          "truncated": false
        }
        """#.utf8)
        let roots = try decoder.decode(ProjectSetupBrowseResponse.self, from: rootsJSON)
        XCTAssertEqual(roots.nodeId, "mac-1")
        XCTAssertEqual(roots.folder, "")
        XCTAssertEqual(roots.folders.map(\.folder), ["Projects", "Work"])
        XCTAssertFalse(roots.canSelect)
        XCTAssertFalse(roots.canCreate)
        XCTAssertFalse(roots.truncated)

        // Reject physical paths and traversal segments in browse & preview payloads.
        for badPath in ["/Users/dev/Projects", "~/Projects", "Projects/../secret", "Projects\\Acme"] {
            let badBrowse = try JSONSerialization.data(withJSONObject: [
                "node_id": "mac-1",
                "folder": badPath,
                "folders": [],
                "can_select": true,
                "can_create": true,
                "truncated": false,
            ])
            XCTAssertThrowsError(try decoder.decode(ProjectSetupBrowseResponse.self, from: badBrowse), "Should reject \(badPath)")

            let badPreview = try JSONSerialization.data(withJSONObject: [
                "node_id": "mac-1",
                "ticket": "tkt-1",
                "folder": badPath,
                "label": "Acme",
                "project_id": "acme",
                "git_state": "new",
                "already_registered": false,
            ])
            XCTAssertThrowsError(try decoder.decode(ProjectSetupPreview.self, from: badPreview), "Should reject \(badPath)")
        }

        for (raw, expectedEmptyCommit, expectedUntracked) in [
            ("new", true, false),
            ("empty", true, false),
            ("untracked", true, true),
            ("unborn", true, true),
            ("ready", false, false),
        ] {
            let previewData = try JSONSerialization.data(withJSONObject: [
                "node_id": "mac-1",
                "ticket": "tkt-\(raw)",
                "folder": "Projects/Sample",
                "label": "Sample",
                "project_id": "sample",
                "git_state": raw,
                "already_registered": false,
            ])
            let preview = try decoder.decode(ProjectSetupPreview.self, from: previewData)
            XCTAssertEqual(preview.gitState.rawValue, raw)
            XCTAssertEqual(preview.gitState.createsEmptyInitialCommit, expectedEmptyCommit)
            XCTAssertEqual(preview.gitState.leavesExistingFilesOutsideGit, expectedUntracked)
        }
    }

    func testChatMessageProjectSetupInstructionDecodingAndAutoPreviewRules() throws {
        let decoder = JSONDecoder()

        let createComplete = Data(#"""
        {
          "message_id": "m1",
          "role": "assistant",
          "content": "Sprawdź podgląd nowego projektu Faktury.",
          "created_at": "2026-12-19T10:00:00Z",
          "model_status": "host",
          "project_setup": {
            "mode": "create",
            "folder": "Projects",
            "name": "Faktury"
          }
        }
        """#.utf8)
        let msg1 = try decoder.decode(ChatMessage.self, from: createComplete)
        XCTAssertEqual(msg1.projectSetup, ProjectSetupInstruction(mode: .create, folder: "Projects", name: "Faktury"))
        XCTAssertEqual(msg1.projectSetup?.canAutoPreview, true)

        // Missing name or folder routes to form instead of auto-preview.
        let missingName = Data(#"""
        {
          "message_id": "m2",
          "role": "assistant",
          "content": "Podaj nazwę projektu.",
          "created_at": "2026-12-19T10:01:00Z",
          "model_status": "host",
          "project_setup": {
            "mode": "create",
            "folder": "Projects",
            "name": ""
          }
        }
        """#.utf8)
        let msg2 = try decoder.decode(ChatMessage.self, from: missingName)
        XCTAssertEqual(msg2.projectSetup?.canAutoPreview, false)
        XCTAssertNotNil(ProjectSetupPresentation.missingFieldsPrompt(for: try XCTUnwrap(msg2.projectSetup), polish: true))

        // Existing folder with optional empty name CAN auto-preview.
        let existingNoLabel = Data(#"""
        {
          "message_id": "m3",
          "role": "assistant",
          "content": "Ready to review Orchard.",
          "created_at": "2026-12-19T10:02:00Z",
          "model_status": "host",
          "project_setup": {
            "mode": "existing",
            "folder": "Projects/Orchard",
            "name": ""
          }
        }
        """#.utf8)
        let msg3 = try decoder.decode(ChatMessage.self, from: existingNoLabel)
        XCTAssertEqual(msg3.projectSetup?.canAutoPreview, true)

        // User messages never carry host project_setup instructions.
        let userAttempt = Data(#"""
        {
          "message_id": "m4",
          "role": "user",
          "content": "Create project",
          "created_at": "2026-12-19T10:03:00Z",
          "project_setup": {
            "mode": "create",
            "folder": "Projects",
            "name": "Injected"
          }
        }
        """#.utf8)
        let msg4 = try decoder.decode(ChatMessage.self, from: userAttempt)
        XCTAssertNil(msg4.projectSetup)

        // Malformed or physical-path project_setup is dropped without breaking message decoding.
        let malformed = Data(#"""
        {
          "message_id": "m5",
          "role": "assistant",
          "content": "Fallback text",
          "created_at": "2026-12-19T10:04:00Z",
          "model_status": "host",
          "project_setup": {
            "mode": "create",
            "folder": "/etc/passwd",
            "name": "Bad"
          }
        }
        """#.utf8)
        let msg5 = try decoder.decode(ChatMessage.self, from: malformed)
        XCTAssertEqual(msg5.content, "Fallback text")
        XCTAssertNil(msg5.projectSetup)
    }

    func testProjectSetupHumanizedPresentationInPolishAndEnglish() {
        let states: [ProjectSetupGitState] = [.new, .empty, .untracked, .unborn, .ready]
        for state in states {
            let preview = ProjectSetupPreview(
                nodeId: "mac-1",
                ticket: "tkt",
                folder: "Projects/Orchard",
                label: "Orchard",
                projectId: "orchard",
                gitState: state,
                alreadyRegistered: false
            )
            for polish in [false, true] {
                let info = ProjectSetupPresentation.gitPresentation(for: preview, polish: polish)
                XCTAssertFalse(info.badgeTitle.isEmpty)
                XCTAssertFalse(info.summary.isEmpty)
                XCTAssertFalse(info.summary.contains("_"), "No raw codes in summary: \(info.summary)")
                if state == .untracked || state == .unborn {
                    XCTAssertNotNil(info.untrackedWarningTitle, "Must prominently warn for \(state)")
                    XCTAssertNotNil(info.untrackedWarningBody, "Must explain untracked files for \(state)")
                    XCTAssertEqual(info.tone, .warning)
                } else {
                    XCTAssertNil(info.untrackedWarningTitle)
                    XCTAssertNil(info.untrackedWarningBody)
                }
            }
        }

        let registered = ProjectSetupPreview(
            nodeId: "mac-1",
            ticket: "tkt",
            folder: "Projects/Orchard",
            label: "Orchard",
            projectId: "orchard",
            gitState: .ready,
            alreadyRegistered: true
        )
        XCTAssertEqual(
            ProjectSetupPresentation.confirmButtonTitle(for: registered, mode: .existing, polish: false),
            "Open Project with Face ID"
        )
        XCTAssertEqual(
            ProjectSetupPresentation.confirmButtonTitle(for: registered, mode: .existing, polish: true),
            "Otwórz projekt z Face ID"
        )

        let unfinished = ProjectSetupPreview(
            nodeId: "mac-1", ticket: "ticket", folder: "Projects/Orchard",
            label: "Orchard", projectId: "orchard", gitState: .unborn, alreadyRegistered: true
        )
        let info = ProjectSetupPresentation.gitPresentation(for: unfinished, polish: false)
        XCTAssertTrue(info.summary.contains("empty initial commit"))
        XCTAssertNotNil(info.untrackedWarningBody)
        XCTAssertEqual(
            ProjectSetupPresentation.confirmButtonTitle(for: unfinished, mode: .existing, polish: false),
            "Set Up Git with Face ID"
        )

        // All contract error codes map to clean PL/EN messages without leaking snake_case identifiers.
        let contractErrors: [(NestraError, ProjectSetupErrorRecovery)] = [
            (.httpError(400, "invalid_name"), .editInput),
            (.httpError(400, "invalid_folder"), .editInput),
            (.forbidden("insufficient_scope"), .none),
            (.httpError(404, "folder_not_found"), .retry),
            (.httpError(404, "unknown_endpoint"), .none),
            (.httpError(409, "folder_exists"), .editInput),
            (.httpError(409, "project_conflict"), .editInput),
            (.httpError(409, "stale_preview"), .refreshPreview),
            (.httpError(409, "unsafe_repository"), .editInput),
            (.httpError(503, "git_unavailable"), .retry),
            (.biometricsFailed("cancelled"), .retry),
            (.biometricsUnavailable("not enrolled"), .retry),
            (.networkFailure("offline"), .retry),
            (.requestTimedOut, .retry),
        ]
        for (err, expectedRecovery) in contractErrors {
            for polish in [false, true] {
                let presented = ProjectSetupPresentation.errorPresentation(err, polish: polish)
                XCTAssertNotNil(presented)
                XCTAssertEqual(presented?.recovery, expectedRecovery)
                XCTAssertFalse(presented?.message.contains("_") ?? true, "Raw code leaked: \(presented?.message ?? "")")
            }
        }
        XCTAssertNil(ProjectSetupPresentation.errorPresentation(CancellationError(), polish: false))
        XCTAssertNil(ProjectSetupPresentation.errorPresentation(URLError(.cancelled), polish: true))

        XCTAssertTrue(ProjectSetupPresentation.preferPolish(threadLanguage: "pl", preferredLanguages: ["en-US"]))
        XCTAssertFalse(ProjectSetupPresentation.preferPolish(threadLanguage: "en", preferredLanguages: ["pl-PL"]))
        XCTAssertTrue(ProjectSetupPresentation.preferPolish(
            threadLanguage: nil,
            messageContent: "Załóż nowy projekt w folderze Projects",
            preferredLanguages: ["en-US"]
        ))
        XCTAssertEqual(
            ProjectSetupPresentation.breadcrumbs(for: "Projects/Acme/Mobile").map(\.folder),
            ["Projects", "Projects/Acme", "Projects/Acme/Mobile"]
        )
        XCTAssertEqual(ProjectSetupPresentation.parentFolder(of: "Projects/Acme"), "Projects")
        XCTAssertEqual(ProjectSetupPresentation.parentFolder(of: "Projects"), "")
    }

    @MainActor
    func testProjectSetupEndToEndBrowsePreviewApplyBiometricGateAndScopes() async throws {
        let serverScript = #"""
        import http.server, json

        registered = []
        apply_calls = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def reply(self, status, payload):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def require_auth(self):
                if self.headers.get("Authorization") != "Bearer secret-token":
                    self.reply(401, {"error": "unauthorized"})
                    return False
                if not (self.headers.get("Origin") or "").startswith("http://127.0.0.1:"):
                    self.reply(403, {"error": "invalid_origin"})
                    return False
                return True

            def do_GET(self):
                if not self.require_auth(): return
                if self.path == "/api/v1/node":
                    return self.reply(200, {
                        "node_id": "mac-setup",
                        "version": "0.24.0",
                        "device_id": "phone-1",
                        "role": "owner",
                        "scopes": ["read", "code_read", "chat", "decide"],
                        "permissions_revision": 1,
                        "credential_generation": 1,
                    })
                if self.path == "/api/v1/projects":
                    return self.reply(200, {"node_id": "mac-setup", "projects": registered})
                if self.path == "/api/v1/runs":
                    return self.reply(200, {"node_id": "mac-setup", "runs": []})
                if self.path == "/api/v1/inbox":
                    return self.reply(200, {"node_id": "mac-setup", "items": []})
                if self.path == "/api/v1/drafts":
                    return self.reply(200, {"node_id": "mac-setup", "drafts": []})
                self.reply(404, {"error": "unknown_endpoint"})

            def do_POST(self):
                if not self.require_auth(): return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length)) if length else {}

                if self.path == "/api/v1/project-setup/browse":
                    folder = body.get("folder", "")
                    if folder == "":
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "folder": "",
                            "folders": [{"name": "Projects", "folder": "Projects"}],
                            "can_select": False,
                            "can_create": False,
                            "truncated": False,
                        })
                    if folder == "Projects":
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "folder": "Projects",
                            "folders": [{"name": "Orchard", "folder": "Projects/Orchard"}],
                            "can_select": False,
                            "can_create": True,
                            "truncated": False,
                        })
                    if folder == "Projects/Missing":
                        return self.reply(404, {"error": "folder_not_found"})
                    return self.reply(400, {"error": "invalid_folder"})

                if self.path == "/api/v1/project-setup/preview":
                    mode = body.get("mode")
                    folder = body.get("folder", "")
                    name = body.get("name", "")
                    if name == "Bad/Name":
                        return self.reply(400, {"error": "invalid_name"})
                    if name == "Taken":
                        return self.reply(409, {"error": "folder_exists"})
                    if name == "Conflict":
                        return self.reply(409, {"error": "project_conflict"})
                    if name == "Unsafe":
                        return self.reply(409, {"error": "unsafe_repository"})
                    if name == "NoGit":
                        return self.reply(503, {"error": "git_unavailable"})
                    if mode == "create" and folder == "Projects" and name == "Faktury":
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "ticket": "tkt-faktury",
                            "folder": "Projects/Faktury",
                            "label": "Faktury",
                            "project_id": "faktury",
                            "git_state": "new",
                            "already_registered": False,
                        })
                    if mode == "existing" and folder == "Projects/Orchard":
                        already = any(p["project_id"] == "orchard" for p in registered)
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "ticket": "tkt-orchard",
                            "folder": "Projects/Orchard",
                            "label": name or "Orchard",
                            "project_id": "orchard",
                            "git_state": "ready" if already else "untracked",
                            "already_registered": already,
                        })
                    return self.reply(400, {"error": "invalid_folder"})

                if self.path == "/api/v1/project-setup/apply":
                    ticket = body.get("ticket", "")
                    apply_calls.append(ticket)
                    if ticket == "tkt-stale":
                        return self.reply(409, {"error": "stale_preview"})
                    if ticket == "tkt-missing-uid":
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "created": True,
                            "project": {"project_id": "broken", "label": "Broken"},
                        })
                    if ticket == "tkt-faktury":
                        existing = next((p for p in registered if p["project_id"] == "faktury"), None)
                        created = existing is None
                        proj = existing or {
                            "project_id": "faktury",
                            "project_uid": "uid-faktury-1",
                            "name": "Faktury",
                            "label": "Faktury",
                            "head_sha": "1111111111111111111111111111111111111111",
                            "has_plan": False,
                            "idea_capture_muted": False,
                        }
                        if created:
                            registered.append(proj)
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "project": proj,
                            "created": created,
                        })
                    if ticket == "tkt-orchard":
                        existing = next((p for p in registered if p["project_id"] == "orchard"), None)
                        created = existing is None
                        proj = existing or {
                            "project_id": "orchard",
                            "project_uid": "uid-orchard-1",
                            "name": "Orchard",
                            "label": "Orchard",
                            "head_sha": "2222222222222222222222222222222222222222",
                            "has_plan": False,
                            "idea_capture_muted": False,
                        }
                        if created:
                            registered.append(proj)
                        return self.reply(200, {
                            "node_id": "mac-setup",
                            "project": proj,
                            "created": created,
                        })
                    return self.reply(404, {"error": "unknown_endpoint"})

                self.reply(404, {"error": "unknown_endpoint"})

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        print(srv.server_port, flush=True)
        srv.serve_forever()
        """#

        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-c", serverScript]
        let outPipe = Pipe()
        server.standardOutput = outPipe
        try server.run()
        defer { server.terminate() }

        let port = String(decoding: outPipe.fileHandleForReading.availableData, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let origin = "http://127.0.0.1:\(port)"
        let ownerNode = PairedNodeConfig(
            nodeId: "mac-setup",
            origin: origin,
            displayName: "Studio Mac",
            deviceId: "phone-1",
            scopes: ["read", "code_read", "chat", "decide"],
            role: "owner",
            permissionsRevision: 1,
            credentialGeneration: 1
        )
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("secret-token", for: ownerNode.id)
        let metadata = InMemoryMetadataStore()
        metadata.saveNodes([ownerNode])
        let gate = MockBiometricGate(shouldApprove: true)
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }

        let coordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: cacheDir)
        )

        // 1. Browse roots -> Projects (no biometric prompt).
        let roots = try await coordinator.browseProjectFolders(on: ownerNode, folder: "")
        XCTAssertEqual(roots.folders.map(\.name), ["Projects"])
        XCTAssertEqual(gate.callCount, 0)

        let projectsFolder = try await coordinator.browseProjectFolders(on: ownerNode, folder: "Projects")
        XCTAssertTrue(projectsFolder.canCreate)
        XCTAssertFalse(projectsFolder.canSelect)
        XCTAssertEqual(projectsFolder.folders.map(\.folder), ["Projects/Orchard"])

        // 2. Preview new project (no biometric prompt).
        let preview = try await coordinator.previewProjectSetup(
            on: ownerNode,
            mode: .create,
            folder: "Projects",
            name: "Faktury"
        )
        XCTAssertEqual(preview.ticket, "tkt-faktury")
        XCTAssertEqual(preview.folder, "Projects/Faktury")
        XCTAssertEqual(preview.gitState, .new)
        XCTAssertFalse(preview.alreadyRegistered)
        XCTAssertEqual(gate.callCount, 0)

        // 3. Biometric denial blocks apply completely.
        gate.setApproved(false)
        do {
            _ = try await coordinator.applyProjectSetup(on: ownerNode, preview: preview, polish: true)
            XCTFail("Expected biometric failure")
        } catch let error as NestraError {
            XCTAssertEqual(error, .biometricsFailed("Mock biometrics rejected"))
        }
        XCTAssertEqual(gate.callCount, 1)
        XCTAssertTrue((coordinator.projectsByNode[ownerNode.id] ?? []).isEmpty)

        // 4. Approved biometrics applies ticket, refreshes coordinator projects, creates no runs.
        gate.setApproved(true)
        let applied = try await coordinator.applyProjectSetup(on: ownerNode, preview: preview, polish: true)
        XCTAssertEqual(gate.callCount, 2)
        XCTAssertTrue(applied.created)
        XCTAssertEqual(applied.project.projectId, "faktury")
        XCTAssertEqual(applied.project.projectUid, "uid-faktury-1")
        XCTAssertEqual(applied.project.headSha, "1111111111111111111111111111111111111111")
        XCTAssertEqual(coordinator.projectsByNode[ownerNode.id]?.map(\.projectId), ["faktury"])
        XCTAssertTrue(coordinator.runs.isEmpty)

        // 5. Idempotent re-apply returns created == false with exact UID and HEAD.
        let reapplied = try await coordinator.applyProjectSetup(on: ownerNode, preview: preview, polish: false)
        XCTAssertFalse(reapplied.created)
        XCTAssertEqual(reapplied.project.projectUid, "uid-faktury-1")
        XCTAssertEqual(reapplied.project.headSha, "1111111111111111111111111111111111111111")

        // 6. Existing untracked folder previews with untracked warning and registers cleanly.
        let orchardPreview = try await coordinator.previewProjectSetup(
            on: ownerNode,
            mode: .existing,
            folder: "Projects/Orchard",
            name: ""
        )
        XCTAssertEqual(orchardPreview.gitState, .untracked)
        XCTAssertTrue(orchardPreview.gitState.leavesExistingFilesOutsideGit)
        let orchardApplied = try await coordinator.applyProjectSetup(on: ownerNode, preview: orchardPreview)
        XCTAssertTrue(orchardApplied.created)
        XCTAssertEqual(
            Set(coordinator.projectsByNode[ownerNode.id]?.map(\.projectId) ?? []),
            Set(["faktury", "orchard"])
        )

        // 7. Contract error mapping from live HTTP responses.
        do {
            _ = try await coordinator.browseProjectFolders(on: ownerNode, folder: "Projects/Missing")
            XCTFail("Expected 404 folder_not_found")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(404, "folder_not_found"))
        }

        for (badName, expected) in [
            ("Bad/Name", NestraError.httpError(400, "invalid_name")),
            ("Taken", NestraError.httpError(409, "folder_exists")),
            ("Conflict", NestraError.httpError(409, "project_conflict")),
            ("Unsafe", NestraError.httpError(409, "unsafe_repository")),
            ("NoGit", NestraError.httpError(503, "git_unavailable")),
        ] {
            do {
                _ = try await coordinator.previewProjectSetup(on: ownerNode, mode: .create, folder: "Projects", name: badName)
                XCTFail("Expected \(expected)")
            } catch let error as NestraError {
                XCTAssertEqual(error, expected)
            }
        }

        let stalePreview = ProjectSetupPreview(
            nodeId: ownerNode.nodeId,
            ticket: "tkt-stale",
            folder: "Projects/Faktury",
            label: "Faktury",
            projectId: "faktury",
            gitState: .new,
            alreadyRegistered: false
        )
        do {
            _ = try await coordinator.applyProjectSetup(on: ownerNode, preview: stalePreview)
            XCTFail("Expected 409 stale_preview")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(409, "stale_preview"))
        }

        // 8. Response missing project_uid or head_sha fails closed.
        let brokenPreview = ProjectSetupPreview(
            nodeId: ownerNode.nodeId,
            ticket: "tkt-missing-uid",
            folder: "Projects/Broken",
            label: "Broken",
            projectId: "broken",
            gitState: .new,
            alreadyRegistered: false
        )
        do {
            _ = try await coordinator.applyProjectSetup(on: ownerNode, preview: brokenPreview)
            XCTFail("Expected decoding failure for missing UID/HEAD")
        } catch let error as NestraError {
            if case .decodingFailed = error {
                // expected
            } else {
                XCTFail("Unexpected error: \(error)")
            }
        }

        // 9. Cross-host preview mismatch fails closed BEFORE biometrics.
        let callsBeforeMismatch = gate.callCount
        let foreignPreview = ProjectSetupPreview(
            nodeId: "other-mac",
            ticket: "tkt-faktury",
            folder: "Projects/Faktury",
            label: "Faktury",
            projectId: "faktury",
            gitState: .new,
            alreadyRegistered: false
        )
        do {
            _ = try await coordinator.applyProjectSetup(on: ownerNode, preview: foreignPreview)
            XCTFail("Expected nodeMismatch")
        } catch let error as NestraError {
            XCTAssertEqual(error, .nodeMismatch(expected: ownerNode.nodeId, actual: "other-mac"))
        }
        XCTAssertEqual(gate.callCount, callsBeforeMismatch)

        // 10. Scope enforcement: missing code_read or decide blocks browse/preview/apply before biometrics.
        let limitedNode = PairedNodeConfig(
            nodeId: "mac-limited",
            origin: origin,
            displayName: "Advisor Mac",
            deviceId: "phone-2",
            scopes: ["read", "chat", "decide"] // missing code_read!
        )
        try tokens.saveToken("secret-token", for: limitedNode.id)
        metadata.saveNodes([ownerNode, limitedNode])
        let limitedCoordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: cacheDir)
        )
        XCTAssertFalse(limitedNode.canSetupProjects)
        let callsBeforeScopeCheck = gate.callCount
        do {
            _ = try await limitedCoordinator.browseProjectFolders(on: limitedNode, folder: "")
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        do {
            _ = try await limitedCoordinator.previewProjectSetup(on: limitedNode, mode: .create, folder: "Projects", name: "X")
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        let limitedPreview = ProjectSetupPreview(
            nodeId: limitedNode.nodeId,
            ticket: "tkt-faktury",
            folder: "Projects/Faktury",
            label: "Faktury",
            projectId: "faktury",
            gitState: .new,
            alreadyRegistered: false
        )
        do {
            _ = try await limitedCoordinator.applyProjectSetup(on: limitedNode, preview: limitedPreview)
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        XCTAssertEqual(gate.callCount, callsBeforeScopeCheck)
    }

    @MainActor
    func testProjectSetupBlocksApplyIfPairingRemovedDuringBiometricPrompt() async throws {
        final class RemovingBiometricGate: BiometricAuthorizer, @unchecked Sendable {
            var onAuthorize: (@Sendable () async -> Void)?
            func authorize(reason: String) async throws {
                await onAuthorize?()
            }
        }

        let gate = RemovingBiometricGate()
        let node = PairedNodeConfig(
            nodeId: "mac-revoke",
            origin: "http://127.0.0.1:9",
            displayName: "Revoke Mac",
            deviceId: "phone-revoke",
            scopes: ["read", "code_read", "chat", "decide"]
        )
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("secret", for: node.id)
        let metadata = InMemoryMetadataStore()
        metadata.saveNodes([node])
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }

        let coordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: cacheDir)
        )
        gate.onAuthorize = {
            await coordinator.removeNode(node)
        }
        let preview = ProjectSetupPreview(
            nodeId: node.nodeId,
            ticket: "tkt-1",
            folder: "Projects/NewOne",
            label: "NewOne",
            projectId: "newone",
            gitState: .new,
            alreadyRegistered: false
        )
        do {
            _ = try await coordinator.applyProjectSetup(on: node, preview: preview)
            XCTFail("Expected permissionsChanged when node is removed during Face ID")
        } catch let error as NestraError {
            XCTAssertEqual(error, .permissionsChanged)
        }
    }
}
