import Foundation
import Security

public protocol SecretTokenStore: Sendable {
    func saveToken(_ token: String, for nodeId: String) throws
    func loadToken(for nodeId: String) throws -> String?
    func deleteToken(for nodeId: String) throws
}

/// Real Apple Keychain store using `kSecAttrAccessibleWhenUnlockedThisDeviceOnly`.
/// Never falls back to UserDefaults or plaintext files.
public final class KeychainTokenStore: SecretTokenStore, @unchecked Sendable {
    private let service: String

    public init(service: String = "dev.nestra.mobile.tokens") {
        self.service = service
    }

    public func saveToken(_ token: String, for nodeId: String) throws {
        guard let data = token.data(using: .utf8), !token.isEmpty else {
            throw NestraError.missingToken(nodeId)
        }
        let baseQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: nodeId,
        ]
        SecItemDelete(baseQuery as CFDictionary)
        var addQuery = baseQuery
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        let status = SecItemAdd(addQuery as CFDictionary, nil)
        guard status == errSecSuccess else {
            throw NestraError.networkFailure("Keychain save failed (OSStatus \(status))")
        }
    }

    public func loadToken(for nodeId: String) throws -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: nodeId,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound {
            return nil
        }
        guard status == errSecSuccess,
              let data = result as? Data,
              let token = String(data: data, encoding: .utf8) else {
            throw NestraError.networkFailure("Keychain read failed (OSStatus \(status))")
        }
        return token
    }

    public func deleteToken(for nodeId: String) throws {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: nodeId,
        ]
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw NestraError.networkFailure("Keychain delete failed (OSStatus \(status))")
        }
    }
}

/// Thread-safe in-memory token store strictly for automated tests.
public final class InMemoryTokenStore: SecretTokenStore, @unchecked Sendable {
    private let lock = NSLock()
    private var tokens: [String: String] = [:]

    public init() {}

    public func saveToken(_ token: String, for nodeId: String) throws {
        lock.lock()
        defer { lock.unlock() }
        tokens[nodeId] = token
    }

    public func loadToken(for nodeId: String) throws -> String? {
        lock.lock()
        defer { lock.unlock() }
        return tokens[nodeId]
    }

    public func deleteToken(for nodeId: String) throws {
        lock.lock()
        defer { lock.unlock() }
        tokens.removeValue(forKey: nodeId)
    }
}
