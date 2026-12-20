import Darwin
import Foundation
import os

/// Standardized 0.27 application performance scenarios aligned with host hill-climbing profiles.
public enum AppPerformanceScenario: String, Codable, CaseIterable, Sendable {
    case appStart = "app_start"
    case appChat = "app_chat"
    case appChart = "app_chart"
    case appLatency = "app_latency"

    /// Absolute reference targets (ms, p95, lower is better) from docs/vision/hill-climbing-027-028.md.
    public var referenceTargetP95Ms: Double? {
        switch self {
        case .appStart: 1200
        case .appChat: 250
        case .appChart: 350
        case .appLatency: nil
        }
    }
}

/// Provenance source aligned with `skill/scripts/nestra_app_perf.py` (`PHYSICAL_SOURCES` / `NON_PHYSICAL_SOURCES`).
public enum PerformanceObservationSource: String, Codable, Hashable, Sendable {
    case physicalDevice = "physical_device"
    case simulator = "simulator"
    case synthetic = "synthetic"
}

/// Build configuration aligned with `skill/scripts/nestra_app_perf.py` (`build_config == "Release"`).
public enum PerformanceBuildConfig: String, Codable, Hashable, Sendable {
    case release = "Release"
    case debug = "Debug"
}

public enum PerformanceVariant: String, Codable, CaseIterable, Hashable, Sendable {
    case baseline
    case candidate
}

public enum PerformancePairOrder: String, Codable, CaseIterable, Hashable, Sendable {
    case ab = "AB"
    case ba = "BA"
    case unknown = "UNKNOWN"
}

public enum PerformanceDatasetSplit: String, Codable, CaseIterable, Hashable, Sendable {
    case holdout
    case separate
    case dev
}

/// Captures exact runtime provenance so simulator, Debug, and synthetic QA sessions are strictly
/// separated from physical Release iPhone evidence.
public struct PerformanceRuntimeEnvironment: Equatable, Hashable, Sendable {
    public let source: PerformanceObservationSource
    public let buildConfig: PerformanceBuildConfig
    public let device: String
    public let osVersion: String
    public let isSyntheticSession: Bool

    public init(
        source: PerformanceObservationSource,
        buildConfig: PerformanceBuildConfig,
        device: String,
        osVersion: String,
        isSyntheticSession: Bool
    ) {
        self.source = isSyntheticSession ? .synthetic : source
        self.buildConfig = buildConfig
        self.device = device.trimmingCharacters(in: .whitespacesAndNewlines)
        self.osVersion = osVersion.trimmingCharacters(in: .whitespacesAndNewlines)
        self.isSyntheticSession = isSyntheticSession
    }

    public var isPhysicalRelease: Bool {
        source == .physicalDevice && buildConfig == .release && !isSyntheticSession
    }

    public static func current(isSyntheticSession: Bool = false) -> PerformanceRuntimeEnvironment {
        #if os(iOS) && !targetEnvironment(simulator)
        let resolvedSource: PerformanceObservationSource = isSyntheticSession ? .synthetic : .physicalDevice
        let osPrefix = "iOS"
        #elseif targetEnvironment(simulator)
        let resolvedSource: PerformanceObservationSource = isSyntheticSession ? .synthetic : .simulator
        let osPrefix = "iOS Simulator"
        #else
        let resolvedSource: PerformanceObservationSource = .synthetic
        let osPrefix = "macOS"
        #endif

        #if DEBUG
        let resolvedBuild: PerformanceBuildConfig = .debug
        #else
        let resolvedBuild: PerformanceBuildConfig = .release
        #endif

        let machine = Self.hardwareModelIdentifier()
        #if targetEnvironment(simulator)
        let deviceLabel = machine.isEmpty ? "iOS Simulator" : "iOS Simulator (\(machine))"
        #else
        let deviceLabel = machine.isEmpty ? "Unknown" : machine
        #endif

        let ver = ProcessInfo.processInfo.operatingSystemVersion
        let osLabel = "\(osPrefix) \(ver.majorVersion).\(ver.minorVersion).\(ver.patchVersion)"

        return PerformanceRuntimeEnvironment(
            source: resolvedSource,
            buildConfig: resolvedBuild,
            device: deviceLabel,
            osVersion: osLabel,
            isSyntheticSession: isSyntheticSession
        )
    }

