import BackgroundTasks
import NestraCore
import SwiftUI
import UIKit
import UserNotifications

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
    @UIApplicationDelegateAdaptor(NestraAppDelegate.self) private var appDelegate
    @State private var coordinator: NestraCoordinator
    private let preview: DemoPreviewState?
    @Environment(\.scenePhase) private var phase
    @State private var pendingDeepLinkPayload: PairingPayload?
    @State private var deepLinkError: String?

    private static let refreshTaskId = "dev.nestra.mobile.refresh"

    init() {
        let demo = DemoPreviewState(process: .processInfo)
        preview = demo
        _coordinator = State(initialValue: demo?.coordinator ?? NestraCoordinator())
        guard demo == nil else { return }

        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.refreshTaskId, using: nil) { task in
            guard let refreshTask = task as? BGAppRefreshTask else {
                task.setTaskCompleted(success: false)
                return
            }
            let bgTask = Task {
                let bgCoord = await MainActor.run { NestraCoordinator() }
                let alerts = await bgCoord.refreshAll()
                await LocalNotificationBridge.postZeroContent(alerts)
                refreshTask.setTaskCompleted(success: true)
            }
            refreshTask.expirationHandler = {
                bgTask.cancel()
                refreshTask.setTaskCompleted(success: false)
            }
            Self.scheduleNextBackgroundRefresh()
        }
    }

    var body: some Scene {
        WindowGroup {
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
                }
            }
            .onOpenURL { url in
                // Deep links NEVER auto-redeem; always open explicit confirmation sheet!
                do {
                    pendingDeepLinkPayload = try PairingURIParser.parse(url.absoluteString)
                } catch {
                    deepLinkError = error.localizedDescription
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
            .onAppear {
                Self.scheduleNextBackgroundRefresh()
            }
    }

    private static func scheduleNextBackgroundRefresh() {
        let req = BGAppRefreshTaskRequest(identifier: refreshTaskId)
        req.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }
}
