import Foundation
import XCTest
@testable import NestraCore

final class SharedFoldersTests: XCTestCase {
    func testSharedFoldersModelsDecodeLocationsAndRejectMalformedPayloads() throws {
        let decoder = JSONDecoder()

        let listJSON = Data(#"""
        {
          "node_id": "mac-1",
          "folders": [
            {"name": "Projects", "location": "~/Projects", "available": true},
            {"name": "External", "location": "/Volumes/SSD/Work", "available": false},
            {"name": "Configured", "location": "@Studio", "available": true}
          ],
          "suggestions": [
            {"name": "Work", "location": "~/Work", "available": true},
            {"name": "Clients", "location": "~/Work/Clients", "available": true}
          ],
          "custom_allowed": true
        }
        """#.utf8)
        let list = try decoder.decode(SharedFoldersListResponse.self, from: listJSON)
        XCTAssertEqual(list.nodeId, "mac-1")
        XCTAssertEqual(list.folders.map(\.name), ["Projects", "External", "Configured"])
        XCTAssertEqual(list.folders.map(\.location), ["~/Projects", "/Volumes/SSD/Work", "@Studio"])
        XCTAssertEqual(list.folders.map(\.available), [true, false, true])
        XCTAssertEqual(list.suggestions.map(\.location), ["~/Work", "~/Work/Clients"])
        XCTAssertTrue(list.customAllowed)

        // Reject blank node_id, name, or location.
        for badList in [
            #"{"node_id": "   ", "folders": [], "suggestions": [], "custom_allowed": true}"#,
            #"{"node_id": "mac-1", "folders": [{"name": "", "location": "~/Work", "available": true}], "suggestions": [], "custom_allowed": true}"#,
            #"{"node_id": "mac-1", "folders": [{"name": "Work", "location": "  ", "available": true}], "suggestions": [], "custom_allowed": true}"#,
        ] {
            XCTAssertThrowsError(try decoder.decode(SharedFoldersListResponse.self, from: Data(badList.utf8)))
        }

        let previewAddJSON = Data(#"""
        {
          "node_id": "mac-1",
          "ticket": "tkt-add-work",
          "action": "add",
          "name": "Work",
          "location": "~/Work",
          "available": true,
          "remaining": 2
        }
        """#.utf8)
        let previewAdd = try decoder.decode(SharedFolderPreview.self, from: previewAddJSON)
        XCTAssertEqual(previewAdd.action, .add)
        XCTAssertEqual(previewAdd.name, "Work")
        XCTAssertEqual(previewAdd.location, "~/Work")
        XCTAssertEqual(previewAdd.remaining, 2)
        XCTAssertFalse(previewAdd.removesLastFolder)

        let previewLastJSON = Data(#"""
        {
          "node_id": "mac-1",
          "ticket": "tkt-rem-last",
          "action": "remove",
          "name": "Projects",
          "location": "~/Projects",
          "available": true,
          "remaining": 0
        }
        """#.utf8)
        let previewLast = try decoder.decode(SharedFolderPreview.self, from: previewLastJSON)
        XCTAssertEqual(previewLast.action, .remove)
        XCTAssertEqual(previewLast.remaining, 0)
        XCTAssertTrue(previewLast.removesLastFolder)

        // Reject negative remaining or empty ticket.
        for badPreview in [
            #"{"node_id":"mac-1","ticket":"tkt","action":"remove","name":"Work","location":"~/Work","available":true,"remaining":-1}"#,
            #"{"node_id":"mac-1","ticket":"  ","action":"add","name":"Work","location":"~/Work","available":true,"remaining":1}"#,
            #"{"node_id":"mac-1","ticket":"tkt","action":"delete","name":"Work","location":"~/Work","available":true,"remaining":1}"#,
        ] {
            XCTAssertThrowsError(try decoder.decode(SharedFolderPreview.self, from: Data(badPreview.utf8)))
        }
    }

    func testChatMessageSharedFoldersInstructionDecodingAndAutoPreviewRules() throws {
        let decoder = JSONDecoder()

        let removeTarget = Data(#"""
        {
          "message_id": "m1",
          "role": "assistant",
          "content": "Sprawdź podgląd usunięcia udostępniania katalogu Work.",
          "created_at": "2026-12-19T12:00:00Z",
          "model_status": "host",
          "shared_folders": {
            "action": "remove",
            "target": "Work"
          }
        }
        """#.utf8)
        let msg1 = try decoder.decode(ChatMessage.self, from: removeTarget)
        XCTAssertEqual(msg1.sharedFolders, SharedFoldersInstruction(action: .remove, target: "Work"))
        XCTAssertEqual(msg1.sharedFolders?.canAutoPreview, true)
        XCTAssertEqual(msg1.sharedFolders?.previewAction, .remove)

        // Blank target opens picker rather than auto-previewing.
        let addBlank = Data(#"""
        {
          "message_id": "m2",
          "role": "assistant",
          "content": "Choose a folder to share.",
          "created_at": "2026-12-19T12:01:00Z",
          "model_status": "host",
          "shared_folders": {
            "action": "add",
            "target": "   "
          }
        }
        """#.utf8)
        let msg2 = try decoder.decode(ChatMessage.self, from: addBlank)
        XCTAssertEqual(msg2.sharedFolders, SharedFoldersInstruction(action: .add, target: ""))
        XCTAssertEqual(msg2.sharedFolders?.canAutoPreview, false)
        XCTAssertNotNil(SharedFoldersPresentation.missingTargetPrompt(for: try XCTUnwrap(msg2.sharedFolders), polish: false))

        // List action opens settings directly, never auto-preview.
        let listAction = Data(#"""
        {
          "message_id": "m3",
          "role": "assistant",
          "content": "Here are your shared folders.",
          "created_at": "2026-12-19T12:02:00Z",
          "model_status": "host",
          "shared_folders": {
            "action": "list",
            "target": ""
          }
        }
        """#.utf8)
        let msg3 = try decoder.decode(ChatMessage.self, from: listAction)
        XCTAssertEqual(msg3.sharedFolders?.action, .list)
        XCTAssertEqual(msg3.sharedFolders?.canAutoPreview, false)
        XCTAssertNil(msg3.sharedFolders?.previewAction)
        XCTAssertNil(SharedFoldersPresentation.missingTargetPrompt(for: try XCTUnwrap(msg3.sharedFolders), polish: true))

        // User messages must never carry shared_folders instructions.
        let userAttempt = Data(#"""
        {
          "message_id": "m4",
          "role": "user",
          "content": "Przestań udostępniać folder Work",
          "created_at": "2026-12-19T12:03:00Z",
          "shared_folders": {
            "action": "remove",
            "target": "Work"
          }
        }
        """#.utf8)
        let msg4 = try decoder.decode(ChatMessage.self, from: userAttempt)
        XCTAssertNil(msg4.sharedFolders)

        // Malformed shared_folders is dropped cleanly without failing ChatMessage decoding.
        let malformed = Data(#"""
        {
          "message_id": "m5",
          "role": "assistant",
          "content": "Plain reply",
          "created_at": "2026-12-19T12:04:00Z",
          "model_status": "host",
          "shared_folders": {
            "action": "nuke",
            "target": "Work"
          }
        }
        """#.utf8)
        let msg5 = try decoder.decode(ChatMessage.self, from: malformed)
        XCTAssertEqual(msg5.content, "Plain reply")
        XCTAssertNil(msg5.sharedFolders)
    }

    func testSharedFoldersPresentationInPolishAndEnglish() {
        let addPreview = SharedFolderPreview(
            nodeId: "mac-1",
            ticket: "tkt-1",
            action: .add,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 2
        )
        let removePreview = SharedFolderPreview(
            nodeId: "mac-1",
            ticket: "tkt-2",
            action: .remove,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 1
        )
        let removeLastPreview = SharedFolderPreview(
            nodeId: "mac-1",
            ticket: "tkt-3",
            action: .remove,
            name: "Projects",
            location: "~/Projects",
            available: false,
            remaining: 0
        )

        for polish in [false, true] {
            let addInfo = SharedFoldersPresentation.previewPresentation(for: addPreview, polish: polish)
            XCTAssertNil(addInfo.lastShareWarningTitle)
            XCTAssertNil(addInfo.unavailableWarningTitle)
            XCTAssertFalse(addInfo.globalNote.isEmpty)
            XCTAssertFalse(addInfo.impactNote.isEmpty)
            XCTAssertFalse(addInfo.confirmButtonTitle.isEmpty)

            let removeInfo = SharedFoldersPresentation.previewPresentation(for: removePreview, polish: polish)
            XCTAssertNil(removeInfo.lastShareWarningTitle)
            XCTAssertNil(removeInfo.unavailableWarningTitle)
            XCTAssertEqual(removeInfo.tone, .warning)

            let lastInfo = SharedFoldersPresentation.previewPresentation(for: removeLastPreview, polish: polish)
            XCTAssertNotNil(lastInfo.lastShareWarningTitle, "Must warn when stopping the last share")
            XCTAssertNotNil(lastInfo.lastShareWarningBody)
            XCTAssertNotNil(lastInfo.unavailableWarningTitle, "Must warn when folder is unavailable")
            XCTAssertNotNil(lastInfo.unavailableWarningBody)
        }

        // Verify all contract errors map cleanly without leaking raw snake_case codes.
        let contractErrors: [(NestraError, SharedFoldersErrorRecovery)] = [
            (.httpError(400, "invalid_folder"), .editInput),
            (.httpError(404, "folder_not_found"), .editInput),
            (.httpError(409, "folder_unavailable"), .retry),
            (.httpError(409, "unsafe_repository"), .editInput),
            (.httpError(409, "already_shared"), .retry),
            (.httpError(409, "not_shared"), .retry),
            (.httpError(409, "folder_conflict"), .editInput),
            (.httpError(409, "stale_preview"), .refreshPreview),
            (.httpError(403, "restricted_folder"), .editInput),
            (.forbidden("restricted_folder"), .editInput),
            (.forbidden("insufficient_scope"), .none),
            (.httpError(409, "too_many_folders"), .none),
            (.httpError(404, "unknown_endpoint"), .updateMac),
            (.biometricsUnavailable("not enrolled"), .retry),
            (.biometricsFailed("cancelled"), .retry),
            (.unauthorized("revoked"), .none),
            (.permissionsChanged, .none),
            (.networkFailure("offline"), .retry),
            (.requestTimedOut, .retry),
            (.nodeMismatch(expected: "a", actual: "b"), .retry),
        ]
        for (err, expectedRecovery) in contractErrors {
            for polish in [false, true] {
                let presented = SharedFoldersPresentation.errorPresentation(err, polish: polish)
                XCTAssertNotNil(presented)
                XCTAssertEqual(presented?.recovery, expectedRecovery, "Mismatch for \(err)")
                XCTAssertFalse(presented?.message.contains("_") ?? true, "Raw code leaked: \(presented?.message ?? "")")
            }
        }
        XCTAssertNil(SharedFoldersPresentation.errorPresentation(CancellationError(), polish: false))
        XCTAssertNil(SharedFoldersPresentation.errorPresentation(URLError(.cancelled), polish: true))

        XCTAssertTrue(SharedFoldersPresentation.preferPolish(threadLanguage: "pl", preferredLanguages: ["en-US"]))
        XCTAssertFalse(SharedFoldersPresentation.preferPolish(threadLanguage: "en", preferredLanguages: ["pl-PL"]))
        XCTAssertTrue(SharedFoldersPresentation.preferPolish(
            threadLanguage: nil,
            messageContent: "Przestań udostępniać folder Work",
            preferredLanguages: ["en-US"]
        ))
    }

    @MainActor
    func testSharedFoldersEndToEndAPIStateBiometricsScopesAndCapabilities() async throws {
        let serverScript = #"""
        import http.server, json, threading

        applying = threading.Event()
        refreshed = threading.Event()
        first_node_request = True

        state = {
            "folders": [{"name": "Projects", "location": "~/Projects", "available": True}],
            "suggestions": [{"name": "Work", "location": "~/Work", "available": True}],
            "custom_allowed": True,
            "capabilities": ["runs", "project_setup", "shared_folders"],
        }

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

            def list_payload(self, node_id="mac-sf"):
                return {
                    "node_id": node_id,
                    "folders": state["folders"],
                    "suggestions": state["suggestions"],
                    "custom_allowed": state["custom_allowed"],
                }

            def do_GET(self):
                if not self.require_auth(): return
                if self.path == "/api/v1/node":
                    global first_node_request
                    if not first_node_request and not applying.wait(5):
                        return self.reply(500, {"error": "missing_apply"})
                    first_node_request = False
                    return self.reply(200, {
                        "node_id": "mac-sf",
                        "version": "0.24.1",
                        "capabilities": state["capabilities"],
                        "device_id": "phone-1",
                        "role": "owner",
                        "scopes": ["read"] if applying.is_set() else ["read", "code_read", "chat", "decide"],
                        "permissions_revision": 2 if applying.is_set() else 1,
                        "credential_generation": 1,
                    })
                if self.path == "/api/v1/projects":
                    return self.reply(200, {"node_id": "mac-sf", "projects": []})
                if self.path == "/api/v1/runs":
                    if applying.is_set():
                        refreshed.set()
                    return self.reply(200, {"node_id": "mac-sf", "runs": []})
                if self.path == "/api/v1/inbox":
                    return self.reply(200, {"node_id": "mac-sf", "items": []})
                if self.path == "/api/v1/drafts":
                    return self.reply(200, {"node_id": "mac-sf", "drafts": []})
                self.reply(404, {"error": "unknown_endpoint"})

            def do_POST(self):
                if not self.require_auth(): return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length)) if length else {}

