import Foundation
import NestraCore
import UserNotifications

enum LocalNotificationBridge {
    static func requestPermissionIfNeeded() async {
        let center = UNUserNotificationCenter.current()
        _ = try? await center.requestAuthorization(options: [.alert, .sound, .badge])
    }

    /// Schedule strictly zero-content local notifications (`Nestra czeka na decyzję` + opaque ID).
    static func postZeroContent(_ payloads: [ZeroContentNotificationPayload]) async {
        guard !payloads.isEmpty else { return }
        let center = UNUserNotificationCenter.current()
        for item in payloads {
            let content = UNMutableNotificationContent()
            content.title = item.title
            content.body = item.body
            content.sound = .default
            content.userInfo = ["notification_id": item.opaqueNotificationId]
            let req = UNNotificationRequest(identifier: item.identifier, content: content, trigger: nil)
            try? await center.add(req)
        }
    }
}