    private static func hardwareModelIdentifier() -> String {
        var systemInfo = utsname()
        uname(&systemInfo)
        return withUnsafePointer(to: &systemInfo.machine) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: Int(_SYS_NAMELEN)) { cString in
                String(cString: cString)
            }
        }
    }
}

/// Captures monotonic phase timings for one sample of an app performance scenario.
public struct PerformanceSample: Equatable, Sendable {
    public let totalMs: Double
    public let phasesMs: [String: Double]
    public let memoryMb: Double?
    public let hitchesMsPerMin: Double?
    public let energy: Double?

    public init(
        totalMs: Double,
        phasesMs: [String: Double] = [:],
        memoryMb: Double? = nil,
        hitchesMsPerMin: Double? = nil,
        energy: Double? = nil
    ) {
        self.totalMs = max(0, totalMs.isFinite ? totalMs : 0)
        var cleanPhases: [String: Double] = [:]
        cleanPhases.reserveCapacity(phasesMs.count)
        for (key, value) in phasesMs where value.isFinite && value >= 0 {
            let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                cleanPhases[trimmed] = value
            }
        }
        self.phasesMs = cleanPhases
        self.memoryMb = memoryMb.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.hitchesMsPerMin = hitchesMsPerMin.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        self.energy = energy.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
    }
}

/// One captured in-app measurement tagged with immutable provenance.
public struct RecordedPerformanceObservation: Equatable, Sendable, Identifiable {
    public let id: UUID
    public let scenario: String
    public let sample: PerformanceSample
    public let environment: PerformanceRuntimeEnvironment
    public let functionalOk: Bool
    public let timedOut: Bool
    public let skeletonOnly: Bool
    public let error: String?
    public let recordedAt: Date

    public init(
        id: UUID = UUID(),
        scenario: String,
        sample: PerformanceSample,
        environment: PerformanceRuntimeEnvironment,
        functionalOk: Bool = true,
        timedOut: Bool = false,
        skeletonOnly: Bool = false,
        error: String? = nil,
        recordedAt: Date = Date()
    ) {
        self.id = id
        self.scenario = scenario.trimmingCharacters(in: .whitespacesAndNewlines)
        self.sample = sample
        self.environment = environment
        let cleanError = error?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.error = cleanError?.isEmpty == false ? cleanError : nil
        self.timedOut = timedOut
        self.skeletonOnly = skeletonOnly
        self.functionalOk = functionalOk && !timedOut && !skeletonOnly && self.error == nil
        self.recordedAt = recordedAt
    }
}

/// Wire record strictly compatible with `skill/scripts/nestra_app_perf.py` (`load_paired_records` Format 2 JSONL).
public struct NestraAppPerfJSONLRecord: Codable, Equatable, Sendable {
    public let pairId: String
    public let scenario: String
    public let variant: PerformanceVariant
    public let order: PerformancePairOrder
    public let source: PerformanceObservationSource
    public let device: String
    public let osVersion: String
    public let buildConfig: PerformanceBuildConfig
    public let networkProfile: String?
    public let datasetId: String
    public let datasetSplit: PerformanceDatasetSplit
    public let durationMs: Double
    public let phasesMs: [String: Double]
    public let memoryMb: Double?
    public let hitchesMsPerMin: Double?
    public let energy: Double?
    public let functionalOk: Bool
    public let timedOut: Bool
    public let skeletonOnly: Bool
    public let error: String?
    public let recordedAt: String

