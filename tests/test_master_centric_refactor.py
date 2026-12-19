"""마스터 에이전트(__core__) 중심 스케줄러 및 웹 UI/UX 개편 통합 검증 테스트."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_SRC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import bot.core.agent_configs as agent_configs
import bot.core.chat_db as chat_db
import bot.scheduler.scheduler as scheduler
import bot.web.automation as web_automation
import bot.web.server as web_server

_WT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STATIC_DIR = os.path.join(_WT_ROOT, "src", "bot", "web", "static")


class TestMasterCentricScheduler(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "chat.db")
        chat_db.init_db(self.db_path)

    async def asyncTearDown(self):
        self.tmp_dir.cleanup()

    async def test_trigger_schedule_always_targets_core_regardless_of_target_agent(self):
        """target_agent 가 지정되어 있어도 _trigger_schedule_in_master 는 항상 __core__ 만 트리거해야 한다."""
        for target_agent in (
            "__expert_vault__",
            "__expert_coding__",
            "__expert_general__",
            "__custom_skincare__",
            "__custom_deleted__",
            "",
        ):
            enqueued_calls = []
            broadcast_calls = []

            async def fake_enqueue(**kwargs):
                enqueued_calls.append(kwargs)
                return {"already_running": False, "queue_size": 1, "delivery_mode": "immediate"}

            async def fake_broadcast(payload):
                broadcast_calls.append(payload)

            entry = {
                "id": f"sched-{target_agent or 'core'}",
                "description": "테스트 스케줄",
                "cron": "0 8 * * *",
                "prompt": "작업 수행",
                "target_agent": target_agent,
            }
            master_prompt = scheduler.build_master_schedule_prompt(entry)

            with mock.patch.object(web_server, "chat_db", chat_db), \
                 mock.patch("bot.core.chat_db_schema.CHAT_DB_FILE", self.db_path), \
                 mock.patch.object(chat_db, "CHAT_DB_FILE", self.db_path), \
                 mock.patch.object(web_server, "get_session", return_value=None), \
                 mock.patch.object(web_server, "get_session_workdir", return_value=None), \
                 mock.patch.object(web_server, "enqueue_room_turn", side_effect=fake_enqueue), \
                 mock.patch.object(web_server, "broadcast_ws_json", side_effect=fake_broadcast), \
                 mock.patch.dict(web_server._room_session_ids, {}, clear=True):
                await web_server._trigger_schedule_in_master(entry, master_prompt)

            self.assertEqual(len(enqueued_calls), 1, f"target_agent={target_agent}")
            self.assertEqual(enqueued_calls[0]["room_id"], "__core__")
            self.assertEqual(enqueued_calls[0]["channel"], scheduler.SCHEDULE_TRIGGER_CHANNEL)

            self.assertEqual(len(broadcast_calls), 1)
            self.assertEqual(broadcast_calls[0]["type"], "scheduler_notice")
            self.assertEqual(broadcast_calls[0]["roomId"], "__core__")

    async def test_fire_with_trigger_master_never_calls_run_agent_directly(self):
        """scheduler._fire 는 trigger_master 가 주어지면 target_agent 유무와 무관하게 run_agent 직접 실행을 하지 않는다."""
        entry = {
            "id": "skincare-am",
            "chat_id": 0,
            "cron": "0 8 * * *",
            "description": "아침 스킨케어",
            "prompt": "오늘 AM 루틴 설계",
            "target_agent": "__custom_skincare__",
        }
        captured_prompts = []

        async def fake_trigger_master(sched, prompt):
            captured_prompts.append((sched["id"], prompt))

        with mock.patch("bot.scheduler.scheduler.run_agent", new_callable=mock.AsyncMock) as mock_run, \
             mock.patch.object(
                 agent_configs,
                 "get_agent_config",
                 return_value={
                     "id": "__custom_skincare__",
                     "name": "스킨케어",
                     "delegationMode": "pure_orchestrator",
                     "canSpawnChildren": True,
                 },
             ):
            await scheduler._fire(
                None,
                entry,
                workdir="/tmp",
                extra_args=[],
                timeout=60,
                send_to_chat=None,
                trigger_master=fake_trigger_master,
                trigger_source="cron",
            )

        mock_run.assert_not_called()
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("권장 위임 에이전트: 스킨케어 (__custom_skincare__)", captured_prompts[0][1])
        self.assertIn("--parent __custom_skincare__", captured_prompts[0][1])

    def test_format_schedule_view_exposes_master_execution_entry(self):
        with mock.patch.object(
            agent_configs,
            "get_agent_config",
            return_value={"id": "__expert_vault__", "name": "세컨브레인"},
        ):
            view = web_automation._format_schedule_view({
                "id": "s1",
                "cron": "0 5 * * *",
                "prompt": "드리밍",
                "description": "문서 고도화",
                "target_agent": "__expert_vault__",
            })
        self.assertEqual(view["executionEntry"], "__core__")
        self.assertEqual(view["targetAgent"], "__expert_vault__")
        self.assertEqual(view["targetAgentLabel"], "세컨브레인")


class TestMasterCentricWebUi(unittest.TestCase):
    def test_light_theme_ssot_no_dark_hardcoding_in_updated_css(self):
        """수정/추가된 CSS 영역에 다크 배경 하드코딩이 없는지 검증."""
        targets = (
            os.path.join(_STATIC_DIR, "css", "master-inspector.css"),
            os.path.join(_STATIC_DIR, "css", "automation.css"),
            os.path.join(_STATIC_DIR, "css", "layout.css"),
            os.path.join(_STATIC_DIR, "css", "layout-master-tree.css"),
            os.path.join(_STATIC_DIR, "css", "layout-topbar.css"),
            os.path.join(_STATIC_DIR, "css", "chat.css"),
            os.path.join(_STATIC_DIR, "css", "chat-composer.css"),
            os.path.join(_STATIC_DIR, "css", "chat-turns.css"),
        )
        forbidden = ("#18181b", "#09090b", "#121215", "#1c1c1e", "rgba(0, 0, 0, 0.25)")
        for path in targets:
            with open(path, "r", encoding="utf-8") as f:
                css = f.read()
            for token in forbidden:
                self.assertNotIn(token, css.lower(), f"{os.path.basename(path)}에 금지 다크 토큰 발견: {token}")

    def test_frontend_master_default_entry_and_back_button_via_node_vm(self):
        node_bin = shutil.which("node") or "/Users/user/.nvm/versions/node/v24.18.0/bin/node"
        if not os.path.isfile(node_bin):
            self.skipTest("node binary not available")

        script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const staticDir = process.argv[1];
const coreIconsCode = fs.readFileSync(path.join(staticDir, 'js/core-icons.js'), 'utf8');
const coreCode = fs.readFileSync(path.join(staticDir, 'js/core.js'), 'utf8');
const syncCode = fs.readFileSync(path.join(staticDir, 'js/rooms-sync.js'), 'utf8');
const memCode = fs.readFileSync(path.join(staticDir, 'js/master-memory.js'), 'utf8');

function makeClassList() {
  const set = new Set();
  return {
    add: (...cls) => cls.forEach(c => c && set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    toggle: (c, force) => {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) set.add(c); else set.delete(c);
      return Boolean(force);
    },
    contains: (c) => set.has(c),
  };
}

const els = new Map();
function ensureEl(id) {
  if (!els.has(id)) {
    els.set(id, {
      id,
      style: {},
      classList: makeClassList(),
      innerHTML: '',
      textContent: '',
      setAttribute: () => {},
      getAttribute: () => null,
      removeAttribute: () => {},
      querySelector: () => null,
    });
  }
  return els.get(id);
}

const storage = { oshyun_current_room_id: 'room-old-child' };
const sandbox = {
  console, Date, Math, Set, Map, JSON, Array, Object, String, Boolean, Number,
  URLSearchParams,
  URL,
  navigator: { userAgent: 'Mozilla/5.0' },
  location: { href: 'https://localhost:58392/', pathname: '/', search: '' },
  window: {
    location: { href: 'https://localhost:58392/', pathname: '/', search: '' },
    addEventListener: () => {},
    fetch: async () => ({ ok: true, json: async () => ({ ok: true }) }),
    _topicContainerCollapsedMap: {},
  },
  document: {
    title: '',
    documentElement: { style: { setProperty: () => {} }, removeAttribute: () => {} },
    getElementById: (id) => ensureEl(id),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null),
    setItem: (k, v) => { storage[k] = String(v); },
    removeItem: (k) => { delete storage[k]; },
  },
  sessionStorage: {
    getItem: () => null,
    setItem: () => {},
  },
  fetch: async () => ({ ok: true, json: async () => ({ ok: true }) }),
};
sandbox.window.window = sandbox.window;
vm.createContext(sandbox);
vm.runInContext(coreIconsCode, sandbox);
vm.runInContext(coreCode, sandbox);
vm.runInContext(syncCode, sandbox);
vm.runInContext(memCode, sandbox);

// 1. 초기 currentRoomId 는 __core__ (let 바인딩 조회)
assert.strictEqual(vm.runInContext('currentRoomId', sandbox), '__core__');

// 2. loadChatRoomsFromStorage() 도 메인 진입 시 __core__ 로 초기화 (이전 localStorage 하위 방 잔류 방지)
sandbox.loadChatRoomsFromStorage();
assert.strictEqual(vm.runInContext('currentRoomId', sandbox), '__core__');

// 3. applyMasterModeElements(): 마스터 방에서는 #btn-topbar-back-master 숨김, 하위 방에서는 노출
vm.runInContext("currentRoomId = '__core__';", sandbox);
assert.strictEqual(sandbox.applyMasterModeElements(), true);
assert.strictEqual(ensureEl('btn-topbar-back-master').style.display, 'none');

vm.runInContext("currentRoomId = '__expert_vault__';", sandbox);
assert.strictEqual(sandbox.applyMasterModeElements(), false);
assert.strictEqual(ensureEl('btn-topbar-back-master').style.display, 'inline-flex');
"""
        res = subprocess.run(
            [node_bin, "-e", script, _STATIC_DIR],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"Node VM check failed:\n{res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
