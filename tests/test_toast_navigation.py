"""test_toast_navigation.py — 작업 토스트 클릭 시 해당 대화방 이동 및 닫기 버튼 분리 검증."""

import os
import shutil
import subprocess
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STATIC_DIR = os.path.join(_REPO_ROOT, "src", "bot", "web", "static")


class TestToastRoomClickNavigation(unittest.TestCase):
    """작업 알림 토스트 클릭 시 대상 대화방 이동 및 UX/이벤트 격리 검증."""

    def setUp(self):
        self.css_path = os.path.join(_STATIC_DIR, "css", "views-modals.css")
        self.base_css_path = os.path.join(_STATIC_DIR, "css", "base.css")
        self.responsive_css_path = os.path.join(_STATIC_DIR, "css", "responsive.css")
        self.sync_path = os.path.join(_STATIC_DIR, "js", "toast-clipboard.js")
        self.ws_path = os.path.join(_STATIC_DIR, "js", "ws.js")
        self.ws_turn_events_path = os.path.join(_STATIC_DIR, "js", "ws-turn-events.js")
        self.memory_path = os.path.join(_STATIC_DIR, "js", "master-memory.js")
        self.html_path = os.path.join(_STATIC_DIR, "index.html")

        with open(self.css_path, "r", encoding="utf-8") as f:
            self.css = f.read()
        with open(self.base_css_path, "r", encoding="utf-8") as f:
            self.base_css = f.read()
        with open(self.responsive_css_path, "r", encoding="utf-8") as f:
            self.responsive_css = f.read()
        with open(self.sync_path, "r", encoding="utf-8") as f:
            self.sync_js = f.read()
        with open(self.ws_path, "r", encoding="utf-8") as f:
            self.ws_js = f.read()
        with open(self.ws_turn_events_path, "r", encoding="utf-8") as f:
            self.ws_js += "\n" + f.read()
        with open(self.memory_path, "r", encoding="utf-8") as f:
            self.memory_js = f.read()
        with open(self.html_path, "r", encoding="utf-8") as f:
            self.html = f.read()

    def test_css_toast_tokens_and_visibility(self):
        """토스트 전용 디자인 토큰(라이트 화이트톤 SSOT) 및 시인성/대비 스타일 정의 검증."""
        # base.css 라이트 모드 토큰 SSOT
        self.assertIn("--toast-bg:", self.base_css)
        self.assertIn("--toast-border:", self.base_css)
        self.assertIn("--toast-text:", self.base_css)
        self.assertIn("--toast-shadow:", self.base_css)
        self.assertIn("color-scheme: light;", self.base_css)

        # 화이트톤 통일 원칙: 임의 다크 모드 오버라이드 제거 검증
        self.assertNotIn("@media (prefers-color-scheme: dark)", self.base_css)

        # views-modals.css에서 하드코딩된 밝은 배경 대신 토큰 사용 검증
        self.assertNotIn("background: rgba(255, 255, 255, 0.88);", self.css)
        self.assertIn("background: var(--toast-bg);", self.css)
        self.assertIn("color: var(--toast-text);", self.css)
        self.assertIn("border: 1px solid var(--toast-border);", self.css)
        self.assertIn("box-shadow: var(--toast-shadow);", self.css)
        self.assertIn(".toast-message", self.css)

        # 모바일 Safe-area 및 반응형 폭 검증
        self.assertIn("safe-area-inset-bottom", self.responsive_css)

    def test_css_toast_clickable_and_hover_styles(self):
        """토스트 표시 시 pointer-events 활성화 및 클릭 가능 토스트 호버 스타일 존재 검증."""
        self.assertIn("#toast.show", self.css)
        self.assertIn("pointer-events: auto", self.css)
        self.assertIn("#toast.clickable", self.css)
        self.assertIn("cursor: pointer", self.css)
        self.assertIn("#toast.clickable:hover", self.css)
        self.assertIn(".toast-action-badge", self.css)
        self.assertIn(".toast-close-btn", self.css)

    def test_rooms_sync_toast_implementation(self):
        """showToast 확장 구현(targetRoomId/taskId 매핑, openRoom/selectRoom 연동, stopPropagation 분리)."""
        self.assertIn("function showToast(msg, options = {})", self.sync_js)
        self.assertIn("findRoomIdByTaskId", self.sync_js)
        self.assertIn("window.openRoom", self.sync_js)
        self.assertIn("toast.classList.add('clickable')", self.sync_js)
        self.assertIn("selectRoom(targetRoomId)", self.sync_js)
        self.assertIn("openRoom(targetRoomId)", self.sync_js)
        # 닫기 버튼 stopPropagation 확인
        self.assertIn("e.stopPropagation()", self.sync_js)
        self.assertIn("hideToast()", self.sync_js)

    def test_ws_events_pass_room_id_to_toast(self):
        """웹소켓 하위 세션 생성·시작 토스트는 제거되고, 답변 도착·실행 오류·스케줄러 공지에서는 roomId가 전달되는지 검증."""
        # 하위 세션 생성 (byOrchestrator) 및 하위 작업 시작 (started) 토스트 제거 검증
        self.assertNotIn("showToast(`${creatorLabel}가 새 세션", self.ws_js)
        self.assertNotIn("작업이 시작되었습니다.", self.ws_js)

        # 답변 도착 (result)
        self.assertIn("답변 도착", self.ws_js)

        # 실행 오류 (error)
        self.assertIn("실행 오류", self.ws_js)
        self.assertIn("roomId: targetRoom.id", self.ws_js)

        # 스케줄러 알림 (scheduler_notice)
        self.assertIn("scheduler_notice", self.ws_js)

    def test_ws_child_room_events_do_not_show_toast_runtime(self):
        """Node 런타임에서 하위 채팅 room_created·started 시 showToast가 호출되지 않고 error 토스트는 유지됨을 검증."""
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 바이너리가 없어 JS 런타임 시뮬레이션을 건너뜁니다.")

        js_script = r"""
const fs = require("fs");
const assert = require("assert");
const wsJs = fs.readFileSync(process.argv[1], "utf8");
const wsTurnJs = fs.readFileSync(process.argv[2], "utf8");

const routerStart = wsJs.indexOf("function handleWsEvent(");
const turnStart = wsTurnJs.indexOf("function _clearLiveInEvent(");
const turnEnd = wsTurnJs.indexOf("\nfunction handleRoomTopicContainerAssigned(");
if (routerStart < 0 || turnStart < 0 || turnEnd < 0 || turnEnd <= turnStart) {
  throw new Error("Missing handleWsEvent block in ws.js / ws-turn-events.js");
}
const wsEventBlock = wsJs.slice(routerStart) + "\n" + wsTurnJs.slice(turnStart, turnEnd);

const code = `
const CORE_ROOM_ID = '__core__';
const EXPERT_VAULT_ROOM_ID = '__expert_vault__';
const EXPERT_CODING_ROOM_ID = '__expert_coding__';
let chatRooms = [
  { id: 'room-main', roomId: 'room-main', title: '메인 대화', messages: [], isOrchestratorChild: false },
  { id: '__core__', roomId: '__core__', title: '마스터 에이전트', messages: [], isOrchestratorChild: false }
];
let currentRoomId = 'room-main';
let roomLiveStates = {};
const toasts = [];

function getRoomById(id) { return chatRooms.find(r => r.id === id) || null; }
function ensureRoomLiveState(id) {
  if (!roomLiveStates[id]) roomLiveStates[id] = { isRunning: false, steps: [], queueCount: 0, feed: '' };
  return roomLiveStates[id];
}
function resolveEventRoom(data) {
  const id = (data && (data.roomId || data.sessionId)) || currentRoomId;
  return getRoomById(id) || chatRooms[0];
}
function sortChatRooms() {}
function saveChatRoomsToStorage() {}
function renderRoomList() {}
function renderMessagesForCurrentRoom() {}
function updateRoomConfigBar() {}
function updateComposerStatusBar() {}
function updateSendButtonState() {}
function syncLiveElapsedTimer() {}
function setAgentAvatarStatus() {}
function setOrbState() {}
function upsertRoomMessage() {}
function getQueuedMessagesCount() { return 0; }
function renumberQueuedMessages() { return 0; }
function updateInlineChatChipsStatus() {}
function updateSubAgentChipsStatus() {}
function handleAgentResponseNotification() {}
function showToast(msg, opts) { toasts.push({ msg, opts: opts || {} }); }

${wsEventBlock}

module.exports = { handleWsEvent, chatRooms, toasts };
`;

const m = { exports: {} };
const fn = new Function("module", "exports", code);
fn(m, m.exports);
const { handleWsEvent, chatRooms, toasts } = m.exports;

// 1. 하위 채팅방 생성 (room_created with byOrchestrator) -> 토스트 없음, 방은 등록됨
handleWsEvent({
  type: "room_created",
  byOrchestrator: true,
  parentAgentId: "__expert_coding__",
  room: { id: "child-1", title: "하위 코딩 작업", isOrchestratorChild: true, parentAgentId: "__expert_coding__" }
});
assert.ok(chatRooms.some(r => r.id === "child-1"), "child room must still be registered");
assert.strictEqual(toasts.length, 0, "room_created for child room must NOT show toast");

// 2. 하위 채팅방 실행 시작 (started) -> 토스트 없음
handleWsEvent({
  type: "started",
  roomId: "child-1",
  channel: "orchestrator",
  text: "작업 수행 중"
});
assert.strictEqual(toasts.length, 0, "started for child room must NOT show toast");

// 3. task_report 채널 시작 (started) -> 토스트 없음
handleWsEvent({
  type: "started",
  roomId: "__core__",
  channel: "task_report",
  text: "하위 보고 처리"
});
assert.strictEqual(toasts.length, 0, "started for task_report must NOT show toast");

// 4. 무관한 오류 알림 (error on non-current direct room) -> 토스트 유지
handleWsEvent({
  type: "error",
  roomId: "__core__",
  message: "테스트 오류"
});
assert.strictEqual(toasts.length, 1, "error toast on non-current room must remain");
assert.ok(toasts[0].msg.includes("실행 오류"));
assert.strictEqual(toasts[0].opts.roomId, "__core__");
"""

        proc = subprocess.run(
            [node_bin, "-e", js_script, self.ws_path, self.ws_turn_events_path],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node 런타임 토스트 검증 실패:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_master_memory_rebalance_passes_room_id(self):
        """메모리 리밸런싱 시작 시 하위 세션 roomId 전달 검증."""
        self.assertIn("메모리 리밸런싱을 시작했습니다.", self.memory_js)
        self.assertIn("roomId: data.roomId || parentRoomId", self.memory_js)


if __name__ == "__main__":
    unittest.main()
