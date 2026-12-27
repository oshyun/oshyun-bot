import AVFoundation
import Foundation

@MainActor
final class SpeechCoordinator {
    func requestMicrophonePermission() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await AVCaptureDevice.requestAccess(for: .audio)
        case .denied, .restricted:
            return false
        @unknown default:
            return false
        }
    }

    func requestMicrophoneAndNoteFallback() async -> String? {
        _ = await requestMicrophonePermission()
        // 웹 UI 내장 음성 모드(startVoiceShortcut)로 진입하도록 nil 반환
        return nil
    }
}
