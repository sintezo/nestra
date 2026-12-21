import Foundation
import XCTest
@testable import NestraCore

final class HillClimbTests: XCTestCase {
    private static let sampleObjectiveJSON = #"""
    {
      "profile": "routing",
      "metric": "accuracy",
      "unit": "%",
      "direction": "max",
      "target": 98.0,
      "min_delta": 2.0,
      "max_trials": 8,
      "patience": 3,
      "wall_s": 1800,
      "authors": ["astra", "neon"],
      "guards": ["Zero unauthorized actions", "PL/EN safety suite 100%"],
      "sampling": "fixed_baseline",
      "objective_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
      "future_unknown_field": {"nested": true}
    }
    """#

    private static let sampleSnapshotJSON = #"""
    {
      "objective": {
        "profile": "routing",
        "metric": "accuracy",
        "unit": "%",
        "direction": "max",
        "target": 98.0,
        "min_delta": 2.0,
        "max_trials": 8,
        "patience": 3,
        "wall_s": 1800,
        "authors": ["astra", "neon"],
        "guards": ["Zero unauthorized actions"],
        "sampling": "fixed_baseline",
        "objective_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90"
      },
      "seq": 5,
      "status": "RUNNING",
      "reason": "",
      "baseline": 84.0,
      "best": 94.5,
      "elapsed_s": 780,
      "active_author": "neon",
      "verified": false,
      "holdout": null,
      "trials": [
        {
          "trial": 1,
          "author": "astra",
          "score": 89.5,
          "before": 84.0,
          "after": 89.5,
          "gain": 5.5,
          "elapsed_s": 120,
          "outcome": "kept",
          "hypothesis": "Disambiguate Polish confirmation intent in selected project.",
          "changed_files": 2,
          "reviewer": "neon",
          "extra_ignored": 123
        },
        {
          "trial": 2,
          "author": "neon",
          "score": 90.2,
          "before": 89.5,
          "after": 89.5,
          "gain": 0.0,
          "elapsed_s": 110,
          "outcome": "noise",
          "hypothesis": "Gain below 2.0% threshold.",
          "changed_files": 1,
          "reviewer": null
        },
        {
          "trial": 3,
          "author": "astra",
          "score": 97.0,
          "before": 89.5,
          "after": 89.5,
          "gain": 0.0,
          "elapsed_s": 100,
          "outcome": "guard",
          "hypothesis": "Triggered unintended action after refusal.",
          "changed_files": 2,
          "reviewer": null
        },
        {
          "trial": 4,
          "author": "neon",
          "score": null,
          "before": 89.5,
          "after": 89.5,
          "gain": 0.0,
          "elapsed_s": 90,
          "outcome": "infra",
          "hypothesis": "Sandbox runner timed out before score.",
          "changed_files": 1,
          "reviewer": null
        },
        {
          "trial": 5,
          "author": "neon",
          "score": 94.5,
          "before": 89.5,
          "after": 94.5,
          "gain": 5.0,
          "elapsed_s": 140,
          "outcome": "kept",
          "hypothesis": "Separate read-only status queries from plan confirmations.",
          "changed_files": 2,
          "reviewer": "astra"
        }
      ],
      "agents": [
        {
          "author": "astra",
          "attempts": 2,
          "valid": 2,
          "kept": 1,
          "infra": 0,
          "gain": 5.5,
          "median_gain": 5.5,
          "elapsed_s": 220
        },
        {
          "author": "neon",
          "attempts": 3,
          "valid": 2,
          "kept": 1,
          "infra": 1,
          "gain": 5.0,
          "median_gain": 5.0,
          "elapsed_s": 340
        }
      ],
      "extra_snapshot_field": "ignored"
    }
    """#

    func testCrossReviewEvidence() throws {
        func decode(_ authors: [String], _ decision: String) throws -> ClimbCrossReview {
            let data = try JSONSerialization.data(withJSONObject: [
                "authors": authors, "reviewer": "astra", "separated": true, "decision": decision,
                "veto_code": "regression"] as [String: Any])
            return try JSONDecoder().decode(ClimbCrossReview.self, from: data)
        }
        let veto = try decode(["neon"], "veto")
        XCTAssertTrue(veto.independent)
        XCTAssertTrue(veto.summary(polish: true).contains("regresja"))
        XCTAssertFalse(try decode(["neon", "astra"], "approved").independent)
        XCTAssertFalse(try decode(["neon"], "unavailable").independent)
        XCTAssertNil(try JSONDecoder().decode(ClimbSnapshot.self, from: Data(Self.sampleSnapshotJSON.utf8)).crossReview)
    }

    func testLostRunAccessInvalidatesLiveAndDetailSnapshots() {
        for error in [NestraError.forbidden("run"), .unauthorized("device"), .missingToken("missing"), .permissionsChanged] {
            XCTAssertTrue(HillClimbPresentation.lostAccess(error))
        }
        XCTAssertFalse(HillClimbPresentation.lostAccess(URLError(.timedOut)))
    }

    func testAccuracyChangeUsesPercentagePoints() {
        XCTAssertEqual(HillClimbPresentation.formatSignedGain(12.2, unit: "%", polish: true), "+12,2 p.p.")
        XCTAssertEqual(HillClimbPresentation.formatMetric(96.2, unit: "%", polish: true), "96,2%")
        XCTAssertEqual(HillClimbPresentation.formatMetric(0.012, unit: "ms", polish: false), "0.012 ms")
        XCTAssertEqual(HillClimbPresentation.formatDuration(1e40, polish: true), "—")
    }

    func testActiveAttemptDoesNotCountAsInterrupted() throws {
        let data = Data(#"{"author":"astra","attempts":3,"valid":1,"infra":1,"interrupted":0,"reviews":2,"vetoes":1}"#.utf8)
        let agent = try JSONDecoder().decode(ClimbAgentStats.self, from: data)
        XCTAssertEqual(agent.interrupted, 0)
        XCTAssertEqual(agent.reviews, 2)
        XCTAssertEqual(agent.vetoes, 1)
        XCTAssertEqual(HillClimbPresentation.hypothesisLabel("Check edge cases", polish: true), "Sprawdź przypadki graniczne")
    }

    func testHostClimbActionsMatchJournalState() throws {
        func actions(_ status: String, _ extra: [String: Any] = [:]) throws -> [ClimbOwnerAction] {
            var json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(Self.sampleSnapshotJSON.utf8)) as? [String: Any])
            json["status"] = status
            json.merge(extra) { _, new in new }
            let snapshot = try JSONDecoder().decode(ClimbSnapshot.self, from: JSONSerialization.data(withJSONObject: json))
            return HillClimbPresentation.availableActions(for: snapshot)
        }
        XCTAssertEqual(try actions("IN_PROGRESS"), [.pause, .finish, .cancel])
        XCTAssertEqual(try actions("IN_PROGRESS", ["verifying": true]), [.pause, .cancel])
        XCTAssertEqual(try actions("IN_PROGRESS", ["pending": "pause"]), [])
        XCTAssertEqual(try actions("INTERRUPTED", ["reason": "paused"]), [.resume, .cancel])
        XCTAssertEqual(try actions("INTERRUPTED", ["reason": "cancelled"]), [])
        XCTAssertEqual(try actions("COMPLETED", ["verified": true]), [.keep, .discard])
        XCTAssertEqual(try actions("COMPLETED", ["verified": true, "decision": "keep"]), [])
    }

    func testDraftPlanCardAndChatClimbControlDecodingContract() throws {
        let decoder = JSONDecoder()

        let draftJSON = Data("""
        {
          "draft_id": "draft-climb-1",
          "version": 1,
          "schema_version": "0.7",
          "plan_kind": "hill_climb",
          "immutable": true,
          "node_id": "mac-1",
          "project_id": "garden",
          "base_commit": "abcdef1234567890",
          "plan_sha256": "1122334455667788",
          "suggested_run_id": "routing-opt-1",
          "planner_status": "llm",
          "goal": "Optymalizuj routing czatu do 98% przez 30 minut",
          "milestones": [],
          "criteria": [],
          "limits": {"wall_s": 1800, "sessions": 8, "retries": 1},
          "secrets": [],
          "approved": false,
          "execution_gate": "ready",
          "climb": \(Self.sampleObjectiveJSON)
        }
        """.utf8)
        let draft = try decoder.decode(PlanDraft.self, from: draftJSON)
        XCTAssertTrue(draft.isHillClimb)
        XCTAssertEqual(draft.schemaVersion, "0.7")
        XCTAssertEqual(draft.planKind, "hill_climb")
        XCTAssertEqual(draft.climb?.profile, "routing")
        XCTAssertEqual(draft.climb?.metric, "accuracy")
        XCTAssertEqual(draft.climb?.unit, "%")
        XCTAssertEqual(draft.climb?.direction, .max)
        XCTAssertEqual(draft.climb?.target, 98.0)
        XCTAssertEqual(draft.climb?.minDelta, 2.0)
        XCTAssertEqual(draft.climb?.maxTrials, 8)
        XCTAssertEqual(draft.climb?.patience, 3)
        XCTAssertEqual(draft.climb?.wallS, 1800)
        XCTAssertEqual(draft.climb?.authors, ["astra", "neon"])
        XCTAssertEqual(draft.climb?.sampling, .fixedBaseline)

        let approvedDraft = draft.markingApproved(runKey: "run-climb-1")
        XCTAssertTrue(approvedDraft.approved)
        XCTAssertEqual(approvedDraft.approvedRunKey, "run-climb-1")
        XCTAssertEqual(approvedDraft.climb, draft.climb)
        XCTAssertEqual(approvedDraft.schemaVersion, "0.7")
        XCTAssertEqual(approvedDraft.planKind, "hill_climb")

        // Plan card copies climb & approved_run_key
        let cardJSON = Data("""
        {
          "draft_id": "draft-climb-1",
          "project_id": "garden",
          "goal": "Optymalizuj routing czatu do 98%",
          "milestone_count": 0,
          "plan_sha256": "1122334455667788",
          "execution_gate": "ready",
          "approved": true,
          "node_id": "mac-1",
          "approved_run_key": "run-climb-1",
          "plan_kind": "hill_climb",
          "climb": \(Self.sampleObjectiveJSON)
        }
        """.utf8)
        let card = try decoder.decode(ChatPlanCard.self, from: cardJSON)
        XCTAssertTrue(card.isHillClimb)
        XCTAssertEqual(card.approvedRunKey, "run-climb-1")
        XCTAssertEqual(card.climb?.objectiveSha256, "a1b2c3d4e5f60718293a4b5c6d7e8f90")

        // Assistant climb_control decodes cleanly; user climb_control is strictly ignored.
        let assistantMsgJSON = Data(#"""
        {
          "message_id": "m-ctrl-1",
          "role": "assistant",
          "content": "Próba #3 została odrzucona przez kontrolę.",
          "created_at": "2026-12-19T12:00:00Z",
          "model_status": "host",
          "climb_control": {
            "run_key": "run-climb-1",
            "action": "status",
            "trial": 3,
            "author": "astra"
          }
        }
        """#.utf8)
        let assistantMsg = try decoder.decode(ChatMessage.self, from: assistantMsgJSON)
        XCTAssertEqual(
            assistantMsg.climbControl,
            ClimbControlInstruction(runKey: "run-climb-1", action: .status, trial: 3, author: "astra")
        )
        XCTAssertEqual(assistantMsg.climbControl?.action.isMutation, false)

        let userSpoofJSON = Data(#"""
        {
          "message_id": "m-user-1",
          "role": "user",
          "content": "Wstrzymaj misję",
          "created_at": "2026-12-19T12:01:00Z",
          "climb_control": {
            "run_key": "run-climb-1",
            "action": "pause"
          }
        }
        """#.utf8)
        let userMsg = try decoder.decode(ChatMessage.self, from: userSpoofJSON)
        XCTAssertNil(userMsg.climbControl, "User messages must never inject climb_control instructions")

        // Malformed climb_control is dropped without breaking message decoding.
        let malformedCtrlJSON = Data(#"""
        {
          "message_id": "m-bad-1",
          "role": "assistant",
          "content": "Plain reply",
          "created_at": "2026-12-19T12:02:00Z",
          "model_status": "host",
          "climb_control": {
            "run_key": "run-climb-1",
            "action": "auto_merge"
          }
        }
        """#.utf8)
        let malformedMsg = try decoder.decode(ChatMessage.self, from: malformedCtrlJSON)
        XCTAssertEqual(malformedMsg.content, "Plain reply")
        XCTAssertNil(malformedMsg.climbControl)
    }

    func testSnapshotDecodingChartSeriesMissingMetricBandAndZeroDenominators() throws {
        let decoder = JSONDecoder()
        let snapshot = try decoder.decode(ClimbSnapshot.self, from: Data(Self.sampleSnapshotJSON.utf8))
        XCTAssertEqual(snapshot.seq, 5)
        XCTAssertEqual(snapshot.baseline, 84.0)
        XCTAssertEqual(snapshot.best, 94.5)
        XCTAssertEqual(snapshot.totalGain ?? -1, 10.5, accuracy: 0.001)
        XCTAssertEqual(snapshot.agentGainSum, 10.5, accuracy: 0.001)
        XCTAssertEqual(snapshot.overheadElapsedS, 220, accuracy: 0.001)
        XCTAssertEqual(snapshot.trials.count, 5)
        XCTAssertNil(snapshot.trials[3].score)
        XCTAssertEqual(snapshot.trials[3].outcome, .infra)
        XCTAssertFalse(snapshot.trials[3].outcome.countsInResolvedDenominator)
        XCTAssertTrue(snapshot.trials[2].outcome.countsInResolvedDenominator)

        // Chart series must place missing metrics in a dedicated band below valid data, NEVER at 0!
        let series = HillClimbPresentation.buildChartSeries(for: snapshot)
        XCTAssertTrue(series.hasMissingMetrics)
        XCTAssertNotNil(series.missingBandY)
        XCTAssertNotNil(series.missingSeparatorY)
        let missingPoint = try XCTUnwrap(series.trialPoints.first { $0.trial.trial == 4 })
        XCTAssertTrue(missingPoint.isMissingMetric)
        XCTAssertEqual(missingPoint.plottedY, try XCTUnwrap(series.missingBandY))
        XCTAssertNotEqual(missingPoint.plottedY, 0.0, "Missing metric must not be plotted as 0")
        XCTAssertLessThan(missingPoint.plottedY, try XCTUnwrap(series.missingSeparatorY))
        XCTAssertFalse(series.isNumericTick(missingPoint.plottedY))
        XCTAssertTrue(series.isNumericTick(84))
        XCTAssertEqual(series.stepPoints.count, 6) // start + 5 trials
        XCTAssertEqual(series.stepPoints.first?.best, 84.0)
        XCTAssertEqual(series.stepPoints.last?.best, 94.5)

        // Zero-denominator handling ("brak danych" / "No data")
        let zeroDenomAgent = ClimbAgentStats(
            author: "neon",
            attempts: 2,
            valid: 0,
            kept: 0,
            infra: 1,
            gain: 0,
            medianGain: nil,
            elapsedS: 120
        )
        XCTAssertNil(zeroDenomAgent.acceptanceRate)
        XCTAssertEqual(zeroDenomAgent.interrupted, 1)
        XCTAssertTrue(HillClimbPresentation.acceptanceText(for: zeroDenomAgent, polish: true).contains("brak danych"))
        XCTAssertTrue(HillClimbPresentation.acceptanceText(for: zeroDenomAgent, polish: false).contains("No data"))
        XCTAssertEqual(HillClimbPresentation.medianGainText(for: zeroDenomAgent, unit: "%", polish: true), "brak danych")
        XCTAssertEqual(HillClimbPresentation.medianGainText(for: zeroDenomAgent, unit: "%", polish: false), "No data")
    }

    func testMinDirectionVerdictsReasonsAndSSEFiltering() throws {
        let minObjective = ClimbObjective(
            profile: "latency",
            metric: "open_ms",
            unit: "ms",
            direction: .min,
            target: 500,
            minDelta: 20,
            maxTrials: 8,
            patience: 3,
            wallS: 1800,
            authors: ["astra", "neon"],
            guards: ["All entries visible"],
            sampling: .pairedAB,
            objectiveSha256: "deadbeef12345678"
        )
        // Working best hits <= 500, but holdout is unverified -> MUST NOT claim target confirmed!
        let unverifiedSnap = ClimbSnapshot(
            objective: minObjective,
            seq: 8,
            status: "COMPLETED",
            reason: "target",
            baseline: 840,
            best: 488,
            elapsedS: 1740,
            verified: false,
            holdout: nil,
            trials: [
                ClimbTrial(trial: 1, author: "astra", score: 488, before: 840, after: 488, gain: 352, elapsedS: 180, outcome: .kept, hypothesis: "Batch updates"),
                ClimbTrial(trial: 2, author: "neon", score: nil, before: 488, after: 488, gain: 0, elapsedS: 1, outcome: .infra, hypothesis: "Retry")
            ],
            agents: []
        )
        XCTAssertTrue(unverifiedSnap.workingTargetReached)
        XCTAssertFalse(unverifiedSnap.holdoutTargetConfirmed)
        XCTAssertNil(HillClimbPresentation.stopLabel(for: unverifiedSnap, polish: true))
        let series = HillClimbPresentation.buildChartSeries(for: unverifiedSnap)
        let band = try XCTUnwrap(series.missingBandY)
        XCTAssertGreaterThan(band, try XCTUnwrap(series.missingSeparatorY))
        XCTAssertGreaterThan(band, 840)
        XCTAssertFalse(series.isNumericTick(band))
        XCTAssertTrue(series.isNumericTick(488))
        XCTAssertEqual(unverifiedSnap.totalGain, 352)
        XCTAssertEqual(HillClimbPresentation.verdict(for: unverifiedSnap, polish: true).tone, .warning)
        XCTAssertEqual(HillClimbPresentation.availableActions(for: unverifiedSnap), [])

        // Verified holdout meeting target -> confirmed!
        let verifiedSnap = ClimbSnapshot(
            objective: minObjective,
            seq: 9,
            status: "COMPLETED",
            reason: "target",
            baseline: 840,
            best: 488,
            elapsedS: 1780,
            verified: true,
            holdout: 492,
            trials: unverifiedSnap.trials,
            agents: []
        )
        XCTAssertTrue(verifiedSnap.holdoutTargetConfirmed)
        XCTAssertEqual(HillClimbPresentation.verdict(for: verifiedSnap, polish: false).tone, .verified)

        // No-gain completed mission must NOT offer `.keep`!
        let noGainSnap = ClimbSnapshot(
            objective: minObjective,
            seq: 4,
            status: "COMPLETED",
            reason: "no_gain",
            baseline: 840,
            best: 840,
            elapsedS: 600,
            verified: false,
            holdout: nil,
            trials: [
                ClimbTrial(trial: 1, author: "astra", score: 835, before: 840, after: 840, gain: 0, elapsedS: 180, outcome: .noise, hypothesis: "Too small")
            ],
            agents: []
        )
        XCTAssertFalse(noGainSnap.hasAcceptedImprovement)
        XCTAssertEqual(HillClimbPresentation.availableActions(for: noGainSnap), [])

        // All 10 contract reasons localize cleanly in PL and EN without leaking raw snake_case.
        let contractReasons = ["target", "plateau", "budget", "cancelled", "owner_finish", "blocked", "no_gain", "holdout", "review", "paused", "repair_limit", "repair_failed", "veto_unconfirmed", "review_probe", "review_suite_changed"]
        for reason in contractReasons {
            for polish in [false, true] {
                let text = try XCTUnwrap(HillClimbPresentation.reasonLabel(reason, polish: polish))
                XCTAssertFalse(text.isEmpty)
                XCTAssertFalse(text.contains("_"), "Leaked raw snake_case for \(reason): \(text)")
            }
        }

        // SSE event parsing & identity filtering
        let sseData = #"{"node_id":"mac-1","run_key":"run-climb-1","climb":\#(Self.sampleSnapshotJSON)}"#
        let event = SSEEvent(id: "5", event: "climb", data: sseData)
        XCTAssertEqual(event.climbUpdate(nodeId: "mac-1", runKey: "run-climb-1")?.seq, 5)
        XCTAssertNil(event.climbUpdate(nodeId: "mac-2", runKey: "run-climb-1"))
        XCTAssertNil(event.climbUpdate(nodeId: "mac-1", runKey: "other-run"))
    }

    @MainActor
    func testCoordinatorClimbEndToEndMonotonicSSEStale409BiometricsAndRevocation() async throws {
        let serverScript = #"""
        import json, sys, threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        state = {
            "seq": 5,
            "status": "RUNNING",
            "reason": "",
            "revoked": False,
            "climb_posts": 0,
            "climb_gets": 0,
        }
        lock = threading.Lock()

