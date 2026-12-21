#if NESTRA_RELAUNCH_HELPER || (NESTRA_DIRECT && !NESTRA_SANDBOX)
import AppKit
import Security

// Sparkle 2.11's immediate-install callback uses NSWorkspace.openURL, which
// activates the new process. For unattended installs use install-on-quit and
// let this short-lived, unprivileged helper open only the expected replacement.
enum HiddenLaunch {
    static let argument = "--nestra-hidden-update"

    static func configuration() -> NSWorkspace.OpenConfiguration {
        let config = NSWorkspace.OpenConfiguration()
        config.activates = false
        config.hides = true
        config.promptsUserIfNeeded = false
        config.addsToRecentItems = false
        config.allowsRunningApplicationSubstitution = false
        config.arguments = [argument]
        return config
    }

    static func requirement() -> Data? {
        var code: SecCode?, original: SecStaticCode?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let code,
              SecCodeCopyStaticCode(code, [], &original) == errSecSuccess, let original else { return nil }
        return requirement(for: original)
    }

    static func requirement(for original: SecStaticCode) -> Data? {
        var requirement: SecRequirement?, data: CFData?
        guard SecCodeCopyDesignatedRequirement(original, [], &requirement) == errSecSuccess, let requirement,
              SecRequirementCopyData(requirement, [], &data) == errSecSuccess else { return nil }
        return data as Data?
    }

    static func matches(_ url: URL, identifier: String, build: String, requirement: Data) -> Bool {
        // Read the plist directly. Bundle(url:) caches the old installation.
        var code: SecStaticCode?, expected: SecRequirement?
        guard let data = try? Data(contentsOf: url.appendingPathComponent("Contents/Info.plist")),
              let info = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              info["CFBundleVersion"] as? String == build,
              info["CFBundleIdentifier"] as? String == identifier,
              SecRequirementCreateWithData(requirement as CFData, [], &expected) == errSecSuccess, let expected,
              SecStaticCodeCreateWithPath(url as CFURL, [], &code) == errSecSuccess, let code,
              SecStaticCodeCheckValidity(code, [], expected) == errSecSuccess else { return false }
        return true
    }

    #if !NESTRA_RELAUNCH_HELPER
    static func prepare(build: String) -> Bool {
        let bundle = Bundle.main
        guard let identifier = bundle.bundleIdentifier,
              let version = bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String,
              let current = Int(version), let next = Int(build), next > current,
              let requirement = requirement() else { return false }
        let helper = Process()
        helper.executableURL = bundle.bundleURL.appendingPathComponent("Contents/Helpers/HiddenLaunch")
        helper.arguments = [bundle.bundlePath, identifier, build, requirement.base64EncodedString(),
                            String(ProcessInfo.processInfo.processIdentifier)]
        helper.standardInput = FileHandle.nullDevice
        helper.standardOutput = FileHandle.nullDevice
        helper.standardError = FileHandle.nullDevice
        do { try helper.run(); return true } catch { return false }
    }
    #endif
}

#if NESTRA_RELAUNCH_HELPER
@main
struct RelaunchHelper {
    @MainActor static func main() async {
        let args = CommandLine.arguments
        guard args.count == 6, let oldPID = Int32(args[5]), let requirement = Data(base64Encoded: args[4]) else { return }
        let url = URL(fileURLWithPath: args[1], isDirectory: true)
        let deadline = ContinuousClock.now.advanced(by: .seconds(90))
        while ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(500))
            guard HiddenLaunch.matches(url, identifier: args[2], build: args[3], requirement: requirement) else { continue }
            // Never send an open event to an instance the user already started.
            let running = NSRunningApplication.runningApplications(withBundleIdentifier: args[2]).filter { !$0.isTerminated }
            guard running.allSatisfy({ $0.processIdentifier == oldPID }) else { return }
            if !running.isEmpty { continue }
            _ = try? await NSWorkspace.shared.openApplication(at: url, configuration: HiddenLaunch.configuration())
            return
        }
    }
}
#endif
#endif