    enum CodingKeys: String, CodingKey {
        case pairId = "pair_id"
        case scenario, variant, order, source, device
        case osVersion = "os_version"
        case buildConfig = "build_config"
        case networkProfile = "network_profile"
        case datasetId = "dataset_id"
        case datasetSplit = "dataset_split"
        case durationMs = "duration_ms"
        case phasesMs = "phases_ms"
        case memoryMb = "memory_mb"
        case hitchesMsPerMin = "hitches_ms_per_min"
        case energy
        case functionalOk = "functional_ok"
        case timedOut = "timed_out"
        case skeletonOnly = "skeleton_only"
        case error
        case recordedAt = "recorded_at"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(pairId, forKey: .pairId)
        try c.encode(scenario, forKey: .scenario)
        try c.encode(variant, forKey: .variant)
        try c.encode(order, forKey: .order)
        try c.encode(source, forKey: .source)
        try c.encode(device, forKey: .device)
        try c.encode(osVersion, forKey: .osVersion)
        try c.encode(buildConfig, forKey: .buildConfig)
        if let networkProfile { try c.encode(networkProfile, forKey: .networkProfile) } else { try c.encodeNil(forKey: .networkProfile) }
        try c.encode(datasetId, forKey: .datasetId)
        try c.encode(datasetSplit, forKey: .datasetSplit)
        try c.encode(durationMs, forKey: .durationMs)
        try c.encode(phasesMs, forKey: .phasesMs)
        if let memoryMb { try c.encode(memoryMb, forKey: .memoryMb) } else { try c.encodeNil(forKey: .memoryMb) }
        if let hitchesMsPerMin { try c.encode(hitchesMsPerMin, forKey: .hitchesMsPerMin) } else { try c.encodeNil(forKey: .hitchesMsPerMin) }
        if let energy { try c.encode(energy, forKey: .energy) } else { try c.encodeNil(forKey: .energy) }
        try c.encode(functionalOk, forKey: .functionalOk)
        try c.encode(timedOut, forKey: .timedOut)
        try c.encode(skeletonOnly, forKey: .skeletonOnly)
        if let error { try c.encode(error, forKey: .error) } else { try c.encodeNil(forKey: .error) }
        try c.encode(recordedAt, forKey: .recordedAt)
    }
}

public enum PhysicalPerfExportError: Error, LocalizedError, Equatable, Sendable {
    case syntheticSessionBlocked
    case nonPhysicalEnvironment(source: PerformanceObservationSource)
    case nonReleaseBuild(buildConfig: PerformanceBuildConfig)
    case noPhysicalObservations
    case noDiagnosticObservations
    case contaminatedObservationDetected
    case invalidPairMetadata
    case emptyDatasetId

    public var errorDescription: String? {
        switch self {
        case .syntheticSessionBlocked:
            return "Synthetic or QA sessions cannot export physical Release performance observations."
        case .nonPhysicalEnvironment(let source):
            return "Physical Release export requires a physical iPhone (current source: \(source.rawValue))."
        case .nonReleaseBuild(let cfg):
            return "Physical Release export requires a Release build (current build: \(cfg.rawValue))."
        case .noPhysicalObservations:
            return "No physical Release observations have been captured yet."
        case .noDiagnosticObservations:
            return "No non-physical diagnostic observations have been captured yet."
        case .contaminatedObservationDetected:
            return "Export blocked: non-physical, Debug, or synthetic data cannot be mixed into physical Release evidence."
        case .invalidPairMetadata:
            return "Enter a network profile and a positive first pair number."
        case .emptyDatasetId:
            return "Enter a dataset identifier before exporting observations."
        }
    }
}

public struct PhysicalPerfExportArtifact: Equatable, Sendable {
    public let fileURL: URL
    public let fileName: String
    public let observationCount: Int
    public let scenarios: [String]
    public let source: PerformanceObservationSource
    public let buildConfig: PerformanceBuildConfig
    public let isPhysicalRelease: Bool
    public let jsonlContent: String

    public var cliValidationCommand: String {
        "python3 skill/scripts/nestra_app_perf.py validate --input \(fileName)"
    }
}

/// Explicit offline JSONL exporter compatible with `skill/scripts/nestra_app_perf.py`.
/// Strictly separates physical Release device measurements from simulator, Debug, and synthetic data.
public enum AppPerformanceOfflineExporter {
    public static func buildPhysicalReleaseJSONL(
        observations: [RecordedPerformanceObservation],
        environment: PerformanceRuntimeEnvironment,
        variant: PerformanceVariant,
        order: PerformancePairOrder,
        datasetId: String,
        datasetSplit: PerformanceDatasetSplit,
        networkProfile: String? = nil,
        firstPair: Int = 1
    ) throws -> (content: String, scenarios: [String]) {
        if environment.isSyntheticSession {
            throw PhysicalPerfExportError.syntheticSessionBlocked
        }
        guard environment.source == .physicalDevice else {
            throw PhysicalPerfExportError.nonPhysicalEnvironment(source: environment.source)
        }
        guard environment.buildConfig == .release else {
            throw PhysicalPerfExportError.nonReleaseBuild(buildConfig: environment.buildConfig)
        }
        let cleanDataset = datasetId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanDataset.isEmpty else {
            throw PhysicalPerfExportError.emptyDatasetId
        }
        guard !observations.isEmpty else {
            throw PhysicalPerfExportError.noPhysicalObservations
        }
        // Fail closed if ANY observation in the physical bucket is not strictly physical Release.
        for obs in observations {
            guard obs.environment.isPhysicalRelease else {
                throw PhysicalPerfExportError.contaminatedObservationDetected
            }
        }
        guard networkProfile?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false,
              firstPair > 0, firstPair <= Int.max - observations.count else {
            throw PhysicalPerfExportError.invalidPairMetadata
        }
        return try encodeJSONL(
            observations: observations,
            variant: variant,
            order: order,
            datasetId: cleanDataset,
            datasetSplit: datasetSplit,
            networkProfile: networkProfile,
            firstPair: firstPair,
            forceNonPhysicalSource: nil
        )
    }

