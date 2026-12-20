import Foundation
import XCTest
@testable import NestraCore

final class PipelineTests: XCTestCase {
    func testObserverProgressRequiresAReportedTotal() throws {
        func activity(_ extra: [String: Any]) throws -> PipelineActivity {
            var object: [String: Any] = ["source": "T3", "actor": "Astra", "phase": "running", "connected": true]
            object.merge(extra, uniquingKeysWith: { _, latest in latest })
            return try JSONDecoder().decode(PipelineActivity.self, from: JSONSerialization.data(withJSONObject: object))
        }
        let legacy = try activity([:])
        XCTAssertNil(legacy.brief)
        XCTAssertNil(legacy.backgroundCount)
        XCTAssertFalse(legacy.waitingOnWork)
        var report: [String: Any] = ["goal": "Release", "current": "Testing", "recorded_at": "2026-12-20T13:00:00Z", "done": 4, "total": 5]
        let live = try activity(["brief": report, "background_count": 2, "waiting_on_work": true])
        XCTAssertEqual(live.brief?.progress, 0.8)
        XCTAssertEqual(live.backgroundCount, 2)
        XCTAssertTrue(live.waitingOnWork)
        report["total"] = 0
        XCTAssertNil(try activity(["brief": report]).brief?.progress)
        XCTAssertNil(try activity(["brief": ["unexpected": true]]).brief)
    }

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

    // MARK: - v0.30 Delivery Evidence, Safe Links & Blocking Decisions

