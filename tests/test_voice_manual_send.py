"""실시간 음성 수동 전송 모드 및 전송 트리거 키워드 제거 단위 테스트."""

import unittest
from pathlib import Path

from bot.web.speech import strip_voice_send_trigger


class TestStripVoiceSendTrigger(unittest.TestCase):
    def test_trailing_triggers_are_stripped(self):
        cases = [
            ("오늘 일정 알려줘 전송", ("오늘 일정 알려줘", True)),
            ("오늘 일정 알려줘, 전송해줘", ("오늘 일정 알려줘", True)),
            ("내일 회의 잡아줘 전송해 줘.", ("내일 회의 잡아줘", True)),
            ("메모 저장해줘 전송합니다!", ("메모 저장해줘", True)),
            ("할 일 보여줘 전송요?", ("할 일 보여줘", True)),
            ("이거 확인해줘 전송할게요", ("이거 확인해줘", True)),
            ("오늘 날씨 어때 전송해 주세요", ("오늘 날씨 어때", True)),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(strip_voice_send_trigger(raw), expected)

    def test_only_trigger_returns_empty_body(self):
        for raw in ("전송", "전송해줘", "전송해 줘.", "전송합니다!"):
            with self.subTest(raw=raw):
                self.assertEqual(strip_voice_send_trigger(raw), ("", True))

    def test_non_trigger_text_preserved(self):
        cases = [
            "이메일 전송 방법 알려줘",
            "데이터 전송 속도가 느려요",
            "파일전송",
            "오늘 할 일 정리해줘",
            "",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(strip_voice_send_trigger(raw), (raw, False))


class TestVoiceManualSendFrontendAssets(unittest.TestCase):
    def test_settings_and_voice_js_have_manual_send_support(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "src/bot/web/static/index.html").read_text(encoding="utf-8")
        core_js = (root / "src/bot/web/static/js/core.js").read_text(encoding="utf-8")
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")

        self.assertIn('id="select-voice-send-mode"', html)
        self.assertIn('value="manual"', html)
        self.assertIn("getVoiceSendMode", core_js)
        self.assertIn("voiceCommittedBuffer", core_js)
        self.assertIn("stripVoiceSendTrigger", voice_js)
        self.assertIn("dispatchCurrentVoiceTranscript", voice_js)
        self.assertIn("rec.continuous = true;", voice_js)

    def test_stt_allowed_during_generation_with_tts_echo_guard(self):
        root = Path(__file__).resolve().parent.parent
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")
        ws_js = (root / "src/bot/web/static/js/ws.js").read_text(encoding="utf-8") + "\n" + (root / "src/bot/web/static/js/ws-turn-events.js").read_text(encoding="utf-8")

        self.assertNotIn("답변 생성 중입니다. 잠시 후 말씀해 주세요.", voice_js)
        self.assertIn("if (!isRestart && currentAudio)", voice_js)
        self.assertIn("shouldPlayTts && !isVoiceRecording", ws_js)

    def test_voice_js_overlap_dedup_behavior(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")
        self.assertIn("function mergeVoiceOverlap", voice_js)
        self.assertIn("function joinVoiceSegments", voice_js)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 미설치로 JS 동작 검증 생략")

        script = (
            "const fs = require('fs');\n"
            f"const code = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/voice.js'))}, 'utf8');\n"
            "eval(code);\n"
            "const cases = [\n"
            "  [['오늘 오후에 회의가', '회의가 있어요'], '오늘 오후에 회의가 있어요'],\n"
            "  [['내일 오전 10시', '오전 10시 30분'], '내일 오전 10시 30분'],\n"
            "  [['오늘 날씨 알려줘', '오늘 날씨 알려줘'], '오늘 날씨 알려줘'],\n"
            "  [['오늘 회의', '회의록 작성'], '오늘 회의록 작성'],\n"
            "  [['오늘 날씨 어때', '내일 일정 알려줘'], '오늘 날씨 어때 내일 일정 알려줘'],\n"
            "  [['오늘 일정,', '일정 정리해줘'], '오늘 일정, 정리해줘'],\n"
            "  [['', '안녕하세요'], '안녕하세요'],\n"
            "  [['안녕하세요', ''], '안녕하세요'],\n"
            "  [['이메일 전송', '전송해줘'], '이메일 전송해줘'],\n"
            "  [['하나 둘', '둘 셋', '셋 넷'], '하나 둘 셋 넷'],\n"
            "];\n"
            "for (const [args, expected] of cases) {\n"
            "  const actual = joinVoiceSegments(...args);\n"
            "  if (actual !== expected) {\n"
            "    console.error(JSON.stringify({ args, expected, actual }));\n"
            "    process.exit(1);\n"
            "  }\n"
            "}\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

    def test_voice_edit_commands_backoff_and_manual_sync(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")
        composer_js = (root / "src/bot/web/static/js/composer.js").read_text(encoding="utf-8")

        self.assertIn("STT_RETRY_BACKOFF_MS", voice_js)
        self.assertIn("음성 인식 재연결 중…", voice_js)
        self.assertIn("syncVoiceBufferFromManualEdit", composer_js)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 미설치로 JS 동작 검증 생략")

        script = (
            "const fs = require('fs');\n"
            f"const code = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/voice.js'))}, 'utf8');\n"
            "eval(code);\n"
            "const cmdCases = [\n"
            "  ['오늘 일정 알려줘 취소', 'clear', '오늘 일정 알려줘'],\n"
            "  ['다시 말할게요', 'clear', ''],\n"
            "  ['다 지워줘', 'clear', ''],\n"
            "  ['오늘 회의 정리. 방금 거 지워줘', 'undo', '오늘 회의 정리'],\n"
            "  ['방금 말 취소', 'undo', ''],\n"
            "  ['오늘 일정 알려줘', null, '오늘 일정 알려줘'],\n"
            "  ['오늘 일정 알려줘 전송 취소', 'cancel_voice', '오늘 일정 알려줘'],\n"
            "  ['오늘 일정 알려줘 전송취소', 'cancel_voice', '오늘 일정 알려줘'],\n"
            "  ['전송 취소해줘.', 'cancel_voice', ''],\n"
            "  ['전송취소', 'cancel_voice', ''],\n"
            "];\n"
            "for (const [input, expAction, expText] of cmdCases) {\n"
            "  const got = detectVoiceEditCommand(input);\n"
            "  if (got.action !== expAction || got.text !== expText) {\n"
            "    console.error(JSON.stringify({ input, expAction, expText, got }));\n"
            "    process.exit(1);\n"
            "  }\n"
            "}\n"
            "const undoSeg = removeLastVoiceSegment('첫 번째 문장. 두 번째 문장.');\n"
            "if (undoSeg !== '첫 번째 문장.') { console.error(undoSeg); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

    def test_cancel_send_trigger_priority_in_python(self):
        for raw in ("오늘 일정 알려줘 전송 취소", "오늘 일정 알려줘 전송취소", "전송 취소", "전송취소해줘."):
            with self.subTest(raw=raw):
                self.assertEqual(strip_voice_send_trigger(raw), ("", False))

    def test_manual_edit_buffer_resolution_never_overwrites_user_edit(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")
        self.assertIn("function resolveVoiceBaseBuffer", voice_js)
        self.assertIn("lastVoiceAppliedText", voice_js)
        self.assertIn("if (!sessionLatestText) return;", voice_js)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 미설치로 JS 동작 검증 생략")

        script = (
            "const fs = require('fs');\n"
            f"const code = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/voice.js'))}, 'utf8');\n"
            "eval(code);\n"
            "const c1 = resolveVoiceBaseBuffer('오늘 회의', '내일 오전 회의', '오늘 회의');\n"
            "if (c1.base !== '내일 오전 회의' || !c1.edited) { console.error(c1); process.exit(1); }\n"
            "const c2 = resolveVoiceBaseBuffer('오늘 회의', '', '오늘 회의');\n"
            "if (c2.base !== '' || !c2.edited) { console.error(c2); process.exit(1); }\n"
            "const c3 = resolveVoiceBaseBuffer('오늘 회의', '오늘 회의', '오늘 회의');\n"
            "if (c3.base !== '오늘 회의' || c3.edited) { console.error(c3); process.exit(1); }\n"
            "const merged = joinVoiceSegments(c1.base, '정리해줘');\n"
            "if (merged !== '내일 오전 회의 정리해줘') { console.error(merged); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)


    def test_set_chat_input_text_moves_caret_to_end_when_focused(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        composer_js = (root / "src/bot/web/static/js/composer.js").read_text(encoding="utf-8")
        self.assertIn("function moveChatInputCaretToEnd", composer_js)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 미설치로 JS 동작 검증 생략")

        script = (
            "const fs = require('fs');\n"
            f"const code = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/composer.js'))}, 'utf8');\n"
            "let selectedRange = null;\n"
            "const sel = { removeAllRanges() { selectedRange = null; }, addRange(r) { selectedRange = r; } };\n"
            "const fakeInput = { tagName: 'DIV', textContent: '', innerHTML: '', scrollTop: 0, scrollHeight: 120 };\n"
            "global.document = {\n"
            "  activeElement: fakeInput,\n"
            "  getElementById: (id) => id === 'chat-input' ? fakeInput : null,\n"
            "  createRange: () => ({ target: null, toEnd: null, selectNodeContents(el) { this.target = el; }, collapse(v) { this.toEnd = !v; } }),\n"
            "};\n"
            "global.window = { getSelection: () => sel };\n"
            "eval(code);\n"
            "setChatInputText('음성 테스트');\n"
            "if (!selectedRange || selectedRange.target !== fakeInput || selectedRange.toEnd !== true) {\n"
            "  console.error('contenteditable caret failed', selectedRange);\n"
            "  process.exit(1);\n"
            "}\n"
            "if (fakeInput.scrollTop !== 120) { console.error('scroll failed'); process.exit(1); }\n"
            "selectedRange = null;\n"
            "global.document.activeElement = null;\n"
            "setChatInputText('비포커스 테스트');\n"
            "if (selectedRange !== null) { console.error('should not move caret when unfocused'); process.exit(1); }\n"
            "let taRange = null;\n"
            "const fakeTa = { tagName: 'TEXTAREA', value: '', scrollTop: 0, scrollHeight: 80, setSelectionRange(a, b) { taRange = [a, b]; } };\n"
            "global.document.activeElement = fakeTa;\n"
            "global.document.getElementById = (id) => id === 'chat-input' ? fakeTa : null;\n"
            "setChatInputText('안녕');\n"
            "if (!taRange || taRange[0] !== 2 || taRange[1] !== 2) { console.error('textarea caret failed', taRange); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

    def test_insert_chat_input_text_at_cursor_and_replace_selection(self):
        import json
        import shutil
        import subprocess

        root = Path(__file__).resolve().parent.parent
        composer_js = (root / "src/bot/web/static/js/composer.js").read_text(encoding="utf-8")
        voice_js = (root / "src/bot/web/static/js/voice.js").read_text(encoding="utf-8")
        settings_js = (root / "src/bot/web/static/js/settings-notifications.js").read_text(encoding="utf-8")
        self.assertIn("function insertChatInputTextAtCursor", composer_js)
        self.assertIn("function buildVoiceInputWithAnchors", voice_js)
        self.assertIn("insertChatInputTextAtCursor", settings_js)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 미설치로 JS 동작 검증 생략")

        script = (
            "const fs = require('fs');\n"
            f"const composerCode = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/composer.js'))}, 'utf8');\n"
            f"const voiceCode = fs.readFileSync({json.dumps(str(root / 'src/bot/web/static/js/voice.js'))}, 'utf8');\n"
            "let taRange = null;\n"
            "const fakeTa = {\n"
            "  tagName: 'TEXTAREA', value: '오늘 오후 회의', selectionStart: 3, selectionEnd: 5,\n"
            "  scrollTop: 0, scrollHeight: 80,\n"
            "  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; taRange = [a, b]; }\n"
            "};\n"
            "global.document = {\n"
            "  activeElement: fakeTa,\n"
            "  getElementById: (id) => id === 'chat-input' ? fakeTa : null,\n"
            "  createRange: () => ({}),\n"
            "};\n"
            "global.window = {};\n"
            "eval(composerCode);\n"
            "eval(voiceCode);\n"
            "// 1) 선택 영역 대체 (오후 -> 오전)\n"
            "const r1 = insertChatInputTextAtCursor('오전', { spaceWhenAppending: true });\n"
            "if (r1.text !== '오늘 오전 회의' || fakeTa.value !== '오늘 오전 회의' || taRange[0] !== 5 || taRange[1] !== 5) {\n"
            "  console.error('replace selection failed', r1, fakeTa.value, taRange); process.exit(1);\n"
            "}\n"
            "// 2) 중간 커서 삽입 (오늘 오전| 회의 -> 오늘 오전 3시 회의)\n"
            "const r2 = insertChatInputTextAtCursor(' 3시', { spaceWhenAppending: true });\n"
            "if (r2.text !== '오늘 오전 3시 회의' || taRange[0] !== 8 || taRange[1] !== 8) {\n"
            "  console.error('mid insert failed', r2, taRange); process.exit(1);\n"
            "}\n"
            "// 3) 맨 끝 커서 삽입 시 자동 공백 (오늘 회의| + 정리해줘)\n"
            "fakeTa.value = '오늘 회의'; fakeTa.selectionStart = 5; fakeTa.selectionEnd = 5;\n"
            "const r3 = insertChatInputTextAtCursor('정리해줘', { spaceWhenAppending: true });\n"
            "if (r3.text !== '오늘 회의 정리해줘' || taRange[0] !== 10 || taRange[1] !== 10) {\n"
            "  console.error('end append failed', r3, taRange); process.exit(1);\n"
            "}\n"
            "// 4) contenteditable 커서 및 선택 영역 대체\n"
            "let ceCaret = null;\n"
            "const textNode = { nodeType: 3, nodeValue: '가나다라마', textContent: '가나다라마' };\n"
            "const fakeCe = {\n"
            "  tagName: 'DIV', childElementCount: 0, textContent: '가나다라마', innerHTML: '', firstChild: textNode,\n"
            "  scrollTop: 0, scrollHeight: 40,\n"
            "  contains: (n) => n === fakeCe || n === textNode,\n"
            "  querySelector: () => null,\n"
            "};\n"
            "const activeRange = { startContainer: textNode, startOffset: 1, commonAncestorContainer: textNode, toString: () => '나다' };\n"
            "const sel = { rangeCount: 1, getRangeAt: () => activeRange, removeAllRanges() {}, addRange(r) { ceCaret = r; } };\n"
            "global.document.activeElement = fakeCe;\n"
            "global.document.getElementById = (id) => id === 'chat-input' ? fakeCe : null;\n"
            "global.document.createRange = () => {\n"
            "  const obj = { startOffset: 0, collapsed: false, selectNodeContents() {}, setEnd(_c, off) { this._end = off; }, toString() { return fakeCe.textContent.slice(0, this._end || 0); }, setStart(n, off) { this.node = n; this.startOffset = off; }, collapse(v) { this.collapsed = v; } };\n"
            "  return obj;\n"
            "};\n"
            "global.window.getSelection = () => sel;\n"
            "const r4 = insertChatInputTextAtCursor('XY', { spaceWhenAppending: true });\n"
            "if (r4.text !== '가XY라마' || fakeCe.textContent !== '가XY라마' || !ceCaret || ceCaret.startOffset !== 3) {\n"
            "  console.error('contenteditable replace failed', r4, fakeCe.textContent, ceCaret); process.exit(1);\n"
            "}\n"
            "// 5) buildVoiceInputWithAnchors\n"
            "const b1 = buildVoiceInputWithAnchors('오늘 ', '오전', ' 회의');\n"
            "if (b1.text !== '오늘 오전 회의' || b1.caret !== 5) { console.error('b1', b1); process.exit(1); }\n"
            "const b2 = buildVoiceInputWithAnchors('오늘 회의', '정리해줘', '');\n"
            "if (b2.text !== '오늘 회의 정리해줘' || b2.caret !== 10) { console.error('b2', b2); process.exit(1); }\n"
            "const b3 = buildVoiceInputWithAnchors('가나다', 'AB', '라마');\n"
            "if (b3.text !== '가나다AB라마' || b3.caret !== 5) { console.error('b3', b3); process.exit(1); }\n"
        )
        res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main()