                if self.path == "/api/v1/shared-folders/list":
                    return self.reply(200, self.list_payload())

                if self.path == "/api/v1/shared-folders/preview":
                    action = body.get("action")
                    target = body.get("target", "")
                    error_map = {
                        "__invalid": (400, "invalid_folder"),
                        "__missing": (404, "folder_not_found"),
                        "__unavail": (409, "folder_unavailable"),
                        "__unsafe": (409, "unsafe_repository"),
                        "__already": (409, "already_shared"),
                        "__not_shared": (409, "not_shared"),
                        "__conflict": (409, "folder_conflict"),
                        "__restricted": (403, "restricted_folder"),
                        "__too_many": (409, "too_many_folders"),
                        "__old_host": (404, "unknown_endpoint"),
                    }
                    if target in error_map:
                        code, err = error_map[target]
                        return self.reply(code, {"error": err})
                    if target == "__wrong_node":
                        return self.reply(200, {
                            "node_id": "other-mac",
                            "ticket": "tkt-bad",
                            "action": action,
                            "name": "Bad",
                            "location": "~/Bad",
                            "available": True,
                            "remaining": 1,
                        })
                    if target == "__wrong_action":
                        return self.reply(200, {
                            "node_id": "mac-sf",
                            "ticket": "tkt-bad-action",
                            "action": "remove" if action == "add" else "add",
                            "name": "Work",
                            "location": "~/Work",
                            "available": True,
                            "remaining": 1,
                        })
                    if action == "add" and target in ("~/Work", "Work"):
                        return self.reply(200, {
                            "node_id": "mac-sf",
                            "ticket": "tkt-add-work",
                            "action": "add",
                            "name": "Work",
                            "location": "~/Work",
                            "available": True,
                            "remaining": 2,
                        })
                    if action == "remove" and target == "Work":
                        return self.reply(200, {
                            "node_id": "mac-sf",
                            "ticket": "tkt-remove-work",
                            "action": "remove",
                            "name": "Work",
                            "location": "~/Work",
                            "available": True,
                            "remaining": 1,
                        })
                    return self.reply(400, {"error": "invalid_folder"})

