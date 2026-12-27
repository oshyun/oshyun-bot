# Second Bot Apple App (macOS & iPadOS)

`WKWebView` 기반 멀티플랫폼 SwiftUI 래퍼 및 공유 네이티브 코어(`SecondBotCore`) 패키지.

## 지원 기능
- **WebView 호스트**: 세션 쿠키 영속화, 외부 링크 기본 브라우저 전환, 파일 선택(macOS)
- **설정**: 서버 URL 변경/검증/기본값 복원, 알림 모드(`background`/`always`/`off`), 자동 업데이트 확인, 입력창 자동 포커스 방지, macOS 항상 위 표시
- **딥링크**: `oshyun://voice`, `oshyun://room?id=<id>`, `oshyun://update`
- **음성/마이크**: `AVCaptureDevice` 권한 요청 및 웹 음성 모드 진입 연동
- **JS 브리지**: `window.OshyunApple` (`WKScriptMessageHandler`) + `window.OshyunNativeBridge` 호출
- **업데이트 확인**: `/api/app/version` 조회 및 비교 (macOS/iPadOS는 안내 알림 표시)

## macOS 실행 (Xcode 불필요)
```bash
cd apple
swift test --disable-sandbox -Xswiftc -plugin-path -Xswiftc /Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing
./scripts/build_macos_app.sh
open "dist/Second Bot.app"
```

## iPadOS 및 서명된 macOS 빌드 (Xcode 필요)
1. App Store에서 Xcode 설치 후 개발자 디렉터리 전환:
   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   ```
2. `brew install xcodegen`
3. 프로젝트 생성 및 빌드:
   ```bash
   cd apple
   ./scripts/generate_xcode.sh
   open SecondBotApple.xcodeproj
   ```
4. Xcode에서 Signing & Capabilities의 Team 설정 후 iPad 기기 또는 시뮬레이터에 설치.
