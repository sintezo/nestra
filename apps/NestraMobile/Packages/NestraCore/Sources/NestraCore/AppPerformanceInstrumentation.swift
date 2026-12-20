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

/// Lightweight, thread-safe instrumentation hooks (`os_signpost` + `ContinuousClock`) for
/// startup, chat rendering, and chart hot paths. Never fabricates physical-device verification.
public final class AppPerformanceMonitor: @unchecked Sendable {
    public static let shared = AppPerformanceMonitor()

    private let signposter: OSSignposter
    private let lock = OSAllocatedUnfairLock(initialState: [String: [PerformanceSample]]())
    private let maxSamplesPerScenario: Int

    public init(subsystem: String = "dev.nestra.mobile", category: String = "Performance", maxSamplesPerScenario: Int = 200) {
        self.signposter = OSSignposter(subsystem: subsystem, category: category)
        self.maxSamplesPerScenario = max(10, maxSamplesPerScenario)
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
        let key = scenarioKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { return }
        lock.withLock { storage in
            var list = storage[key] ?? []
            list.append(sample)
            if list.count > maxSamplesPerScenario {
                list.removeFirst(list.count - maxSamplesPerScenario)
            }
            storage[key] = list
        }
    }

    public func samples(for scenario: AppPerformanceScenario) -> [PerformanceSample] {
        samples(scenarioKey: scenario.rawValue)
    }

    public func samples(scenarioKey: String) -> [PerformanceSample] {
        lock.withLock { $0[scenarioKey] ?? [] }
    }

    public func reset(scenario: AppPerformanceScenario? = nil) {
        lock.withLock { storage in
            if let scenario {
                storage.removeValue(forKey: scenario.rawValue)
            } else {
                storage.removeAll()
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
