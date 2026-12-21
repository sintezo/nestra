import Foundation

/// Blocks HTTP redirects that change scheme, host, or port so Bearer tokens can NEVER leak to another origin.
public final class StrictRedirectDelegate: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let approvedOrigin: String
    private let lock = NSLock()
    private var blockedDestinations: [String] = []

    public init(approvedOrigin: String) {
        self.approvedOrigin = approvedOrigin
    }

    public func consumeBlockedDestination() -> String? {
        lock.lock()
        defer { lock.unlock() }
        return blockedDestinations.isEmpty ? nil : blockedDestinations.removeFirst()
    }

    public func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        // Even a same-origin 307/308 can replay an approval or a pairing code.
        guard task.originalRequest?.httpMethod == "GET", let dest = request.url, OriginGuard.matchesApprovedOrigin(dest, approvedOrigin: approvedOrigin) else {
            lock.lock()
            blockedDestinations.append(request.url?.absoluteString ?? "unknown")
            lock.unlock()
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }
}

public enum EphemeralSessionFactory {
    public static func makeSession(approvedOrigin: String, timeoutSeconds: TimeInterval = 20) -> (URLSession, StrictRedirectDelegate) {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.timeoutIntervalForRequest = timeoutSeconds
        config.timeoutIntervalForResource = max(timeoutSeconds, 300)
        let delegate = StrictRedirectDelegate(approvedOrigin: approvedOrigin)
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        return (session, delegate)
    }
}
