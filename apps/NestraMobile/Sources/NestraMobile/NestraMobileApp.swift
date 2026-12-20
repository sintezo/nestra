import BackgroundTasks
import NestraCore
import os
import SwiftUI
import UIKit
import UserNotifications

/// Non-MainActor one-shot completion guard for BGAppRefreshTask.
/// Apple documents `BGTask.setTaskCompleted(success:)` as callable from any thread,
/// and `OSAllocatedUnfairLock` guarantees completion is reported at most once across
/// normal finish and expiration.
private final class OneShotBGTaskCompletion: @unchecked Sendable {
    private let task: BGAppRefreshTask
    private let completed = OSAllocatedUnfairLock(initialState: false)

    init(task: BGAppRefreshTask) {
        self.task = task
    }

    func complete(success: Bool) {
        let shouldComplete = completed.withLock { alreadyCompleted -> Bool in
            guard !alreadyCompleted else { return false }
            alreadyCompleted = true
            return true
        }
        if shouldComplete {
            task.setTaskCompleted(success: success)
        }
    }
}

/// Top-level nonisolated namespace for BGTaskScheduler registration and handling.
/// Must NOT live inside `@MainActor struct NestraMobileApp`: in Swift 6, closures
/// formed inside `@MainActor` functions (including `App.init()`) inherit `@MainActor`
/// runtime assertions and crash (`_dispatch_assert_queue_fail`) when iOS invokes the
/// background refresh launch or expiration handler on a private background queue.
private enum BackgroundRefreshManager {
    static let taskIdentifier = "dev.nestra.mobile.refresh"
    private static let registered = OSAllocatedUnfairLock(initialState: false)

    static func registerIfNeeded() {
        let shouldRegister = registered.withLock { didRegister -> Bool in
            guard !didRegister else { return false }
            didRegister = true
            return true
        }
        guard shouldRegister else { return }

        BGTaskScheduler.shared.register(forTaskWithIdentifier: taskIdentifier, using: nil) { task in
            handle(task)
        }
    }

    static func scheduleNext() {
        let req = BGAppRefreshTaskRequest(identifier: taskIdentifier)
        req.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }

    private static func handle(_ task: BGTask) {
        guard let refreshTask = task as? BGAppRefreshTask else {
            task.setTaskCompleted(success: false)
            return
        }
        scheduleNext()

        let completion = OneShotBGTaskCompletion(task: refreshTask)
        let bgTask = Task {
            let bgCoord = await MainActor.run { NestraCoordinator() }
            let alerts = await bgCoord.refreshAll()
            guard !Task.isCancelled else {
                completion.complete(success: false)
                return
            }
            await LocalNotificationBridge.postZeroContent(alerts)
            completion.complete(success: true)
        }

        refreshTask.expirationHandler = {
            bgTask.cancel()
            completion.complete(success: false)
        }
    }
}

struct NotificationRoute: Equatable, Sendable {
    let id = UUID()
    let nodeID: String?
    let runID: String?
    let event: String?
}

@MainActor
final class NestraAppDelegate: NSObject, UIApplicationDelegate, ObservableObject, UNUserNotificationCenterDelegate {
    enum Registration { case pending, denied, failed, ready }
    @Published private(set) var registration = Registration.pending
    @Published var route: NotificationRoute?
    private weak var coordinator: NestraCoordinator?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func enableNotifications(for coordinator: NestraCoordinator) async {
        self.coordinator = coordinator
        do {
            let allowed = try await UNUserNotificationCenter.current()
                .requestAuthorization(options: [.alert, .sound, .badge])
            guard allowed else {
                registration = .denied
                return
            }
            UIApplication.shared.registerForRemoteNotifications()
        } catch {
            registration = .failed
        }
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let token = deviceToken.map { String(format: "%02x", $0) }.joined()
        #if DEBUG
        let environment = "sandbox"
        #else
        let environment = "production"
        #endif
        registration = .ready
        Task { await coordinator?.registerPushToken(token, environment: environment) }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        registration = .failed
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { return }
        let info = response.notification.request.content.userInfo["nestra"] as? [String: Any]
        let target = NotificationRoute(nodeID: info?["node_id"] as? String,
                                       runID: info?["run_id"] as? String,
                                       event: info?["event"] as? String)
        await MainActor.run { self.route = target }
    }
}

@main
struct NestraMobileApp: App {
    private let launchStartedAt = ContinuousClock.now
    @UIApplicationDelegateAdaptor(NestraAppDelegate.self) private var appDelegate
    @State private var coordinator: NestraCoordinator
    private let preview: DemoPreviewState?
    @Environment(\.scenePhase) private var phase
    @State private var pendingDeepLinkPayload: PairingPayload?
    @State private var deepLinkError: String?
    @State private var didRecordColdStart = false

    #if DEBUG && targetEnvironment(simulator)
    private let qa = LiveQA(arguments: CommandLine.arguments)
    #endif

    init() {
        #if DEBUG && targetEnvironment(simulator)
        if qa != nil || CommandLine.arguments.contains("--qa-unpaired") {
            preview = nil
            // Synthetic biometric approval is compiled out of Release/device builds and restricted
            // to explicit loopback XCUITest journeys that opt in with `--qa-journey --qa-mock-biometrics`.
            let useSyntheticBiometrics = qa != nil
                && CommandLine.arguments.contains("--qa-journey")
                && CommandLine.arguments.contains("--qa-mock-biometrics")
            let gate: any BiometricAuthorizer = useSyntheticBiometrics
                ? MockBiometricGate(shouldApprove: true)
                : LocalAuthBiometricGate()
            _coordinator = State(initialValue: NestraCoordinator(
                tokenStore: InMemoryTokenStore(), metadataStore: LiveQA.EmptyStore(),
                biometricGate: gate,
                cache: OfflineSummaryCache(directory: FileManager.default.temporaryDirectory
                    .appendingPathComponent(UUID().uuidString))
            ))
            return
        }
        #endif
        let demo = DemoPreviewState(process: .processInfo)
        preview = demo
        _coordinator = State(initialValue: demo?.coordinator ?? NestraCoordinator())
        guard demo == nil else { return }

        BackgroundRefreshManager.registerIfNeeded()
    }

