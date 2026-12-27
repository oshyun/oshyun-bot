"""하위 에이전트 → 마스터 실시간 SSE 스트림 및 점진적 A2UI 렌더링 단위 테스트."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import unittest
from unittest.mock import MagicMock, patch

import bot.web.runtime_state as runtime_state
from bot.web.ws import handle_stream_sse

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_JS_DIR = os.path.join(ROOT_DIR, "src", "bot", "web", "static", "js")


class TestBackendSseStream(unittest.IsolatedAsyncioTestCase):
    async def test_broadcast_fans_out_to_sse_subscribers_with_room_filter(self):
        sub_all = runtime_state.register_sse_subscriber()
        sub_filtered = runtime_state.register_sse_subscriber({"room-child-1"})
        try:
            await runtime_state.broadcast_ws_json({
                "type": "stream_delta",
                "roomId": "room-child-1",
                "delta": "안녕하세요",
            })
            await runtime_state.broadcast_ws_json({
                "type": "stream_delta",
                "roomId": "room-other",
                "delta": "다른방",
            })

            q_all, _ = sub_all
            q_filt, _ = sub_filtered
            ev1 = q_all.get_nowait()
            ev2 = q_all.get_nowait()
            self.assertEqual(ev1["roomId"], "room-child-1")
            self.assertEqual(ev1["delta"], "안녕하세요")
            self.assertEqual(ev2["roomId"], "room-other")

            f1 = q_filt.get_nowait()
            self.assertEqual(f1["roomId"], "room-child-1")
            self.assertTrue(q_filt.empty())
        finally:
            runtime_state.unregister_sse_subscriber(sub_all)
            runtime_state.unregister_sse_subscriber(sub_filtered)

    async def test_handle_stream_sse_emits_snapshot_and_live_deltas(self):
        written_chunks: list[bytes] = []

        class _FakeStreamResponse:
            def __init__(self, status=200, headers=None):
                self.status = status
                self.headers = headers or {}
                self.prepared = False

            async def prepare(self, req):
                self.prepared = True

            async def write(self, data: bytes):
                written_chunks.append(data)
                if len(written_chunks) >= 2:
                    raise asyncio.CancelledError()

            async def write_eof(self):
                return None

        req = MagicMock()
        req.match_info = {"room_id": "room-sub-9"}
        req.query = {}

        async def _emit_soon():
            await asyncio.sleep(0.02)
            await runtime_state.broadcast_ws_json({
                "type": "stream_delta",
                "roomId": "room-sub-9",
                "taskId": "mt-9",
                "delta": "실시간 델타",
            })

        with patch("bot.web.ws.web.StreamResponse", _FakeStreamResponse), patch.object(
            runtime_state,
            "build_active_runs_payload",
            return_value=[{"roomId": "room-sub-9", "isRunning": True, "streamText": "초기 텍스트"}],
        ):
            sender = asyncio.create_task(_emit_soon())
            resp = await handle_stream_sse(req)
            await sender

        self.assertEqual(resp.headers.get("Content-Type"), "text/event-stream; charset=utf-8")
        combined = b"".join(written_chunks).decode("utf-8")
        self.assertIn("event: snapshot", combined)
        self.assertIn("초기 텍스트", combined)
        self.assertIn("event: stream_delta", combined)
        self.assertIn("실시간 델타", combined)


class TestFrontendProgressiveA2uiAndMasterSlot(unittest.TestCase):
    def test_progressive_a2ui_and_master_live_slot_markdown_rendering(self):
        script = f"""
const fs = require('fs');
const vm = require('vm');