    public static func exportPhysicalReleaseJSONL(
        observations: [RecordedPerformanceObservation],
        environment: PerformanceRuntimeEnvironment,
        variant: PerformanceVariant,
        order: PerformancePairOrder,
        datasetId: String,
        datasetSplit: PerformanceDatasetSplit,
        networkProfile: String? = nil,
        firstPair: Int = 1,
        directory: URL = FileManager.default.temporaryDirectory
    ) throws -> PhysicalPerfExportArtifact {
        let (content, scenarios) = try buildPhysicalReleaseJSONL(
            observations: observations,
            environment: environment,
            variant: variant,
            order: order,
            datasetId: datasetId,
            datasetSplit: datasetSplit,
            networkProfile: networkProfile,
            firstPair: firstPair
        )
        let stamp = Self.filenameTimestamp(Date())
        let fileName = "nestra-physical-release-perf-\(variant.rawValue)-\(stamp).jsonl"
        let fileURL = try writeOfflineFile(content: content, fileName: fileName, directory: directory)
        return PhysicalPerfExportArtifact(
            fileURL: fileURL,
            fileName: fileName,
            observationCount: observations.count,
            scenarios: scenarios,
            source: .physicalDevice,
            buildConfig: .release,
            isPhysicalRelease: true,
            jsonlContent: content
        )
    }

    /// Exports strictly non-physical / Debug / simulator diagnostic observations to a separately named file
    /// that `nestra_app_perf.py` will always classify as non-physical (`verified = false`).
    public static func exportNonPhysicalDiagnosticJSONL(
        observations: [RecordedPerformanceObservation],
        environment: PerformanceRuntimeEnvironment,
        variant: PerformanceVariant,
        order: PerformancePairOrder,
        datasetId: String,
        networkProfile: String? = nil,
        directory: URL = FileManager.default.temporaryDirectory
    ) throws -> PhysicalPerfExportArtifact {
        let cleanDataset = datasetId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanDataset.isEmpty else {
            throw PhysicalPerfExportError.emptyDatasetId
        }
        guard !observations.isEmpty else {
            throw PhysicalPerfExportError.noDiagnosticObservations
        }
        let nonPhysicalSource: PerformanceObservationSource = environment.source == .simulator ? .simulator : .synthetic
        let (content, scenarios) = try encodeJSONL(
            observations: observations,
            variant: variant,
            order: order,
            datasetId: cleanDataset,
            datasetSplit: .dev,
            networkProfile: networkProfile,
            forceNonPhysicalSource: nonPhysicalSource
        )
        let stamp = Self.filenameTimestamp(Date())
        let fileName = "nestra-nonphysical-diagnostic-\(nonPhysicalSource.rawValue)-\(stamp).jsonl"
        let fileURL = try writeOfflineFile(content: content, fileName: fileName, directory: directory)
        return PhysicalPerfExportArtifact(
            fileURL: fileURL,
            fileName: fileName,
            observationCount: observations.count,
            scenarios: scenarios,
            source: nonPhysicalSource,
            buildConfig: environment.buildConfig,
            isPhysicalRelease: false,
            jsonlContent: content
        )
    }

    private static func encodeJSONL(
        observations: [RecordedPerformanceObservation],
        variant: PerformanceVariant,
        order: PerformancePairOrder,
        datasetId: String,
        datasetSplit: PerformanceDatasetSplit,
        networkProfile: String?,
        firstPair: Int = 1,
        forceNonPhysicalSource: PerformanceObservationSource?
    ) throws -> (content: String, scenarios: [String]) {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]

