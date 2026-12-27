# AGENTS.md — oshyun-bot 개발 워커 규칙

> 코딩 워커 전용 지침이다. 볼트 런타임 워커는 이 파일을 읽지 않는다.
> 아키텍처·셋업·패키지 맵·`.env` 키 상세는 온디맨드 참조: `docs/DEVELOPER_GUIDE.md`.

## ⛔ 1순위 절대 원칙 — 고유 워크트리에서만 작업
`main`을 절대 직접 수정하지 않는다(한 줄 수정·문서·설정 포함 예외 없음).
1. 고유 경로로 워크트리 생성 (`rm -rf`/`git worktree prune` 금지, 경로 충돌 시 중단):
   ```bash
   BR=<브랜치명>
   WT=/Users/user/repos/oshyun-bot-wt-$(echo "$BR" | tr '/' '-')
   test -e "$WT" && { echo "경로 이미 존재 — 중단"; exit 1; }
   git worktree add -b "$BR" "$WT" HEAD
   ```
2. 전후 단위 테스트 실행: `PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests`
3. 코딩 변경 시 merge 전 워크트리 안에서 `/simplify` 실행 및 정리 항목 적용(순수 문서/설정은 생략 가능).
4. `main` merge 후 **내가 만든 워크트리만** 제거: `git -C /Users/user/repos/oshyun-bot merge "$BR" && git worktree remove "$WT"`
5. 서비스 재시작: 웹/프론트엔드 변경은 `./scripts/restart.sh web`(ACP 워커 유지), `cal` 변경은 `./scripts/restart.sh cal`, `acp_daemon.py`/`agy_acp.py` 변경 시에만 인자 없는 `./scripts/restart.sh`.
6. 확인 후 원격 동기화: `git push origin main`.

## 📱 Android/앱 패치 시 OTA 자동 배포 (필수)
`android/` 변경 시 요청 여부 불문 완료 전 필수:
1. `./scripts/publish_apk.sh --bump patch --notes "변경 요약"` (`versionCode`/`versionName` 상향 → APK 빌드 → `data/releases/` 배치/`latest.json` 갱신 → FCM 알림)
2. `./scripts/check_ota_sync.sh` 정합성 검증
3. 상향된 `android/version.properties` 커밋 → `main` merge → `git push origin main`.

## 운영 & 접속 요약
- 스크립트: `./scripts/{start,stop,restart,status,logs}.sh [web|cal]`
- 운영 주소: `https://oshyun.duckdns.org:58392` (`WEB__PORT=58392`, HTTPS/TLS)
- 가상환경: `.venv`, 상태/로그: `data/state/`, `data/logs/` (`DATA_DIR`로 분리 가능)

## 핵심 관례 & 금지 사항
- **라이트 테마 SSOT**: 웹 UI 기본 테마는 화이트/에메랄드(`var(--bg)`, `var(--bg-subtle)`, `var(--bg-card)`, `var(--border)`, `var(--text)`, `var(--accent)`, `.btn.accent`). `#18181b`/`#09090b`/`#121215`/`#161B26` 등 다크 배경 하드코딩 및 `.btn.primary` 남발 금지.
- **SSL 인증서**: `paths.py`/`common.sh`의 `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` certifi 자동 주입을 unset·차단하지 않는다.
- **셸/서브프로세스 안전**: Python `subprocess`에서 `shell=True` 절대 금지(인자 리스트 사용). 셸 조합 시 `shlex.quote()`, JSON 생성 시 비인용 Heredoc 대신 파일 도구/`json.dump()` 사용.
- 주석·문서·사용자 응답·UI 문자열은 한국어, 비밀(토큰)은 로그에 남기지 않는다.
