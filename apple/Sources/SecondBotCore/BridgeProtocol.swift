import Foundation

public enum BridgeCommand: Equatable, Sendable {
    case setActiveRoom(String)
    case setNotificationMode(NotificationMode)
    case setKeepScreenOn(Bool)
    case checkForAppUpdate
    case requestNotificationPermission
    case startNativeSpeechInput
    case shareText(title: String, text: String)
    case performHaptic(String)
    case generationStateChanged(roomID: String, title: String, statusText: String, isRunning: Bool)
    case sendTestNotification(title: String, body: String, roomID: String)

    public static func parse(from dictionary: [String: Any]) -> BridgeCommand? {
        guard let action = (dictionary["action"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !action.isEmpty else {
            return nil
        }
        switch action {
        case "setActiveRoom":
            let roomID = (dictionary["roomId"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return .setActiveRoom(roomID)
        case "setNotificationMode":
            return .setNotificationMode(NotificationMode.parse(dictionary["mode"] as? String))
        case "setKeepScreenOn":
            return .setKeepScreenOn((dictionary["enabled"] as? Bool) ?? false)
        case "checkForAppUpdate":
            return .checkForAppUpdate
        case "requestNotificationPermission":
            return .requestNotificationPermission
        case "startNativeSpeechInput":
            return .startNativeSpeechInput
        case "shareText":
            let title = (dictionary["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let text = (dictionary["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { return nil }
            return .shareText(title: title.isEmpty ? "Second Bot 답변" : title, text: text)
        case "performHaptic":
            let style = (dictionary["style"] as? String ?? "light").trimmingCharacters(in: .whitespacesAndNewlines)
            return .performHaptic(style.isEmpty ? "light" : style)
        case "onGenerationStateChanged":
            let roomID = (dictionary["roomId"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let title = (dictionary["title"] as? String ?? "Second Bot").trimmingCharacters(in: .whitespacesAndNewlines)
            let status = (dictionary["statusText"] as? String ?? "응답 생성 중…").trimmingCharacters(in: .whitespacesAndNewlines)
            let running = (dictionary["isRunning"] as? Bool) ?? false
            return .generationStateChanged(
                roomID: roomID.isEmpty ? AppConstants.defaultRoomID : roomID,
                title: title.isEmpty ? "Second Bot" : title,
                statusText: status.isEmpty ? "응답 생성 중…" : status,
                isRunning: running
            )
        case "sendTestLocalNotification":
            let title = (dictionary["title"] as? String ?? "Second Bot 테스트 알림").trimmingCharacters(in: .whitespacesAndNewlines)
            let body = (dictionary["body"] as? String ?? "로컬 알림 설정을 테스트할 수 있습니다.").trimmingCharacters(in: .whitespacesAndNewlines)
            let roomID = (dictionary["roomId"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return .sendTestNotification(title: title, body: body, roomID: roomID)
        default:
            return nil
        }
    }
}

public enum BridgeJavaScript {
    public static let messageHandlerName = "OshyunApple"

    public static func quotedJSString(_ value: String) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: [value], options: []),
              let json = String(data: data, encoding: .utf8),
              json.count >= 2 else {
            return "\"\""
        }
        return String(json.dropFirst().dropLast())
    }

    public static func openRoom(_ roomID: String) -> String {
        "window.OshyunNativeBridge && window.OshyunNativeBridge.openRoom && window.OshyunNativeBridge.openRoom(\(quotedJSString(roomID)));"
    }

    public static func blurChatInput() -> String {
        "window.OshyunNativeBridge && window.OshyunNativeBridge.blurChatInput && window.OshyunNativeBridge.blurChatInput();"
    }

    public static func startVoiceShortcut() -> String {
        "window.OshyunNativeBridge && window.OshyunNativeBridge.startVoiceShortcut && window.OshyunNativeBridge.startVoiceShortcut();"
    }

    public static func receiveNativeSpeechResult(_ text: String) -> String {
        "window.OshyunNativeBridge && window.OshyunNativeBridge.onNativeSpeechResult && window.OshyunNativeBridge.onNativeSpeechResult(\(quotedJSString(text)));"
    }

    public static func syncRunningRooms() -> String {
        "window.OshyunNativeBridge && window.OshyunNativeBridge.syncRunningRooms && window.OshyunNativeBridge.syncRunningRooms();"
    }

    public static func handleBackPress() -> String {
        "Boolean(window.OshyunNativeBridge && window.OshyunNativeBridge.handleBackPress && window.OshyunNativeBridge.handleBackPress())"
    }

    public static let bootstrapScript: String = """
    (function() {
      if (window.OshyunApple && window.OshyunApple.__installed) return;
      function post(payload) {
        try {
          if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.\(messageHandlerName)) {
            window.webkit.messageHandlers.\(messageHandlerName).postMessage(payload);
          }
        } catch (_) {}
      }
      window.OshyunApple = {
        __installed: true,
        isNativeApp: function() { return true; },
        getPlatform: function() { return 'apple'; },
        getAppVersionName: function() { return \(quotedJSString(AppConstants.appVersionName)); },
        getAppVersionCode: function() { return \(AppConstants.appVersionCode); },
        setActiveRoom: function(roomId) { post({ action: 'setActiveRoom', roomId: String(roomId || '') }); },
        setNotificationMode: function(mode) { post({ action: 'setNotificationMode', mode: String(mode || 'background') }); },
        setKeepScreenOn: function(enabled) { post({ action: 'setKeepScreenOn', enabled: Boolean(enabled) }); },
        checkForAppUpdate: function() { post({ action: 'checkForAppUpdate' }); },
        requestNotificationPermission: function() { post({ action: 'requestNotificationPermission' }); },
        startNativeSpeechInput: function() { post({ action: 'startNativeSpeechInput' }); },
        shareText: function(title, text) { post({ action: 'shareText', title: String(title || ''), text: String(text || '') }); },
        performHaptic: function(style) { post({ action: 'performHaptic', style: String(style || 'light') }); },
        onGenerationStateChanged: function(roomId, title, statusText, isRunning) {
          post({ action: 'onGenerationStateChanged', roomId: String(roomId || ''), title: String(title || ''), statusText: String(statusText || ''), isRunning: Boolean(isRunning) });
        },
        sendTestLocalNotification: function(title, body, roomId) {
          post({ action: 'sendTestLocalNotification', title: String(title || ''), body: String(body || ''), roomId: String(roomId || '') });
        }
      };
      if (document.body) {
        document.body.classList.add('apple-native');
      } else {
        document.addEventListener('DOMContentLoaded', function() {
          if (document.body) document.body.classList.add('apple-native');
        });
      }
    })();
    """
}