    func testDeliverySafeURLValidationAndEvidenceDecoding() throws {
        let validCases = [
            "https://github.com/sintezo/nestra/pull/52",
            "https://appstoreconnect.apple.com/apps/123456/testflight/ios",
            "https://github.com/sintezo/nestra/releases/tag/v0.30.0",
        ]
        for raw in validCases {
            XCTAssertNotNil(PipelineDeliveryItem.safeExternalURL(from: raw), "Expected safe URL: \(raw)")
        }

        let unsafeCases: [String?] = [
            nil,
            "",
            "   ",
            "http://github.com/sintezo/nestra/pull/52",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,<script>alert(1)</script>",
            "nestra://pair?code=123",
            "tel:+1234567890",
            "https://user:pass@github.com/sintezo/nestra",
            "https://github.com@evil.example/phish",
            "https://localhost/internal",
            "https://github.com/org/repo\\evil",
            "https://github.com/org/repo\nSet-Cookie: a=b",
        ]
        for raw in unsafeCases {
            XCTAssertNil(PipelineDeliveryItem.safeExternalURL(from: raw), "Expected unsafe URL to be blocked: \(String(describing: raw))")
        }

        let json = #"""
        {
          "pipeline_id": "pipe-030",
          "goal": "Dostarcz sprawdzony PR i wersję TestFlight",
          "phase": "deliver",
          "status": "BLOCKED",
          "verified": false,
          "next_action": "Potwierdź przypisanie grupy wewnętrznej TestFlight na Macu",
          "elapsed_s": 900,
          "wall_s": 1800,
          "calls": 8,
          "reported": 8,
          "tokens": 31200,
          "criteria": [
            {"name": "CI zielone", "passed": true},
            {"name": "Dostęp grupy TestFlight potwierdzony", "passed": false}
          ],
          "delivery": [
            {"action": "open_pr", "status": "confirmed", "url": "https://github.com/sintezo/nestra/pull/52"},
            {"action": "testflight_upload", "status": "uploaded", "url": "https://appstoreconnect.apple.com/apps/12345/testflight/ios"},
            {"action": "testflight_group", "status": "blocked", "url": "javascript:alert(1)"}
          ]
        }
        """#

        let snapshot = try JSONDecoder().decode(PipelineSnapshot.self, from: Data(json.utf8))
        XCTAssertEqual(snapshot.deliveryItems.count, 3)
        XCTAssertEqual(snapshot.confirmedDeliveryCount, 1)
        XCTAssertTrue(snapshot.hasPartialDelivery)
        XCTAssertTrue(snapshot.hasBlockingDecision)
        XCTAssertEqual(snapshot.blockingDeliveryItems.map(\.action), ["testflight_group"])

        XCTAssertNotNil(snapshot.deliveryItems[0].safeExternalURL)
        XCTAssertFalse(snapshot.deliveryItems[0].hasUnsafeURL)
        XCTAssertTrue(snapshot.deliveryItems[1].isIntermediate)
        XCTAssertTrue(PipelinePresentation.deliveryStatusLabel("uploaded", polish: true).contains("oczekuje"))
        XCTAssertTrue(PipelinePresentation.deliveryStatusLabel("uploaded", polish: false).contains("awaiting"))

        XCTAssertNil(snapshot.deliveryItems[2].safeExternalURL)
        XCTAssertTrue(snapshot.deliveryItems[2].hasUnsafeURL)

        let decisionPL = try XCTUnwrap(PipelinePresentation.blockingDecision(for: snapshot, openQuestion: nil, polish: true))
        XCTAssertTrue(decisionPL.requiresMacAuthority)
        XCTAssertFalse(decisionPL.canResolveInApp)
        XCTAssertTrue(decisionPL.detail.contains("Macu"))

        let decisionEN = try XCTUnwrap(PipelinePresentation.blockingDecision(for: snapshot, openQuestion: nil, polish: false))
        XCTAssertTrue(decisionEN.requiresMacAuthority)
        XCTAssertEqual(decisionEN.unlockStep, snapshot.nextAction)

        // Round-trip encode/decode preserves delivery array.
        let roundTripped = try JSONDecoder().decode(PipelineSnapshot.self, from: JSONEncoder().encode(snapshot))
        XCTAssertEqual(roundTripped.delivery, snapshot.delivery)
    }

    func testBlockingDecisionWithOpenQuestionAllowsInAppResolution() throws {
        let qData = Data(#"{"question_id":"q1","prompt":"Approve internal TestFlight group?","seq":2,"options":["Keep branch only","Wait for Mac"]}"#.utf8)
        let question = try JSONDecoder().decode(OpenQuestion.self, from: qData)
        let snapshot = PipelineSnapshot(
            pipelineId: "pipe-q",
            goal: "Ship build",
            phase: "deliver",
            status: "WAITING_FOR_OWNER",
            verified: false,
            nextAction: "Choose delivery end state",
            elapsedS: 300,
            wallS: 1800,
            calls: 2,
            reported: 2,
            tokens: 4000
        )
        let decision = try XCTUnwrap(PipelinePresentation.blockingDecision(for: snapshot, openQuestion: question, polish: false))
        XCTAssertTrue(decision.canResolveInApp)
        XCTAssertFalse(decision.requiresMacAuthority)
        XCTAssertEqual(decision.detail, question.prompt)
    }

    // MARK: - v0.31 Queue, Learning & Device Evidence

    func testQueueLearningAndDeviceEvidenceDecodingAndThresholds() throws {
        let json = #"""
        {
          "pipeline_id": "pipe-031",
          "goal": "Praca ciągła w granicach budżetu i kolejki",
          "phase": "learn",
          "status": "RUNNING",
          "verified": false,
          "next_action": "Zbierz 100 par fizycznych pomiarów Release",
          "elapsed_s": 1200,
          "wall_s": 3600,
          "calls": 14,
          "reported": 14,
          "tokens": 48200,
          "criteria": [
            {"name": "Niezależny postęp kolejki", "passed": true}
          ],
          "queue": {"waiting": 3, "blocked": 1, "completed": 4},
          "learning": {"tasks": 240, "eligible": true},
          "device_verified": false
        }
        """#
        let snapshot = try JSONDecoder().decode(PipelineSnapshot.self, from: Data(json.utf8))
        let queue = try XCTUnwrap(snapshot.queue)
        XCTAssertEqual(queue.waiting, 3)
        XCTAssertEqual(queue.blocked, 1)
        XCTAssertEqual(queue.completed, 4)
        XCTAssertEqual(queue.total, 8)
        XCTAssertTrue(queue.hasIndependentProgressAlongsideBlocked)

        let learning = try XCTUnwrap(snapshot.learning)
        XCTAssertEqual(learning.tasks, 240)
        XCTAssertTrue(learning.eligible)
        // Below 300 matched tasks -> proposal eligibility gate must stay false!
        XCTAssertFalse(learning.meetsMinimumMatchedTasks)
        XCTAssertFalse(learning.isProposalEligible)
        XCTAssertTrue(PipelinePresentation.learningDetail(learning, polish: true).contains("240 z 300"))
        XCTAssertTrue(PipelinePresentation.learningDetail(learning, polish: false).contains("240 of 300"))

        XCTAssertEqual(snapshot.deviceVerified, false)
        XCTAssertTrue(PipelinePresentation.deviceEvidenceLabel(verified: false, polish: true).contains("Niezweryfikowane"))
        XCTAssertTrue(PipelinePresentation.deviceEvidenceLabel(verified: true, polish: false).contains("Verified on physical iPhone"))

        let eligibleLearning = PipelineLearningSummary(tasks: 320, eligible: true)
        XCTAssertTrue(eligibleLearning.isProposalEligible)
        XCTAssertTrue(PipelinePresentation.learningDetail(eligibleLearning, polish: false).contains("explicit owner approval"))

        // Round-trip encode/decode preserves v0.31 fields.
        let roundTripped = try JSONDecoder().decode(PipelineSnapshot.self, from: JSONEncoder().encode(snapshot))
        XCTAssertEqual(roundTripped.queue, queue)
        XCTAssertEqual(roundTripped.learning, learning)
        XCTAssertEqual(roundTripped.deviceVerified, false)
    }
}
