import Foundation
import XCTest
@testable import NestraCore

final class PipelineTests: XCTestCase {
    func testHostStatusAndActionLabels() {
        let cases: [(String, String, PipelineTone)] = [
            ("waiting", "answer_question", .blocked), ("expired", "renew_budget", .warning),
            ("ready", "start", .neutral), ("interrupted", "resume", .neutral)
        ]
        for (status, action, tone) in cases {
            let item = PipelineSnapshot(pipelineId: "id", goal: "goal", phase: "build", status: status,
                verified: false, nextAction: action, elapsedS: 1, wallS: 10, calls: 0, reported: 0, tokens: nil)
            for polish in [true, false] {
                let verdict = PipelinePresentation.verdict(for: item, polish: polish)
                XCTAssertEqual(verdict.tone, tone)
                XCTAssertEqual(verdict.detail, PipelinePresentation.actionLabel(action, polish: polish))
                XCTAssertNotEqual(verdict.detail, action)
                XCTAssertNotEqual(PipelinePresentation.statusLabel(status, polish: polish),
                                  PipelinePresentation.statusLabel("unknown", polish: polish))
            }
        }
    }


    private static let sampleRunDetailWithPipelineJSON = #"""
    {
      "node_id": "mac-1",
      "project_id": "garden",
      "run_key": "pipeline-chat-speed",
      "host_name": "Garden Mac",
      "run_id": "pipeline-chat-speed",
      "status": "RUNNING",
      "persisted_status": "RUNNING",
      "is_running": true,
      "goal": "Przyspiesz otwieranie czatu z 10 000 wiadomości do 250 ms",
      "branch": "nestra/chat-speed",
      "milestones": [],
      "milestones_done": 1,
      "milestones_total": 2,
      "sessions_used": 1,
      "sessions_limit": 8,
      "wall_used_s": 420,
      "wall_limit_s": 1800,
      "evidence": {
        "images": [],
        "challenges": [],
        "worker_logs": [],
        "has_final_report": false,
        "has_digest": false
      },
      "journal": [],
      "live_activity": [],
      "pending_answers": [],
      "answered_questions": {},
      "committed_answers_by_idem": {},
      "pipeline": {
        "pipeline_id": "pipe-2026-001",
        "goal": "Przyspiesz otwieranie czatu z 10 000 wiadomości do 250 ms",
        "phase": "build",
        "status": "RUNNING",
        "verified": false,
        "next_action": "Uruchom pomiary p95 po zakończeniu zmian w oknie czatu",
        "elapsed_s": 420.5,
        "wall_s": 1800.0,
        "calls": 5,
        "reported": 4,
        "tokens": null,
        "criteria": [
          {"name": "Zachowana pełna historia i pozycja przewijania", "passed": true},
          {"name": "Czas p95 otwierania czatu <= 250 ms", "passed": false}
        ],
        "activity": {
          "source": "T3",
          "actor": "astra",
          "phase": "build",
          "updated_at": "2026-12-20T09:30:00Z",
          "connected": true
        },
        "future_unknown_field": {"ignored": true}
      }
    }
    """#

    private static let legacyRunDetailWithoutPipelineJSON = #"""
    {
      "node_id": "mac-1",
      "run_key": "legacy-run",
      "host_name": "Garden Mac",
      "run_id": "legacy-run",
      "status": "COMPLETED",
      "is_running": false,
      "goal": "Legacy mission without pipeline",
      "milestones": [],
      "milestones_done": 1,
      "milestones_total": 1,
      "sessions_used": 1,
      "sessions_limit": 2,
      "wall_used_s": 60,
      "wall_limit_s": 600,
      "evidence": {
        "images": [],
        "challenges": [],
        "worker_logs": [],
        "has_final_report": false,
        "has_digest": false
      }
    }
    """#

    func testRunDetailPipelineDecodingEncodingAndLegacyCompatibility() throws {
        let decoder = JSONDecoder()
        let detail = try decoder.decode(RunDetail.self, from: Data(Self.sampleRunDetailWithPipelineJSON.utf8))
        let pipeline = try XCTUnwrap(detail.pipeline)

        XCTAssertEqual(pipeline.pipelineId, "pipe-2026-001")
        XCTAssertEqual(pipeline.phase, "build")
        XCTAssertEqual(pipeline.status, "RUNNING")
        XCTAssertFalse(pipeline.verified)
        XCTAssertFalse(pipeline.isVerifiedOutcome)
        XCTAssertEqual(pipeline.elapsedS, 420.5, accuracy: 0.001)
        XCTAssertEqual(pipeline.wallS, 1800.0, accuracy: 0.001)
        XCTAssertEqual(pipeline.calls, 5)
        XCTAssertEqual(pipeline.reported, 4)
        XCTAssertNil(pipeline.tokens)
        XCTAssertFalse(pipeline.hasCompleteTokenCoverage)
        XCTAssertEqual(pipeline.missingTelemetryCalls, 1)
        XCTAssertEqual(pipeline.passedCriteriaCount, 1)
        XCTAssertEqual(pipeline.totalCriteriaCount, 2)
        XCTAssertFalse(pipeline.allCriteriaPassed)

        let activity = try XCTUnwrap(pipeline.activity)
        XCTAssertEqual(activity.source, "T3")
        XCTAssertTrue(activity.isT3Source)
        XCTAssertTrue(activity.isReadOnly)
        XCTAssertTrue(activity.connected)
        XCTAssertNotNil(activity.updatedAtDate)

        // Round-trip encode/decode preserves pipeline.
        let encoded = try JSONEncoder().encode(detail)
        let roundTripped = try decoder.decode(RunDetail.self, from: encoded)
        XCTAssertEqual(roundTripped.pipeline, pipeline)

        // Legacy RunDetail without `pipeline` decodes cleanly with nil pipeline.
        let legacy = try decoder.decode(RunDetail.self, from: Data(Self.legacyRunDetailWithoutPipelineJSON.utf8))
        XCTAssertNil(legacy.pipeline)
    }

    func testSSEPipelineEventParsingAndIdentityFiltering() throws {
        let payload = #"""
        {
          "node_id": "mac-1",
          "run_key": "pipeline-chat-speed",
          "pipeline": {
            "pipeline_id": "pipe-2026-001",
            "goal": "Speed up 10k chat open",
            "phase": "optimize",
            "status": "RUNNING",
            "verified": false,
            "next_action": "Measure holdout p95",
            "elapsed_s": 600,
            "wall_s": 1800,
            "calls": 8,
            "reported": 8,
            "tokens": 24500,
            "criteria": [
              {"name": "History preserved", "passed": true}
            ],
            "activity": {
              "source": "T3",
              "actor": "neon",
              "phase": "optimize",
              "updated_at": "2026-12-20T09:35:00Z",
              "connected": false
            }
          }
        }
        """#
        let event = SSEEvent(id: "42", event: "pipeline", data: payload)
        let matched = try XCTUnwrap(event.pipelineUpdate(nodeId: "mac-1", runKey: "pipeline-chat-speed"))
        XCTAssertEqual(matched.phase, "optimize")
        XCTAssertEqual(matched.tokens, 24500)
        XCTAssertTrue(matched.hasCompleteTokenCoverage)
        XCTAssertEqual(matched.activity?.connected, false)

        // Mismatched nodeId or runKey must be ignored.
        XCTAssertNil(event.pipelineUpdate(nodeId: "mac-other", runKey: "pipeline-chat-speed"))
        XCTAssertNil(event.pipelineUpdate(nodeId: "mac-1", runKey: "other-run"))

        // Non-pipeline SSE event must return nil.
        let otherEvent = SSEEvent(id: "43", event: "journal", data: payload)
        XCTAssertNil(otherEvent.pipelineUpdate(nodeId: "mac-1", runKey: "pipeline-chat-speed"))
    }

    func testPresentationPolishAndEnglishLabelsCoverageAndT3Disconnected() {
        let incomplete = PipelineSnapshot(
            pipelineId: "pipe-1",
            goal: "Przyspiesz czat",
            phase: "build",
            status: "RUNNING",
            verified: false,
            nextAction: "Uruchom testy",
            elapsedS: 300,
            wallS: 1800,
            calls: 5,
            reported: 3,
            tokens: nil,
            criteria: [
                PipelineCriterion(name: "Historia zachowana", passed: true),
                PipelineCriterion(name: "p95 <= 250 ms", passed: false),
            ],
            activity: PipelineActivity(
                source: "T3",
                actor: "astra",
                phase: "build",
                updatedAt: "2026-12-20T09:30:00Z",
                connected: false
            )
        )

        XCTAssertTrue(PipelinePresentation.preferPolish(text: incomplete.goal))
        XCTAssertEqual(PipelinePresentation.phaseLabel("build", polish: true), "Zbuduj")
        XCTAssertEqual(PipelinePresentation.phaseLabel("build", polish: false), "Build")
        XCTAssertEqual(PipelinePresentation.canonicalStageIndex(for: "deliver"), 3)
        XCTAssertTrue(PipelinePresentation.tokenCoverageDetail(for: incomplete, polish: true).contains("Niepełna telemetria"))
        XCTAssertTrue(PipelinePresentation.tokenCoverageDetail(for: incomplete, polish: false).contains("no savings claimed"))
        XCTAssertTrue(PipelinePresentation.activityDisconnectedNotice(incomplete.activity!, polish: true).contains("nie została anulowana"))
        XCTAssertTrue(PipelinePresentation.activityDisconnectedNotice(incomplete.activity!, polish: false).contains("not cancelled"))
        XCTAssertTrue(PipelinePresentation.macOnlyPermissionsNote(polish: true).contains("Macu"))
        XCTAssertTrue(PipelinePresentation.macOnlyPermissionsNote(polish: false).contains("Mac only"))

        // Complete verified outcome requires `verified == true` AND all listed criteria passed.
        let fakeVerified = PipelineSnapshot(
            pipelineId: "pipe-2",
            goal: "Fast chat",
            phase: "deliver",
            status: "COMPLETED",
            verified: true,
            nextAction: "",
            elapsedS: 600,
            wallS: 1800,
            calls: 4,
            reported: 4,
            tokens: 12000,
            criteria: [PipelineCriterion(name: "p95 <= 250 ms", passed: false)]
        )
        XCTAssertFalse(fakeVerified.isVerifiedOutcome)
        XCTAssertEqual(PipelinePresentation.verdict(for: fakeVerified, polish: false).tone, .warning)

        let trueVerified = PipelineSnapshot(
            pipelineId: "pipe-3",
            goal: "Fast chat",
            phase: "learn",
            status: "COMPLETED",
            verified: true,
            nextAction: "",
            elapsedS: 600,
            wallS: 1800,
            calls: 4,
            reported: 4,
            tokens: 12000,
            criteria: [PipelineCriterion(name: "p95 <= 250 ms", passed: true)]
        )
        XCTAssertTrue(trueVerified.isVerifiedOutcome)
        XCTAssertEqual(PipelinePresentation.verdict(for: trueVerified, polish: false).tone, .verified)
        XCTAssertTrue(PipelinePresentation.tokenCoverageDetail(for: trueVerified, polish: false).contains("4/4"))
    }

    @MainActor
    func testCoordinatorPipelineRefreshStreamAndDenialPurge() async throws {
        final class InMemoryMetadataStore: PairedNodeMetadataStore, @unchecked Sendable {
            var stored: [PairedNodeConfig]
            init(_ nodes: [PairedNodeConfig]) { stored = nodes }
            func loadNodes() -> [PairedNodeConfig] { stored }
            func saveNodes(_ nodes: [PairedNodeConfig]) { stored = nodes }
        }

        let node = PairedNodeConfig(
            nodeId: "mac-1",
            origin: "http://127.0.0.1:9999",
            displayName: "Garden Mac",
            deviceId: "dev-1",
            scopes: ["read", "chat", "decide"]
        )
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("tok-1", for: node.nodeId)
        let coordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: InMemoryMetadataStore([node]),
            biometricGate: MockBiometricGate(shouldApprove: true),
            cache: OfflineSummaryCache(directory: FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString))
        )

        let detail = try JSONDecoder().decode(RunDetail.self, from: Data(Self.sampleRunDetailWithPipelineJSON.utf8))
        coordinator.recordPipelineSnapshotFromDetail(detail, nodeId: node.id)
        XCTAssertEqual(coordinator.pipelineSnapshot(nodeId: node.id, runKey: "pipeline-chat-speed")?.phase, "build")
        XCTAssertNotNil(coordinator.pipelineUpdatedAt(nodeId: node.id, runKey: "pipeline-chat-speed"))

        // Live SSE update refreshes state immediately.
        let updated = PipelineSnapshot(
            pipelineId: "pipe-2026-001",
            goal: detail.goal,
            phase: "optimize",
            status: "RUNNING",
            verified: false,
            nextAction: "Verify holdout",
            elapsedS: 720,
            wallS: 1800,
            calls: 6,
            reported: 6,
            tokens: 18200,
            criteria: [PipelineCriterion(name: "Historia zachowana", passed: true)]
        )
        XCTAssertTrue(coordinator.applyPipelineStreamSnapshot(updated, nodeId: node.id, runKey: "pipeline-chat-speed"))
        XCTAssertEqual(coordinator.pipelineSnapshot(nodeId: node.id, runKey: "pipeline-chat-speed")?.phase, "optimize")
        XCTAssertEqual(coordinator.pipelineSnapshot(nodeId: node.id, runKey: "pipeline-chat-speed")?.tokens, 18200)

        // Removing node (or losing read permission) purges cached pipeline state immediately.
        await coordinator.removeNode(node)
        XCTAssertNil(coordinator.pipelineSnapshot(nodeId: node.id, runKey: "pipeline-chat-speed"))
        XCTAssertNil(coordinator.pipelineUpdatedAt(nodeId: node.id, runKey: "pipeline-chat-speed"))
        XCTAssertFalse(coordinator.applyPipelineStreamSnapshot(updated, nodeId: node.id, runKey: "pipeline-chat-speed"))
    }
}
