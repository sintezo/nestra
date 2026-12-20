import Foundation
import XCTest
@testable import NestraCore

final class AppPerformanceTests: XCTestCase {
    func testAppPerformanceDecodingEncodingAndLegacyCompatibility() throws {
        let json = #"""
        {
          "objective": {
            "profile": "app_chat",
            "metric": "p95",
            "unit": "ms",
            "direction": "min",
            "target": 250.0,
            "min_delta": 15.0,
            "max_trials": 12,
            "patience": 3,
            "wall_s": 1800,
            "authors": ["astra", "neon"],
            "guards": ["Keep history", "Preserve scroll and VoiceOver"],
            "sampling": "paired_ab",
            "objective_sha256": "0123456789abcdef0123456789abcdef"
          },
          "seq": 3,
          "status": "RUNNING",
          "reason": "",
          "baseline": 480.0,
          "best": 212.0,
          "elapsed_s": 420,
          "active_author": "astra",
          "verified": false,
          "holdout": null,
          "app_performance": {
            "scenario": "app_chat",
            "p50_ms": 148.5,
            "p95_ms": 212.0,
            "samples": 100,
            "phases_ms": {
              "network": 41.0,
              "host": 55.5,
              "decode": 18.0,
              "render": 34.0
            },
            "memory_mb": 134.2,
            "hitches_ms_per_min": 11.5,
            "energy": null,
            "source": "device",
            "verified": true,
            "future_ignored": 42
          },
          "trials": [
            {
              "trial": 1,
              "author": "astra",
              "score": 212.0,
              "before": 480.0,
              "after": 212.0,
              "gain": 268.0,
              "elapsed_s": 120,
              "outcome": "kept",
              "hypothesis": "Window 10k transcript and cache parsed Markdown.",
              "changed_files": 3,
              "reviewer": "neon",
              "app_performance": {
                "scenario": "app_chat",
                "p50_ms": 148.5,
                "p95_ms": 212.0,
                "samples": 100,
                "phases_ms": {"network": 41.0, "host": 55.5, "decode": 18.0, "render": 34.0},
                "memory_mb": 134.2,
                "hitches_ms_per_min": 11.5,
                "energy": 0.4,
                "source": "device",
                "verified": true
              }
            },
            {
              "trial": 2,
              "author": "neon",
              "score": null,
              "before": 212.0,
              "after": 212.0,
              "gain": 0.0,
              "elapsed_s": 90,
              "outcome": "infra",
              "hypothesis": "Device disconnected during run.",
              "changed_files": 1,
              "reviewer": null,
              "app_performance": null
            }
          ],
          "agents": []
        }
        """#

        let decoded = try JSONDecoder().decode(ClimbSnapshot.self, from: Data(json.utf8))
        let trials = Dictionary(decoded.trials.map { ($0.trial, $0) }, uniquingKeysWith: { _, latest in latest })
        XCTAssertEqual(HillClimbPresentation.trialSelection(current: nil, requested: 1, trials: trials, latest: 2), 1)
        XCTAssertEqual(HillClimbPresentation.trialSelection(current: 2, requested: 1, trials: trials, latest: 2), 2)
        XCTAssertEqual(HillClimbPresentation.trialSelection(current: nil, requested: 99, trials: trials, latest: 2), 2)
        let perf = try XCTUnwrap(decoded.appPerformance)
        XCTAssertEqual(perf.scenario, "app_chat")
        XCTAssertEqual(perf.p50Ms, 148.5, accuracy: 0.001)
        XCTAssertEqual(perf.p95Ms, 212.0, accuracy: 0.001)
        XCTAssertEqual(perf.samples, 100)
        XCTAssertEqual(perf.phasesMs["decode"] ?? -1, 18.0, accuracy: 0.001)
        XCTAssertEqual(perf.memoryMb ?? -1, 134.2, accuracy: 0.001)
        XCTAssertEqual(perf.hitchesMsPerMin ?? -1, 11.5, accuracy: 0.001)
        XCTAssertNil(perf.energy)
        XCTAssertEqual(perf.source, "device")
        XCTAssertTrue(perf.verified)

        XCTAssertEqual(decoded.trials[0].appPerformance?.energy ?? -1, 0.4, accuracy: 0.001)
        XCTAssertNil(decoded.trials[1].appPerformance)

        // Round-trip encode/decode preserves additive fields.
        let encoded = try JSONEncoder().encode(decoded)
        let roundTripped = try JSONDecoder().decode(ClimbSnapshot.self, from: encoded)
        XCTAssertEqual(roundTripped.appPerformance, perf)
        XCTAssertEqual(roundTripped.trials[0].appPerformance, decoded.trials[0].appPerformance)

        // Trial performance points separate measured trials from missing trials (never fabricating 0).
        let points = HillClimbPresentation.buildAppPerformancePoints(for: decoded)
        XCTAssertEqual(points.count, 2)
        XCTAssertTrue(points[0].hasMeasurement)
        XCTAssertFalse(points[1].hasMeasurement)
        XCTAssertNil(points[1].p95Ms)
        XCTAssertNil(points[1].memoryMb)

        // Sorted phases sum cleanly to 1.0 share.
        let phases = HillClimbPresentation.sortedPhases(for: perf, polish: true)
        XCTAssertEqual(phases.first?.key, "host")
        XCTAssertEqual(phases.reduce(0.0) { $0 + $1.share }, 1.0, accuracy: 0.001)
    }

    func testProfilesScenariosPhasesAndVerificationLabelsInPLAndEN() {
        for profile in ["app_start", "app_chat", "app_chart", "app_latency"] {
            for polish in [false, true] {
                let pLabel = HillClimbPresentation.profileLabel(profile, polish: polish)
                let sLabel = HillClimbPresentation.scenarioLabel(profile, polish: polish)
                XCTAssertFalse(pLabel.isEmpty)
                XCTAssertFalse(pLabel.contains("_"), "Raw snake_case leaked in profileLabel(\(profile)): \(pLabel)")
                XCTAssertFalse(sLabel.isEmpty)
                XCTAssertFalse(sLabel.contains("_"), "Raw snake_case leaked in scenarioLabel(\(profile)): \(sLabel)")
            }
        }
        XCTAssertEqual(HillClimbPresentation.metricLabel("p95", polish: true), "Czas p95")
        XCTAssertEqual(HillClimbPresentation.metricLabel("p95", polish: false), "p95 latency")
        XCTAssertEqual(HillClimbPresentation.phaseLabel("network", polish: true), "Sieć")
        XCTAssertEqual(HillClimbPresentation.phaseLabel("decode", polish: true), "Dekodowanie")
        XCTAssertEqual(HillClimbPresentation.phaseLabel("render", polish: false), "Render")

        let simPerf = ClimbAppPerformance(
            scenario: "app_chat",
            p50Ms: 140,
            p95Ms: 210,
            samples: 10,
            source: "simulator",
            verified: false
        )
        XCTAssertTrue(HillClimbPresentation.performanceVerificationLabel(simPerf, polish: true).contains("Niezweryfikowane"))
        XCTAssertTrue(HillClimbPresentation.performanceVerificationLabel(simPerf, polish: false).contains("Unverified"))

        let devPerf = ClimbAppPerformance(
            scenario: "app_chat",
            p50Ms: 140,
            p95Ms: 210,
            samples: 100,
            source: "device",
            verified: true
        )
        XCTAssertTrue(HillClimbPresentation.performanceVerificationLabel(devPerf, polish: true).contains("Zweryfikowane"))
        XCTAssertTrue(HillClimbPresentation.performanceVerificationLabel(devPerf, polish: false).contains("verified"))
    }

    func testChatMessageWindowAndMarkdownCachePreservation() {
        let total = 10_000
        let messages = (0..<total).map { idx in
            ChatMessage(
                messageId: "m-\(idx)",
                role: idx % 2 == 0 ? .user : .assistant,
                content: idx % 5 == 0
                    ? "Step **\(idx)** with `code` and [blocked link](https://example.invalid)"
                    : "Plain status update number \(idx) without formatting.",
                createdAt: "2026-12-20T08:00:00Z"
            )
        }

        let initialWindow = ChatMessageWindow(totalCount: messages.count, visibleLimit: ChatMessageWindow.defaultPageSize)
        XCTAssertEqual(initialWindow.hiddenCount, total - ChatMessageWindow.defaultPageSize)
        let tailSlice = initialWindow.slice(messages)
        XCTAssertEqual(tailSlice.count, ChatMessageWindow.defaultPageSize)
        XCTAssertEqual(tailSlice.last?.id, "m-9999")
        XCTAssertEqual(tailSlice.first?.id, "m-\(total - ChatMessageWindow.defaultPageSize)")

        let expandedLimit = ChatMessageWindow.expandedLimit(current: ChatMessageWindow.defaultPageSize, totalCount: total)
        let expandedWindow = ChatMessageWindow(totalCount: messages.count, visibleLimit: expandedLimit)
        XCTAssertEqual(expandedWindow.slice(messages).count, ChatMessageWindow.defaultPageSize + ChatMessageWindow.pageIncrement)
        XCTAssertEqual(expandedWindow.slice(messages).last?.id, "m-9999")

        // Plain-text fast path vs inline Markdown parsing with link stripping.
        XCTAssertFalse(NestraMarkdownCache.mayContainInlineMarkdown("Plain status update 123"))
        XCTAssertTrue(NestraMarkdownCache.mayContainInlineMarkdown("Bold **text**"))

        let cache = NestraMarkdownCache(countLimit: 64)
        let rendered = cache.attributedString(for: "Check **bold** and [no link](https://example.invalid)")
        XCTAssertEqual(String(rendered.characters), "Check bold and no link")
        for run in rendered.runs {
            XCTAssertNil(run.link, "Cached Markdown must continue stripping interactive links")
        }
    }

    @MainActor
    func testCacheRecoversAfterPurgeAndIgnoresFailedGeneration() async throws {
        let path = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: path) }
        let cache = OfflineSummaryCache(directory: path)
        let now = Date()
        func sample(_ delay: Double) -> CachedNodeSnapshot {
            CachedNodeSnapshot(nodeId: "test", updatedAt: now.addingTimeInterval(delay), runs: [], inbox: [], projects: [])
        }
        try await cache.save(sample(0), generation: 1)
        try FileManager.default.removeItem(at: path)
        try Data().write(to: path)
        do {
            try await cache.save(sample(80), generation: 3)
            XCTFail("Expected write to fail")
        } catch {}
        let cached = await cache.load(nodeId: "test")
        XCTAssertEqual(cached?.updatedAt, now)
        try FileManager.default.removeItem(at: path)
        try await cache.save(sample(10), generation: 2)
        let restored = await OfflineSummaryCache(directory: path).load(nodeId: "test")
        XCTAssertNotNil(restored)
    }

    @MainActor
    func testInstrumentedAppPerformanceGoalsColdStartChat10kAndChart100() async throws {
        let monitor = AppPerformanceMonitor(maxSamplesPerScenario: 100)

        // 1. Cold start goal: Coordinator initialization + offline cache load (target <= 1200 ms).
        let cacheDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: cacheDir) }
        let cache = OfflineSummaryCache(directory: cacheDir)
        let node = PairedNodeConfig(
            nodeId: "perf-mac",
            origin: "http://127.0.0.1:8787",
            displayName: "Studio Mac",
            deviceId: "iphone-perf",
            scopes: ["read", "code_read", "chat", "decide"]
        )
        let seededSnapshot = CachedNodeSnapshot(
            nodeId: node.nodeId,
            updatedAt: Date(),
            runs: [],
            inbox: [],
            projects: [RegisteredProject(projectId: "garden", projectUid: "u-1", name: "Garden Journal")]
        )
        try await cache.save(seededSnapshot, generation: 1)

        struct PerfMeta: PairedNodeMetadataStore {
            let nodes: [PairedNodeConfig]
            func loadNodes() -> [PairedNodeConfig] { nodes }
            func saveNodes(_ nodes: [PairedNodeConfig]) {}
        }

        for _ in 0..<25 {
            let (_, initMs) = monitor.measure("ColdStartInit") {
                NestraCoordinator(
                    tokenStore: InMemoryTokenStore(),
                    metadataStore: PerfMeta(nodes: [node]),
                    biometricGate: MockBiometricGate(shouldApprove: true),
                    cache: OfflineSummaryCache(directory: cacheDir)
                )
            }
            let (loaded, cacheMs) = await monitor.measureAsync("ColdStartCacheLoad") {
                await cache.load(nodeId: node.nodeId)
            }
            XCTAssertEqual(loaded?.projects.count, 1)
            monitor.record(
                PerformanceSample(totalMs: initMs + cacheMs, phasesMs: ["startup": initMs, "cache": cacheMs]),
                for: .appStart
            )
        }
        let startSummary = try XCTUnwrap(monitor.summarize(scenario: .appStart, source: "unit_test", verified: false))
        XCTAssertEqual(startSummary.samples, 25)
        XCTAssertFalse(startSummary.verified, "Unit tests must never mark physical-device verified = true")
        XCTAssertLessThan(startSummary.p95Ms, 1200.0)

        // 2. Chat 10,000 messages goal: tail windowing + Markdown rendering of latest page (target <= 250 ms).
        let messages10k = (0..<10_000).map { idx in
            ChatMessage(
                messageId: "msg-\(idx)",
                role: idx % 2 == 0 ? .user : .assistant,
                content: idx % 4 == 0
                    ? "Wiadomość **#\(idx)** z fragmentem `NestraCore` i podsumowaniem."
                    : "Zwykła wiadomość numer \(idx) w długiej historii projektu.",
                createdAt: "2026-12-20T08:00:00Z"
            )
        }
        let mdCache = NestraMarkdownCache(countLimit: 256)
        for _ in 0..<30 {
            let (slice, windowMs) = monitor.measure("Chat10kWindow") {
                ChatMessageWindow(totalCount: messages10k.count, visibleLimit: ChatMessageWindow.defaultPageSize)
                    .slice(messages10k)
            }
            let (renderedCount, renderMs) = monitor.measure("Chat10kRenderPage") {
                var count = 0
                for msg in slice {
                    _ = mdCache.attributedString(for: msg.content)
                    count += 1
                }
                return count
            }
            XCTAssertEqual(renderedCount, ChatMessageWindow.defaultPageSize)
            monitor.record(
                PerformanceSample(totalMs: windowMs + renderMs, phasesMs: ["decode": windowMs, "render": renderMs]),
                for: .appChat
            )
        }
        let chatSummary = try XCTUnwrap(monitor.summarize(scenario: .appChat, source: "unit_test", verified: false))
        XCTAssertEqual(chatSummary.samples, 30)
        XCTAssertLessThan(chatSummary.p95Ms, 250.0)

        // 3. Mission 100 trials chart goal: series build + binary search tap selection across 20 open/close cycles (target <= 350 ms).
        let chartObjective = ClimbObjective(
            profile: "app_chart",
            metric: "p95",
            unit: "ms",
            direction: .min,
            target: 350.0,
            minDelta: 10.0,
            maxTrials: 100,
            patience: 10,
            wallS: 3600,
            authors: ["astra", "neon"],
            guards: ["Zero missing data", "VoiceOver preserved"],
            sampling: .pairedAB,
            objectiveSha256: "fedcba9876543210fedcba9876543210"
        )
        var currentBest = 700.0
        let trials100: [ClimbTrial] = (1...100).map { i in
            let isInfra = i % 17 == 0
            let isKept = !isInfra && i % 4 == 0
            let before = currentBest
            let score: Double? = isInfra ? nil : max(190.0, before - (isKept ? 18.0 : -4.0))
            if isKept, let score { currentBest = score }
            let perf: ClimbAppPerformance? = isInfra ? nil : ClimbAppPerformance(
                scenario: "app_chart",
                p50Ms: (score ?? 250) * 0.72,
                p95Ms: score ?? 250,
                samples: 30,
                phasesMs: ["decode": 14.0, "render": 28.0],
                memoryMb: 120.0,
                hitchesMsPerMin: 8.0,
                source: "unit_test",
                verified: false
            )
            return ClimbTrial(
                trial: i,
                author: i % 2 == 0 ? "neon" : "astra",
                score: score,
                before: before,
                after: currentBest,
                gain: isKept ? (before - currentBest) : 0,
                elapsedS: 12.0,
                outcome: isInfra ? .infra : (isKept ? .kept : .noise),
                hypothesis: "Trial #\(i) optimization",
                changedFiles: 2,
                reviewer: isKept ? (i % 2 == 0 ? "astra" : "neon") : nil,
                appPerformance: perf
            )
        }
        let snapshot100 = ClimbSnapshot(
            objective: chartObjective,
            seq: 100,
            status: "COMPLETED",
            reason: "target",
            baseline: 700.0,
            best: currentBest,
            elapsedS: 1200.0,
            verified: false,
            holdout: nil,
            trials: trials100,
            agents: [],
            appPerformance: trials100.last?.appPerformance
        )

        for cycle in 1...20 {
            let (series, buildMs) = monitor.measure("Chart100Build") {
                HillClimbPresentation.buildChartSeries(for: snapshot100)
            }
            let (selectedTrial, selectMs) = monitor.measure("Chart100Select") {
                HillClimbPresentation.nearestTrial(in: series, to: Double((cycle * 5) % 100 + 1), byTime: false)
            }
            XCTAssertEqual(series.trialPoints.count, 100)
            XCTAssertTrue(series.hasMissingMetrics)
            XCTAssertNotNil(selectedTrial)
            monitor.record(
                PerformanceSample(totalMs: buildMs + selectMs, phasesMs: ["decode": buildMs, "render": selectMs]),
                for: .appChart
            )
        }
        let chartSummary = try XCTUnwrap(monitor.summarize(scenario: .appChart, source: "unit_test", verified: false))
        XCTAssertEqual(chartSummary.samples, 20)
        XCTAssertLessThan(chartSummary.p95Ms, 350.0)
    }

    func testPhysicalReleaseOfflineExportStrictSeparationAndNestraAppPerfCompatibility() throws {
        let physicalReleaseEnv = PerformanceRuntimeEnvironment(
            source: .physicalDevice,
            buildConfig: .release,
            device: "iPhone17,1",
            osVersion: "iOS 19.2",
            isSyntheticSession: false
        )
        let simulatorEnv = PerformanceRuntimeEnvironment(
            source: .simulator,
            buildConfig: .debug,
            device: "iOS Simulator (arm64)",
            osVersion: "iOS Simulator 19.2",
            isSyntheticSession: false
        )
        let debugPhysicalEnv = PerformanceRuntimeEnvironment(
            source: .physicalDevice,
            buildConfig: .debug,
            device: "iPhone17,1",
            osVersion: "iOS 19.2",
            isSyntheticSession: false
        )
        let syntheticEnv = PerformanceRuntimeEnvironment(
            source: .physicalDevice,
            buildConfig: .release,
            device: "iPhone17,1",
            osVersion: "iOS 19.2",
            isSyntheticSession: true
        )

        XCTAssertTrue(physicalReleaseEnv.isPhysicalRelease)
        XCTAssertFalse(simulatorEnv.isPhysicalRelease)
        XCTAssertFalse(debugPhysicalEnv.isPhysicalRelease)
        XCTAssertFalse(syntheticEnv.isPhysicalRelease)
        XCTAssertEqual(syntheticEnv.source, .synthetic)
        // Host SwiftPM runner is never physical Release by default.
        XCTAssertFalse(PerformanceRuntimeEnvironment.current().isPhysicalRelease)

        let monitor = AppPerformanceMonitor(runtimeEnvironment: simulatorEnv)
        monitor.recordObservation(
            PerformanceSample(totalMs: 210.0, phasesMs: ["network": 20, "render": 190], memoryMb: 140.0),
            for: .appChat
        )
        monitor.recordObservation(
            PerformanceSample(totalMs: 205.0, phasesMs: ["network": 18, "render": 187], memoryMb: 138.0),
            for: .appChat,
            environment: debugPhysicalEnv
        )
        monitor.recordObservation(
            PerformanceSample(totalMs: 199.0, phasesMs: ["network": 19, "render": 180], memoryMb: 135.0),
            for: .appChat,
            environment: syntheticEnv
        )
        // Simulator, Debug, and synthetic records MUST NEVER enter physicalReleaseObservations!
        XCTAssertTrue(monitor.physicalReleaseObservations().isEmpty)
        XCTAssertEqual(monitor.nonPhysicalObservations().count, 3)

        // Fail-closed export checks for non-physical, Debug, synthetic, empty, and contaminated observations.
        XCTAssertThrowsError(try AppPerformanceOfflineExporter.buildPhysicalReleaseJSONL(
            observations: monitor.nonPhysicalObservations(),
            environment: simulatorEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout
        )) { error in
            XCTAssertEqual(error as? PhysicalPerfExportError, .nonPhysicalEnvironment(source: .simulator))
        }
        XCTAssertThrowsError(try AppPerformanceOfflineExporter.buildPhysicalReleaseJSONL(
            observations: monitor.nonPhysicalObservations(),
            environment: debugPhysicalEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout
        )) { error in
            XCTAssertEqual(error as? PhysicalPerfExportError, .nonReleaseBuild(buildConfig: .debug))
        }
        XCTAssertThrowsError(try AppPerformanceOfflineExporter.buildPhysicalReleaseJSONL(
            observations: monitor.nonPhysicalObservations(),
            environment: syntheticEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout
        )) { error in
            XCTAssertEqual(error as? PhysicalPerfExportError, .syntheticSessionBlocked)
        }
        XCTAssertThrowsError(try AppPerformanceOfflineExporter.buildPhysicalReleaseJSONL(
            observations: monitor.nonPhysicalObservations(),
            environment: physicalReleaseEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout
        )) { error in
            XCTAssertEqual(error as? PhysicalPerfExportError, .contaminatedObservationDetected)
        }

        // Record genuine physical Release baseline & candidate observations and export offline JSONL.
        let exportDir = FileManager.default.temporaryDirectory.appendingPathComponent("nestra-perf-export-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: exportDir) }

        let baseMonitor = AppPerformanceMonitor(runtimeEnvironment: physicalReleaseEnv)
        let candMonitor = AppPerformanceMonitor(runtimeEnvironment: physicalReleaseEnv)
        for idx in 1...4 {
            baseMonitor.recordObservation(
                PerformanceSample(
                    totalMs: 490.0 + Double(idx),
                    phasesMs: ["network": 20.0, "host": 180.0, "decode": 140.0, "render": 150.0],
                    memoryMb: 230.0,
                    hitchesMsPerMin: 44.0,
                    energy: 14.0
                ),
                for: .appChat
            )
            candMonitor.recordObservation(
                PerformanceSample(
                    totalMs: 185.0 + Double(idx),
                    phasesMs: ["network": 19.0, "host": 55.0, "decode": 50.0, "render": 61.0],
                    memoryMb: 145.0,
                    hitchesMsPerMin: 12.0,
                    energy: 13.5
                ),
                for: .appChat
            )
        }

        let baseArtifact = try AppPerformanceOfflineExporter.exportPhysicalReleaseJSONL(
            observations: baseMonitor.physicalReleaseObservations(),
            environment: physicalReleaseEnv,
            variant: .baseline,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout,
            networkProfile: "LAN",
            directory: exportDir
        )
        let candArtifact = try AppPerformanceOfflineExporter.exportPhysicalReleaseJSONL(
            observations: candMonitor.physicalReleaseObservations(),
            environment: physicalReleaseEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            datasetSplit: .holdout,
            networkProfile: "LAN",
            directory: exportDir
        )
        func batch(_ variant: PerformanceVariant, _ order: PerformancePairOrder, start: Int,
                   network: String = "LAN") throws -> String {
            try AppPerformanceOfflineExporter.buildPhysicalReleaseJSONL(
                observations: (variant == .baseline ? baseMonitor : candMonitor).physicalReleaseObservations(),
                environment: physicalReleaseEnv, variant: variant, order: order,
                datasetId: "chat-10k-v1", datasetSplit: .holdout, networkProfile: network, firstPair: start
            ).content
        }
        XCTAssertThrowsError(try batch(.baseline, .ab, start: 1, network: " "))
        XCTAssertThrowsError(try batch(.baseline, .ab, start: 0))
        var combined = baseArtifact.jsonlContent + candArtifact.jsonlContent
        for start in stride(from: 1, through: 49, by: 4) {
            for order in [PerformancePairOrder.ab, .ba] where !(start == 1 && order == .ab) {
                for variant in [PerformanceVariant.baseline, .candidate] {
                    combined += try batch(variant, order, start: start)
                }
            }
        }
        XCTAssertTrue(baseArtifact.isPhysicalRelease)
        XCTAssertTrue(baseArtifact.fileName.hasPrefix("nestra-physical-release-perf-baseline-"))
        XCTAssertEqual(baseArtifact.observationCount, 4)
        XCTAssertEqual(candArtifact.observationCount, 4)

        // Diagnostic non-physical export stays strictly separated with simulator source and dev split.
        let diagArtifact = try AppPerformanceOfflineExporter.exportNonPhysicalDiagnosticJSONL(
            observations: monitor.nonPhysicalObservations(),
            environment: simulatorEnv,
            variant: .candidate,
            order: .ab,
            datasetId: "chat-10k-v1",
            directory: exportDir
        )
        XCTAssertFalse(diagArtifact.isPhysicalRelease)
        XCTAssertEqual(diagArtifact.source, .simulator)
        XCTAssertTrue(diagArtifact.fileName.hasPrefix("nestra-nonphysical-diagnostic-simulator-"))

        // Verify offline CLI compatibility directly against `skill/scripts/nestra_app_perf.py` when present in repo.
        let repoRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent() // NestraCoreTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // NestraCore
            .deletingLastPathComponent() // Packages
            .deletingLastPathComponent() // NestraMobile
            .deletingLastPathComponent() // apps
            .deletingLastPathComponent() // repo root
        let scriptURL = repoRoot.appendingPathComponent("skill/scripts/nestra_app_perf.py")
        if FileManager.default.isExecutableFile(atPath: "/usr/bin/python3"),
           FileManager.default.fileExists(atPath: scriptURL.path) {
            let combinedURL = exportDir.appendingPathComponent("combined_physical.jsonl")
            try Data(combined.utf8).write(to: combinedURL, options: .atomic)

            func runValidate(_ fileURL: URL) throws -> [String: Any] {
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
                proc.arguments = [scriptURL.path, "validate", "--input", fileURL.path]
                let pipe = Pipe()
                proc.standardOutput = pipe
                proc.standardError = pipe
                try proc.run()
                proc.waitUntilExit()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                XCTAssertEqual(proc.terminationStatus, 0, String(decoding: data, as: UTF8.self))
                return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            }

            let physVal = try runValidate(combinedURL)
            XCTAssertEqual(physVal["ok"] as? Bool, true)
            let physScenarios = try XCTUnwrap(physVal["scenarios"] as? [String: [String: Any]])
            let physChat = try XCTUnwrap(physScenarios["app_chat"])
            XCTAssertEqual(physChat["pairs"] as? Int, 104)
            XCTAssertEqual(physChat["source"] as? String, "physical_device")
            XCTAssertEqual(physChat["physical_status"] as? String, "pass")

            let diagVal = try runValidate(diagArtifact.fileURL)
            XCTAssertEqual(diagVal["ok"] as? Bool, true)
            let diagScenarios = try XCTUnwrap(diagVal["scenarios"] as? [String: [String: Any]])
            let diagChat = try XCTUnwrap(diagScenarios["app_chat"])
            XCTAssertEqual(diagChat["unpaired"] as? Int, 3)
            XCTAssertNotEqual(diagChat["physical_status"] as? String, "pass")

            let diagBaseArtifact = try AppPerformanceOfflineExporter.exportNonPhysicalDiagnosticJSONL(
                observations: monitor.nonPhysicalObservations(),
                environment: simulatorEnv,
                variant: .baseline,
                order: .ab,
                datasetId: "chat-10k-v1",
                directory: exportDir
            )
            let combinedDiagURL = exportDir.appendingPathComponent("combined_diagnostic.jsonl")
            try Data((diagBaseArtifact.jsonlContent + diagArtifact.jsonlContent).utf8)
                .write(to: combinedDiagURL, options: .atomic)
            let pairedDiagVal = try runValidate(combinedDiagURL)
            XCTAssertEqual(pairedDiagVal["ok"] as? Bool, true)
            let pairedDiagScenarios = try XCTUnwrap(pairedDiagVal["scenarios"] as? [String: [String: Any]])
            let pairedDiagChat = try XCTUnwrap(pairedDiagScenarios["app_chat"])
            XCTAssertEqual(pairedDiagChat["pairs"] as? Int, 3)
            XCTAssertEqual(pairedDiagChat["source"] as? String, "simulator")
            XCTAssertEqual(pairedDiagChat["physical_status"] as? String, "non_physical")
        }
    }
}
