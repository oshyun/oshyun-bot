import Foundation

public enum DeepLink: Equatable, Sendable {
    case voice
    case room(String)
    case checkUpdate

    public static func parse(_ url: URL) -> DeepLink? {
        guard url.scheme?.lowercased() == AppConstants.urlScheme else {
            return nil
        }
        let host = url.host?.lowercased() ?? ""
        switch host {
        case "voice":
            return .voice
        case "update":
            return .checkUpdate
        case "room":
            let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
            if let roomID = components?.queryItems?.first(where: { $0.name == "id" || $0.name == "room" })?.value?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !roomID.isEmpty {
                return .room(roomID)
            }
            let pathID = url.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if !pathID.isEmpty {
                return .room(pathID)
            }
            return nil
        default:
            return nil
        }
    }
}
