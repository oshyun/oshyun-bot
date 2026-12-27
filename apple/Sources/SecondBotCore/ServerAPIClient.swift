import Foundation

public struct ServerAPIClient: Sendable {
    private let session: URLSession

    public init(session: URLSession = .shared) {
        self.session = session
    }

    public func checkForUpdate(
        baseURL: String,
        currentVersionCode: Int = AppConstants.appVersionCode,
        currentVersionName: String = AppConstants.appVersionName
    ) async -> UpdateCheckResult {
        guard let url = ServerEndpoint.apiURL(baseURL: baseURL, path: "/api/app/version") else {
            return .failed
        }
        var request = URLRequest(url: url, timeoutInterval: 10)
        request.httpMethod = "GET"
        request.setValue(AppConstants.userAgentSuffix, forHTTPHeaderField: "User-Agent")
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, (200...299).contains(http.statusCode) else {
                return .failed
            }
            return UpdateChecker.evaluate(
                data: data,
                currentVersionCode: currentVersionCode,
                currentVersionName: currentVersionName
            )
        } catch {
            return .failed
        }
    }

    public func sendQuickReply(baseURL: String, roomID: String, text: String) async -> Bool {
        let cleanText = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanText.isEmpty else { return false }
        return await postJSON(
            baseURL: baseURL,
            path: "/api/chat/quick-reply",
            payload: ["roomId": roomID, "text": cleanText]
        )
    }

    public func cancelRoom(baseURL: String, roomID: String) async -> Bool {
        var payload: [String: Any] = [:]
        if !roomID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            payload["roomId"] = roomID
        }
        return await postJSON(baseURL: baseURL, path: "/api/chat/room/cancel", payload: payload)
    }

    private func postJSON(baseURL: String, path: String, payload: [String: Any]) async -> Bool {
        guard let url = ServerEndpoint.apiURL(baseURL: baseURL, path: path),
              let body = try? JSONSerialization.data(withJSONObject: payload, options: []) else {
            return false
        }
        var request = URLRequest(url: url, timeoutInterval: 15)
        request.httpMethod = "POST"
        request.httpBody = body
        request.setValue("application/json; charset=UTF-8", forHTTPHeaderField: "Content-Type")
        request.setValue(AppConstants.userAgentSuffix, forHTTPHeaderField: "User-Agent")
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, (200...299).contains(http.statusCode) else {
                return false
            }
            if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let ok = json["ok"] as? Bool {
                return ok
            }
            return true
        } catch {
            return false
        }
    }
}