const ctx = vm.createContext({{
  console,
  window: {{}},
  escapeHtml: (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  sanitizeUrl: (u) => u,
  roomLiveStates: {{}},
  getRoomById: () => null,
  ICONS: {{ spark: '', file: '', edit: '', search: '', terminal: '', globe: '', folder: '', tool: '', brain: '' }},
}});

vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "a2ui.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "markdown.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-flat-timeline.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-flat-render.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-turn-groups.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-turns.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-subagent-parse.js"))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(os.path.join(STATIC_JS_DIR, "messages-subagents.js"))}, 'utf8'), ctx);

// 1. 스트리밍 중 미완결 A2UI 배열: 앞 2개 카드는 즉시 렌더링, 3번째 미완결 카드는 tail 스켈레톤
const partialA2ui = '```a2ui\\n[{{"c":"callout","d":{{"title":"완료된 요약","msg":"먼저 그려짐"}}}},{{"c":"metrics","d":{{"items":[{{"l":"진행","v":"2/3"}}]}}}},{{"c":"steps","d":{{"title":"아직 스트리밍중';
const mdHtml = ctx.formatMarkdown('실시간 서문입니다.\\n\\n' + partialA2ui);
if (!mdHtml.includes('완료된 요약')) throw new Error('callout not progressively rendered');
if (!mdHtml.includes('2/3')) throw new Error('metrics not progressively rendered');
if (!mdHtml.includes('is-streaming-tail')) throw new Error('streaming tail skeleton missing');

// 2. 아직 첫 객체도 미완결인 A2UI 블록은 기본 스켈레톤 유지
const veryEarlyHtml = ctx.formatMarkdown('```a2ui\\n[{{"c":"callout","d":{{"title":"미완');
if (!veryEarlyHtml.includes('a2ui-skeleton') || veryEarlyHtml.includes('is-streaming-tail')) {{
  throw new Error('early skeleton mismatch');
}}

// 3. 마스터 대기 슬롯이 220자 평문 자르기 대신 풀 마크다운 + A2UI 를 실시간 렌더링하는지 검증
ctx.roomLiveStates['room-sub-1'] = {{
  isRunning: true,
  taskId: 'mt-1',
  steps: [{{ title: 'read_file: note.md', status: 'done' }}],
  streamText: '## 실시간 분석 결과\\n\\n' + partialA2ui,
}};
const slotHtml = ctx._buildSlotLivePreviewHtml('room-sub-1', 'mt-1');
if (!slotHtml.includes('slot-live-stream-rendered')) throw new Error('full markdown live container missing');
if (!slotHtml.includes('완료된 요약')) throw new Error('A2UI card missing inside master live slot');
if (!slotHtml.includes('실시간 분석 결과')) throw new Error('heading missing inside master live slot');

// 4. A2UI 카드 내부 클릭 시 슬롯 네비게이션 차단 가드 검증
const fakeA2uiTarget = {{ closest: (sel) => sel.includes('.a2ui-card') ? {{}} : null }};
const fakeHeaderTarget = {{ closest: () => null }};
if (!ctx._isSlotInteractiveClickTarget(fakeA2uiTarget)) throw new Error('a2ui click guard failed');
if (ctx._isSlotInteractiveClickTarget(fakeHeaderTarget)) throw new Error('header should remain clickable');

// 5. steer 재실행 시 이전 턴의 방향 전환 메시지가 새 실행 중 슬롯 실시간 미리보기로 중복 노출되지 않아야 함
ctx.getRoomById = (id) => id === 'room-steer-dup' ? {{
  id: 'room-steer-dup',
  messages: [
    {{ id: 11, sender: 'assistant', role: 'assistant', text: '🔄 후속 지시(steer)로 방향이 전환되었습니다.' }}
  ]
}} : null;
ctx.roomLiveStates['room-steer-dup'] = {{
  isRunning: true,
  taskId: 'mt-steer-2',
  asstMsgId: 22,
  steps: [{{ title: 'read_file: AppPrefs.kt', status: 'running' }}],
  streamText: '',
}};
const steerSlotHtml = ctx._buildSlotLivePreviewHtml('room-steer-dup', 'mt-steer-2');
if (steerSlotHtml.includes('방향이 전환') || steerSlotHtml.includes('slot-live-stream-rendered')) {{
  throw new Error('stale previous turn steer message leaked into active slot preview: ' + steerSlotHtml);
}}
if (steerSlotHtml !== '') throw new Error('preview body should stay empty when only running tool exists (shown in top single line): ' + steerSlotHtml);

// 6. steer 안내 문구는 🔄 이모지 대신 깔끔한 SVG pill(.steer-notice-row)로 렌더링되어야 함
const steerNoticeHtml = ctx.tryBuildSteerNoticeHtml('🔄 **[위젯 작업]** 후속 지시(steer)로 방향 전환되었습니다.');
if (!steerNoticeHtml.includes('steer-notice-row') || !steerNoticeHtml.includes('<svg')) {{
  throw new Error('steer notice SVG pill missing: ' + steerNoticeHtml);
}}
if (steerNoticeHtml.includes('🔄')) {{
  throw new Error('legacy emoji should be stripped from steer notice: ' + steerNoticeHtml);
}}
console.log('ALL_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("ALL_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
