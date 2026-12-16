import BackgroundTasks
import NestraCore
import SwiftUI

@main
struct NestraMobileApp: App {
    @State private var coordinator = NestraCoordinator()
    @State private var pendingDeepLinkPayload: PairingPayload?
    @State private var deepLinkError: String?

    private static let refreshTaskId = "dev.nestra.mobile.refresh"

    init() {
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
            RootTabView(coordinator: coordinator, pendingDeepLinkPayload: $pendingDeepLinkPayload)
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
    }

    private static func scheduleNextBackgroundRefresh() {
        let req = BGAppRefreshTaskRequest(identifier: refreshTaskId)
        req.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(req)
    }
}
