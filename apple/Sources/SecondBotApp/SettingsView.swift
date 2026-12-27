import SecondBotCore
import SwiftUI

struct SettingsView: View {
    @ObservedObject var model: AppStateModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section("서버 연결") {
                    TextField(AppConstants.defaultServerURL, text: $model.urlDraft)
                        .autocorrectionDisabled()
                    if let urlError = model.urlError {
                        Text(urlError)
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
                    HStack {
                        Button("적용 및 새로고침") {
                            if model.applyServerURL(model.urlDraft) {
                                model.urlError = nil
                                dismiss()
                            } else {
                                model.urlError = "유효한 http/https URL을 입력하세요."
                            }
                        }
                        Spacer()
                        Button("기본값 복원", role: .destructive) {
                            model.resetServerURL()
                            model.urlDraft = model.serverURL
                            model.urlError = nil
                        }
                    }
                }

                Section("알림 및 동작") {
                    Picker("알림 모드", selection: Binding(
                        get: { model.notificationMode },
                        set: { model.updateNotificationMode($0) }
                    )) {
                        Text("백그라운드만").tag(NotificationMode.background)
                        Text("항상 받기").tag(NotificationMode.always)
                        Text("끄기").tag(NotificationMode.off)
                    }
                    Toggle("시작 시 입력창 자동 포커스 방지", isOn: Binding(
                        get: { model.suppressAutoFocus },
                        set: { model.updateSuppressAutoFocus($0) }
                    ))
                    Toggle("시작 시 업데이트 확인", isOn: Binding(
                        get: { model.checkUpdateOnLaunch },
                        set: { model.updateCheckUpdateOnLaunch($0) }
                    ))
                    Toggle("화면 켜짐 유지", isOn: Binding(
                        get: { model.keepScreenAwake },
                        set: { model.updateKeepScreenAwake($0) }
                    ))
                    Button("알림 권한 요청") {
                        Task { _ = await model.notifications.requestAuthorization() }
                    }
                    Button("테스트 알림 보내기") {
                        model.notifications.postLocalNotification(
                            title: "Second Bot 테스트",
                            body: "Apple 네이티브 알림이 정상 연결되었습니다.",
                            roomID: model.activeRoomID
                        )
                    }
                }

                Section("앱 정보") {
                    LabeledContent("버전", value: "v\(AppConstants.appVersionName) (build \(AppConstants.appVersionCode))")
                    Button("업데이트 확인") {
                        Task { await model.checkForUpdate(silent: false) }
                    }
                }
            }
            .navigationTitle("Second Bot 설정")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("닫기") { dismiss() }
                }
            }
        }
        .onAppear {
            model.urlDraft = model.serverURL
            model.urlError = nil
        }
        #if os(macOS)
        .frame(minWidth: 460, minHeight: 400)
        #endif
    }
}