        let cleanNetwork = networkProfile?.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedNetwork = cleanNetwork?.isEmpty == false ? cleanNetwork : nil

        var pairCounters: [String: Int] = [:]
        var lines: [String] = []
        lines.reserveCapacity(observations.count)
        var scenarioSet = Set<String>()

        for obs in observations {
            let scenario = obs.scenario.isEmpty ? AppPerformanceScenario.appLatency.rawValue : obs.scenario
            scenarioSet.insert(scenario)
            let nextIndex = (pairCounters[scenario] ?? 0) + 1
            pairCounters[scenario] = nextIndex

            let roundedDuration = (obs.sample.totalMs * 1000.0).rounded() / 1000.0
            var roundedPhases: [String: Double] = [:]
            for (k, v) in obs.sample.phasesMs {
                roundedPhases[k] = (v * 1000.0).rounded() / 1000.0
            }
            let roundedMem = obs.sample.memoryMb.map { ($0 * 100.0).rounded() / 100.0 }
            let roundedHitches = obs.sample.hitchesMsPerMin.map { ($0 * 1000.0).rounded() / 1000.0 }
            let roundedEnergy = obs.sample.energy.map { ($0 * 1000.0).rounded() / 1000.0 }

            let record = NestraAppPerfJSONLRecord(
                pairId: "\(order.rawValue)-\(firstPair + nextIndex - 1)",
                scenario: scenario,
                variant: variant,
                order: order,
                source: forceNonPhysicalSource ?? obs.environment.source,
                device: obs.environment.device,
                osVersion: obs.environment.osVersion,
                buildConfig: obs.environment.buildConfig,
                networkProfile: resolvedNetwork,
                datasetId: datasetId,
                datasetSplit: datasetSplit,
                durationMs: roundedDuration,
                phasesMs: roundedPhases,
                memoryMb: roundedMem,
                hitchesMsPerMin: roundedHitches,
                energy: roundedEnergy,
                functionalOk: obs.functionalOk,
                timedOut: obs.timedOut,
                skeletonOnly: obs.skeletonOnly,
                error: obs.error,
                recordedAt: iso.string(from: obs.recordedAt)
            )
            let data = try encoder.encode(record)
            guard let line = String(data: data, encoding: .utf8) else { continue }
            lines.append(line)
        }
        return (lines.joined(separator: "\n") + "\n", scenarioSet.sorted())
    }

    private static func writeOfflineFile(content: String, fileName: String, directory: URL) throws -> URL {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent(fileName)
        try Data(content.utf8).write(to: url, options: [.atomic])
        return url
    }

    private static func filenameTimestamp(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "yyyyMMdd-HHmmss"
        return formatter.string(from: date)
    }
}

/// Lightweight, thread-safe instrumentation hooks (`os_signpost` + `ContinuousClock`) for
/// startup, chat rendering, and chart hot paths. Never fabricates physical-device verification
/// and keeps physical Release observations strictly separate from simulator/Debug/synthetic data.
public final class AppPerformanceMonitor: @unchecked Sendable {
    public static let shared = AppPerformanceMonitor()

    private struct Storage {
        var samplesByScenario: [String: [PerformanceSample]] = [:]
        var runtimeEnvironment: PerformanceRuntimeEnvironment
        var physicalReleaseObservations: [RecordedPerformanceObservation] = []
        var nonPhysicalObservations: [RecordedPerformanceObservation] = []
    }

    private let signposter: OSSignposter
    private let lock: OSAllocatedUnfairLock<Storage>
    private let maxSamplesPerScenario: Int
    private let maxStoredObservations: Int

    public init(
        subsystem: String = "dev.nestra.mobile",
        category: String = "Performance",
        maxSamplesPerScenario: Int = 200,
        maxStoredObservations: Int = 1000,
        runtimeEnvironment: PerformanceRuntimeEnvironment = .current()
    ) {
        self.signposter = OSSignposter(subsystem: subsystem, category: category)
        self.maxSamplesPerScenario = max(10, maxSamplesPerScenario)
        self.maxStoredObservations = max(50, maxStoredObservations)
        self.lock = OSAllocatedUnfairLock(initialState: Storage(runtimeEnvironment: runtimeEnvironment))
    }

