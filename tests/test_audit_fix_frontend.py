"""프론트엔드 JS 및 Service Worker 결함 13건 회귀 검증 테스트 (audit49)."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

WORKTREE_ROOT = Path(__file__).resolve().parents[1]
JS_DIR = WORKTREE_ROOT / "src" / "bot" / "web" / "static" / "js"
SW_PATH = WORKTREE_ROOT / "src" / "bot" / "web" / "static" / "sw.js"


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestAudit49FrontendFixes(unittest.TestCase):
    """13건 전수 수정 항목에 대한 런타임 및 계약 회귀 테스트."""

    def test_01_live_stream_buffer_isolated_by_room_and_reset_on_select(self) -> None:
        """[1] 방별 라이브 스트림 버퍼 격리, selectRoom 시 리셋, isCurrentRoom일 때만 flush."""
        md_path = str(JS_DIR / "markdown.js")
        result = _run_node(
            f"""
const fs = require('fs');
const vm = require('vm');
let rafSeq = 0;
const rafMap = new Map();
const cancelled = [];
const streamEl = {{
  style: {{}},
  innerHTML: '',
  classes: new Set(),
  classList: {{
    toggle(c, v) {{ if (v) streamEl.classes.add(c); else streamEl.classes.delete(c); }},
    remove(c) {{ streamEl.classes.delete(c); }},
  }},
}};
const sandbox = {{
  currentRoomId: 'room-A',
  document: {{
    getElementById(id) {{ return id === 'live-stream-md' ? streamEl : null; }},
  }},
  escapeHtml: (s) => String(s || ''),
  scrollToBottomIfNear: () => {{}},
  requestAnimationFrame: (cb) => {{ const id = ++rafSeq; rafMap.set(id, cb); return id; }},
  cancelAnimationFrame: (id) => {{ cancelled.push(id); rafMap.delete(id); }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(md_path)}, 'utf8'), sandbox);

// room-A 스트리밍 시작
sandbox.updateLiveStreamMarkdownDom('Hello Room A', 'room-A');
// room-B로 전환 후 리셋
sandbox.resetLiveStreamBuffer();
sandbox.currentRoomId = 'room-B';
// 이전 room-A용 flush가 room-B DOM을 오염시키지 않아야 함
sandbox.updateLiveStreamMarkdownDom('Room B Text', 'room-B');
sandbox.flushLiveStreamBuffer('room-A');
const bDomBeforeFlush = streamEl.innerHTML;
sandbox.flushLiveStreamBuffer('room-B');
const bDomAfterFlush = streamEl.innerHTML;