                if self.path == "/api/v1/shared-folders/apply":
                    ticket = body.get("ticket", "")
                    if ticket == "tkt-delayed":
                        applying.set()
                        if not refreshed.wait(5):
                            return self.reply(500, {"error": "missing_refresh"})
                        return self.reply(200, self.list_payload())
                    if ticket == "tkt-stale":
                        return self.reply(409, {"error": "stale_preview"})
                    if ticket == "tkt-add-work":
                        if not any(f["name"] == "Work" for f in state["folders"]):
                            state["folders"].append({"name": "Work", "location": "~/Work", "available": True})
                        state["suggestions"] = [s for s in state["suggestions"] if s["name"] != "Work"]
                        return self.reply(200, self.list_payload())
                    if ticket == "tkt-remove-work":
                        state["folders"] = [f for f in state["folders"] if f["name"] != "Work"]
                        if not any(s["name"] == "Work" for s in state["suggestions"]):
                            state["suggestions"].append({"name": "Work", "location": "~/Work", "available": True})
                        return self.reply(200, self.list_payload())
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
            nodeId: "mac-sf",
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

        // 1. Refresh node captures capabilities including `shared_folders`.
        await coordinator.refreshNode(ownerNode)
        XCTAssertEqual(coordinator.nodeStatuses[ownerNode.id]?.supportsCapability("shared_folders"), true)

        // 2. List shared folders (no biometric prompt).
        let initial = try await coordinator.listSharedFolders(on: ownerNode)
        XCTAssertEqual(initial.folders.map(\.name), ["Projects"])
        XCTAssertEqual(initial.suggestions.map(\.location), ["~/Work"])
        XCTAssertTrue(initial.customAllowed)
        XCTAssertEqual(gate.callCount, 0)
        XCTAssertEqual(coordinator.sharedFoldersByNode[ownerNode.id], initial)

