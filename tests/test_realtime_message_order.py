"""test_realtime_message_order.py — 실시간 수신 중 마스터/워커 메시지 순서 역전 방지 검증."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_JS = ROOT / "src" / "bot" / "web" / "static" / "js"


class TestRealtimeMessageOrder(unittest.TestCase):
    """실시간 upsertRoomMessage ID 오름차순 삽입 및 liveRow 배치 검증."""

    def test_js_syntax_valid(self) -> None:
        for fname in ("ws.js", "ws-turn-events.js", "messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages-context-menu.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js", "rooms-sync.js", "rooms-history.js"):
            res = subprocess.run(
                ["node", "--check", str(STATIC_JS / fname)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"{fname} syntax error: {res.stderr}")

    def test_upsert_room_message_orders_by_numeric_id(self) -> None:
        ws_path = STATIC_JS / "ws.js"
        script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const fnStart = src.indexOf('function getQueuedMessagesCount(');
const fnEnd = src.indexOf('function renumberQueuedMessages(');
if (fnStart === -1 || fnEnd === -1) throw new Error('Target functions not found');
const slice = src.slice(fnStart, fnEnd);

const ctx = { console };
vm.createContext(ctx);
vm.runInContext(slice, ctx);

// 1. user(100) -> slot(102) -> master(101)
const room1 = { messages: [] };
ctx.upsertRoomMessage(room1, { id: 100, role: 'user', sender: 'user', text: '질문' }, { beforeQueued: true });
ctx.upsertRoomMessage(room1, { id: 102, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', isSlotPlaceholder: true, text: '' }, { beforeQueued: true });
ctx.upsertRoomMessage(room1, { id: 101, role: 'assistant', sender: 'assistant', text: '하위 작업을 시작했습니다.' }, { beforeQueued: true, updateTimestamp: true });

// 2. 대기열(queued) 메시지는 항상 맨 뒤에 유지
ctx.upsertRoomMessage(room1, { clientMsgId: 'q1', role: 'user', sender: 'user', text: '대기 질문', queued: true });
ctx.upsertRoomMessage(room1, { id: 103, role: 'assistant', sender: 'assistant', text: '후속 보고' }, { beforeQueued: true });

// 3. id 없이 먼저 들어온 메시지가 추후 id=101 을 부여받을 때 재정렬
const room2 = { messages: [] };
ctx.upsertRoomMessage(room2, { id: 100, role: 'user', sender: 'user', text: '질문' }, { beforeQueued: true });
ctx.upsertRoomMessage(room2, { clientMsgId: 'm-pending', role: 'assistant', sender: 'assistant', text: '' }, { beforeQueued: true });
ctx.upsertRoomMessage(room2, { id: 102, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', isSlotPlaceholder: true, text: '' }, { beforeQueued: true });
ctx.upsertRoomMessage(room2, { id: 101, clientMsgId: 'm-pending', role: 'assistant', sender: 'assistant', text: '완료' }, { beforeQueued: true });

console.log(JSON.stringify({
  ids1: room1.messages.map(m => m.id || m.clientMsgId),
  ids2: room2.messages.map(m => m.id || m.clientMsgId),
}));
"""
        res = subprocess.run(
            ["node", "-e", script, str(ws_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["ids1"], [100, 101, 102, 103, "q1"])
        self.assertEqual(data["ids2"], [100, 101, 102])

    def test_live_row_mounts_before_higher_id_entries(self) -> None:
        messages_src = (STATIC_JS / "messages-turns.js").read_text(encoding="utf-8")
        rooms_sync_src = (STATIC_JS / "rooms-sync.js").read_text(encoding="utf-8") + "\n" + (STATIC_JS / "rooms-history.js").read_text(encoding="utf-8")

        self.assertIn("liveInsertBeforeNode", messages_src)
        self.assertIn("turnBody.insertBefore(liveRow, liveInsertBeforeNode)", messages_src)
        self.assertIn("activeEntries.findIndex", messages_src)
        self.assertIn("serverMsgs.findIndex", rooms_sync_src)


if __name__ == "__main__":
    unittest.main()
