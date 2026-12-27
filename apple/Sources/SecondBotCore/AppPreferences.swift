import Foundation

public final class AppPreferences: @unchecked Sendable {
    private enum Keys {
        static let serverURL = "oshyun.serverURL"
        static let notificationMode = "oshyun.notificationMode"
        static let keepScreenAwake = "oshyun.keepScreenAwake"
        static let checkUpdateOnLaunch = "oshyun.checkUpdateOnLaunch"
        static let suppressAutoFocus = "oshyun.suppressAutoFocus"
    }

    private let defaults: UserDefaults

    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    public var serverURL: String {
        get {
            let raw = defaults.string(forKey: Keys.serverURL) ?? ""
            return ServerEndpoint.normalizeBaseURL(raw) ?? AppConstants.defaultServerURL
        }
        set {
            if let normalized = ServerEndpoint.normalizeBaseURL(newValue) {
                defaults.set(normalized, forKey: Keys.serverURL)
            }
        }
    }

    public var notificationMode: NotificationMode {
        get { NotificationMode.parse(defaults.string(forKey: Keys.notificationMode)) }
        set { defaults.set(newValue.rawValue, forKey: Keys.notificationMode) }
    }

    public var keepScreenAwake: Bool {
        get { defaults.bool(forKey: Keys.keepScreenAwake) }
        set { defaults.set(newValue, forKey: Keys.keepScreenAwake) }
    }

    public var checkUpdateOnLaunch: Bool {
        get {
            if defaults.object(forKey: Keys.checkUpdateOnLaunch) == nil {
                return true
            }
            return defaults.bool(forKey: Keys.checkUpdateOnLaunch)
        }
        set { defaults.set(newValue, forKey: Keys.checkUpdateOnLaunch) }
    }

    public var suppressAutoFocus: Bool {
        get {
            if defaults.object(forKey: Keys.suppressAutoFocus) == nil {
                return true
            }
            return defaults.bool(forKey: Keys.suppressAutoFocus)
        }
        set { defaults.set(newValue, forKey: Keys.suppressAutoFocus) }
    }

    public func resetServerURL() {
        defaults.removeObject(forKey: Keys.serverURL)
    }
}