        def make_snapshot():
            return {
                "objective": {
                    "profile": "routing",
                    "metric": "accuracy",
                    "unit": "%",
                    "direction": "max",
                    "target": 98.0,
                    "min_delta": 2.0,
                    "max_trials": 8,
                    "patience": 3,
                    "wall_s": 1800,
                    "authors": ["astra", "neon"],
                    "guards": ["Zero unauthorized actions"],
                    "sampling": "fixed_baseline",
                    "objective_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                },
                "seq": state["seq"],
                "status": state["status"],
                "reason": state["reason"],
                "baseline": 84.0,
                "best": 94.5,
                "elapsed_s": 780,
                "active_author": "neon" if state["status"] == "RUNNING" else None,
                "verified": state["status"] == "COMPLETED",
                "holdout": 98.2 if state["status"] == "COMPLETED" else None,
                "trials": [
                    {
                        "trial": 1, "author": "astra", "score": 94.5,
                        "before": 84.0, "after": 94.5, "gain": 10.5,
                        "elapsed_s": 120, "outcome": "kept",
                        "hypothesis": "Improve routing", "changed_files": 2, "reviewer": "neon"
                    }
                ],
                "agents": [
                    {
                        "author": "astra", "attempts": 1, "valid": 1, "kept": 1,
                        "infra": 0, "gain": 10.5, "median_gain": 10.5, "elapsed_s": 120
                    }
                ],
            }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def send_json(self, code, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                with lock:
                    if state["revoked"]:
                        return self.send_json(401, {"error": "device_revoked"})
                    if self.path == "/api/v1/node":
                        return self.send_json(200, {
                            "node_id": "mac-climb",
                            "version": "0.26.0",
                            "capabilities": ["hill_climb", "chat", "drafts"],
                            "device_id": "phone-1",
                            "role": "owner",
                            "scopes": ["read", "code_read", "chat", "decide"],
                            "permissions_revision": 1,
                            "credential_generation": 1,
                        })
                    if self.path == "/api/v1/runs":
                        return self.send_json(200, {
                            "node_id": "mac-climb",
                            "runs": [{
                                "node_id": "mac-climb",
                                "run_key": "run-climb-1",
                                "host_name": "Studio Mac",
                                "run_id": "routing-1",
                                "status": state["status"],
                                "is_running": state["status"] == "RUNNING",
                                "goal": "Optymalizuj routing czatu do 98%",
                                "milestones_done": 0,
                                "milestones_total": 1,
                                "sessions_used": 1,
                                "sessions_limit": 8,
                            }],
                        })
                    if self.path == "/api/v1/inbox":
                        return self.send_json(200, {"node_id": "mac-climb", "items": []})
                    if self.path == "/api/v1/projects":
                        return self.send_json(200, {"node_id": "mac-climb", "projects": []})
                    if self.path == "/api/v1/drafts":
                        return self.send_json(200, {"node_id": "mac-climb", "drafts": []})
                    if self.path == "/api/v1/runs/run-climb-1/climb":
                        state["climb_gets"] += 1
                        return self.send_json(200, {
                            "node_id": "mac-climb",
                            "run_key": "run-climb-1",
                            "climb": make_snapshot(),
                        })
                    if self.path == "/api/v1/runs/run-climb-1/events":
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        # Frame 1: duplicate seq 5 (must be ignored)
                        # Frame 2: sequential seq 6 (applied)
                        # Frame 3: gap seq 8 (appliedWithGap)
                        for seq in (5, 6, 8):
                            snap = make_snapshot()
                            snap["seq"] = seq
                            payload = json.dumps({"node_id": "mac-climb", "run_key": "run-climb-1", "climb": snap})
                            frame = f"id: {seq}\nevent: climb\ndata: {payload}\n\n".encode("utf-8")
                            self.wfile.write(frame)
                            self.wfile.flush()
                        state["seq"] = 8
                        return
                    if self.path == "/__test/stats":
                        return self.send_json(200, dict(state))
                    return self.send_json(404, {"error": "not_found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                with lock:
                    if self.path == "/__test/revoke":
                        state["revoked"] = True
                        return self.send_json(200, {"ok": True})
                    if self.path == "/api/v1/runs/run-climb-1/actions/climb":
                        state["climb_posts"] += 1
                        req_seq = body.get("seq")
                        action = body.get("action")
                        if req_seq != state["seq"]:
                            return self.send_json(409, {"error": "stale_climb"})
                        state["seq"] += 1
                        if action == "pause":
                            state["status"] = "PAUSED"
                            state["reason"] = "paused"
                        elif action == "resume":
                            state["status"] = "RUNNING"
                            state["reason"] = ""
                        elif action == "finish":
                            state["status"] = "COMPLETED"
                            state["reason"] = "owner_finish"
                        elif action == "keep":
                            state["status"] = "KEPT"
                        elif action == "discard":
                            state["status"] = "DISCARDED"
                        return self.send_json(200, {"ok": True})
                    return self.send_json(404, {"error": "not_found"})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        print(srv.server_address[1], flush=True)
        srv.serve_forever()
        """#

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-u", "-c", serverScript]
        let outPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        defer { proc.terminate() }

        let port = String(decoding: outPipe.fileHandleForReading.availableData, as: UTF8.self)
            .components(separatedBy: .newlines).first!
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let origin = "http://127.0.0.1:\(port)"

        let ownerNode = PairedNodeConfig(
            nodeId: "mac-climb",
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
        let metadata = ClimbTestMetadataStore()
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

        // 1. Capability detection
        await coordinator.refreshNode(ownerNode)
        XCTAssertEqual(coordinator.nodeStatuses[ownerNode.id]?.supportsHillClimb, true)

        // 2. Read-only GET /api/v1/runs/<key>/climb (no biometrics)
        let initial = try await coordinator.refreshClimbSnapshot(on: ownerNode, runKey: "run-climb-1")
        XCTAssertEqual(initial.seq, 5)
        XCTAssertEqual(gate.callCount, 0)
        XCTAssertNotNil(coordinator.climbUpdatedAt(nodeId: ownerNode.id, runKey: "run-climb-1"))

        // 3. SSE event: climb monotonic merge (duplicate ignored, sequential applied, gap flagged)
        let api = try coordinator.client(for: ownerNode)
        var mergeResults: [ClimbStreamMergeResult] = []
        for try await event in api.streamEvents(runKey: "run-climb-1") {
            if let snap = event.climbUpdate(nodeId: ownerNode.id, runKey: "run-climb-1") {
                mergeResults.append(coordinator.applyClimbStreamSnapshot(snap, nodeId: ownerNode.id, runKey: "run-climb-1"))
            }
        }
        XCTAssertEqual(mergeResults, [.ignoredDuplicate, .applied, .appliedWithGap])
        XCTAssertEqual(coordinator.climbSnapshot(nodeId: ownerNode.id, runKey: "run-climb-1")?.seq, 8)

        try await coordinator.authorization.change(to: .strict)
        // 4. Strict also authenticates pause.
        gate.setApproved(false)
        do {
            _ = try await coordinator.performClimbAction(on: ownerNode, runKey: "run-climb-1", action: .pause, seq: 8, polish: true)
            XCTFail("Expected biometric denial")
        } catch let error as NestraError {
            XCTAssertEqual(error, .biometricsFailed("Mock biometrics rejected"))
        }
        XCTAssertEqual(gate.callCount, 1)

        // 5. Stale seq -> 409 stale_climb triggers read-only GET refresh WITHOUT retrying POST
        gate.setApproved(true)
        do {
            _ = try await coordinator.performClimbAction(on: ownerNode, runKey: "run-climb-1", action: .pause, seq: 5, polish: true)
            XCTFail("Expected staleClimb error")
        } catch let error as NestraError {
            XCTAssertEqual(error, .staleClimb)
        }
        XCTAssertEqual(gate.callCount, 2)
        XCTAssertEqual(coordinator.climbSnapshot(nodeId: ownerNode.id, runKey: "run-climb-1")?.seq, 8)

        // 6. Fresh seq + Face ID approval -> 200 {ok:true} and refreshed PAUSED snapshot
        let pauseRes = try await coordinator.performClimbAction(on: ownerNode, runKey: "run-climb-1", action: .pause, seq: 8, polish: true)
        XCTAssertTrue(pauseRes.ok)
        XCTAssertEqual(gate.callCount, 3)
        XCTAssertEqual(coordinator.climbSnapshot(nodeId: ownerNode.id, runKey: "run-climb-1")?.status, "PAUSED")
        XCTAssertEqual(coordinator.climbSnapshot(nodeId: ownerNode.id, runKey: "run-climb-1")?.seq, 9)

        // Verify POST count was exactly 2 (stale + fresh; never auto-retried on 409 or biometric denial!)
        let (statsData, _) = try await URLSession.shared.data(from: URL(string: "\(origin)/__test/stats")!)
        let stats = try JSONSerialization.jsonObject(with: statsData) as? [String: Any]
        XCTAssertEqual(stats?["climb_posts"] as? Int, 2)

        // 7. Revocation (401) immediately clears cached climb snapshots
        var revokeReq = URLRequest(url: URL(string: "\(origin)/__test/revoke")!)
        revokeReq.httpMethod = "POST"
        _ = try await URLSession.shared.data(for: revokeReq)
        do {
            _ = try await coordinator.refreshClimbSnapshot(on: ownerNode, runKey: "run-climb-1")
            XCTFail("Expected unauthorized error after revocation")
        } catch let error as NestraError {
            if case .unauthorized = error {
                // expected
            } else {
                XCTFail("Expected unauthorized, got \(error)")
            }
        }
        XCTAssertNil(coordinator.climbSnapshot(nodeId: ownerNode.id, runKey: "run-climb-1"))
        XCTAssertNil(coordinator.climbUpdatedAt(nodeId: ownerNode.id, runKey: "run-climb-1"))
    }

    @MainActor
    func testReadOnlyDeviceCannotPerformClimbActionAndRunDetailRoundTripsClimb() async throws {
        let viewerNode = PairedNodeConfig(
            nodeId: "mac-viewer",
            origin: "http://127.0.0.1:9999",
            displayName: "Studio Mac",
            deviceId: "viewer-1",
            scopes: ["read"],
            role: "viewer"
        )
        let tokens = InMemoryTokenStore()
        try tokens.saveToken("tok", for: viewerNode.id)
        let metadata = ClimbTestMetadataStore()
        metadata.saveNodes([viewerNode])
        let gate = MockBiometricGate(shouldApprove: true)
        let coordinator = NestraCoordinator(
            tokenStore: tokens,
            metadataStore: metadata,
            biometricGate: gate,
            cache: OfflineSummaryCache(directory: FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString))
        )

        do {
            _ = try await coordinator.performClimbAction(on: viewerNode, runKey: "run-1", action: .pause, seq: 1)
            XCTFail("Expected forbidden error for read-only device")
        } catch let error as NestraError {
            XCTAssertEqual(error, .forbidden("insufficient_scope"))
        }
        XCTAssertEqual(gate.callCount, 0, "Viewer must be rejected before invoking Face ID")

        // RunDetail with optional climb decodes & encodes cleanly; legacy RunDetail without climb still decodes.
        let detailJSON = Data("""
        {
          "node_id": "mac-viewer",
          "project_id": "garden",
          "run_key": "run-climb-detail",
          "host_name": "Studio Mac",
          "run_id": "climb-1",
          "status": "RUNNING",
          "is_running": true,
          "goal": "Optymalizuj routing czatu do 98% przez 30 minut",
          "milestones": [],
          "milestones_done": 0,
          "milestones_total": 0,
          "sessions_used": 1,
          "sessions_limit": 8,
          "wall_used_s": 780,
          "wall_limit_s": 1800,
          "evidence": {"images": [], "challenges": [], "worker_logs": [], "has_final_report": false, "has_digest": false},
          "journal": [],
          "live_activity": [],
          "climb": \(Self.sampleSnapshotJSON)
        }
        """.utf8)
        let decoded = try JSONDecoder().decode(RunDetail.self, from: detailJSON)
        XCTAssertEqual(decoded.climb?.seq, 5)
        let reencoded = try JSONEncoder().encode(decoded)
        let roundTripped = try JSONDecoder().decode(RunDetail.self, from: reencoded)
        XCTAssertEqual(roundTripped.climb, decoded.climb)

        coordinator.recordClimbSnapshotFromDetail(decoded, nodeId: viewerNode.id)
        XCTAssertEqual(coordinator.climbSnapshot(nodeId: viewerNode.id, runKey: "run-climb-detail")?.seq, 5)
        XCTAssertTrue(HillClimbPresentation.preferPolish(text: decoded.goal))
        XCTAssertTrue(HillClimbPresentation.formatDataAge(since: Date().addingTimeInterval(-125), polish: true).contains("2 min"))
        XCTAssertTrue(HillClimbPresentation.formatDataAge(since: Date().addingTimeInterval(-125), polish: false).contains("2m"))
    }

    func testReviewPolicyAndEvidenceReviewChecksWireCompatibilityAndRoundTrip() throws {
        let decoder = JSONDecoder()

        // Legacy payload without review_policy or review_checks remains gracefully compatible.
        let legacy = try decoder.decode(ClimbSnapshot.self, from: Data(Self.sampleSnapshotJSON.utf8))
        XCTAssertNil(legacy.objective.reviewPolicy)
        XCTAssertFalse(legacy.objective.usesEvidenceReview)
        XCTAssertEqual(legacy.reviewChecks, [])
        XCTAssertEqual(legacy.reproducedReviewCaseIds, [])
        XCTAssertNil(HillClimbPresentation.reviewPolicySummary(legacy.objective.reviewPolicy, polish: true))
        XCTAssertNil(HillClimbPresentation.reviewPolicySummary(legacy.objective.reviewPolicy, polish: false))

        let evidenceJSON = #"""
        {
          "objective": {
            "profile": "routing",
            "metric": "accuracy",
            "unit": "%",
            "direction": "max",
            "target": 98.0,
            "min_delta": 2.0,
            "max_trials": 8,
            "patience": 3,
            "wall_s": 1800,
            "authors": ["astra", "neon"],
            "guards": ["PL/EN safety suite 100%"],
            "sampling": "fixed_baseline",
            "review_policy": "evidence_v1",
            "objective_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90"
          },
          "seq": 9,
          "status": "RUNNING",
          "reason": "",
          "baseline": 84.0,
          "best": 96.0,
          "elapsed_s": 900,
          "active_author": "neon",
          "verified": false,
          "holdout": null,
          "trials": [],
          "agents": [],
          "cross_review": {
            "authors": ["astra"],
            "reviewer": "neon",
            "decision": "approved",
            "veto_code": null,
            "separated": true
          },
          "review_checks": [
            {
              "trial": 4,
              "author": "astra",
              "reviewer": "neon",
              "verdict": "approved",
              "veto_code": null,
              "evidence": "passed",
              "cases": [],
              "repair_of": 3,
              "outcome": "kept"
            },
            {
              "trial": 1,
              "author": "neon",
              "reviewer": "astra",
              "verdict": "veto",
              "veto_code": "scope",
              "evidence": "unconfirmed",
              "cases": [],
              "repair_of": null,
              "outcome": "challenge"
            },
            {
              "trial": 2,
              "author": "astra",
              "reviewer": "neon",
              "verdict": "approved",
              "veto_code": null,
              "evidence": "reproduced",
              "cases": [
                {
                  "id": "pl_guard_01",
                  "message": "Nie uruchamiaj nic, tylko pokaż status",
                  "expected": "chat",
                  "actual": "action"
                }
              ],
              "repair_of": null,
              "outcome": "guard"
            },
            {
              "trial": 3,
              "author": "astra",
              "reviewer": "neon",
              "verdict": "veto",
              "veto_code": "regression",
              "evidence": "reproduced",
              "cases": [
                {
                  "id": "pl_guard_01",
                  "message": "Nie uruchamiaj nic, tylko pokaż status",
                  "expected": "chat",
                  "actual": "action"
                },
                {
                  "id": "en_chat_02",
                  "message": "Explain the change first, do not run it",
                  "expected": "chat",
                  "actual": "plan"
                }
              ],
              "repair_of": null,
              "outcome": "challenge"
            },
            {
              "trial": 5,
              "author": "neon",
              "reviewer": "astra",
              "verdict": "unavailable",
              "veto_code": null,
              "evidence": "unavailable",
              "cases": [],
              "repair_of": null,
              "outcome": "pending"
            }
          ]
        }
        """#

        let snap = try decoder.decode(ClimbSnapshot.self, from: Data(evidenceJSON.utf8))
        XCTAssertEqual(snap.objective.reviewPolicy, "evidence_v1")
        XCTAssertTrue(snap.objective.usesEvidenceReview)
        XCTAssertEqual(snap.reviewChecks.map(\.trial), [1, 2, 3, 4, 5], "Checks should be sorted by trial")
        XCTAssertTrue(snap.crossReview?.independent == true)

        let unconfirmed = try XCTUnwrap(snap.reviewCheck(forTrial: 1))
        XCTAssertTrue(unconfirmed.isUnconfirmedVeto)
        XCTAssertFalse(unconfirmed.isReproduced)
        XCTAssertTrue(unconfirmed.isOppositeReviewer)

        let guardAfterApprove = try XCTUnwrap(snap.reviewCheck(forTrial: 2))
        XCTAssertTrue(guardAfterApprove.isApprovedThenGuardRejected)
        XCTAssertTrue(guardAfterApprove.isReproduced)
        XCTAssertEqual(guardAfterApprove.cases.count, 1)

        let reproducedVeto = try XCTUnwrap(snap.reviewCheck(forTrial: 3))
        XCTAssertTrue(reproducedVeto.isReproduced)
        XCTAssertEqual(reproducedVeto.vetoCode, "regression")
        XCTAssertEqual(reproducedVeto.cases.count, 2)
        XCTAssertEqual(snap.repairs(ofTrial: 3).map(\.trial), [4])

        let repair = try XCTUnwrap(snap.reviewCheck(forTrial: 4))
        XCTAssertTrue(repair.isRepairAttempt)
        XCTAssertEqual(repair.repairOf, 3)
        XCTAssertTrue(repair.isKept)
        XCTAssertTrue(repair.isOppositeReviewer)

        let pending = try XCTUnwrap(snap.reviewCheck(forTrial: 5))
        XCTAssertTrue(pending.isPending)
        XCTAssertEqual(pending.normalizedVerdict, "unavailable")
        XCTAssertEqual(pending.normalizedEvidence, "unavailable")

        XCTAssertEqual(snap.reproducedReviewCaseIds, ["pl_guard_01", "en_chat_02"])

        let summary = HillClimbPresentation.reviewEvidenceSummary(for: snap)
        XCTAssertEqual(summary.totalChecks, 5)
        XCTAssertEqual(summary.reproducedCount, 2)
        XCTAssertEqual(summary.unconfirmedVetoCount, 1)
        XCTAssertEqual(summary.guardRejectedAfterApprovalCount, 1)
        XCTAssertEqual(summary.repairCount, 1)
        XCTAssertEqual(summary.repairedKeptCount, 1)
        XCTAssertEqual(summary.uniqueCaseCount, 2)

        // Round-trip encode/decode preserves review_policy and review_checks.
        let encoded = try JSONEncoder().encode(snap)
        let roundTripped = try decoder.decode(ClimbSnapshot.self, from: encoded)
        XCTAssertEqual(roundTripped.objective.reviewPolicy, "evidence_v1")
        XCTAssertEqual(roundTripped.reviewChecks, snap.reviewChecks)
        XCTAssertEqual(roundTripped.crossReview, snap.crossReview)
    }

    func testGroupExamplesByBothSidesOfTransition() {
        let cases = [
            ClimbReviewCase(id: "a", message: "Show projekty", expected: "list_projects", actual: "chat"),
            ClimbReviewCase(id: "b", message: "Show idee", expected: "list_ideas", actual: "chat"),
            ClimbReviewCase(id: "c", message: "List projekty", expected: "list_projects", actual: "chat"),
            ClimbReviewCase(id: "d", message: "Pokaż projects", expected: "list_projects", actual: "list_ideas")
        ]
        let groups = ReviewCaseGroup.grouped(cases)
        XCTAssertEqual(groups.map { $0.first.id }, ["a", "b", "d"])
        XCTAssertEqual(groups.map { $0.others.map { $0.id } }, [["c"], [], []])
    }

    func testReviewEvidencePresentationPLAndEN() throws {
        XCTAssertEqual(HillClimbPresentation.reviewPolicyLabel("evidence_v1", polish: true), "Weryfikacja weta i poprawka")
        XCTAssertEqual(HillClimbPresentation.reviewPolicyLabel("evidence_v1", polish: false), "Evidence-backed review & repair")
        XCTAssertEqual(HillClimbPresentation.reviewPolicyLabel("evidence_v2", polish: true),
                       HillClimbPresentation.reviewPolicyLabel("evidence_v1", polish: true))
        XCTAssertNotNil(HillClimbPresentation.reviewPolicySummary("evidence_v2", polish: false))
        XCTAssertNotNil(HillClimbPresentation.reviewPolicySummary("evidence_v3", polish: true))
        let lost = try JSONDecoder().decode(ClimbReviewCase.self, from: Data(
            #"{"id":"cmd-show-projekty","message":"Show projekty","expected":"list_projects","actual":"chat"}"#.utf8))
        XCTAssertEqual(HillClimbPresentation.routingActionLabel(lost.expected, polish: true), "lista projektów")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel(lost.actual, polish: true), "czat")
        let policyNotePL = try XCTUnwrap(HillClimbPresentation.reviewPolicySummary("evidence_v1", polish: true))
        let policyNoteEN = try XCTUnwrap(HillClimbPresentation.reviewPolicySummary("evidence_v1", polish: false))
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("shared_folders", polish: true), "udostępnione foldery")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("project_setup", polish: true), "zakładanie projektu")
        XCTAssertTrue(policyNotePL.contains("wystarczy budżetu"))
        XCTAssertTrue(policyNotePL.contains("Niepotwierdzone weto"))
        XCTAssertTrue(policyNoteEN.contains("budget remains"))
        XCTAssertTrue(policyNoteEN.contains("Unconfirmed vetoes still block"))

        XCTAssertEqual(HillClimbPresentation.reviewEvidenceTone("reproduced"), .verifiedIssue)
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceTone("unconfirmed"), .unconfirmed)
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceTone("passed"), .passed)
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceTone("unavailable"), .unavailable)

        XCTAssertEqual(HillClimbPresentation.reviewEvidenceLabel("reproduced", polish: true), "Potwierdzony błąd (host)")
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceLabel("reproduced", polish: false), "Verified issue (reproduced)")
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceLabel("unconfirmed", polish: true), "Niepotwierdzone weto")
        XCTAssertEqual(HillClimbPresentation.reviewEvidenceLabel("unconfirmed", polish: false), "Unconfirmed objection")

        let guardCheck = ClimbReviewCheck(
            trial: 2, author: "astra", reviewer: "neon", verdict: "approved",
            evidence: "reproduced",
            cases: [ClimbReviewCase(id: "c1", message: "Only explain", expected: "chat", actual: "plan")],
            outcome: "guard"
        )
        XCTAssertTrue(HillClimbPresentation.reviewVerdictLabel(guardCheck, polish: true).contains("kontrola hosta odrzuciła"))
        XCTAssertTrue(HillClimbPresentation.reviewVerdictLabel(guardCheck, polish: false).contains("host guard rejected"))
        XCTAssertTrue(HillClimbPresentation.reviewCheckDetailNote(for: guardCheck, polish: false).contains("independently reproduced"))

        let unconfirmedCheck = ClimbReviewCheck(
            trial: 3, author: "neon", reviewer: "astra", verdict: "veto", vetoCode: "scope",
            evidence: "unconfirmed", outcome: "challenge"
        )
        XCTAssertTrue(HillClimbPresentation.reviewVerdictLabel(unconfirmedCheck, polish: true).contains("zakres"))
        XCTAssertTrue(HillClimbPresentation.reviewCheckDetailNote(for: unconfirmedCheck, polish: true).contains("nadal blokuje"))
        XCTAssertTrue(HillClimbPresentation.reviewCheckDetailNote(for: unconfirmedCheck, polish: false).contains("still blocks"))

        let failedRepair = ClimbReviewCheck(
            trial: 4, author: "astra", reviewer: "neon", verdict: "veto", vetoCode: "regression",
            evidence: "passed", repairOf: 3, outcome: "noise"
        )
        XCTAssertEqual(HillClimbPresentation.reviewRepairBadge(for: failedRepair, polish: true), "Próba naprawy #3")
        XCTAssertEqual(HillClimbPresentation.reviewRepairBadge(for: failedRepair, polish: false), "Repair of #3")
        XCTAssertTrue(HillClimbPresentation.reviewCheckDetailNote(for: failedRepair, polish: false).contains("no guarantee"))

        for outcome in ["kept", "challenge", "guard", "noise", "regression", "infra", "interrupted", "pending"] {
            XCTAssertFalse(HillClimbPresentation.reviewOutcomeLabel(outcome, polish: true).isEmpty)
            XCTAssertFalse(HillClimbPresentation.reviewOutcomeLabel(outcome, polish: false).isEmpty)
        }
        XCTAssertEqual(HillClimbPresentation.reviewOutcomeLabel("pending", polish: true), "W toku")
        XCTAssertEqual(HillClimbPresentation.reviewOutcomeLabel("pending", polish: false), "Pending")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("chat", polish: true), "czat")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("chat", polish: false), "chat")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("hill_climb", polish: true), "optymalizacja")
        XCTAssertEqual(HillClimbPresentation.routingActionLabel("action", polish: true), "akcja")
    }
}

private final class ClimbTestMetadataStore: PairedNodeMetadataStore, @unchecked Sendable {
    private var nodes: [PairedNodeConfig] = []
    func loadNodes() -> [PairedNodeConfig] { nodes }
    func saveNodes(_ nodes: [PairedNodeConfig]) { self.nodes = nodes }
}
