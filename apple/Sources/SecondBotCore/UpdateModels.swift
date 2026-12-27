import Foundation

public struct AppReleaseInfo: Equatable, Sendable {
    public let versionCode: Int
    public let versionName: String
    public let filename: String
    public let sha256: String
    public let fileSize: Int64
    public let changelog: String
    public let downloadURL: String

    public init(
        versionCode: Int,
        versionName: String,
        filename: String,
        sha256: String,
        fileSize: Int64,
        changelog: String,
        downloadURL: String
    ) {
        self.versionCode = versionCode
        self.versionName = versionName
        self.filename = filename
        self.sha256 = sha256
        self.fileSize = fileSize
        self.changelog = changelog
        self.downloadURL = downloadURL
    }
}

public enum UpdateCheckResult: Equatable, Sendable {
    case upToDate(currentVersion: String)
    case updateAvailable(AppReleaseInfo)
    case unavailable
    case failed
}

public enum UpdateChecker {
    public static func parseVersionResponse(_ data: Data) -> AppReleaseInfo? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              (object["ok"] as? Bool) == true,
              (object["available"] as? Bool) == true else {
            return nil
        }
        let code = (object["versionCode"] as? Int) ?? (object["versionCode"] as? NSNumber)?.intValue ?? 0
        let name = (object["versionName"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard code > 0, !name.isEmpty else {
            return nil
        }
        let filename = (object["filename"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let sha256 = (object["sha256"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let fileSize = (object["fileSize"] as? Int64) ?? (object["fileSize"] as? NSNumber)?.int64Value ?? 0
        let changelog = (object["changelog"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let downloadURL = (object["downloadUrl"] as? String ?? "/api/app/download").trimmingCharacters(in: .whitespacesAndNewlines)
        return AppReleaseInfo(
            versionCode: code,
            versionName: name,
            filename: filename,
            sha256: sha256,
            fileSize: fileSize,
            changelog: changelog,
            downloadURL: downloadURL
        )
    }

    public static func evaluate(
        data: Data,
        currentVersionCode: Int = AppConstants.appVersionCode,
        currentVersionName: String = AppConstants.appVersionName
    ) -> UpdateCheckResult {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              (object["ok"] as? Bool) == true else {
            return .failed
        }
        guard (object["available"] as? Bool) == true else {
            return .unavailable
        }
        guard let info = parseVersionResponse(data) else {
            return .failed
        }
        if info.versionCode > currentVersionCode {
            return .updateAvailable(info)
        }
        return .upToDate(currentVersion: currentVersionName)
    }
}
