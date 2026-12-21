import Foundation
import Testing
@testable import NestraCore

struct AuthorizationTests {
    @Test func aRunDecisionIsBoundToTheSameApprovalAndHost() throws {
        let base: [String: Any] = [
            "node_id": "mac", "run_key": "rk", "run_id": "r", "status": "READY", "goal": "Test",
            "approved_at": "t1", "sessions_limit": 2, "wall_limit_s": 30, "sessions_used": 0,
            "is_running": false, "evidence": [String: Any]()
        ]
        func detail(_ changes: [String: Any]) throws -> RunDetail {
            let data = try JSONSerialization.data(withJSONObject: base.merging(changes) { _, value in value })
            return try JSONDecoder().decode(RunDetail.self, from: data)
        }
        let prior = try detail([:])
        #expect(prior.identifies(run: "rk", on: "mac"))
        #expect(!prior.identifies(run: "rk", on: "other"))
        #expect(AuthorizationAction.run("start", detail: prior) == .routine)
        #expect(try detail(["wall_used_s": 3]).matchesAuthorization(prior, for: "start"))
        let changes: [[String: Any]] = [
            ["node_id": "other"], ["run_key": "other"], ["approved_at": "t2"], ["sessions_limit": 4],
            ["wall_limit_s": 60], ["persisted_status": "BLOCKED"], ["is_running": NSNull()],
            ["sessions_used": NSNull()], ["pending_answers": [["question_id": "q", "expected_state_seq": 1,
                "idempotency_key": "k", "queued_at": "t2", "state": "queued"]]]
        ]
        for change in changes {
            let current = try detail(change)
            #expect(!current.matchesAuthorization(prior, for: "start"))
            #expect(!current.matchesAuthorization(prior, for: "resume"))
        }
    }

    @Test func knownRoutineActionsAndUnknownActions() {
        let routine: [AuthorizationAction] = [
            .workspace("plan"), .workspace("assess"), .workspace("link"), .run("stop"), .run("archive"),
            .idea("archived"), .idea("captured"), .idea("candidate"), .climb(.pause), .climb(.resume)
        ]
        for action in routine {
            #expect(!AuthorizationProfile.standard.requiresAuthentication(for: action))
            #expect(!AuthorizationProfile.relaxed.requiresAuthentication(for: action))
            #expect(AuthorizationProfile.strict.requiresAuthentication(for: action))
        }
        let protected: [AuthorizationAction] = [
            .workspace("review"), .workspace("approve"), .workspace("decline"), .run("start"), .run("resume"),
            .climb(.discard), .climb(.cancel), .idea("delete"), .workspace("publish"), .run("future")
        ]
        for profile in AuthorizationProfile.allCases {
            for action in protected { #expect(profile.requiresAuthentication(for: action)) }
        }
    }

    @Test @MainActor func loweringRequiresFreshAuthenticationAndPersistsOnlyOnSuccess() async throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let gate = MockBiometricGate(shouldApprove: false)
        let policy = DeviceAuthorization(gate: gate, defaults: defaults)
        #expect(policy.profile == .standard)
        try await policy.change(to: .strict)
        #expect(gate.callCount == 0)
        for profile in [AuthorizationProfile.standard, .relaxed] {
            do {
                try await policy.change(to: profile)
                Issue.record("Denied change to \\(profile) was accepted")
            } catch NestraError.biometricsFailed {}
            #expect(policy.profile == .strict && !policy.changing)
            #expect(DeviceAuthorization(gate: gate, defaults: defaults).profile == .strict)
        }
        gate.setApproved(true)
        try await policy.change(to: .standard)
        try await policy.change(to: .relaxed)
        #expect(gate.callCount == 4)
        #expect(DeviceAuthorization(gate: gate, defaults: defaults).profile == .relaxed)
        try await policy.authorize(.boundedApproval, reason: "Internal plan")
        #expect(gate.callCount == 4)
        try await policy.authorize(.sensitive, reason: "Add folder")
        gate.setApproved(false)
        do {
            try await policy.authorize(.sensitive, reason: "Add folder")
            Issue.record("A previous verification was reused")
        } catch NestraError.biometricsFailed {}
        #expect(gate.callCount == 6)
        defaults.set("future", forKey: "dev.nestra.authorization.profile")
        #expect(DeviceAuthorization(gate: gate, defaults: defaults).profile == .strict)
    }

    @Test func onlyKnownBoundedPlansQualifyForRelaxedApproval() {
        func draft(scope: [String] = ["Sources"], secrets: [String] = [], gate: String? = "ready",
                   kind: String? = nil, wall: Double? = 300) -> PlanDraft {
            PlanDraft(draftId: "draft", version: 1, immutable: true, nodeId: "host", projectId: "project",
                      baseCommit: "base", planSha256: String(repeating: "a", count: 64), suggestedRunId: nil,
                      plannerStatus: "ok", goal: "Build a filter", milestones: [], criteria: [],
                      permissions: DraftPermissions(allowedScope: scope),
                      limits: DraftLimits(wallS: wall, sessions: 2, retries: 1, sessionS: 150),
                      secrets: secrets, createdAt: nil, approved: false, approvedRunKey: nil,
                      executionGate: gate, planKind: kind)
        }
        #expect(AuthorizationProfile.standard.requiresAuthentication(for: .approval(draft())))
        #expect(!AuthorizationProfile.relaxed.requiresAuthentication(for: .approval(draft())))
        for plan in [draft(scope: []), draft(scope: ["../x"]), draft(secrets: ["TOKEN"]),
                     draft(gate: nil), draft(gate: "manual_review_required"), draft(kind: "external"),
                     draft(wall: nil), draft(wall: 0)] {
            #expect(AuthorizationProfile.relaxed.requiresAuthentication(for: .approval(plan)))
        }
    }

    @Test @MainActor func rejectedAccessChangesLeavePairingIntact() async throws {
        let node = PairedNodeConfig(nodeId: "mac", origin: "http://127.0.0.1:9", displayName: "Mac",
                                    deviceId: "test", scopes: ["read"])
        let store = InMemoryMetadataStore()
        store.saveNodes([node])
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("test", for: node.id)
        let gate = MockBiometricGate()
        let coordinator = NestraCoordinator(tokenStore: tokens, metadataStore: store, biometricGate: gate)
        try await coordinator.authorization.change(to: .relaxed)
        gate.setApproved(false)
        let payload = PairingPayload(origin: node.origin, nodeId: node.id, code: "fake", scopes: ["read"],
                                     expiresAt: nil, expiresAtRaw: "", label: "Mac")
        do {
            _ = try await coordinator.confirmAndCompletePairing(payload: payload, deviceLabel: "Test")
            Issue.record("Denied pairing was accepted")
        } catch NestraError.biometricsFailed {}
        await coordinator.removeNode(node)
        #expect(gate.callCount == 3)
        #expect(try tokens.loadToken(for: node.id) == "test")
        #expect(coordinator.nodes == [node] && store.loadNodes() == [node])
    }
}