    public var runtimeEnvironment: PerformanceRuntimeEnvironment {
        lock.withLock { $0.runtimeEnvironment }
    }

    public func configureRuntimeEnvironment(_ environment: PerformanceRuntimeEnvironment) {
        lock.withLock { storage in
            storage.runtimeEnvironment = environment
        }
    }

    /// Captures genuine current process physical memory footprint in MiB via Mach `task_vm_info`.
    public static func currentResidentMemoryMB() -> Double? {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let kr: kern_return_t = withUnsafeMutablePointer(to: &info) { ptr in
            ptr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { intPtr in
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), intPtr, &count)
            }
        }
        guard kr == KERN_SUCCESS else { return nil }
        let bytes = Double(info.phys_footprint)
        guard bytes.isFinite, bytes > 0 else { return nil }
        return bytes / (1024.0 * 1024.0)
    }

    /// Measure a synchronous work block, emitting an `os_signpost` interval and returning elapsed milliseconds.
    @discardableResult
    public func measure<T>(
        _ name: StaticString,
        _ work: () throws -> T
    ) rethrows -> (value: T, elapsedMs: Double) {
        let signpostID = signposter.makeSignpostID()
        let state = signposter.beginInterval(name, id: signpostID)
        let start = ContinuousClock.now
        defer {
            signposter.endInterval(name, state)
        }
        let result = try work()
        let elapsed = start.duration(to: ContinuousClock.now)
        return (result, Self.milliseconds(from: elapsed))
    }

    /// Measure an async work block, emitting an `os_signpost` interval and returning elapsed milliseconds.
    @discardableResult
    public func measureAsync<T: Sendable>(
        _ name: StaticString,
        isolation: isolated (any Actor)? = #isolation,
        _ work: () async throws -> T
    ) async rethrows -> (value: T, elapsedMs: Double) {
        let signpostID = signposter.makeSignpostID()
        let state = signposter.beginInterval(name, id: signpostID)
        let start = ContinuousClock.now
        defer {
            signposter.endInterval(name, state)
        }
        let result = try await work()
        let elapsed = start.duration(to: ContinuousClock.now)
        return (result, Self.milliseconds(from: elapsed))
    }

    public func record(_ sample: PerformanceSample, for scenario: AppPerformanceScenario) {
        record(sample, scenarioKey: scenario.rawValue)
    }

    public func record(_ sample: PerformanceSample, scenarioKey: String) {
        recordObservation(sample, scenarioKey: scenarioKey)
    }

    public func recordObservation(
        _ sample: PerformanceSample,
        for scenario: AppPerformanceScenario,
        environment: PerformanceRuntimeEnvironment? = nil,
        functionalOk: Bool = true,
        timedOut: Bool = false,
        skeletonOnly: Bool = false,
        error: String? = nil,
        recordedAt: Date = Date()
    ) {
        recordObservation(
            sample,
            scenarioKey: scenario.rawValue,
            environment: environment,
            functionalOk: functionalOk,
            timedOut: timedOut,
            skeletonOnly: skeletonOnly,
            error: error,
            recordedAt: recordedAt
        )
    }

    public func recordObservation(
        _ sample: PerformanceSample,
        scenarioKey: String,
        environment: PerformanceRuntimeEnvironment? = nil,
        functionalOk: Bool = true,
        timedOut: Bool = false,
        skeletonOnly: Bool = false,
        error: String? = nil,
        recordedAt: Date = Date()
    ) {
        let key = scenarioKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { return }
        let enrichedSample: PerformanceSample
        if sample.memoryMb == nil, let mem = Self.currentResidentMemoryMB() {
            enrichedSample = PerformanceSample(
                totalMs: sample.totalMs,
                phasesMs: sample.phasesMs,
                memoryMb: mem,
                hitchesMsPerMin: sample.hitchesMsPerMin,
                energy: sample.energy
            )
        } else {
            enrichedSample = sample
        }
        lock.withLock { storage in
            var list = storage.samplesByScenario[key] ?? []
            list.append(sample)
            if list.count > maxSamplesPerScenario {
                list.removeFirst(list.count - maxSamplesPerScenario)
            }
            storage.samplesByScenario[key] = list

            let env = environment ?? storage.runtimeEnvironment
            let obs = RecordedPerformanceObservation(
                scenario: key,
                sample: enrichedSample,
                environment: env,
                functionalOk: functionalOk,
                timedOut: timedOut,
                skeletonOnly: skeletonOnly,
                error: error,
                recordedAt: recordedAt
            )
            if env.isPhysicalRelease {
                storage.physicalReleaseObservations.append(obs)
                if storage.physicalReleaseObservations.count > maxStoredObservations {
                    storage.physicalReleaseObservations.removeFirst(
                        storage.physicalReleaseObservations.count - maxStoredObservations
                    )
                }
            } else {
                storage.nonPhysicalObservations.append(obs)
                if storage.nonPhysicalObservations.count > maxStoredObservations {
                    storage.nonPhysicalObservations.removeFirst(
                        storage.nonPhysicalObservations.count - maxStoredObservations
                    )
                }
            }
        }
    }

    public func samples(for scenario: AppPerformanceScenario) -> [PerformanceSample] {
        samples(scenarioKey: scenario.rawValue)
    }

    public func samples(scenarioKey: String) -> [PerformanceSample] {
        lock.withLock { $0.samplesByScenario[scenarioKey] ?? [] }
    }

    public func physicalReleaseObservations(for scenario: AppPerformanceScenario? = nil) -> [RecordedPerformanceObservation] {
        lock.withLock { storage in
            guard let scenario else { return storage.physicalReleaseObservations }
            return storage.physicalReleaseObservations.filter { $0.scenario == scenario.rawValue }
        }
    }

    public func nonPhysicalObservations(for scenario: AppPerformanceScenario? = nil) -> [RecordedPerformanceObservation] {
        lock.withLock { storage in
            guard let scenario else { return storage.nonPhysicalObservations }
            return storage.nonPhysicalObservations.filter { $0.scenario == scenario.rawValue }
        }
    }

    public func reset(scenario: AppPerformanceScenario? = nil) {
        lock.withLock { storage in
            if let scenario {
                storage.samplesByScenario.removeValue(forKey: scenario.rawValue)
                storage.physicalReleaseObservations.removeAll { $0.scenario == scenario.rawValue }
                storage.nonPhysicalObservations.removeAll { $0.scenario == scenario.rawValue }
            } else {
                storage.samplesByScenario.removeAll()
                storage.physicalReleaseObservations.removeAll()
                storage.nonPhysicalObservations.removeAll()
            }
        }
    }

    /// Aggregate recorded samples into a wire-compatible `ClimbAppPerformance` summary.
    /// `verified` is always `false` unless explicitly confirmed from physical-device evidence.
    public func summarize(
        scenario: AppPerformanceScenario,
        source: String,
        verified: Bool = false
    ) -> ClimbAppPerformance? {
        Self.summarize(
            scenario: scenario.rawValue,
            samples: samples(for: scenario),
            source: source,
            verified: verified
        )
    }

    public static func summarize(
        scenario: String,
        samples: [PerformanceSample],
        source: String,
        verified: Bool = false
    ) -> ClimbAppPerformance? {
        guard !samples.isEmpty else { return nil }
        let totals = samples.map(\.totalMs).sorted()
        let p50 = percentile(0.50, sortedValues: totals)
        let p95 = percentile(0.95, sortedValues: totals)

        var phaseBuckets: [String: [Double]] = [:]
        for sample in samples {
            for (phase, value) in sample.phasesMs {
                phaseBuckets[phase, default: []].append(value)
            }
        }
        var medianPhases: [String: Double] = [:]
        medianPhases.reserveCapacity(phaseBuckets.count)
        for (phase, values) in phaseBuckets {
            medianPhases[phase] = percentile(0.50, sortedValues: values.sorted())
        }

        let memoryValues = samples.compactMap(\.memoryMb)
        let peakMemory = memoryValues.max()
        let hitchValues = samples.compactMap(\.hitchesMsPerMin).sorted()
        let p95Hitches = hitchValues.isEmpty ? nil : percentile(0.95, sortedValues: hitchValues)
        let energyValues = samples.compactMap(\.energy).sorted()
        let p50Energy = energyValues.isEmpty ? nil : percentile(0.50, sortedValues: energyValues)

        return ClimbAppPerformance(
            scenario: scenario,
            p50Ms: p50,
            p95Ms: p95,
            samples: samples.count,
            phasesMs: medianPhases,
            memoryMb: peakMemory,
            hitchesMsPerMin: p95Hitches,
            energy: p50Energy,
            source: source,
            verified: verified
        )
    }

    /// Linear-interpolated nearest-rank percentile on a non-empty sorted ascending slice.
    public static func percentile(_ p: Double, sortedValues: [Double]) -> Double {
        guard !sortedValues.isEmpty else { return 0 }
        if sortedValues.count == 1 { return sortedValues[0] }
        let clamped = min(1.0, max(0.0, p))
        let rank = clamped * Double(sortedValues.count - 1)
        let lower = Int(rank.rounded(.down))
        let upper = min(sortedValues.count - 1, lower + 1)
        let weight = rank - Double(lower)
        return sortedValues[lower] + (sortedValues[upper] - sortedValues[lower]) * weight
    }

    public static func milliseconds(from duration: Duration) -> Double {
        let components = duration.components
        return Double(components.seconds) * 1000.0 + Double(components.attoseconds) / 1e15
    }
}