        // 3. Preview adding Work (no biometric prompt).
        let addPreview = try await coordinator.previewSharedFolderChange(
            on: ownerNode,
            action: .add,
            target: "~/Work"
        )
        XCTAssertEqual(addPreview.ticket, "tkt-add-work")
        XCTAssertEqual(addPreview.name, "Work")
        XCTAssertEqual(addPreview.location, "~/Work")
        XCTAssertEqual(addPreview.remaining, 2)
        XCTAssertEqual(gate.callCount, 0)

        // 4. Biometric denial blocks apply completely.
        gate.setApproved(false)
        do {
            _ = try await coordinator.applySharedFolderChange(on: ownerNode, preview: addPreview, polish: true)
            XCTFail("Expected biometric failure")
        } catch let error as NestraError {
            XCTAssertEqual(error, .biometricsFailed("Mock biometrics rejected"))
        }
        XCTAssertEqual(gate.callCount, 1)
        XCTAssertEqual(coordinator.sharedFoldersByNode[ownerNode.id]?.folders.map(\.name), ["Projects"])

        // 5. Biometric approval applies add and updates coordinator state; idempotent replay succeeds.
        gate.setApproved(true)
        let afterAdd = try await coordinator.applySharedFolderChange(on: ownerNode, preview: addPreview, polish: false)
        XCTAssertEqual(gate.callCount, 2)
        XCTAssertEqual(afterAdd.folders.map(\.name), ["Projects", "Work"])
        XCTAssertTrue(afterAdd.suggestions.isEmpty)
        XCTAssertEqual(coordinator.sharedFoldersByNode[ownerNode.id], afterAdd)

        let replayedAdd = try await coordinator.applySharedFolderChange(on: ownerNode, preview: addPreview, polish: false)
        XCTAssertEqual(replayedAdd.folders.map(\.name), ["Projects", "Work"])

        // 6. Preview and apply removal of Work.
        let removePreview = try await coordinator.previewSharedFolderChange(
            on: ownerNode,
            action: .remove,
            target: "Work"
        )
        XCTAssertEqual(removePreview.action, .remove)
        XCTAssertEqual(removePreview.remaining, 1)
        let afterRemove = try await coordinator.applySharedFolderChange(on: ownerNode, preview: removePreview, polish: true)
        XCTAssertEqual(afterRemove.folders.map(\.name), ["Projects"])
        XCTAssertEqual(afterRemove.suggestions.map(\.name), ["Work"])
        XCTAssertEqual(coordinator.sharedFoldersByNode[ownerNode.id], afterRemove)

        // 7. All contract HTTP errors round-trip properly; 403 restricted_folder must NOT lock or pollute host permissions.
        let expectedHTTPErrors: [(String, NestraError)] = [
            ("__invalid", .httpError(400, "invalid_folder")),
            ("__missing", .httpError(404, "folder_not_found")),
            ("__unavail", .httpError(409, "folder_unavailable")),
            ("__unsafe", .httpError(409, "unsafe_repository")),
            ("__already", .httpError(409, "already_shared")),
            ("__not_shared", .httpError(409, "not_shared")),
            ("__conflict", .httpError(409, "folder_conflict")),
            ("__restricted", .httpError(403, "restricted_folder")),
            ("__too_many", .httpError(409, "too_many_folders")),
            ("__old_host", .httpError(404, "unknown_endpoint")),
        ]
        for (target, expected) in expectedHTTPErrors {
            do {
                _ = try await coordinator.previewSharedFolderChange(on: ownerNode, action: .add, target: target)
                XCTFail("Expected \(expected) for \(target)")
            } catch let error as NestraError {
                XCTAssertEqual(error, expected)
            }
        }
        // Host status remains healthy and unlocked after 403 restricted_folder.
        XCTAssertNil(coordinator.nodeStatuses[ownerNode.id]?.errorMessage)
        XCTAssertEqual(coordinator.nodeStatuses[ownerNode.id]?.unauthorized, false)

        // 8. Node mismatch and action mismatch fail closed.
        do {
            _ = try await coordinator.previewSharedFolderChange(on: ownerNode, action: .add, target: "__wrong_node")
            XCTFail("Expected nodeMismatch")
        } catch let error as NestraError {
            XCTAssertEqual(error, .nodeMismatch(expected: ownerNode.nodeId, actual: "other-mac"))
        }
        do {
            _ = try await coordinator.previewSharedFolderChange(on: ownerNode, action: .add, target: "__wrong_action")
            XCTFail("Expected decodingFailed on action mismatch")
        } catch let error as NestraError {
            if case .decodingFailed = error {
                // expected
            } else {
                XCTFail("Unexpected error: \(error)")
            }
        }

