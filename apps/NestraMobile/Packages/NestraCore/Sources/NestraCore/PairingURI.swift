import Foundation

public enum OriginGuard {
    private static let loopbackHosts: Set<String> = ["127.0.0.1", "localhost", "::1"]

    /// Normalize and validate an origin (`scheme://host[:port]`).
    /// Enforces HTTPS for all non-loopback origins; permits HTTP strictly for loopback dev/test.
    public static func normalize(_ raw: String, allowHTTPLoopback: Bool = true) throws -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              let host = components.host?.lowercased(),
              !host.isEmpty else {
            throw NestraError.invalidOrigin("Expected scheme://host[:port]")
        }
        if components.user != nil || components.password != nil {
            throw NestraError.invalidOrigin("Embedded credentials are forbidden")
        }
        if !(components.path.isEmpty || components.path == "/") || components.query != nil || components.fragment != nil {
            throw NestraError.invalidOrigin("Origin must not include path, query, or fragment")
        }

        let isLoopback = loopbackHosts.contains(host)
        if scheme == "https" {
            // Allowed for remote & tailnet hosts (and loopback HTTPS if explicitly used).
        } else if scheme == "http" {
            guard allowHTTPLoopback && isLoopback else {
                throw NestraError.invalidOrigin("HTTPS is required for non-loopback origins")
            }
        } else {
            throw NestraError.invalidOrigin("Unsupported scheme '\(scheme)'")
        }

        let defaultPort = (scheme == "https") ? 443 : 80
        let hostFormatted = host.contains(":") ? "[\(host)]" : host
        if let port = components.port {
            guard (1...65535).contains(port) else {
                throw NestraError.invalidOrigin("Invalid port \(port)")
            }
            if port == defaultPort {
                return "\(scheme)://\(hostFormatted)"
            }
            return "\(scheme)://\(hostFormatted):\(port)"
        }
        return "\(scheme)://\(hostFormatted)"
    }

    public static func matchesApprovedOrigin(_ url: URL, approvedOrigin: String) -> Bool {
        guard let approved = URLComponents(string: approvedOrigin),
              let target = URLComponents(url: url, resolvingAgainstBaseURL: true),
              let aScheme = approved.scheme?.lowercased(),
              let tScheme = target.scheme?.lowercased(),
              let aHost = approved.host?.lowercased(),
              let tHost = target.host?.lowercased() else {
            return false
        }
        let aPort = approved.port ?? (aScheme == "https" ? 443 : 80)
        let tPort = target.port ?? (tScheme == "https" ? 443 : 80)
        return aScheme == tScheme && aHost == tHost && aPort == tPort
    }
}

public enum PairingURIParser {
    private static let validScopes: Set<String> = ["read", "code_read", "chat", "decide", "admin"]

    public static func parse(_ raw: String, allowHTTPLoopback: Bool = true) throws -> PairingPayload {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let components = URLComponents(string: trimmed),
              components.scheme?.lowercased() == "nestra",
              components.host?.lowercased() == "pair",
              let items = components.queryItems else {
            throw NestraError.invalidPairingURI("Expected nestra://pair?v=1&...")
        }
        var map: [String: String] = [:]
        for item in items {
            if let value = item.value {
                map[item.name] = value
            }
        }
        guard map["v"] == "1" else {
            throw NestraError.invalidPairingURI("Unsupported pairing payload version '\(map["v"] ?? "missing")'")
        }
        guard let rawOrigin = map["origin"], !rawOrigin.isEmpty else {
            throw NestraError.invalidPairingURI("Missing origin")
        }
        let origin = try OriginGuard.normalize(rawOrigin, allowHTTPLoopback: allowHTTPLoopback)

        guard let nodeId = map["node"]?.trimmingCharacters(in: .whitespacesAndNewlines),
              !nodeId.isEmpty, nodeId.count <= 128 else {
            throw NestraError.invalidPairingURI("Missing or invalid node_id")
        }
        guard let code = map["code"]?.trimmingCharacters(in: .whitespacesAndNewlines),
              code.count >= 6, code.count <= 128 else {
            throw NestraError.invalidPairingURI("Missing or invalid pairing code")
        }
        let rawScopes = (map["scopes"] ?? "read")
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
            .filter { !$0.isEmpty }
        guard !rawScopes.isEmpty, rawScopes.allSatisfy({ validScopes.contains($0) }) else {
            throw NestraError.invalidPairingURI("Invalid scopes in pairing payload")
        }

        let expRaw = map["exp"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var expDate: Date?
        if !expRaw.isEmpty {
            let iso = ISO8601DateFormatter()
            iso.formatOptions = [.withInternetDateTime]
            if let parsed = iso.date(from: expRaw) {
                expDate = parsed
            } else {
                iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
                expDate = iso.date(from: expRaw)
            }
            if expDate == nil {
                throw NestraError.invalidPairingURI("Invalid expires_at timestamp")
            }
        }

        let payload = PairingPayload(
            version: 1,
            origin: origin,
            nodeId: nodeId,
            code: code,
            scopes: Array(Set(rawScopes)).sorted(),
            expiresAt: expDate,
            expiresAtRaw: expRaw,
            label: (map["label"] ?? "iPhone").trimmingCharacters(in: .whitespacesAndNewlines)
        )
        if payload.isExpired {
            throw NestraError.expiredPairingCode
        }
        return payload
    }
}
