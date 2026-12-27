# Second Bot Apple App (macOS & iPadOS)

`WKWebView` 기반 멀티플랫폼 SwiftUI 래퍼 및 공유 네이티브 코어(`SecondBotCore`) 패키지.

## 지원 기능
- **WebView 호스트**: 세션 쿠키 영속화, 외부 링크 기본 브라우저 전환, 파일 선택(macOS)
- **설정**: 서버 URL 변경/검증/기본값 복원, 알림 모드(`background`/`always`/`off`), 자동 업데이트 확인, 입력창 자동 포커스 방지, macOS 항상 위 표시
- **딥링크**: `oshyun://voice`, `oshyun://room?id=<id>`, `oshyun://update`
- **음성/마이크**: `AVCaptureDevice` 권한 요청 및 웹 음성 모드 진입 연동
- **JS 브리지**: `window.OshyunApple` (`WKScriptMessageHandler`) + `window.OshyunNativeBridge` 호출
- **업데이트 확인**: `/api/app/version` 조회 및 비교 (macOS/iPadOS는 안내 알림 표시)

## macOS 빌드 및 배포 (Xcode 불필요)
```bash
cd apple
swift test --disable-sandbox -Xswiftc -plugin-path -Xswiftc /Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing
./scripts/build_macos_app.sh              # dist/Second Bot.app 생성
./scripts/build_macos_app.sh --archive    # .app.zip 및 .dmg 생성
./scripts/build_macos_app.sh --publish    # data/releases/ 배포 포함
```
- 웹 서버 다운로드 엔드포인트: `/api/app/download/<파일명>` (`.dmg`, `.zip`, `.ipa`, `.apk` 지원)
- 애드혹 서명(`codesign --sign -`) 빌드는 최초 실행 시 Gatekeeper 경고가 뜰 수 있음 → 우클릭 `열기` 또는 `xattr -dr com.apple.quarantine "/Applications/Second Bot.app"` 실행.

## iPadOS 빌드 및 배포 (Xcode + Apple Developer 계정 필요)
1. App Store에서 Xcode 설치 및 iOS 플랫폼(SDK) 추가 후 개발자 디렉터리 전환:
   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   ```
2. `brew install xcodegen`
3. `.ipa` 아카이브 생성 및 배포:
   ```bash
   cd apple
   chmod +x scripts/build_ipados_ipa.sh
   DEVELOPMENT_TEAM=<TEAM_ID> PUBLISH=1 ./scripts/build_ipados_ipa.sh
   ```
4. 무료 Apple ID 사용 시 Xcode에서 `SecondBotApple.xcodeproj`를 열어 `Signing & Capabilities` Team 선택 후 USB 연결 iPad에 직접 설치(7일 만료).
