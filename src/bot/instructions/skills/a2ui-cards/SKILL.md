---
name: a2ui-cards
description: oshyun-bot A2UI v1.0 선언적 카드 스키마 및 작성 가이드. 구조화 보고·비교·목록·선택 액션·지표 카드를 ```a2ui 블록으로 출력할 때 온디맨드로 참조한다.
---

# A2UI Cards Skill (Protocol v1.0 / Catalog `oshyun.bot.cards.v1`)

웹·앱 대화에서 구조화 보고·비교·목록·수치·선택형 액션을 출력할 때는 마크다운 표(`| ... |`) 대신 ```` ```a2ui ```` JSON 펜스를 사용한다.

## 기본 규칙
- **항상 `{"c":"타입","d":{...}}` 래퍼**를 사용한다. 단일 객체, JSON 배열 `[...]`, JSONL(줄바꿈 연속 객체), `{"components":[...]}` 또는 A2UI v1.0 엔벨로프(`agent_to_renderer` / `createSurface` / `updateComponents`)를 지원한다.
- **순수 JSON만 출력**: 문자열 값에 JS식 `+` 연결(`"a" + "b"`) 금지. 큰따옴표는 반드시 `\"`로만 이스케이프한다.
- **`table` 컴포넌트 금지**: 비교·일정·요약은 `kv` 또는 `steps`를 사용한다.
- **컴팩트 원칙**: 중복 요약 카드 및 사용자가 요청하지 않은 `accordion` 금지.
- **복수 선택/수정**: 삭제·읽음 등 복수 선택 목록은 `steps`(`selectable:true`, `items[].id`, `actions`)를 사용하고, 복수 수정 제안 시 `[전부 다 수정]` 버튼을 포함한다.

## 지원 컴포넌트 스키마

1. **`callout`** (결론·경고·핵심 안내)
   ```json
   {"c":"callout","d":{"t":"tip|info|warn|danger","title":"선택 제목","m":"본문 (**굵게**만 허용)","tags":["태그"]}}
   ```
2. **`steps`** (순서·체크리스트·복수 선택 목록)
   ```json
   {"c":"steps","d":{"id":"선택 그룹ID","title":"제목","checkable":true,"selectable":true,"items":[{"id":"item-1","k":"항목명","badge":"뱃지","sub":"부제","v":"설명"}],"actions":[{"lbl":"선택 처리","payload":"처리 요청:\n{{selected}}","style":"accent|danger"}]}}
   ```
3. **`metrics`** (수치·진행률 그리드)
   ```json
   {"c":"metrics","d":{"title":"제목","cols":2,"items":[{"k":"지표명","v":"96%","p":96,"sub":"보조 설명"}]}}
   ```
4. **`kv`** (키-값 요약 표 대체)
   ```json
   {"c":"kv","d":{"title":"제목","items":[{"k":"키","v":"값","badge":"선택"}]}}
   ```
5. **`accordion`** (요청 시 상세 접기)
   ```json
   {"c":"accordion","d":{"title":"상세 보기","content":"내용","open":false}}
   ```
6. **`actions`** (단독 액션 버튼 바 / 외부 `steps` 연결)
   ```json
   {"c":"actions","d":{"btns":[{"lbl":"전부 다 수정","payload":"전부 다 수정해줘","style":"accent","target":"선택 그룹ID","withSelected":false}]}}
   ```

## A2UI v1.0 엔벨로프 호환 (선택)
다중 컴포넌트나 메타데이터가 필요한 경우 v1.0 표준 래퍼를 사용할 수 있다.
```json
{"a2ui":"1.0","agent_to_renderer":{"createSurface":{"@catalogId":"oshyun.bot.cards.v1","components":[{"c":"callout","@accessibility":{"label":"완료 알림"},"d":{"t":"tip","title":"완료","m":"배포 완료"}}]}}}
```
