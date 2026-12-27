"""A2UI 선언적 UI 렌더러·스트리밍 스켈레톤·XSS 방어·TTS 요약 테스트."""

import json
import os
import shutil
import subprocess
import unittest

from bot.core.a2ui_parser import parse_a2ui_components, parse_a2ui_nodes
from bot.master.memory_text import clean_memory_markdown
from bot.web.push import _extract_final_a2ui_lines
from bot.web.speech import VOICE_MODE_PROMPT_SUFFIX, clean_text_for_speech
from bot.web.widget import clean_widget_body, extract_widget_blocks


class TestA2uiRendering(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.a2ui_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "a2ui.js")
        self.markdown_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "markdown.js")
        self.a2ui_css = os.path.join(self.repo_root, "src", "bot", "web", "static", "css", "a2ui.css")
        self.index_html = os.path.join(self.repo_root, "src", "bot", "web", "static", "index.html")
        self.node_bin = shutil.which("node")

    def _render_markdown(self, text: str) -> str:
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const a2uiCode = fs.readFileSync(process.argv[1], 'utf8');\n"
            "const mdCode = fs.readFileSync(process.argv[2], 'utf8');\n"
            "const sandbox = {\n"
            "  escapeHtml: s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;').replace(/'/g,'&#39;'),\n"
            "  ICONS: { link: '', file: '', globe: '', externalLink: '' },\n"
            "  findChatRoom: () => null,\n"
            "  buildChatRoomChipHtml: () => '',\n"
            "  decodeSafeUrlPart: s => s,\n"
            "  vaultTreeCache: [],\n"
            "};\n"
            "vm.createContext(sandbox);\n"
            "vm.runInContext(a2uiCode, sandbox);\n"
            "vm.runInContext(mdCode, sandbox);\n"
            "const input = JSON.parse(process.argv[3]);\n"
            "process.stdout.write(sandbox.formatMarkdown(input));\n"
        )
        res = subprocess.run(
            [self.node_bin, "-e", script, self.a2ui_js, self.markdown_js, json.dumps(text)],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    def test_renders_all_core_components(self):
        payload = [
            {"c": "callout", "d": {"t": "tip", "title": "AM 루틴", "m": "**비타민C** 직행", "tags": ["바쿠치올 5%"]}},
            {"c": "steps", "d": {"title": "단계별 루틴", "checkable": True, "items": [{"k": "포밍 클렌저", "badge": "1펌프", "sub": "세라마이드", "v": "자극 없이 세안"}]}},
            {"c": "metrics", "d": {"title": "쿼터", "items": [{"k": "Gemini 5h", "v": "96%", "p": 96, "sub": "13:00 초기화"}]}},
            {"c": "kv", "d": {"items": [{"k": "결제", "v": "70,000원", "badge": "완료"}]}},
            {"c": "accordion", "d": {"title": "제외 성분", "content": "나이아신 21% 제외"}},
            {"c": "actions", "d": {"btns": [{"lbl": "루틴 완료", "payload": "오늘 루틴 완료", "style": "accent"}]}},
        ]
        md = f"```a2ui\n{json.dumps(payload, ensure_ascii=False)}\n```"
        html = self._render_markdown(md)
        self.assertIn("a2ui-callout is-tip", html)
        self.assertIn("<strong>비타민C</strong> 직행", html)
        self.assertIn("a2ui-step-item is-checkable", html)
        self.assertIn("1펌프", html)
        self.assertIn("a2ui-progress-fill is-warn", html)
        self.assertIn("70,000원", html)
        self.assertIn("<details class=\"a2ui-card a2ui-accordion\"", html)
        self.assertIn('data-a2ui-payload="오늘 루틴 완료"', html)

    def test_streaming_unclosed_a2ui_shows_skeleton(self):
        md = '요약입니다.\n\n```a2ui\n{"c":"steps","d":{"items":[{"k":"1단계"'
        html = self._render_markdown(md)
        self.assertIn("a2ui-skeleton", html)
        self.assertIn("UI 카드 구성 중", html)
        self.assertNotIn("SyntaxError", html)

    def test_invalid_json_falls_back_to_code_block(self):
        md = "```a2ui\n{not valid json}\n```"
        html = self._render_markdown(md)
        self.assertIn("<pre>", html)
        self.assertIn("not valid json", html)

    def test_xss_payload_is_escaped(self):
        payload = {
            "c": "callout",
            "d": {
                "title": '<script>alert(1)</script>',
                "m": '<img src=x onerror="alert(2)">',
            },
        }
        md = f"```a2ui\n{json.dumps(payload)}\n```"
        html = self._render_markdown(md)
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_speech_summarizes_a2ui_block(self):
        md = (
            "루틴 안내입니다.\n\n"
            '```a2ui\n{"c":"steps","d":{"title":"아침 루틴","items":[{"k":"클렌저","v":"1펌프 세안"}]}}\n```'
        )
        spoken = clean_text_for_speech(md)
        self.assertIn("아침 루틴", spoken)
        self.assertIn("클렌저: 1펌프 세안", spoken)
        self.assertNotIn("```", spoken)

    def test_speech_handles_single_line_broken_a2ui_and_code_block(self):
        single_line = '```a2ui {"c":"callout","d":{"title":"완료","m":"배포 끝"}}```'
        spoken_single = clean_text_for_speech(single_line)
        self.assertIn("배포 끝", spoken_single)
        self.assertNotIn('{"c":', spoken_single)

        broken = '```a2ui\n{"c":"callout","d":{"m":"깨짐\n```'
        spoken_broken = clean_text_for_speech(broken)
        self.assertIn("화면의 요약 카드", spoken_broken)
        self.assertNotIn('{"c":', spoken_broken)

        title_only = '```a2ui\n{"c":"callout","d":{"title":"제목만 있음"}}\n```'
        self.assertIn("제목만 있음", clean_text_for_speech(title_only))

        code_md = "확인해 보세요.\n```python\nprint('hello')\n```"
        spoken_code = clean_text_for_speech(code_md)
        self.assertIn("코드 블록은 화면을 참고해 주세요.", spoken_code)
        self.assertNotIn("print", spoken_code)

    def test_voice_mode_prompt_follows_normal_a2ui_rules(self):
        # 음성 모드 중복 접미사 제거(일반 응답 원칙과 동일, TTS 정제는 서버 처리).
        self.assertEqual(VOICE_MODE_PROMPT_SUFFIX, "")

    def test_index_and_light_theme_tokens(self):
        with open(self.index_html, "r", encoding="utf-8") as f:
            index_src = f.read()
        self.assertIn('/css/a2ui.css', index_src)
        self.assertIn('/js/a2ui.js', index_src)
        with open(self.a2ui_css, "r", encoding="utf-8") as f:
            css_src = f.read()
        for forbidden in ("#18181b", "#09090b", "#121215", "#161B26"):
            self.assertNotIn(forbidden.lower(), css_src.lower())

    def test_selectable_steps_with_nested_actions_markup(self):
        payload = {
            "c": "steps",
            "d": {
                "id": "mail-list",
                "title": "미열람 메일",
                "selectable": True,
                "items": [
                    {"k": "카드 명세서", "id": "msg-101", "badge": "신한카드", "v": "12월 청구서"},
                    {"k": "배송 완료", "id": "msg-102", "badge": "쿠팡", "v": "세럼 도착"},
                ],
                "actions": [
                    {"lbl": "선택 메일 읽음 처리", "payload": "아래 메일을 읽음 처리해줘:\n{{selected}}", "style": "accent"},
                    {"lbl": "선택 메일 삭제", "payload": "아래 메일을 삭제해줘:\n{{selected}}", "style": "danger"},
                ],
            },
        }
        md = f"```a2ui\n{json.dumps(payload, ensure_ascii=False)}\n```"
        html = self._render_markdown(md)
        self.assertIn('data-a2ui-group="mail-list"', html)
        self.assertIn('data-a2ui-selectable="1"', html)
        self.assertIn('data-a2ui-value="msg-101"', html)
        self.assertIn('data-a2ui-with-selected="1"', html)
        self.assertIn('data-a2ui-require-selected="1"', html)
        self.assertIn("a2ui-action-btn is-danger", html)
        self.assertIn("전체 선택", html)
        self.assertIn("0개 선택됨", html)

    def test_selection_submit_behavior_and_empty_guard(self):
        if not self.node_bin:
            self.skipTest("node binary not found")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const a2uiCode = fs.readFileSync(process.argv[1], 'utf8');
const sent = [];
const toasts = [];
const sandbox = {
  escapeHtml: s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'),
  sendUserMessage: msg => sent.push(msg),
  showToast: (msg, level) => toasts.push({ msg, level }),
};
vm.createContext(sandbox);
vm.runInContext(a2uiCode, sandbox);

function makeItem(label, value, selected = false) {
  const classes = new Set(['a2ui-step-item', 'is-checkable']);
  if (selected) classes.add('is-selected');
  return {
    attrs: { 'data-a2ui-label': label, 'data-a2ui-value': value },
    classList: {
      toggle(cls, force) {
        const next = force === undefined ? !classes.has(cls) : Boolean(force);
        if (next) classes.add(cls); else classes.delete(cls);
        return next;
      },
      contains: cls => classes.has(cls),
    },
    getAttribute(k) { return this.attrs[k] || ''; },
    setAttribute(k, v) { this.attrs[k] = v; },
    querySelector: () => null,
    closest: sel => sel === '.a2ui-steps' ? card : null,
  };
}

const hintEl = { textContent: '', hidden: true };
const countEl = { textContent: '0개 선택됨' };
const toggleBtn = { textContent: '전체 선택' };
const items = [makeItem('할일 A', 'todo-1'), makeItem('할일 B', 'todo-2')];
const card = {
  getAttribute: k => k === 'data-a2ui-selectable' ? '1' : (k === 'data-a2ui-group' ? 'todo-list' : ''),
  querySelectorAll(sel) {
    if (sel === '.a2ui-step-item.is-checkable') return items;
    if (sel === '.a2ui-step-item.is-selected, .a2ui-step-item.is-done') {
      return items.filter(it => it.classList.contains('is-selected') || it.classList.contains('is-done'));
    }
    return [];
  },
  querySelector(sel) {
    if (sel === '.a2ui-selection-hint') return hintEl;
    if (sel === '.a2ui-selection-count') return countEl;
    if (sel === '.a2ui-select-all-btn') return toggleBtn;
    return null;
  },
};

const actionBtn = {
  attrs: {
    'data-a2ui-payload': '선택 할일 삭제 ({{count}}건):\n{{selected}}',
    'data-a2ui-with-selected': '1',
    'data-a2ui-require-selected': '1',
  },
  getAttribute(k) { return this.attrs[k] || ''; },
  closest: sel => sel === '.a2ui-steps' ? card : null,
};

// 1) 체크 0건일 때 제출 차단 및 피드백
sandbox.handleA2uiAction(actionBtn);
if (sent.length !== 0) throw new Error('Expected 0 sent messages when empty');
if (hintEl.hidden !== false || !toasts.length) throw new Error('Expected empty guard feedback');

// 2) 항목 1개 체크 후 제출
sandbox.toggleA2uiStep(items[0]);
if (countEl.textContent !== '1개 선택됨') throw new Error('Expected 1개 선택됨, got ' + countEl.textContent);
sandbox.handleA2uiAction(actionBtn);
if (sent.length !== 1) throw new Error('Expected 1 sent message');
if (!sent[0].includes('1건') || !sent[0].includes('- 할일 A (todo-1)')) {
  throw new Error('Unexpected payload: ' + sent[0]);
}

// 3) 전체 선택 / 전체 해제 토글
const selectAllBtn = { closest: sel => sel === '.a2ui-steps' ? card : null };
sandbox.toggleA2uiSelectAll(selectAllBtn);
if (countEl.textContent !== '2개 선택됨' || toggleBtn.textContent !== '전체 해제') {
  throw new Error('Expected all selected');
}
sandbox.toggleA2uiSelectAll(selectAllBtn);
if (countEl.textContent !== '0개 선택됨' || toggleBtn.textContent !== '전체 선택') {
  throw new Error('Expected all deselected');
}

// 4) 기존 단순 액션 버튼 하위 호환
const simpleBtn = {
  attrs: { 'data-a2ui-payload': '오늘 루틴 완료' },
  getAttribute(k) { return this.attrs[k] || ''; },
  closest: () => null,
};
sandbox.handleA2uiAction(simpleBtn);
if (sent[1] !== '오늘 루틴 완료') throw new Error('Simple action broken: ' + sent[1]);
"""
        subprocess.run([self.node_bin, "-e", script, self.a2ui_js], capture_output=True, text=True, check=True)

    def test_consecutive_jsonl_multiline_objects_render_all_cards(self):
        raw = (
            '{"c":"callout","d":{"t":"tip","title":"마스터 응답 위젯 최근 5건 페이지 전환 구현 완료","m":"상단 페이지 전환 바로 최근 5개를 전환합니다.","tags":["위젯","A2UI"]}}\n'
            '{"c":"kv","d":{"title":"핵심 반영 요약","items":[\n'
            '  {"k":"RemoteViews 제약","v":"좌우 버튼 방식 채택","badge":"제약"},\n'
            '  {"k":"백엔드 API","v":"limit=1~10 클램프","badge":"완료"}\n'
            ']}}\n'
            '{"c":"steps","d":{"title":"검증 및 배포","items":[\n'
            '  {"k":"단위 테스트","badge":"940 통과","v":"전수 통과"},\n'
            '  {"k":"재시작·푸시","badge":"PID 80998","v":"완료"}\n'
            ']}}'
        )
        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("a2ui-callout is-tip", html)
        self.assertIn("a2ui-kv", html)
        self.assertIn("a2ui-steps", html)
        self.assertIn("핵심 반영 요약", html)
        self.assertIn("검증 및 배포", html)
        self.assertNotIn("a2ui-fallback-raw", html)
        self.assertNotIn("<pre>", html)

    def test_space_separated_consecutive_objects_render(self):
        raw = (
            '{"c":"callout","d":{"t":"info","title":"첫번째","m":"내용 A"}} '
            '{"c":"kv","d":{"items":[{"k":"키","v":"값"}]}}'
        )
        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("a2ui-callout is-info", html)
        self.assertIn("첫번째", html)
        self.assertIn("a2ui-kv", html)
        self.assertIn("키", html)

    def test_partial_broken_object_renders_valid_and_fallback(self):
        raw = (
            '{"c":"callout","d":{"t":"tip","title":"정상1","m":"렌더 성공"}}\n'
            '{"c":"kv","d":{"title":"깨짐" broken <script>alert(1)</script>}}\n'
            '{"c":"steps","d":{"title":"정상2","items":[{"k":"항목","v":"설명"}]}}'
        )
        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("정상1", html)
        self.assertIn("정상2", html)
        self.assertIn("a2ui-fallback-raw", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_unclosed_fragment_followed_by_valid_object_recovers(self):
        raw = (
            '{"c":"callout","d":{"t":"warn","title":"미완성"\n'
            '{"c":"kv","d":{"title":"복구됨","items":[{"k":"상태","v":"OK"}]}}'
        )
        nodes, broken = parse_a2ui_nodes(raw)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["d"]["title"], "복구됨")
        self.assertEqual(len(broken), 1)
        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("복구됨", html)
        self.assertIn("a2ui-fallback-raw", html)

    def test_backend_parsers_accept_jsonl_and_preserve_compat(self):
        jsonl = (
            '{"c":"callout","d":{"t":"tip","title":"완료 보고","m":"모든 작업 완료"}}\n'
            '{"c":"kv","d":{"title":"요약","items":[\n'
            '  {"k":"테스트","v":"통과","badge":"OK"}\n'
            ']}}\n'
            '{"c":"steps","d":{"title":"단계","items":[\n'
            '  {"k":"병합","v":"main 반영"}\n'
            ']}}'
        )
        md = f"```a2ui\n{jsonl}\n```"
        # parser SSOT
        self.assertEqual(len(parse_a2ui_components(jsonl)), 3)
        self.assertEqual(len(parse_a2ui_components('{"components":[{"c":"callout","d":{"m":"x"}}]}')), 1)
        # widget
        blocks = extract_widget_blocks(md)
        self.assertEqual([b["type"] for b in blocks], ["callout", "header", "kv", "header", "step"])
        body = clean_widget_body(md)
        self.assertIn("완료 보고", body)
        self.assertIn("테스트 (OK): 통과", body)
        # push
        push_lines = _extract_final_a2ui_lines(md)
        self.assertIn("완료 보고", push_lines)
        self.assertTrue(any("병합" in line for line in push_lines))
        # speech
        spoken = clean_text_for_speech(md)
        self.assertIn("모든 작업 완료", spoken)
        self.assertIn("테스트: 통과", spoken)
        # memory
        mem = clean_memory_markdown(md)
        self.assertIn("완료 보고", mem)
        self.assertIn("모든 작업 완료", mem)

    def test_frontend_notification_extracts_jsonl_a2ui(self):
        if not self.node_bin:
            self.skipTest("node binary not found")
        notif_js = os.path.join(self.repo_root, "src", "bot", "web", "static", "js", "settings-notifications.js")
        raw = (
            '```a2ui\n'
            '{"c":"callout","d":{"t":"tip","title":"알림 제목","m":"알림 본문"}}\n'
            '{"c":"steps","d":{"title":"배포","items":[{"k":"푸시","v":"완료"}]}}\n'
            '```'
        )
        script = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            "const sandbox = { escapeHtml: s => String(s), window: { addEventListener: () => {}, matchMedia: () => ({ matches: false }) }, navigator: {}, document: { getElementById: () => null, addEventListener: () => {} }, localStorage: { getItem: () => null, setItem: () => {} } };\n"
            "vm.createContext(sandbox);\n"
            "vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);\n"
            "vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);\n"
            "const out = sandbox._extractFinalA2uiLinesForNotification(JSON.parse(process.argv[3]));\n"
            "process.stdout.write(JSON.stringify(out));\n"
        )
        res = subprocess.run(
            [self.node_bin, "-e", script, self.a2ui_js, notif_js, json.dumps(raw)],
            capture_output=True,
            text=True,
            check=True,
        )
        lines = json.loads(res.stdout)
        self.assertIn("알림 제목", lines)
        self.assertIn("알림 본문", lines)
        self.assertTrue(any("푸시" in line for line in lines))

    def test_flat_t_key_component_renders_and_common_prompt_preserves_wrapper(self):
        raw = (
            '{"t":"steps","title":"바로 이어서 개선할 포인트 3가지",'
            '"items":[{"k":"항목1","badge":"우선 추천","sub":"설명"}],'
            '"actions":[{"lbl":"1번 진행","payload":"1번 진행"}]}'
        )
        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("a2ui-steps", html)
        self.assertIn("바로 이어서 개선할 포인트 3가지", html)
        self.assertIn("항목1", html)
        self.assertNotIn("<pre>", html)

        # callout의 tone("tip")이 컴포넌트 타입으로 오인되지 않아야 함
        tone_only = '{"t":"tip","m":"경고"}'
        html_tone = self._render_markdown(f"```a2ui\n{tone_only}\n```")
        self.assertNotIn("a2ui-callout", html_tone)

        # common/AGENTS.md는 경량화(a2ui-cards 스킬 참조 + c/d 래퍼 규칙 유지)
        common_path = os.path.join(self.repo_root, "src", "bot", "instructions", "common", "AGENTS.md")
        with open(common_path, encoding="utf-8") as fp:
            common_md = fp.read()
        self.assertIn('{"c":"타입","d":{...}}', common_md)
        self.assertIn("a2ui-cards", common_md)
        self.assertNotIn('{"c":"callout","d":{', common_md)

        # 온디맨드 a2ui-cards 스킬에 상세 스키마와 v1.0 안내가 존재하는지 검증
        skill_path = os.path.join(
            self.repo_root, "src", "bot", "instructions", "skills", "a2ui-cards", "SKILL.md"
        )
        with open(skill_path, encoding="utf-8") as fp:
            skill_md = fp.read()
        self.assertIn('{"c":"callout","d":{', skill_md)
        self.assertIn('{"c":"steps","d":{', skill_md)
        self.assertIn("v1.0", skill_md)

    def test_v1_envelope_and_accessibility_supported(self):
        v1_payload = {
            "a2ui": "1.0",
            "agent_to_renderer": {
                "createSurface": {
                    "@catalogId": "oshyun.bot.cards.v1",
                    "components": [
                        {
                            "c": "callout",
                            "@accessibility": {"label": "배포 완료 알림"},
                            "d": {"t": "tip", "title": "v1.0 테스트", "m": "엔벨로프 정상"},
                        }
                    ],
                }
            },
        }
        raw = json.dumps(v1_payload, ensure_ascii=False)
        nodes = parse_a2ui_components(raw)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["d"]["title"], "v1.0 테스트")

        update_payload = json.dumps(
            {"updateComponents": {"components": [{"c": "kv", "d": {"items": [{"k": "버전", "v": "1.0"}]}}]}},
            ensure_ascii=False,
        )
        self.assertEqual(len(parse_a2ui_components(update_payload)), 1)

        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("a2ui-callout is-tip", html)
        self.assertIn('aria-label="배포 완료 알림"', html)
        self.assertIn("엔벨로프 정상", html)

    def test_js_string_concat_in_json_recovers_in_fe_and_be(self):
        raw = (
            '[\n'
            '  {"c":"callout","d":{"t":"tip","title":"A2UI 갱신 완료","m":"완료"}},\n'
            '  {"c":"kv","d":{"title":"핵심 변경","items":[\n'
            '    {"k":"공통·웹 지침","v":"{" + "\\"c\\":\\"타입\\",\\"d\\":{...}" + "} 규칙만 남김","badge":"경량화"},\n'
            '    {"k":"표기 보존","v":"1 + 2 = 3"}\n'
            '  ]}}\n'
            ']'
        )
        nodes, broken = parse_a2ui_nodes(raw)
        self.assertEqual(len(broken), 0)
        self.assertEqual(len(nodes), 2)
        self.assertEqual(
            nodes[1]["d"]["items"][0]["v"],
            '{"c":"타입","d":{...}} 규칙만 남김',
        )
        self.assertEqual(nodes[1]["d"]["items"][1]["v"], "1 + 2 = 3")

        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("a2ui-callout is-tip", html)
        self.assertIn("a2ui-kv", html)
        self.assertIn("규칙만 남김", html)
        self.assertIn("1 + 2 = 3", html)
        self.assertNotIn("<pre>", html)
        self.assertNotIn("a2ui-fallback-raw", html)

    def test_partial_broken_array_recovers_valid_items(self):
        raw = (
            '[\n'
            '  {"c":"callout","d":{"t":"tip","title":"정상 카드","m":"유지됨"}},\n'
            '  {"c":"kv","d":{"title":"깨짐" invalid <script>x</script>}}\n'
            ']'
        )
        nodes, broken = parse_a2ui_nodes(raw)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["d"]["title"], "정상 카드")
        self.assertEqual(len(broken), 1)

        html = self._render_markdown(f"```a2ui\n{raw}\n```")
        self.assertIn("정상 카드", html)
        self.assertIn("a2ui-fallback-raw", html)
        self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
