import Foundation

public enum ServerEndpoint {
    public static func normalizeBaseURL(_ raw: String) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        guard var components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              (scheme == "https" || scheme == "http"),
              let host = components.host,
              !host.isEmpty else {
            return nil
        }
        components.scheme = scheme
        components.query = nil
        components.fragment = nil
        var path = components.path
        while path.hasSuffix("/") {
            path.removeLast()
        }
        components.path = path
        return components.url?.absoluteString
    }

    public static func startURL(baseURL: String, roomID: String? = nil) -> URL? {
        guard let normalized = normalizeBaseURL(baseURL) else { return nil }
        let cleanRoom = (roomID ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if cleanRoom.isEmpty {
            return URL(string: "\(normalized)/")
        }
        var components = URLComponents(string: "\(normalized)/")
        components?.queryItems = [URLQueryItem(name: "room", value: cleanRoom)]
        return components?.url
    }

    public static func apiURL(baseURL: String, path: String) -> URL? {
        guard let normalized = normalizeBaseURL(baseURL) else { return nil }
        let cleanPath = path.hasPrefix("/") ? path : "/\(path)"
        return URL(string: "\(normalized)\(cleanPath)")
    }

    public static func isSameHost(url: URL, baseURL: String) -> Bool {
        guard let normalized = normalizeBaseURL(baseURL),
              let base = URL(string: normalized),
              let baseHost = base.host?.lowercased(),
              let targetHost = url.host?.lowercased() else {
            return false
        }
        return baseHost == targetHost
    }

    public static func isLoginPath(_ url: URL?) -> Bool {
        guard let path = url?.path else { return false }
        return path.hasPrefix("/login")
    }
}
