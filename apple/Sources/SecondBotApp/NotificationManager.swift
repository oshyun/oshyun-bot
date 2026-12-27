import Foundation
import UserNotifications

@MainActor
final class NotificationManager {
    private var supportsUserNotifications: Bool {
        Bundle.main.bundleURL.pathExtension == "app" && Bundle.main.bundleIdentifier != nil
    }

    func requestAuthorization() async -> Bool {
        guard supportsUserNotifications else { return false }
        return await withCheckedContinuation { continuation in
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, _ in
                continuation.resume(returning: granted)
            }
        }
    }

    func postLocalNotification(title: String, body: String, roomID: String) {
        guard supportsUserNotifications else { return }
        let content = UNMutableNotificationContent()
        content.title = title.isEmpty ? "Second Bot" : title
        content.body = body
        content.sound = .default
        if !roomID.isEmpty {
            content.userInfo = ["roomId": roomID]
        }
        let identifier = "oshyun-\(roomID.isEmpty ? UUID().uuidString : roomID)"
        let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request)
    }
}