    var body: some Scene {
        WindowGroup {
            #if DEBUG && targetEnvironment(simulator)
            if let qa {
                LiveQARoot(qa: qa, coordinator: coordinator).environmentObject(appDelegate)
            } else if CommandLine.arguments.contains("--qa-unpaired") {
                RootTabView(coordinator: coordinator, pendingDeepLinkPayload: .constant(nil))
                    .environmentObject(appDelegate)
            } else {
                standardRoot
            }
            #else
            standardRoot
            #endif
        }
    }

    @ViewBuilder private var standardRoot: some View {
        if let preview {
            RootTabView(coordinator: coordinator, pendingDeepLinkPayload: .constant(nil), preview: preview)
                .environment(\.demoPreview, preview)
                .preferredColorScheme(preview.appearance)
                #if targetEnvironment(simulator)
                .task(id: phase) {
                    if phase == .active { await preview.signalReady() }
                }
                #endif
        } else {
            liveRoot
        }
    }

    private var liveRoot: some View {
        RootTabView(coordinator: coordinator, pendingDeepLinkPayload: $pendingDeepLinkPayload)
            .environmentObject(appDelegate)
            .task(id: coordinator.nodes.isEmpty) {
                guard !coordinator.nodes.isEmpty else { return }
                await appDelegate.enableNotifications(for: coordinator)
            }
            .onChange(of: phase) { _, phase in
                if phase == .active, !coordinator.nodes.isEmpty, appDelegate.registration != .pending {
                    Task { await appDelegate.enableNotifications(for: coordinator) }
                } else if phase == .background {
                    BackgroundRefreshManager.scheduleNext()
                }
            }
            .onOpenURL { url in
                // Deep links NEVER auto-redeem; always open explicit confirmation sheet!
                do {
                    pendingDeepLinkPayload = try PairingURIParser.parse(url.absoluteString)
                } catch {
                    deepLinkError = mobileMessage(error)
                }
            }
            .alert("Invalid Pairing Link", isPresented: Binding(
                get: { deepLinkError != nil },
                set: { if !$0 { deepLinkError = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(deepLinkError ?? "")
            }
            .task {
                if !didRecordColdStart {
                    didRecordColdStart = true
                    let elapsedMs = AppPerformanceMonitor.milliseconds(from: launchStartedAt.duration(to: ContinuousClock.now))
                    #if targetEnvironment(simulator)
                    let source = "simulator"
                    #else
                    let source = "device"
                    #endif
                    AppPerformanceMonitor.shared.record(
                        PerformanceSample(totalMs: elapsedMs, phasesMs: ["startup": elapsedMs]),
                        for: .appStart
                    )
                    _ = source
                }
                await Task.yield()
                BackgroundRefreshManager.scheduleNext()
            }
    }
}

#if DEBUG && targetEnvironment(simulator)
struct LiveQA {
    enum Screen: String { case command, chat, detail }

    struct EmptyStore: PairedNodeMetadataStore {
        func loadNodes() -> [PairedNodeConfig] { [] }
        func saveNodes(_ nodes: [PairedNodeConfig]) {}
    }

    let payload: PairingPayload
    let screen: Screen

    init?(arguments: [String]) {
        func value(_ flag: String) -> String? {
            guard let index = arguments.firstIndex(of: flag), index + 1 < arguments.count else { return nil }
            return arguments[index + 1]
        }
        guard let origin = value("--qa-live-origin"),
              let port = URLComponents(string: origin)?.port,
              origin == "http://127.0.0.1:\(port)",
              (try? OriginGuard.normalize(origin)) != nil,
              let code = value("--qa-live-code"), !code.isEmpty,
              let name = value("--qa-screen"), let screen = Screen(rawValue: name) else { return nil }
        self.screen = screen
        let scopes = arguments.contains("--qa-journey") ? ["read", "code_read", "chat", "decide"] : ["read", "chat"]
        payload = PairingPayload(origin: origin, nodeId: "", code: code, scopes: scopes,
                                 expiresAt: nil, expiresAtRaw: "", label: "Simulator")
    }
}

private struct LiveQARoot: View {
    let qa: LiveQA
    let coordinator: NestraCoordinator
    @State private var ready = false
    @State private var failed = false

    var body: some View {
        if ready {
            RootTabView(coordinator: coordinator, qaScreen: qa.screen)
        } else if failed {
            Text("Live QA could not sync with the local server.")
        } else {
            ProgressView("Syncing…").task {
                do {
                    // Pairing also refreshes the node's runs, inbox, projects and drafts.
                    let node = try await coordinator.confirmAndCompletePairing(payload: qa.payload, deviceLabel: "Simulator")
                    guard coordinator.nodeStatuses[node.id]?.online == true,
                          !coordinator.runs.isEmpty,
                          // Other journeys may have registered projects before the seeded garden.
                          let project = coordinator.projectsByNode[node.id]?.first(where: { $0.id == "garden" }),
                          try await !coordinator.refreshIdeas(for: node, projectId: project.id).isEmpty,
                          try await !coordinator.listChatThreads(on: node).isEmpty else {
                        failed = true
                        return
                    }
                    ready = true
                } catch {
                    failed = true
                }
            }
        }
    }
}
#endif