/// Pure O(1) tail-window slice helper for long chat transcripts (e.g., 10,000+ messages).
/// Keeps the latest page immediately scrollable without dropping message history or breaking VoiceOver.
public struct ChatMessageWindow: Equatable, Sendable {
    public static let defaultPageSize = 80
    public static let pageIncrement = 80

    public let totalCount: Int
    public let visibleStartIndex: Int
    public let hiddenCount: Int

    public init(totalCount: Int, visibleLimit: Int) {
        let safeTotal = max(0, totalCount)
        let safeLimit = max(1, visibleLimit)
        self.totalCount = safeTotal
        if safeTotal <= safeLimit {
            self.visibleStartIndex = 0
            self.hiddenCount = 0
        } else {
            self.visibleStartIndex = safeTotal - safeLimit
            self.hiddenCount = safeTotal - safeLimit
        }
    }

    public func slice<C: RandomAccessCollection>(_ messages: C) -> C.SubSequence where C.Index == Int {
        guard !messages.isEmpty else { return messages[messages.startIndex..<messages.startIndex] }
        let start = min(messages.endIndex, messages.startIndex + visibleStartIndex)
        return messages[start..<messages.endIndex]
    }

    public static func expandedLimit(current: Int, totalCount: Int, step: Int = pageIncrement) -> Int {
        min(max(0, totalCount), max(1, current) + max(1, step))
    }
}

