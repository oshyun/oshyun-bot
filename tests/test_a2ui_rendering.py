"""A2UI 선언적 UI 렌더러·스트리밍 스켈레톤·XSS 방어·TTS 요약 테스트."""

import json
import os
import shutil
import subprocess
import unittest

from bot.web.speech import clean_text_for_speech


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


if __name__ == "__main__":
    unittest.main()
