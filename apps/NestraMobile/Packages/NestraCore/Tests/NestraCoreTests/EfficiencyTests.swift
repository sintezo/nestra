import Foundation
import XCTest
@testable import NestraCore

final class EfficiencyTests: XCTestCase {
    func testEfficiencyCallsAndContextPolicyDecodingAndMissingCoverageGuards() throws {
        let json = #"""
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
            "context_policy": "balanced",
            "objective_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90"
          },
          "seq": 6,
          "status": "RUNNING",
          "reason": "",
          "baseline": 84.0,
          "best": 96.2,
          "elapsed_s": 940,
          "active_author": "astra",
          "verified": false,
          "holdout": null,
          "trials": [
            {
              "trial": 1, "author": "astra", "score": 89.4, "before": 84.0, "after": 89.4,
              "gain": 5.4, "elapsed_s": 180, "outcome": "kept", "hypothesis": "Tighten prompt", "changed_files": 2, "reviewer": "neon"
            },
            {
              "trial": 2, "author": "neon", "score": null, "before": 89.4, "after": 89.4,
              "gain": 0.0, "elapsed_s": 110, "outcome": "infra", "hypothesis": "Timeout", "changed_files": 1, "reviewer": null
            }
          ],
          "agents": [],
          "calls": [
            {"stage": "propose", "author": "astra", "attempt": 1, "elapsed_s": 92.0, "tokens": 7400, "failure": null},
            {"stage": "review", "author": "neon", "attempt": 1, "elapsed_s": 28.0, "tokens": 2600, "failure": null},
            {"stage": "propose", "author": "neon", "attempt": 2, "elapsed_s": 110.0, "tokens": null, "failure": "idle_timeout"}
          ],
          "efficiency": {
            "policy": "balanced",
            "calls": 3,
            "reported": 2,
            "tokens": null,
            "known_tokens": 10000,
            "cost_usd": null,
            "tokens_per_success": 10000.0,
            "verified_successes": 0,
            "by_role": [
              {"role": "author", "author": "astra", "calls": 1, "reported": 1, "tokens": 7400},
              {"role": "author", "author": "neon", "calls": 1, "reported": 0, "tokens": null},
              {"role": "reviewer", "author": "neon", "calls": 1, "reported": 1, "tokens": 2600}
            ],
            "points": [
              {"trial": 1, "tokens": 10000, "score": 89.4, "outcome": "kept", "author": "astra"},
              {"trial": 2, "tokens": null, "score": null, "outcome": "infra", "author": "neon"}
            ]
          }
        }
        """#

        let snap = try JSONDecoder().decode(ClimbSnapshot.self, from: Data(json.utf8))
        XCTAssertEqual(snap.objective.contextPolicy, "balanced")
        XCTAssertEqual(snap.calls.count, 3)
        XCTAssertEqual(snap.calls[2].failure, "idle_timeout")
        XCTAssertNil(snap.calls[2].tokens)

        let eff = try XCTUnwrap(snap.efficiency)
        XCTAssertEqual(eff.policy, "balanced")
        XCTAssertEqual(eff.calls, 3)
        XCTAssertEqual(eff.reported, 2)
        XCTAssertEqual(eff.missingTelemetryCalls, 1)
        XCTAssertNil(eff.tokens)
        XCTAssertEqual(eff.knownTokens, 10000)
        XCTAssertFalse(eff.hasCompleteTelemetry)
        XCTAssertTrue(eff.hasMissingCoverage)
        // Even if host sent a raw tokens_per_success number, incomplete telemetry or 0 verified successes MUST block reporting it!
        XCTAssertFalse(eff.canReportTokensPerSuccess)
        XCTAssertFalse(eff.canReportCostUsd)
        XCTAssertEqual(HillClimbPresentation.formatTokensPerSuccess(eff, polish: true), "niezweryfikowane")
        XCTAssertEqual(HillClimbPresentation.formatTokensPerSuccess(eff, polish: false), "Unverified")
        XCTAssertEqual(HillClimbPresentation.formatCostUsd(eff, polish: true), "niezweryfikowane")
        XCTAssertEqual(HillClimbPresentation.formatCostUsd(eff, polish: false), "Unverified")
        XCTAssertTrue(HillClimbPresentation.formatEfficiencyTotalTokens(eff, polish: true).contains("niepełne"))
        XCTAssertTrue(HillClimbPresentation.formatEfficiencyTotalTokens(eff, polish: false).contains("partial"))

        let noticePL = HillClimbPresentation.efficiencyCoverageNotice(for: eff, calls: snap.calls, polish: true)
        let noticeEN = HillClimbPresentation.efficiencyCoverageNotice(for: eff, calls: snap.calls, polish: false)
        XCTAssertTrue(noticePL.contains("oszczędności nie są ogłaszane"))
        XCTAssertTrue(noticeEN.contains("no savings claimed"))

        // Role coverage flags
        XCTAssertEqual(eff.byRole.count, 3)
        XCTAssertTrue(eff.byRole[0].hasCompleteCoverage)
        XCTAssertFalse(eff.byRole[1].hasCompleteCoverage)

        // Round-trip encode/decode preserves 0.28 additive fields.
        let encoded = try JSONEncoder().encode(snap)
        let roundTripped = try JSONDecoder().decode(ClimbSnapshot.self, from: encoded)
        XCTAssertEqual(roundTripped.objective.contextPolicy, "balanced")
        XCTAssertEqual(roundTripped.calls, snap.calls)
        XCTAssertEqual(roundTripped.efficiency, eff)
    }

    func testEfficiencyScatterSeriesSeparatesMissingTokensAndMissingScoresFromZero() throws {
        let objective = ClimbObjective(
            profile: "routing",
            metric: "accuracy",
            unit: "%",
            direction: .max,
            target: 98.0,
            minDelta: 2.0,
            maxTrials: 6,
            patience: 3,
            wallS: 1800,
            authors: ["astra", "neon"],
            guards: ["Zero regressions"],
            sampling: .fixedBaseline,
            objectiveSha256: "1234567890abcdef1234567890abcdef",
            contextPolicy: "compact"
        )
        let eff = ClimbEfficiency(
            policy: "compact",
            calls: 4,
            reported: 3,
            tokens: nil,
            knownTokens: 21000,
            costUsd: nil,
            tokensPerSuccess: nil,
            verifiedSuccesses: 0,
            byRole: [],
            points: [
                ClimbEfficiencyPoint(trial: 1, tokens: 9500, score: 89.4, outcome: "kept", author: "astra"),
                ClimbEfficiencyPoint(trial: 2, tokens: 11500, score: 94.2, outcome: "kept", author: "neon"),
                ClimbEfficiencyPoint(trial: 3, tokens: nil, score: nil, outcome: "infra", author: "neon"),
            ]
        )
        let snap = ClimbSnapshot(
            objective: objective,
            seq: 3,
            status: "RUNNING",
            baseline: 84.0,
            best: 94.2,
            elapsedS: 300,
            trials: [],
            agents: [],
            calls: [],
            efficiency: eff
        )

        let series = try XCTUnwrap(HillClimbPresentation.buildEfficiencyChartSeries(for: snap))
        XCTAssertTrue(series.hasMissingTokens)
        XCTAssertTrue(series.hasMissingScores)
        let missingBandX = try XCTUnwrap(series.missingTokenBandX)
        let missingSepX = try XCTUnwrap(series.missingTokenSeparatorX)
        let missingBandY = try XCTUnwrap(series.missingScoreBandY)
        let missingSepY = try XCTUnwrap(series.missingScoreSeparatorY)

        let missingPt = try XCTUnwrap(series.points.first { $0.point.trial == 3 })
        XCTAssertTrue(missingPt.isMissingTokens)
        XCTAssertTrue(missingPt.isMissingScore)
        XCTAssertEqual(missingPt.plottedX, missingBandX)
        XCTAssertEqual(missingPt.plottedY, missingBandY)
        XCTAssertLessThan(missingBandX, missingSepX)
        XCTAssertLessThan(missingBandY, missingSepY)
        XCTAssertNotEqual(missingPt.plottedX, 0.0, "Missing tokens must never be plotted at 0")
        XCTAssertNotEqual(missingPt.plottedY, 0.0, "Missing score must never be plotted at 0")
        XCTAssertFalse(series.isNumericTokenTick(missingBandX))
        XCTAssertTrue(series.isNumericTokenTick(9500))
        XCTAssertFalse(series.isNumericScoreTick(missingBandY))
        XCTAssertTrue(series.isNumericScoreTick(89.4))

        // Nearest-point selection hits the exact tapped trial.
        XCTAssertEqual(series.nearestTrial(toX: 9520, yVal: 89.5), 1)
        XCTAssertEqual(series.nearestTrial(toX: 11480, yVal: 94.1), 2)
        XCTAssertEqual(series.nearestTrial(toX: missingBandX, yVal: missingBandY), 3)
    }

    func testCompleteTelemetryReportingContextPoliciesRolesAndNonRankingCopy() {
        let completeEff = ClimbEfficiency(
            policy: "compact",
            calls: 4,
            reported: 4,
            tokens: 18400,
            knownTokens: 18400,
            costUsd: 0.42,
            tokensPerSuccess: 9200,
            verifiedSuccesses: 2,
            byRole: [
                ClimbEfficiencyRole(role: "author", author: "astra", calls: 2, reported: 2, tokens: 12000),
                ClimbEfficiencyRole(role: "reviewer", author: "neon", calls: 2, reported: 2, tokens: 6400),
            ],
            points: [
                ClimbEfficiencyPoint(trial: 1, tokens: 9200, score: 96.5, outcome: "kept", author: "astra"),
            ]
        )
        XCTAssertTrue(completeEff.hasCompleteTelemetry)
        XCTAssertTrue(completeEff.canReportTokensPerSuccess)
        XCTAssertTrue(completeEff.canReportCostUsd)
        XCTAssertEqual(HillClimbPresentation.formatCostUsd(completeEff, polish: false), "$0.42")
        XCTAssertEqual(HillClimbPresentation.formatCostUsd(completeEff, polish: true), "$0,42")
        XCTAssertFalse(HillClimbPresentation.formatTokensPerSuccess(completeEff, polish: false).contains("Unverified"))

        // Even with complete mission telemetry, notice does NOT invent savings claims!
        let noticeEN = HillClimbPresentation.efficiencyCoverageNotice(for: completeEff, calls: [], polish: false)
        XCTAssertTrue(noticeEN.contains("300-task"))

        for policy in ["full", "balanced", "compact"] {
            for polish in [false, true] {
                let label = HillClimbPresentation.contextPolicyLabel(policy, polish: polish)
                XCTAssertFalse(label.isEmpty)
                XCTAssertFalse(label.contains("_"))
            }
        }
        XCTAssertEqual(HillClimbPresentation.efficiencyRoleLabel("author", polish: true), "Autor")
        XCTAssertEqual(HillClimbPresentation.efficiencyRoleLabel("reviewer", polish: true), "Recenzent")
        XCTAssertEqual(HillClimbPresentation.efficiencyRoleLabel("final_review", polish: false), "Final review")

        XCTAssertTrue(HillClimbPresentation.efficiencyNonRankingFootnote(polish: true).contains("rankingu"))
        XCTAssertTrue(HillClimbPresentation.efficiencyNonRankingFootnote(polish: false).contains("does not rank"))
    }
}
