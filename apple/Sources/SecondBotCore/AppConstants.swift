import Foundation

public enum AppConstants {
    public static let defaultServerURL = "https://oshyun.duckdns.org:58392"
    public static let urlScheme = "oshyun"
    public static let userAgentSuffix = "OshyunAppleApp/1.0"
    public static let defaultRoomID = "__core__"
    public static let appVersionName = "1.0.0"
    public static let appVersionCode = 1
}

public enum NotificationMode: String, CaseIterable, Codable, Sendable {
    case background
    case always
    case off

    public var displayName: String {
        switch self {
        case .background: return "백그라운드만"
        case .always: return "항상"
        case .off: return "끄기"
        }
    }

    public static func parse(_ raw: String?) -> NotificationMode {
        let normalized = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return NotificationMode(rawValue: normalized) ?? .background
    }
}

public enum NotificationPolicy {
    public static func shouldShowProgressNotification(
        mode: NotificationMode,
        isAppForeground: Bool,
        activeRoomID: String,
        targetRoomID: String
    ) -> Bool {
        switch mode {
        case .off:
            return false
        case .always:
            return true
        case .background:
            let cleanActive = activeRoomID.trimmingCharacters(in: .whitespacesAndNewlines)
            let cleanTarget = targetRoomID.trimmingCharacters(in: .whitespacesAndNewlines)
            let viewingSameRoom = isAppForeground && !cleanActive.isEmpty && cleanActive == cleanTarget
            return !viewingSameRoom
        }
    }
}
