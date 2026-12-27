import SecondBotCore
import SwiftUI

struct ContentView: View {
    @ObservedObject var model: AppStateModel

    var body: some View {
        ZStack {
            WebViewContainer(model: model)
                .ignoresSafeArea(edges: .bottom)

            if model.isLoading && !model.hasError {
                VStack(spacing: 12) {
                    ProgressView()
                    Text("Second Bot 연결 중…")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                .padding(24)
                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16))
            }

            if model.hasError {
                VStack(spacing: 12) {
                    Image(systemName: "wifi.slash")
                        .font(.system(size: 36))
                        .foregroundStyle(.secondary)
                    Text("서버에 연결할 수 없습니다")
                        .font(.headline)
                    if !model.errorMessage.isEmpty {
                        Text(model.errorMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                    }
                    HStack(spacing: 12) {
                        Button("다시 시도") { model.reload() }
                            .buttonStyle(.borderedProminent)
                        Button("설정") { model.isSettingsPresented = true }
                            .buttonStyle(.bordered)
                    }
                }
                .padding(28)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
                .padding()
            }
        }
        .toolbar {
            ToolbarItemGroup(placement: .automatic) {
                Button {
                    model.triggerVoiceMode()
                } label: {
                    Label("음성 모드", systemImage: "mic.fill")
                }
                Button {
                    model.reload()
                } label: {
                    Label("새로고침", systemImage: "arrow.clockwise")
                }
                #if os(macOS)
                Button {
                    model.toggleAlwaysOnTop()
                } label: {
                    Label("항상 위", systemImage: model.alwaysOnTop ? "pin.fill" : "pin")
                }
                #endif
                Button {
                    model.isSettingsPresented = true
                } label: {
                    Label("설정", systemImage: "gearshape")
                }
            }
        }
        .sheet(isPresented: $model.isSettingsPresented) {
            SettingsView(model: model)
        }
        .alert(
            model.updateAlertTitle ?? "알림",
            isPresented: Binding(
                get: { model.updateAlertTitle != nil },
                set: { if !$0 { model.updateAlertTitle = nil; model.updateAlertMessage = nil } }
            )
        ) {
            Button("확인", role: .cancel) {}
        } message: {
            Text(model.updateAlertMessage ?? "")
        }
    }
}
