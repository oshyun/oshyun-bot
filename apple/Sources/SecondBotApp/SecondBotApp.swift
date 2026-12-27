import SecondBotCore
import SwiftUI

@main
struct SecondBotApp: App {
    @StateObject private var model = AppStateModel()

    var body: some Scene {
        WindowGroup("Second Bot") {
            ContentView(model: model)
                .onOpenURL { url in
                    model.handleDeepLink(url)
                }
        }
        #if os(macOS)
        .defaultSize(width: 1180, height: 820)
        .commands {
            CommandGroup(replacing: .appSettings) {
                Button("설정…") {
                    model.isSettingsPresented = true
                }
                .keyboardShortcut(",", modifiers: .command)
            }
            CommandGroup(after: .toolbar) {
                Button("새로고침") {
                    model.reload()
                }
                .keyboardShortcut("r", modifiers: .command)
                Button("음성 모드") {
                    model.triggerVoiceMode()
                }
                .keyboardShortcut("m", modifiers: [.command, .shift])
                Button("항상 위 토글") {
                    model.toggleAlwaysOnTop()
                }
                .keyboardShortcut("p", modifiers: [.command, .shift])
            }
        }
        #endif
    }
}
