import Foundation
import SecondBotCore
import SwiftUI
#if canImport(AppKit)
import AppKit
#elseif canImport(UIKit)
import UIKit
#endif

@MainActor
final class AppStateModel: ObservableObject {
    @Published var serverURL: String
    @Published var notificationMode: NotificationMode
    @Published var keepScreenAwake: Bool
    @Published var checkUpdateOnLaunch: Bool
    @Published var suppressAutoFocus: Bool

    @Published var isLoading: Bool = true
    @Published var hasError: Bool = false
    @Published var errorMessage: String = ""
    @Published var activeRoomID: String = ""
    @Published var isSettingsPresented: Bool = false
    @Published var urlDraft: String = ""
    @Published var urlError: String?
    @Published var alwaysOnTop: Bool = false
    @Published var updateAlertTitle: String?
    @Published var updateAlertMessage: String?

    @Published var pendingNavigationURL: URL?
    @Published var pendingVoiceTrigger: Bool = false
    @Published var reloadToken: UUID = UUID()
    @Published var evalJSRequest: (id: UUID, script: String)?

    let preferences: AppPreferences
    let apiClient: ServerAPIClient
    let notifications = NotificationManager()
    let speech = SpeechCoordinator()
    private var checkedUpdateOnce = false

    init(preferences: AppPreferences = AppPreferences(), apiClient: ServerAPIClient = ServerAPIClient()) {
        self.preferences = preferences
        self.apiClient = apiClient
        self.serverURL = preferences.serverURL
        self.notificationMode = preferences.notificationMode
        self.keepScreenAwake = preferences.keepScreenAwake
        self.checkUpdateOnLaunch = preferences.checkUpdateOnLaunch
        self.suppressAutoFocus = preferences.suppressAutoFocus
    }

    var startURL: URL {
        ServerEndpoint.startURL(baseURL: serverURL) ?? URL(string: AppConstants.defaultServerURL)!
    }

    func applyServerURL(_ raw: String) -> Bool {
        guard let normalized = ServerEndpoint.normalizeBaseURL(raw) else {
            return false
        }
        preferences.serverURL = normalized
        serverURL = normalized
        hasError = false
        isLoading = true
        pendingNavigationURL = ServerEndpoint.startURL(baseURL: normalized)
        return true
    }

    func resetServerURL() {
        preferences.resetServerURL()
        serverURL = preferences.serverURL
        hasError = false
        isLoading = true
        pendingNavigationURL = startURL
    }

    func updateNotificationMode(_ mode: NotificationMode) {
        preferences.notificationMode = mode
        notificationMode = mode
    }

    func updateKeepScreenAwake(_ enabled: Bool) {
        preferences.keepScreenAwake = enabled
        keepScreenAwake = enabled
        #if canImport(UIKit)
        UIApplication.shared.isIdleTimerDisabled = enabled
        #endif
    }

    func updateCheckUpdateOnLaunch(_ enabled: Bool) {
        preferences.checkUpdateOnLaunch = enabled
        checkUpdateOnLaunch = enabled
    }

    func updateSuppressAutoFocus(_ enabled: Bool) {
        preferences.suppressAutoFocus = enabled
        suppressAutoFocus = enabled
    }

    func toggleAlwaysOnTop() {
        alwaysOnTop.toggle()
        #if canImport(AppKit)
        for window in NSApp.windows where window.isVisible {
            window.level = alwaysOnTop ? .floating : .normal
        }
        #endif
    }

    func reload() {
        hasError = false
        isLoading = true
        reloadToken = UUID()
    }

    func triggerVoiceMode() {
        pendingVoiceTrigger = true
        if !isLoading && !hasError {
            evalJSRequest = (UUID(), BridgeJavaScript.startVoiceShortcut())
            pendingVoiceTrigger = false
        }
    }

    func handleDeepLink(_ url: URL) {
        guard let link = DeepLink.parse(url) else { return }
        switch link {
        case .voice:
            triggerVoiceMode()
        case .room(let roomID):
            activeRoomID = roomID
            if !isLoading && !hasError {
                evalJSRequest = (UUID(), BridgeJavaScript.openRoom(roomID))
            } else {
                pendingNavigationURL = ServerEndpoint.startURL(baseURL: serverURL, roomID: roomID)
            }
        case .checkUpdate:
            Task { await checkForUpdate(silent: false) }
        }
    }