console.log(JSON.stringify({{
  cancelledCount: cancelled.length,
  bDomBeforeFlush,
  bDomAfterFlush,
}}));
"""
        )
        self.assertGreaterEqual(result["cancelledCount"], 1)
        self.assertEqual(result["bDomBeforeFlush"], "")
        self.assertIn("Room B Text", result["bDomAfterFlush"])

        rooms_ui_src = (JS_DIR / "rooms-ui.js").read_text(encoding="utf-8")
        self.assertIn("resetLiveStreamBuffer()", rooms_ui_src)
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        self.assertNotIn("if (typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer();", ws_src)
        self.assertIn("if (isCurrentRoom && typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer(targetRoom.id);", ws_src)

    def test_02_stale_job_guards_and_steer_job_reset(self) -> None:
        """[2] steer 시 oldJobId terminal+초기화, error/cancelled/result stale job 일괄 차단."""
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        # _handleWsTurnSteered: oldJobId terminal + jobId = ''
        self.assertIn("const oldJobId = liveState.jobId ? String(liveState.jobId) : '';", ws_src)
        self.assertIn("markJobTerminal(oldJobId);", ws_src)
        self.assertIn("liveState.jobId = '';", ws_src)
        # _handleWsTurnCancelled & _handleWsTurnError: isStaleJob guard
        self.assertGreaterEqual(
            ws_src.count("const isStaleJob = Boolean(data.jobId && liveState.jobId && data.jobId !== liveState.jobId);"),
            2,
        )
        # _handleWsTurnResult: isStaleJobResult at top before chip updates
        res_start = ws_src.index("function _handleWsTurnResult(")
        res_body = ws_src[res_start : res_start + 1200]
        self.assertLess(res_body.index("isStaleJobResult"), res_body.index("updateSubAgentChipsStatus"))
        self.assertLess(res_body.index("if (isStaleJobResult)"), res_body.index("flushLiveStreamBuffer"))

    def test_03_and_06_extract_slot_metadata_pure_and_no_15s_clock_heuristic(self) -> None:
        """[3,6] extractSlotMetadata에서 15000ms 휴리스틱 및 roomLiveStates 변이 제거, parseTimestampMs 적용."""
        sub_path = str(JS_DIR / "messages-subagents.js")
        sub_src = Path(sub_path).read_text(encoding="utf-8")
        self.assertNotIn("isSlotAgedOut", sub_src)
        self.assertNotIn("<= 15000", sub_src)
        self.assertNotIn("> 15000", sub_src)

        result = _run_node(
            f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{
  CORE_ROOM_ID: '__core__',
  EXPERT_VAULT_ROOM_ID: '__expert_vault__',
  EXPERT_CODING_ROOM_ID: '__expert_coding__',
  EXPERT_GENERAL_ROOM_ID: '__expert_general__',
  getCurrentRoom: () => null,
  getAssistantDisplayInfo: () => ({{ name: '서브', badge: '', color: '' }}),
  escapeHtml: (s) => String(s || ''),
  parseTimestampMs: (v) => {{
    if (typeof v === 'string') return Date.parse(v) || 0;
    const n = Number(v || 0);
    return n > 0 ? (n < 1e12 ? n * 1000 : n) : 0;
  }},
  filterToolSteps: (s) => Array.isArray(s) ? s : [],
  getChildAgentRoomId: (m) => m.bypassedFromRoomId || '',
  getRoomById: (id) => id === 'room-sub-1' ? {{ id: 'room-sub-1', status: 'completed', title: '서브' }} : null,
  roomLiveStates: {{
    'room-sub-1': {{ isRunning: true, taskId: 'task-1', feed: '실행 중' }},
  }},
  serverStatus: {{ activeRuns: [] }},
  latestMasterTasks: [{{ id: 'task-1', roomId: 'room-sub-1', status: 'running' }}],
  isOptimisticRunPending: () => false,
  clearRoomLiveState: () => {{ throw new Error('must not mutate live state in pure render'); }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(sub_path)}, 'utf8'), sandbox);

const meta = sandbox.extractSlotMetadata({{
  isSlotPlaceholder: true,
  slotTaskId: 'task-1',
  bypassedFromRoomId: 'room-sub-1',
  text: '',
  createdAt: '2026-01-01T00:00:00Z', // 아주 오래된 ISO 시각이어도 15s 휴리스틱으로 조기 종료되면 안 됨
  steps: [{{ kind: 'subagent_bypass', roomId: 'room-sub-1', taskId: 'task-1', status: 'running' }}],
}});
console.log(JSON.stringify({{
  isSlotPending: meta.isSlotPending,
  stillRunning: sandbox.roomLiveStates['room-sub-1'].isRunning,
}}));
"""
        )
        self.assertTrue(result["isSlotPending"])
        self.assertTrue(result["stillRunning"])

        # [3] rooms-sync keepOptimistic uses optimisticPendingAt
        sync_src = (JS_DIR / "rooms-sync.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "rooms-history.js").read_text(encoding="utf-8")
        self.assertNotIn("live.startedAt > reqStartedAt", sync_src)
        self.assertNotIn("staleLive.startedAt > reqStartedAt", sync_src)
        self.assertIn("Number(live.optimisticPendingAt || 0) > reqStartedAt", sync_src)
        self.assertIn("Number(staleLive.optimisticPendingAt || 0) > reqStartedAt", sync_src)

        # [3] rooms-ui renderMasterSubtaskTree uses getRoomTimestamp(r)
        ui_src = (JS_DIR / "rooms-ui.js").read_text(encoding="utf-8")
        self.assertIn("getRoomTimestamp(r)", ui_src)

        # [6] _finalizeSubagentLiveState uses taskId ? t.id === taskId : t.roomId === subRoomId
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        self.assertIn("const matched = cleanTaskId ? (t.id === cleanTaskId) : (t.roomId === subRoomId);", ws_src)
        # [6] resolveChatRoomStatus must not mutate checkLive.isRunning or call _clearLiveStateSafe
        chips_src = (JS_DIR / "ws-chips.js").read_text(encoding="utf-8")
        rc_start = chips_src.index("function resolveChatRoomStatus(")
        rc_end = chips_src.index("\nfunction ", rc_start + 1)
        rc_body = chips_src[rc_start:rc_end]
        self.assertNotIn("checkLive.isRunning = false", rc_body)
        self.assertNotIn("_clearLiveStateSafe(", rc_body)

    def test_04_and_11_async_race_guards_in_rooms_ui(self) -> None:
        """[4,11] selectRoom 및 openThreadPanel의 await 직후 stale 가드 확인."""
        ui_src = (JS_DIR / "rooms-ui.js").read_text(encoding="utf-8")
        thread_src = (JS_DIR / "thread-panel.js").read_text(encoding="utf-8")
        self.assertIn("await loadChatHistoryFromServer(roomId, room ? room.sessionId : null);\n  }\n  if (currentRoomId !== roomId) return;", ui_src)
        self.assertIn("await syncRoomsWithServer();\n        if (_threadReqCounter !== reqSeq) return;", thread_src)

    def test_05_visibilitychange_no_rollback_and_single_debounced_sync(self) -> None:
        """[5] visibilitychange 강제 롤백 제거 및 단일 디바운스 동기화 통합."""
        init_src = (JS_DIR / "init.js").read_text(encoding="utf-8")
        self.assertNotIn("currentRoomId = preservedRoomId;", init_src)
        self.assertIn("triggerAppLifecycleRoomSync", init_src)

        sync_src = (JS_DIR / "usage-quota.js").read_text(encoding="utf-8")
        self.assertIn("function triggerAppLifecycleRoomSync(", sync_src)
        # initUsagePolling에서 중복 visibilitychange/pageshow 리스너 제거 확인
        poll_start = sync_src.index("function initUsagePolling()")
        poll_body = sync_src[poll_start:]
        self.assertNotIn("addEventListener('visibilitychange'", poll_body)
        self.assertNotIn("addEventListener('pageshow'", poll_body)

    def test_07_sse_snapshot_unified_and_pending_queue_context_preserved(self) -> None:
        """[7] SSE snapshot -> applyActiveRunsSnapshot 일원화, pendingChatQueue 컨텍스트 보존."""
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        sse_start = ws_src.index("function _connectSseFallback()")
        sse_end = ws_src.index("function _clearWsTimers()", sse_start)
        sse_body = ws_src[sse_start:sse_end]
        self.assertIn("applyActiveRunsSnapshot(parsed.activeRuns, true)", sse_body)
        self.assertIn("sendOptions: queued.sendOptions || null", ws_src)
        self.assertIn("replyContext: queued.replyContext || null", ws_src)

        composer_src = (JS_DIR / "composer.js").read_text(encoding="utf-8")
        self.assertIn("sendOptions: Object.keys(capturedOpts).length > 0 ? capturedOpts : null", composer_src)
        self.assertIn("replyContext: capturedReplyCtx", composer_src)

    def test_08_optimistic_client_msg_id_protection_unread_and_pin_persistence(self) -> None:
        """[8] upsertRoomMessage clientMsgId 보호, unread 보존, pinned 영속화."""
        ws_path = str(JS_DIR / "ws.js")
        result = _run_node(
            f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{
  WebSocket: {{ OPEN: 1, CONNECTING: 0 }},
  location: {{ protocol: 'http:', host: 'localhost' }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(ws_path)}, 'utf8'), sandbox);

const room = {{
  id: 'room-1',
  messages: [
    {{ clientMsgId: 'c-old', sender: 'user', role: 'user', text: '응' }},
  ],
}};
// 다른 clientMsgId를 가진 새 메시지는 텍스트가 같아도 기존 메시지를 덮어쓰면 안 됨
sandbox.upsertRoomMessage(room, {{ id: 101, clientMsgId: 'c-new', sender: 'user', role: 'user', text: '응' }});
console.log(JSON.stringify({{ count: room.messages.length, ids: room.messages.map(m => m.clientMsgId) }}));
"""
        )
        self.assertEqual(result["count"], 2)
        self.assertEqual(set(result["ids"]), {"c-old", "c-new"})

        sync_src = (JS_DIR / "rooms-sync.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "rooms-history.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "rooms-selection.js").read_text(encoding="utf-8")
        self.assertIn("unread: Boolean(sRoom.unread !== undefined ? sRoom.unread : (prevMeta && prevMeta.unread))", sync_src)
        self.assertIn("PINNED_ROOMS_STORAGE_KEY", sync_src)
        self.assertIn("persistedPinnedIds.has(canonId)", sync_src)

    def test_09_live_state_key_migration_and_toast_parent_agent_id(self) -> None:
        """[9] roomLiveStates 키 이전 시 oldRoomId 삭제, showToast parentAgentId 사용."""
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        self.assertRegex(ws_src, r"roomLiveStates\[data\.sessionId\] = roomLiveStates\[oldRoomId\];\s+delete roomLiveStates\[oldRoomId\];")
        sync_src = (JS_DIR / "toast-clipboard.js").read_text(encoding="utf-8")
        self.assertNotIn("targetRoom.parentId", sync_src)
        self.assertIn("targetRoom && targetRoom.parentAgentId && typeof openThreadPanel === 'function'", sync_src)

    def test_10_composer_captures_context_before_upload_and_refreshes_send_ts(self) -> None:
        """[10] uploadPendingAttachments 전 컨텍스트 캡처 및 socket.send 직전 타임스탬프 갱신."""
        composer_src = (JS_DIR / "composer.js").read_text(encoding="utf-8")
        cap_idx = composer_src.index("const capturedSourceRoomId =")
        up_idx = composer_src.index("await uploadPendingAttachments()")
        send_idx = composer_src.index("socket.send(JSON.stringify(")
        ts_idx = composer_src.index("lsBeforeSend.optimisticPendingAt = dispatchTs;")
        self.assertLess(cap_idx, up_idx)
        self.assertLess(up_idx, ts_idx)
        self.assertLess(ts_idx, send_idx)

    def test_12_container_assigned_flat_bucket_key_and_turn_sort(self) -> None:
        """[12] matchPendingLive 제거, bucketKey에 roomId 포함, groupEntriesIntoTurns 타이브레이커."""
        ws_src = (JS_DIR / "ws.js").read_text(encoding="utf-8") + "\n" + (JS_DIR / "ws-turn-events.js").read_text(encoding="utf-8")
        self.assertNotIn("matchPendingLive", ws_src)

        flat_path = str(JS_DIR / "messages-flat-timeline.js")
        flat_render_path = str(JS_DIR / "messages-flat-render.js")
        turn_groups_path = str(JS_DIR / "messages-turn-groups.js")
        turns_path = str(JS_DIR / "messages-turns.js")
        result = _run_node(
            f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{
  window: {{}},
  parseTimestampMs: (v) => {{
    if (typeof v === 'string') return Date.parse(v) || 0;
    const n = Number(v || 0);
    return n > 0 ? (n < 1e12 ? n * 1000 : n) : 0;
  }},
  getChildAgentRoomId: () => '',
  isSubAgentSlotMessage: () => false,
  isSubAgentReportMessage: () => false,
  extractSlotMetadata: () => null,
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({json.dumps(flat_path)}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({json.dumps(flat_render_path)}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({json.dumps(turn_groups_path)}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({json.dumps(turns_path)}, 'utf8'), sandbox);

const entries = [
  {{ m: {{ id: 1, sender: 'user', text: '질문' }}, idx: 0 }},
  {{ m: {{ id: 2, sender: 'assistant', text: '답변' }}, idx: 1 }},
];
const resolved = sandbox.resolveFlatQuestionBucket(entries[1].m, 1, entries, new Map(), 1, 'room-xyz');

// 동률 createdAt 정렬 타이브레이커 검증 (firstMsgId 기준)
const tiedEntries = [
  {{ m: {{ id: 20, sender: 'user', text: '두번째', groupId: 'g2', createdAt: 1700000000 }}, idx: 0 }},
  {{ m: {{ id: 10, sender: 'user', text: '첫번째', groupId: 'g1', createdAt: 1700000000 }}, idx: 1 }},
];
const turns = sandbox.groupEntriesIntoTurns(tiedEntries);
const collapsedOldIso = sandbox.isTurnCollapsed('room-xyz', 't1', '2020-01-01T00:00:00Z');
const collapsedNowIso = sandbox.isTurnCollapsed('room-xyz', 't2', new Date().toISOString());

console.log(JSON.stringify({{
  bucketKey: resolved.bucketKey,
  sortedGroups: turns.map(t => t.groupId),
  collapsedOldIso,
  collapsedNowIso,
}}));
"""
        )
        self.assertEqual(result["bucketKey"], "room-xyz:u:0")
        self.assertEqual(result["sortedGroups"], ["g1", "g2"])
        self.assertTrue(result["collapsedOldIso"])
        self.assertFalse(result["collapsedNowIso"])

    def test_13_sw_no_navigate_room_postmessage_hijack(self) -> None:
        """[13] sw.js에서 navigate 요청의 강제 NAVIGATE_ROOM postMessage 제거 확인."""
        sw_src = SW_PATH.read_text(encoding="utf-8")
        fetch_start = sw_src.index("self.addEventListener('fetch'")
        push_start = sw_src.index("self.addEventListener('push'")
        fetch_body = sw_src[fetch_start:push_start]
        self.assertNotIn("NAVIGATE_ROOM", fetch_body)
        self.assertNotIn("event.request.mode === 'navigate'", fetch_body)


if __name__ == "__main__":
    unittest.main()