        // 9. Stale preview returns 409 stale_preview.
        let stalePreview = SharedFolderPreview(
            nodeId: ownerNode.nodeId,
            ticket: "tkt-stale",
            action: .add,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 2
        )
        do {
            _ = try await coordinator.applySharedFolderChange(on: ownerNode, preview: stalePreview)
            XCTFail("Expected stale_preview")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(409, "stale_preview"))
        }

        // 10. Cross-host preview mismatch fails closed BEFORE biometrics.
        let callsBeforeMismatch = gate.callCount
        let foreignPreview = SharedFolderPreview(
            nodeId: "other-mac",
            ticket: "tkt-add-work",
            action: .add,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 2
        )
        do {
            _ = try await coordinator.applySharedFolderChange(on: ownerNode, preview: foreignPreview)
            XCTFail("Expected nodeMismatch")
        } catch let error as NestraError {
            XCTAssertEqual(error, .nodeMismatch(expected: ownerNode.nodeId, actual: "other-mac"))
        }
        XCTAssertEqual(gate.callCount, callsBeforeMismatch)

        // 11. Scope guard: missing any of read/code_read/chat/decide blocks list/preview/apply BEFORE biometrics.
        let limitedNode = PairedNodeConfig(
            nodeId: "mac-limited",
            origin: origin,
            displayName: "Advisor Mac",
            deviceId: "phone-2",
            scopes: ["read", "chat", "decide"]
        )
        try tokens.saveToken("secret-token", for: limitedNode.id)
        metadata.saveNodes([ownerNode, limitedNode])
        let limitedCoordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: cacheDir)
        )
        XCTAssertFalse(limitedNode.canManageSharedFolders)
        let callsBeforeScopeCheck = gate.callCount
        do {
            _ = try await limitedCoordinator.listSharedFolders(on: limitedNode)
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        do {
            _ = try await limitedCoordinator.previewSharedFolderChange(on: limitedNode, action: .add, target: "~/Work")
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        let limitedPreview = SharedFolderPreview(
            nodeId: limitedNode.nodeId,
            ticket: "tkt-add-work",
            action: .add,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 2
        )
        do {
            _ = try await limitedCoordinator.applySharedFolderChange(on: limitedNode, preview: limitedPreview)
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        XCTAssertEqual(gate.callCount, callsBeforeScopeCheck)

        // A late response cannot repopulate the list after losing owner permissions.
        let delayed = SharedFolderPreview(
            nodeId: ownerNode.id, ticket: "tkt-delayed", action: .add, name: "Work",
            location: "~/Work", available: true, remaining: 2
        )
        async let pending = coordinator.applySharedFolderChange(on: ownerNode, preview: delayed)
        await coordinator.refreshNode(ownerNode)
        do {
            _ = try await pending
            XCTFail("Expected stale response to be discarded")
        } catch is CancellationError {}
        XCTAssertEqual(coordinator.currentNode(for: ownerNode)?.canManageSharedFolders, false)
        XCTAssertNil(coordinator.sharedFoldersByNode[ownerNode.id])
    }

    @MainActor
    func testSharedFoldersBlocksApplyIfPairingRemovedDuringBiometricPrompt() async throws {
        final class RemovingBiometricGate: BiometricAuthorizer, @unchecked Sendable {
            var onAuthorize: (@Sendable () async -> Void)?
            func authorize(reason: String) async throws {
                await onAuthorize?()
            }
        }

        let gate = RemovingBiometricGate()
        let node = PairedNodeConfig(
            nodeId: "mac-revoke-sf",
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
        let preview = SharedFolderPreview(
            nodeId: node.nodeId,
            ticket: "tkt-1",
            action: .add,
            name: "Work",
            location: "~/Work",
            available: true,
            remaining: 2
        )
        do {
            _ = try await coordinator.applySharedFolderChange(on: node, preview: preview)
            XCTFail("Expected permissionsChanged when pairing removed during Face ID")
        } catch let error as NestraError {
            XCTAssertEqual(error, .permissionsChanged)
        }
    }

    func testNodeRuntimeStatusSupportsCapabilityTriState() {
        let node = PairedNodeConfig(
            nodeId: "mac-cap",
            origin: "http://127.0.0.1:8080",
            displayName: "Cap Mac",
            deviceId: "dev-1",
            scopes: ["read", "code_read", "chat", "decide"]
        )
        let unknown = NodeRuntimeStatus(node: node, online: true)
        XCTAssertNil(unknown.supportsCapability("shared_folders"))
        XCTAssertNil(unknown.supportsCapability("shared_folder_browse"))

        let oldHost = NodeRuntimeStatus(node: node, online: true, capabilities: ["runs", "project_setup"])
        XCTAssertEqual(oldHost.supportsCapability("shared_folders"), false)
        XCTAssertEqual(oldHost.supportsCapability("shared_folder_browse"), false)

        let v024Host = NodeRuntimeStatus(node: node, online: true, capabilities: ["runs", "project_setup", "shared_folders"])
        XCTAssertEqual(v024Host.supportsCapability("shared_folders"), true)
        XCTAssertEqual(v024Host.supportsCapability("shared_folder_browse"), false)

        let v025Host = NodeRuntimeStatus(
            node: node,
            online: true,
            capabilities: ["runs", "project_setup", "shared_folders", "shared_folder_browse"]
        )
        XCTAssertEqual(v025Host.supportsCapability("shared_folders"), true)
        XCTAssertEqual(v025Host.supportsCapability("shared_folder_browse"), true)
    }

    func testSharedFolderBrowseModelsInstructionAndPresentation() throws {
        let decoder = JSONDecoder()

        // 1. Entry location "" has parent null and shows ~ and /Volumes.
        let entryJSON = Data(#"""
        {
          "node_id": "mac-1",
          "location": "",
          "parent": null,
          "folders": [
            {"name": "Home", "location": "~"},
            {"name": "Drives", "location": "/Volumes"}
          ],
          "can_share": false,
          "reason": null,
          "next_offset": null
        }
        """#.utf8)
        let entry = try decoder.decode(SharedFolderBrowseResponse.self, from: entryJSON)
        XCTAssertEqual(entry.nodeId, "mac-1")
        XCTAssertEqual(entry.location, "")
        XCTAssertNil(entry.parent)
        XCTAssertEqual(entry.folders.map(\.location), ["~", "/Volumes"])
        XCTAssertFalse(entry.canShare)
        XCTAssertNil(entry.reason)
        XCTAssertNil(entry.nextOffset)

        // 2. ~ has parent "" (empty string, NOT nil) and can_share false with reason null.
        let homeJSON = Data(#"""
        {
          "node_id": "mac-1",
          "location": "~",
          "parent": "",
          "folders": [
            {"name": "Studio", "location": "~/Studio"},
            {"name": "Work", "location": "~/Work"}
          ],
          "can_share": false,
          "reason": null,
          "next_offset": 2
        }
        """#.utf8)
        let home = try decoder.decode(SharedFolderBrowseResponse.self, from: homeJSON)
        XCTAssertEqual(home.location, "~")
        XCTAssertEqual(home.parent, "")
        XCTAssertEqual(home.nextOffset, 2)
        XCTAssertFalse(home.canShare)
        XCTAssertNil(home.reason)

        // 3. Nested logical locations on ~ and /Volumes decode with disabled reasons.
        let nestedJSON = Data(#"""
        {
          "node_id": "mac-1",
          "location": "/Volumes/SSD/Clients",
          "parent": "/Volumes/SSD",
          "folders": [
            {"name": "Sample", "location": "/Volumes/SSD/Clients/Sample"}
          ],
          "can_share": false,
          "reason": "already_shared",
          "next_offset": null
        }
        """#.utf8)
        let nested = try decoder.decode(SharedFolderBrowseResponse.self, from: nestedJSON)
        XCTAssertEqual(nested.location, "/Volumes/SSD/Clients")
        XCTAssertEqual(nested.parent, "/Volumes/SSD")
        XCTAssertEqual(nested.reason, "already_shared")

        // 4. Reject non-logical paths, traversal, trailing slash, blank names, and non-positive next_offset.
        for bad in [
            #"{"node_id":"mac-1","location":"/Users/alice","parent":null,"folders":[],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~/../etc","parent":"~","folders":[],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~/Work/","parent":"~","folders":[],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~","parent":"/etc","folders":[],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~","parent":"","folders":[{"name":"Bad","location":"/etc"}],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~","parent":"","folders":[{"name":"","location":"~/Work"}],"can_share":false,"reason":null,"next_offset":null}"#,
            #"{"node_id":"mac-1","location":"~","parent":"","folders":[],"can_share":false,"reason":null,"next_offset":0}"#,
            #"{"node_id":"mac-1","location":"~","parent":"","folders":[],"can_share":false,"reason":null,"next_offset":-5}"#,
        ] {
            XCTAssertThrowsError(try decoder.decode(SharedFolderBrowseResponse.self, from: Data(bad.utf8)), "Should reject: \(bad)")
        }

        // 5. Chat instruction action='browse', target='' opens browser and never auto-previews or auto-shares.
        let browseMsgJSON = Data(#"""
        {
          "message_id": "m-browse",
          "role": "assistant",
          "content": "Otwieram przeglądarkę folderów na Macu.",
          "created_at": "2026-12-19T12:10:00Z",
          "model_status": "host",
          "shared_folders": {
            "action": "browse",
            "target": ""
          }
        }
        """#.utf8)
        let browseMsg = try decoder.decode(ChatMessage.self, from: browseMsgJSON)
        XCTAssertEqual(browseMsg.sharedFolders, SharedFoldersInstruction(action: .browse, target: ""))
        XCTAssertEqual(browseMsg.sharedFolders?.opensBrowser, true)
        XCTAssertEqual(browseMsg.sharedFolders?.canAutoPreview, false)
        XCTAssertNil(browseMsg.sharedFolders?.previewAction)
        XCTAssertNil(SharedFoldersPresentation.missingTargetPrompt(for: try XCTUnwrap(browseMsg.sharedFolders), polish: true))
        XCTAssertEqual(
            SharedFoldersPresentation.reopenButtonTitle(for: try XCTUnwrap(browseMsg.sharedFolders), polish: true),
            "Przeglądaj foldery na Macu"
        )
        XCTAssertEqual(
            SharedFoldersPresentation.reopenButtonTitle(for: try XCTUnwrap(browseMsg.sharedFolders), polish: false),
            "Browse Mac folders"
        )

        // User message cannot inject browse instruction.
        let userBrowseJSON = Data(#"""
        {
          "message_id": "m-user-browse",
          "role": "user",
          "content": "Pokaż foldery na Macu",
          "created_at": "2026-12-19T12:10:00Z",
          "shared_folders": {"action": "browse", "target": ""}
        }
        """#.utf8)
        XCTAssertNil(try decoder.decode(ChatMessage.self, from: userBrowseJSON).sharedFolders)

        // 6. Localized root entries, symbols, breadcrumbs, parent derivation, and share reasons.
        XCTAssertEqual(SharedFoldersPresentation.browseEntryTitle(entry.folders[0], polish: true), "Katalog domowy")
        XCTAssertEqual(SharedFoldersPresentation.browseEntryTitle(entry.folders[0], polish: false), "Home")
        XCTAssertEqual(SharedFoldersPresentation.browseEntryTitle(entry.folders[1], polish: true), "Dyski")
        XCTAssertEqual(SharedFoldersPresentation.browseEntryTitle(entry.folders[1], polish: false), "Drives")
        XCTAssertEqual(SharedFoldersPresentation.browseEntrySymbol(entry.folders[0]), "house.fill")
        XCTAssertEqual(SharedFoldersPresentation.browseEntrySymbol(entry.folders[1]), "externaldrive.fill")
        XCTAssertEqual(
            SharedFoldersPresentation.browseEntrySymbol(SharedFolderBrowseEntry(name: "SSD", location: "/Volumes/SSD")),
            "externaldrive"
        )
        XCTAssertEqual(
            SharedFoldersPresentation.browseEntrySymbol(SharedFolderBrowseEntry(name: "Clients", location: "/Volumes/SSD/Clients")),
            "folder.fill"
        )

        let plCrumbs = SharedFoldersPresentation.browseBreadcrumbs(for: "~/Studio/Clients", polish: true)
        XCTAssertEqual(plCrumbs.map(\.location), ["", "~", "~/Studio", "~/Studio/Clients"])
        XCTAssertEqual(plCrumbs.map(\.title), ["Miejsca", "Katalog domowy", "Studio", "Clients"])

        let enVolCrumbs = SharedFoldersPresentation.browseBreadcrumbs(for: "/Volumes/SSD/Clients", polish: false)
        XCTAssertEqual(enVolCrumbs.map(\.location), ["", "/Volumes", "/Volumes/SSD", "/Volumes/SSD/Clients"])
        XCTAssertEqual(enVolCrumbs.map(\.title), ["Locations", "Drives", "SSD", "Clients"])

        XCTAssertNil(SharedFoldersPresentation.browseParentLocation(of: ""))
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "~"), "")
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "/Volumes"), "")
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "~/Studio"), "~")
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "~/Studio/Clients"), "~/Studio")
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "/Volumes/SSD"), "/Volumes")
        XCTAssertEqual(SharedFoldersPresentation.browseParentLocation(of: "/Volumes/SSD/Clients"), "/Volumes/SSD")

        for polish in [false, true] {
            let rootStatus = SharedFoldersPresentation.browseShareStatus(for: home, polish: polish)
            XCTAssertFalse(rootStatus.canShare)
            XCTAssertFalse(rootStatus.showsDisabledButton)

            let volRoot = SharedFolderBrowseResponse(
                nodeId: "mac-1",
                location: "/Volumes/SSD",
                parent: "/Volumes",
                folders: [],
                canShare: false,
                reason: nil
            )
            let volStatus = SharedFoldersPresentation.browseShareStatus(for: volRoot, polish: polish)
            XCTAssertFalse(volStatus.canShare)
            XCTAssertFalse(volStatus.showsDisabledButton)

            for reason in ["already_shared", "folder_conflict", "too_many_folders", "restricted_folder", "unsafe_repository", "unknown_reason"] {
                let disabled = SharedFolderBrowseResponse(
                    nodeId: "mac-1",
                    location: "~/Studio/Clients",
                    parent: "~/Studio",
                    folders: [],
                    canShare: false,
                    reason: reason
                )
                let status = SharedFoldersPresentation.browseShareStatus(for: disabled, polish: polish)
                XCTAssertFalse(status.canShare)
                XCTAssertTrue(status.showsDisabledButton)
                XCTAssertFalse(status.message.contains("_"), "Raw reason leaked: \(status.message)")
            }

            let shareable = SharedFolderBrowseResponse(
                nodeId: "mac-1",
                location: "~/Studio/Clients",
                parent: "~/Studio",
                folders: [],
                canShare: true,
                reason: nil
            )
            let okStatus = SharedFoldersPresentation.browseShareStatus(for: shareable, polish: polish)
            XCTAssertTrue(okStatus.canShare)
            XCTAssertFalse(okStatus.showsDisabledButton)

            let oldBrowseErr = SharedFoldersPresentation.browseErrorPresentation(
                NestraError.httpError(404, "unknown_endpoint"),
                polish: polish
            )
            XCTAssertEqual(oldBrowseErr?.recovery, .updateMac)
            XCTAssertEqual(oldBrowseErr?.message, SharedFoldersPresentation.browseUnsupportedMessage(polish: polish))

            let missingErr = SharedFoldersPresentation.browseErrorPresentation(
                NestraError.httpError(404, "folder_not_found"),
                polish: polish
            )
            XCTAssertEqual(missingErr?.recovery, .editInput)
        }

        // English message containing "folder" stays English when locale is en-US.
        XCTAssertFalse(SharedFoldersPresentation.preferPolish(
            threadLanguage: nil,
            messageContent: "Choose a folder on your Mac.",
            preferredLanguages: ["en-US"]
        ))
        XCTAssertTrue(SharedFoldersPresentation.preferPolish(
            threadLanguage: nil,
            messageContent: "Pokaz foldery na Macu",
            preferredLanguages: ["en-US"]
        ))
    }

    @MainActor
    func testSharedFolderBrowseEndToEndPagingGuardsAndErrors() async throws {
        let serverScript = #"""
        import http.server, json, threading

        browsing = threading.Event()
        refreshed = threading.Event()
        first_node_request = True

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
                    global first_node_request
                    if not first_node_request and not browsing.wait(5):
                        return self.reply(500, {"error": "missing_browse"})
                    first_node_request = False
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "version": "0.25.0",
                        "capabilities": ["runs", "project_setup", "shared_folders", "shared_folder_browse"],
                        "device_id": "phone-1",
                        "role": "viewer" if browsing.is_set() else "owner",
                        "scopes": ["read"] if browsing.is_set() else ["read", "code_read", "chat", "decide"],
                        "permissions_revision": 2 if browsing.is_set() else 1,
                        "credential_generation": 1,
                    })
                if self.path == "/api/v1/projects":
                    return self.reply(200, {"node_id": "mac-br", "projects": []})
                if self.path == "/api/v1/runs":
                    if browsing.is_set():
                        refreshed.set()
                    return self.reply(200, {"node_id": "mac-br", "runs": []})
                if self.path == "/api/v1/inbox":
                    return self.reply(200, {"node_id": "mac-br", "items": []})
                if self.path == "/api/v1/drafts":
                    return self.reply(200, {"node_id": "mac-br", "drafts": []})
                self.reply(404, {"error": "unknown_endpoint"})

            def do_POST(self):
                if not self.require_auth(): return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length)) if length else {}

                if self.path != "/api/v1/shared-folders/browse":
                    return self.reply(404, {"error": "unknown_endpoint"})

                location = body.get("location", "")
                offset = body.get("offset", 0)

                if location == "":
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "location": "",
                        "parent": None,
                        "folders": [
                            {"name": "Home", "location": "~"},
                            {"name": "Drives", "location": "/Volumes"},
                        ],
                        "can_share": False,
                        "reason": None,
                        "next_offset": None,
                    })
                if location == "~":
                    if offset == 0:
                        return self.reply(200, {
                            "node_id": "mac-br",
                            "location": "~",
                            "parent": "",
                            "folders": [
                                {"name": "Projects", "location": "~/Projects"},
                                {"name": "Studio", "location": "~/Studio"},
                            ],
                            "can_share": False,
                            "reason": None,
                            "next_offset": 2,
                        })
                    if offset == 2:
                        return self.reply(200, {
                            "node_id": "mac-br",
                            "location": "~",
                            "parent": "",
                            "folders": [
                                {"name": "Work", "location": "~/Work"},
                            ],
                            "can_share": False,
                            "reason": None,
                            "next_offset": None,
                        })
                if location == "~/Studio/Clients":
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "location": "~/Studio/Clients",
                        "parent": "~/Studio",
                        "folders": [{"name": "Sample", "location": "~/Studio/Clients/Sample"}],
                        "can_share": True,
                        "reason": None,
                        "next_offset": None,
                    })
                if location == "~/WrongNode":
                    return self.reply(200, {
                        "node_id": "other-mac",
                        "location": "~/WrongNode",
                        "parent": "~",
                        "folders": [],
                        "can_share": True,
                        "reason": None,
                        "next_offset": None,
                    })
                if location == "~/WrongLocation":
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "location": "~/Other",
                        "parent": "~",
                        "folders": [],
                        "can_share": True,
                        "reason": None,
                        "next_offset": None,
                    })
                if location == "~/StuckPaging":
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "location": "~/StuckPaging",
                        "parent": "~",
                        "folders": [],
                        "can_share": True,
                        "reason": None,
                        "next_offset": offset,
                    })
                if location == "~/Restricted":
                    return self.reply(403, {"error": "restricted_folder"})
                if location == "~/Missing":
                    return self.reply(404, {"error": "folder_not_found"})
                if location == "~/OldHost":
                    return self.reply(404, {"error": "unknown_endpoint"})
                if location == "~/Delayed":
                    browsing.set()
                    if not refreshed.wait(5):
                        return self.reply(500, {"error": "missing_refresh"})
                    return self.reply(200, {
                        "node_id": "mac-br",
                        "location": "~/Delayed",
                        "parent": "~",
                        "folders": [],
                        "can_share": True,
                        "reason": None,
                        "next_offset": None,
                    })
                return self.reply(400, {"error": "invalid_folder"})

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
            nodeId: "mac-br",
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

        // 1. Refresh node captures shared_folder_browse capability.
        await coordinator.refreshNode(ownerNode)
        XCTAssertEqual(coordinator.nodeStatuses[ownerNode.id]?.supportsCapability("shared_folder_browse"), true)

        // 2. Entry "" -> ~ (paged offset 0 -> 2) -> ~/Studio/Clients, zero biometric prompts.
        let root = try await coordinator.browseSharedFolders(on: ownerNode)
        XCTAssertEqual(root.location, "")
        XCTAssertNil(root.parent)
        XCTAssertEqual(root.folders.map(\.location), ["~", "/Volumes"])
        XCTAssertFalse(root.canShare)

        let page1 = try await coordinator.browseSharedFolders(on: ownerNode, location: "~", offset: 0)
        XCTAssertEqual(page1.parent, "")
        XCTAssertEqual(page1.folders.map(\.name), ["Projects", "Studio"])
        XCTAssertEqual(page1.nextOffset, 2)

        let page2 = try await coordinator.browseSharedFolders(on: ownerNode, location: "~", offset: 2)
        XCTAssertEqual(page2.folders.map(\.name), ["Work"])
        XCTAssertNil(page2.nextOffset)

        let clients = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/Studio/Clients")
        XCTAssertEqual(clients.parent, "~/Studio")
        XCTAssertTrue(clients.canShare)
        XCTAssertEqual(clients.folders.map(\.location), ["~/Studio/Clients/Sample"])
        XCTAssertEqual(gate.callCount, 0)

        // 3. Guards: node_id mismatch, location mismatch, stuck pagination, invalid client location.
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/WrongNode")
            XCTFail("Expected nodeMismatch")
        } catch let error as NestraError {
            XCTAssertEqual(error, .nodeMismatch(expected: "mac-br", actual: "other-mac"))
        }
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/WrongLocation")
            XCTFail("Expected decodingFailed on location mismatch")
        } catch let error as NestraError {
            guard case .decodingFailed = error else { return XCTFail("Unexpected error: \(error)") }
        }
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/StuckPaging", offset: 4)
            XCTFail("Expected decodingFailed on non-advancing offset")
        } catch let error as NestraError {
            guard case .decodingFailed = error else { return XCTFail("Unexpected error: \(error)") }
        }
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "/Users/alice")
            XCTFail("Expected client-side invalid_folder")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(400, "invalid_folder"))
        }

        // 4. Contract errors map cleanly and 403 restricted_folder never locks host.
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/Restricted")
            XCTFail("Expected restricted_folder")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(403, "restricted_folder"))
        }
        XCTAssertEqual(coordinator.nodeStatuses[ownerNode.id]?.unauthorized, false)
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/Missing")
            XCTFail("Expected folder_not_found")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(404, "folder_not_found"))
        }
        do {
            _ = try await coordinator.browseSharedFolders(on: ownerNode, location: "~/OldHost")
            XCTFail("Expected unknown_endpoint")
        } catch let error as NestraError {
            XCTAssertEqual(error, .httpError(404, "unknown_endpoint"))
        }

        // 5. Scope guard blocks non-owner before network.
        let advisor = PairedNodeConfig(
            nodeId: "mac-advisor",
            origin: origin,
            displayName: "Advisor Mac",
            deviceId: "phone-2",
            scopes: ["read", "chat", "decide"]
        )
        try tokens.saveToken("secret-token", for: advisor.id)
        metadata.saveNodes([ownerNode, advisor])
        let advisorCoordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: cacheDir)
        )
        do {
            _ = try await advisorCoordinator.browseSharedFolders(on: advisor)
            XCTFail("Expected insufficient_scope")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }

        // 6. Late browse response discarded when permissions are downgraded mid-flight.
        async let pending = coordinator.browseSharedFolders(on: ownerNode, location: "~/Delayed")
        await coordinator.refreshNode(ownerNode)
        do {
            _ = try await pending
            XCTFail("Expected CancellationError when permissions drop during browse")
        } catch is CancellationError {}
        XCTAssertEqual(coordinator.currentNode(for: ownerNode)?.canManageSharedFolders, false)
    }
}
