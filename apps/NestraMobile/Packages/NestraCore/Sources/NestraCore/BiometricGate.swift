import Foundation
import LocalAuthentication

public protocol BiometricAuthorizer: Sendable {
    func authorize(reason: String) async throws
}

/// Mandatory biometric gate (`deviceOwnerAuthenticationWithBiometrics`) before `decide` / `admin` actions.
/// Never silently downgrades to device passcode.
public final class LocalAuthBiometricGate: BiometricAuthorizer, @unchecked Sendable {
    public init() {}

    public func authorize(reason: String) async throws {
        let context = LAContext()
        context.localizedFallbackTitle = "" // Disable silent passcode fallback button
        var evalError: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &evalError) else {
            throw NestraError.biometricsUnavailable(
                evalError?.localizedDescription ?? "Face ID / Touch ID is not enrolled on this device."
            )
        }
        do {
            let ok = try await context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: reason)
            if !ok {
                throw NestraError.biometricsFailed("Authentication was not approved.")
            }
        } catch let err as NestraError {
            throw err
        } catch {
            throw NestraError.biometricsFailed(error.localizedDescription)
        }
    }
}

public final class MockBiometricGate: BiometricAuthorizer, @unchecked Sendable {
    private let lock = NSLock()
    private var shouldApprove: Bool
    public private(set) var callCount: Int = 0
    public private(set) var lastReason: String?

    public init(shouldApprove: Bool = true) {
        self.shouldApprove = shouldApprove
    }

    public func setApproved(_ approved: Bool) {
        lock.lock()
        defer { lock.unlock() }
        shouldApprove = approved
    }

    public func authorize(reason: String) async throws {
        let ok: Bool = lock.withLock {
            callCount += 1
            lastReason = reason
            return shouldApprove
        }
        if !ok {
            throw NestraError.biometricsFailed("Mock biometrics rejected")
        }
    }
}