    func onPageFinished(url: URL?) {
        let isLogin = ServerEndpoint.isLoginPath(url)
        isLoading = false
        if isLogin {
            activeRoomID = ""
            return
        }
        if suppressAutoFocus && !pendingVoiceTrigger {
            evalJSRequest = (UUID(), BridgeJavaScript.blurChatInput())
        }
        if pendingVoiceTrigger {
            pendingVoiceTrigger = false
            evalJSRequest = (UUID(), BridgeJavaScript.startVoiceShortcut())
        }
        if checkUpdateOnLaunch && !checkedUpdateOnce {
            checkedUpdateOnce = true
            Task { await checkForUpdate(silent: true) }
        }
    }

    func handleBridgeCommand(_ command: BridgeCommand) {
        switch command {
        case .setActiveRoom(let roomID):
            activeRoomID = roomID
        case .setNotificationMode(let mode):
            updateNotificationMode(mode)
        case .setKeepScreenOn(let enabled):
            updateKeepScreenAwake(enabled)
        case .checkForAppUpdate:
            Task { await checkForUpdate(silent: false) }
        case .requestNotificationPermission:
            Task { await notifications.requestAuthorization() }
        case .startNativeSpeechInput:
            Task {
                if let text = await speech.requestMicrophoneAndNoteFallback() {
                    evalJSRequest = (UUID(), BridgeJavaScript.receiveNativeSpeechResult(text))
                } else {
                    triggerVoiceMode()
                }
            }
        case .shareText(let title, let text):
            shareText(title: title, text: text)
        case .performHaptic(let style):
            performHaptic(style)
        case .generationStateChanged(let roomID, let title, let statusText, let isRunning):
            guard isRunning else { return }
            let shouldShow = NotificationPolicy.shouldShowProgressNotification(
                mode: notificationMode,
                isAppForeground: isAppActive,
                activeRoomID: activeRoomID,
                targetRoomID: roomID
            )
            if shouldShow {
                notifications.postLocalNotification(title: title, body: statusText, roomID: roomID)
            }
        case .sendTestNotification(let title, let body, let roomID):
            notifications.postLocalNotification(title: title, body: body, roomID: roomID)
        }
    }

    func checkForUpdate(silent: Bool) async {
        let result = await apiClient.checkForUpdate(baseURL: serverURL)
        switch result {
        case .updateAvailable(let info):
            updateAlertTitle = "새 업데이트 확인됨"
            updateAlertMessage = "현재 v\(AppConstants.appVersionName) → 새 버전 v\(info.versionName) (build \(info.versionCode))\n\(info.changelog)"
        case .upToDate(let current):
            if !silent {
                updateAlertTitle = "최신 버전"
                updateAlertMessage = "현재 버전 v\(current)이 최신입니다."
            }
        case .unavailable:
            if !silent {
                updateAlertTitle = "업데이트 정보 없음"
                updateAlertMessage = "서버에 배포된 업데이트가 없습니다."
            }
        case .failed:
            if !silent {
                updateAlertTitle = "업데이트 확인 실패"
                updateAlertMessage = "서버에 연결할 수 없습니다. URL과 네트워크를 확인해 주세요."
            }
        }
    }

    private var isAppActive: Bool {
        #if canImport(AppKit)
        return NSApp.isActive
        #elseif canImport(UIKit)
        return UIApplication.shared.applicationState == .active
        #else
        return true
        #endif
    }

    private func performHaptic(_ style: String) {
        #if canImport(UIKit)
        let feedbackStyle: UIImpactFeedbackGenerator.FeedbackStyle = (style == "heavy") ? .heavy : .light
        UIImpactFeedbackGenerator(style: feedbackStyle).impactOccurred()
        #elseif canImport(AppKit)
        NSHapticFeedbackManager.defaultPerformer.perform(.alignment, performanceTime: .now)
        #endif
    }

    private func shareText(title: String, text: String) {
        #if canImport(AppKit)
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        pasteboard.setString(text, forType: .string)
        notifications.postLocalNotification(title: title, body: "클립보드에 복사되었습니다.", roomID: activeRoomID)
        #elseif canImport(UIKit)
        guard let scene = UIApplication.shared.connectedScenes.first as? UIWindowScene,
              let root = scene.windows.first(where: { $0.isKeyWindow })?.rootViewController else {
            return
        }
        let vc = UIActivityViewController(activityItems: [text], applicationActivities: nil)
        vc.popoverPresentationController?.sourceView = root.view
        root.present(vc, animated: true)
        #endif
    }
}
