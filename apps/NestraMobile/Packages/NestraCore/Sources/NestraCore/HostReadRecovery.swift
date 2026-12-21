import Foundation
import os

/// One per client. Share a host's pause across polling, streams and reconciliation reads.
/// Never enqueue a write for later delivery.
final class HostReadRecovery: Sendable {
    private struct State {
        var resume = ContinuousClock.now
        var generation = 0
    }

    private let state = OSAllocatedUnfairLock(initialState: State())
    var generation: Int { state.withLock { $0.generation } }

    static func retryDelay(_ header: String?, now: Date = Date()) -> Duration? {
        guard let value = header?.trimmingCharacters(in: .whitespaces), !value.isEmpty else { return nil }
        let seconds: Double
        if let delta = UInt64(value) {
            seconds = Double(delta)
        } else {
            let formatter = DateFormatter()
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.timeZone = TimeZone(secondsFromGMT: 0)
            formatter.dateFormat = "EEE, dd MMM yyyy HH:mm:ss 'GMT'"
            guard let date = formatter.date(from: value) else { return nil }
            seconds = date.timeIntervalSince(now)
        }
        // Keep even a malformed host clock from hanging a foreground refresh.
        return .seconds(min(10, max(0.3, seconds)))
    }

    @discardableResult
    func observe(_ response: HTTPURLResponse) -> Bool {
        guard response.statusCode == 503,
              let delay = Self.retryDelay(response.value(forHTTPHeaderField: "Retry-After")) else { return false }
        state.withLock {
            $0.resume = max($0.resume, .now + delay)
            $0.generation += 1
        }
        return true
    }

    func interrupted() {
        state.withLock { $0.generation += 1 }
    }

    func waitForRead() async throws {
        let resume = state.withLock { $0.resume }
        if resume > .now { try await Task.sleep(until: resume, clock: .continuous) }
        try Task.checkCancellation()
    }
}
