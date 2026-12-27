import Foundation
import Testing
@testable import SecondBotCore

@Suite("SecondBotCore Tests")
struct SecondBotCoreTests {
    @Test func normalizeBaseURL() {
        #expect(
            ServerEndpoint.normalizeBaseURL("  https://oshyun.duckdns.org:58392///  ")
                == "https://oshyun.duckdns.org:58392"
        )
        #expect(
            ServerEndpoint.normalizeBaseURL("http://localhost:8080/sub/")
                == "http://localhost:8080/sub"
        )
        #expect(ServerEndpoint.normalizeBaseURL("ftp://example.com") == nil)
        #expect(ServerEndpoint.normalizeBaseURL("not-a-url") == nil)
        #expect(ServerEndpoint.normalizeBaseURL("   ") == nil)
    }

    @Test func startURLAndSameHost() {
        let root = ServerEndpoint.startURL(baseURL: "https://oshyun.duckdns.org:58392/")
        #expect(root?.absoluteString == "https://oshyun.duckdns.org:58392/")

        let room = ServerEndpoint.startURL(baseURL: "https://oshyun.duckdns.org:58392", roomID: "__core__")
        #expect(room?.absoluteString == "https://oshyun.duckdns.org:58392/?room=__core__")

        #expect(
            ServerEndpoint.isSameHost(
                url: URL(string: "https://oshyun.duckdns.org:58392/chat")!,
                baseURL: "https://oshyun.duckdns.org:58392"
            )
        )
        #expect(
            !ServerEndpoint.isSameHost(
                url: URL(string: "https://example.com/chat")!,
                baseURL: "https://oshyun.duckdns.org:58392"
            )
        )
        #expect(ServerEndpoint.isLoginPath(URL(string: "https://oshyun.duckdns.org:58392/login")))
        #expect(!ServerEndpoint.isLoginPath(URL(string: "https://oshyun.duckdns.org:58392/")))
    }

    @Test func deepLinkParsing() {
        #expect(DeepLink.parse(URL(string: "oshyun://voice")!) == .voice)
        #expect(DeepLink.parse(URL(string: "oshyun://update")!) == .checkUpdate)
        #expect(DeepLink.parse(URL(string: "oshyun://room?id=__core__")!) == .room("__core__"))
        #expect(DeepLink.parse(URL(string: "oshyun://room/abc123")!) == .room("abc123"))
        #expect(DeepLink.parse(URL(string: "https://oshyun.duckdns.org:58392/voice")!) == nil)
        #expect(DeepLink.parse(URL(string: "oshyun://unknown")!) == nil)
    }

    @Test func notificationPolicy() {
        #expect(
            !NotificationPolicy.shouldShowProgressNotification(
                mode: .off,
                isAppForeground: false,
                activeRoomID: "__core__",
                targetRoomID: "__core__"
            )
        )
        #expect(
            NotificationPolicy.shouldShowProgressNotification(
                mode: .always,
                isAppForeground: true,
                activeRoomID: "__core__",
                targetRoomID: "__core__"
            )
        )
        #expect(
            !NotificationPolicy.shouldShowProgressNotification(
                mode: .background,
                isAppForeground: true,
                activeRoomID: "__core__",
                targetRoomID: "__core__"
            )
        )
        #expect(
            NotificationPolicy.shouldShowProgressNotification(
                mode: .background,
                isAppForeground: true,
                activeRoomID: "__core__",
                targetRoomID: "other-room"
            )
        )
        #expect(
            NotificationPolicy.shouldShowProgressNotification(
                mode: .background,
                isAppForeground: false,
                activeRoomID: "__core__",
                targetRoomID: "__core__"
            )
        )
    }

    @Test func bridgeCommandParsingAndEscaping() {
        let cmd = BridgeCommand.parse(from: [
            "action": "onGenerationStateChanged",
            "roomId": "__core__",
            "title": "Master",
            "statusText": "Working",
            "isRunning": true
        ])
        #expect(cmd == .generationStateChanged(roomID: "__core__", title: "Master", statusText: "Working", isRunning: true))

        #expect(BridgeCommand.parse(from: ["action": "shareText", "text": "   "]) == nil)
        #expect(BridgeCommand.parse(from: ["action": "nope"]) == nil)

        let js = BridgeJavaScript.receiveNativeSpeechResult("안녕 \"세상\"")
        #expect(js.contains("onNativeSpeechResult"))
        #expect(js.contains("\\\"세상\\\""))
    }

    @Test func updateChecker() {
        let availableJSON = """
        {"ok":true,"available":true,"versionCode":2,"versionName":"1.1.0","filename":"app.apk","sha256":"ABCD","fileSize":1024,"changelog":"Fix","downloadUrl":"/api/app/download"}
        """.data(using: .utf8)!
        let result = UpdateChecker.evaluate(data: availableJSON, currentVersionCode: 1, currentVersionName: "1.0.0")
        guard case .updateAvailable(let info) = result else {
            Issue.record("Expected updateAvailable")
            return
        }
        #expect(info.versionCode == 2)
        #expect(info.versionName == "1.1.0")
        #expect(info.sha256 == "abcd")

        #expect(
            UpdateChecker.evaluate(data: availableJSON, currentVersionCode: 2, currentVersionName: "1.1.0")
                == .upToDate(currentVersion: "1.1.0")
        )

        let unavailableJSON = #"{"ok":true,"available":false}"#.data(using: .utf8)!
        #expect(UpdateChecker.evaluate(data: unavailableJSON) == .unavailable)
    }

    @Test func appPreferencesPersistence() {
        let suiteName = "SecondBotCoreTests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let prefs = AppPreferences(defaults: defaults)
        #expect(prefs.serverURL == AppConstants.defaultServerURL)
        #expect(prefs.notificationMode == .background)
        #expect(prefs.checkUpdateOnLaunch)
        #expect(prefs.suppressAutoFocus)

        prefs.serverURL = "https://example.com:9000/"
        #expect(prefs.serverURL == "https://example.com:9000")

        prefs.serverURL = "invalid-url"
        #expect(prefs.serverURL == "https://example.com:9000")

        prefs.resetServerURL()
        #expect(prefs.serverURL == AppConstants.defaultServerURL)

        prefs.notificationMode = .always
        #expect(prefs.notificationMode == .always)
    }
}
