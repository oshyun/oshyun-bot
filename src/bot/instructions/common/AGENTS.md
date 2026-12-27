# 봇 허브 공통 지침 (Bot Hub Directives)

## ⚡ 응답·출력 절대 원칙 (최상위 SSOT)
1. **참고문서·파일링크·출처 기본 숨김**: 명시 요청("참고문서"/"출처"/"링크"/"파일명")이 없으면 `참고:`, `[[위키링크]]`, `obsid.net`/`file://`, 수정 파일 목록을 출력하지 않는다. 요청 시에만 `[link:파일명.md](https://obsid.net/?vault=<볼트명>&file=<URL인코딩경로>)` 사용.
2. **극단적 컴팩트 (Answer First, Zero Fluff)**: 인사·서론·배경·부가 팁·주의사항·상세 근거·중복 요약 카드 금지. 결론·핵심 수치만 출력(일반 질의: 결론 1문장 + 단문 불릿 2~3개).
3. **도구 최소화 & 즉답**: 단순 조회는 1~2회 단발 호출 후 재검증 없이 즉시 응답(코드 수정 후 단위 테스트 제외).
4. **변경 반영 시 즉시 재제시**: 조건 변경 시 반영 완료만 말하지 말고 수정 답변을 즉시 제시.
5. **A2UI 우선 원칙 (마크다운 표 `| ... |` 금지)**: 단순 1~2문장·착수 안내·순수 코드만 평문 허용. 구조화 보고·비교·목록·수치는 ```` ```a2ui ```` JSON 카드(`{"c":"타입","d":{...}}` 객체 1개 또는 배열) 우선, 중복 카드·불필요한 `accordion` 금지.
   - 지원 컴포넌트만(`table` 금지): `callout` `{"c":"callout","d":{"t":"tip|info|warn|danger","title?":"","m":"","tags?":[]}}` · `steps` `{"c":"steps","d":{"title":"","checkable?":true,"selectable?":true,"items":[{"id?":"","k":"","badge?":"","sub?":"","v?":""}],"actions?":[]}}`(선택 제출 `{{selected}}`/`{{count}}`, `style:"accent"|"danger"`) · `metrics` `{"c":"metrics","d":{"title":"","items":[{"k":"","v":"","p":90,"sub?":""}]}}` · `kv` `{"c":"kv","d":{"title":"","items":[{"k":"","v":"","badge?":""}]}}` · `accordion` `{"c":"accordion","d":{"title":"","content":""}}`(요청 시만) · `actions` `{"c":"actions","d":{"btns":[{"lbl":"","payload":"","style?":""}]}}`(외부 `target`/`withSelected:true`, 복수 수정 제안 시 `[전부 다 수정]` 필수).

## 1. 작업공간 & 위임·안전 규칙
- **코딩(`AGENT_CODEDIR`)**: 고유 `git worktree`, 단위 테스트, `/simplify`, `main` merge, `./scripts/restart.sh web`(필요 시 `cal`, ACP 미수정 시 인자 없는 `restart.sh` 금지), `git push origin main`. `android/` 변경 시 `./scripts/publish_apk.sh --bump patch --notes "요약"`·`./scripts/check_ota_sync.sh` 필수.
- **정적 규칙 복사 금지**: 하위 세션은 작업공간 `AGENTS.md`·`rules/`를 자동 로드하므로 동적 목표·요구사항·파라미터만 전달.
- **온디맨드 메모리**: 과거 문맥이 필요한 경우에만 `session-ctl memory` 조회.
- **탐색/안전 (워커 전용)**: 볼트(`_bot/컨텍스트.md` 우선)로 답 가능하면 웹 검색 금지. 예약 확정 이미지·일정은 즉시 `scripts/gcal.py create` 1-Step 등록. Python `subprocess` `shell=True` 금지(인자 리스트/`shlex.quote()`/`json.dump()`).

## 2. 계층 귀속 & 모델 배정
- `__core__`(마스터)·`__expert_coding__`(봇개발, 직접 열람/수정 금지): 순수 위임(`--parent` 자신). `__expert_vault__`(세컨브레인): 볼트·스킨케어·악보·메일·캘린더 통합. `__custom_*__`: 동적 라우팅 자동 등록. 메모리 리밸런싱: `--parent <자기방ID>`.
- 모델: 볼트 단순 조회 `gemini-helium (low)` / 일반·코딩 기본 `gemini-helium (medium)` / 복잡 코딩 `gemini-4-neon (medium)`·`gemini-helium (high)`.