/// Thread-safe bounded cache and plain-text fast path for inline Markdown rendering.
/// Eliminates redundant `AttributedString(markdown:)` parsing during scroll and keystroke updates.
public final class NestraMarkdownCache: @unchecked Sendable {
    public static let shared = NestraMarkdownCache()

    private final class Box: NSObject {
        let value: AttributedString
        init(_ value: AttributedString) { self.value = value }
    }

    private let cache: NSCache<NSString, Box>

    public init(countLimit: Int = 512, totalCostLimit: Int = 2 * 1024 * 1024) {
        let store = NSCache<NSString, Box>()
        store.countLimit = max(32, countLimit)
        store.totalCostLimit = max(64 * 1024, totalCostLimit)
        self.cache = store
    }

    /// Returns true only when `source` contains characters that can trigger inline Markdown syntax.
    public static func mayContainInlineMarkdown(_ source: String) -> Bool {
        for byte in source.utf8 {
            switch byte {
            case 0x2A, // *
                 0x5F, // _
                 0x60, // `
                 0x5B, // [
                 0x7E, // ~
                 0x5C, // \
                 0x3C: // <
                return true
            default:
                continue
            }
        }
        return false
    }

    public func attributedString(for source: String) -> AttributedString {
        guard !source.isEmpty else { return AttributedString() }
        if !Self.mayContainInlineMarkdown(source) {
            return AttributedString(source)
        }
        let key = source as NSString
        if let cached = cache.object(forKey: key) {
            return cached.value
        }
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        let resolved: AttributedString
        if var parsed = try? AttributedString(markdown: source, options: options),
           parsed.characters.contains(where: { !$0.isWhitespace }) {
            parsed.link = nil
            resolved = parsed
        } else {
            resolved = AttributedString(source)
        }
        cache.setObject(Box(resolved), forKey: key, cost: source.utf8.count)
        return resolved
    }

    public func removeAll() {
        cache.removeAllObjects()
    }
}
