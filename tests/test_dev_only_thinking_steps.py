"""개발 작업(__expert_coding__ 및 하위 코딩 세션) 전용 Thinking/도구 단계 노출 및 비개발 작업 단순 점선 로딩 검증 테스트."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import bot.web.runtime_state as runtime_state
import bot.web.stream_watch as stream_watch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STATIC_DIR = os.path.join(_REPO_ROOT, "src", "bot", "web", "static")


class TestDevOnlyThinkingBackend(unittest.TestCase):
    def test_is_dev_task_room_hierarchy_and_cycle_guard(self):
        rooms = {
            "__core__": {"id": "__core__", "parentAgentId": None},
            "__expert_coding__": {"id": "__expert_coding__", "parentAgentId": "__core__"},
            "__expert_vault__": {"id": "__expert_vault__", "parentAgentId": "__core__"},
            "__custom_fin__": {"id": "__custom_fin__", "parentAgentId": "__core__"},
            "room-code-1": {"id": "room-code-1", "parentAgentId": "__expert_coding__"},
            "room-code-2": {"id": "room-code-2", "parentAgentId": "room-code-1"},
            "room-vault-1": {"id": "room-vault-1", "parentAgentId": "__expert_vault__"},
            "room-cycle-a": {"id": "room-cycle-a", "parentAgentId": "room-cycle-b"},
            "room-cycle-b": {"id": "room-cycle-b", "parentAgentId": "room-cycle-a"},
        }
        with patch("bot.core.chat_db.get_room", side_effect=lambda rid: rooms.get(rid)), \
             patch("bot.core.agent_configs.get_agent_config", return_value=None):
            self.assertTrue(runtime_state.is_dev_task_room("__expert_coding__"))
            self.assertTrue(runtime_state.is_dev_task_room("room-code-1"))
            self.assertTrue(runtime_state.is_dev_task_room("room-code-2"))
            self.assertTrue(runtime_state.is_dev_task_room("room-uncommitted", parent_agent_id="__expert_coding__"))

            self.assertFalse(runtime_state.is_dev_task_room("__core__"))
            self.assertFalse(runtime_state.is_dev_task_room("__expert_vault__"))
            self.assertFalse(runtime_state.is_dev_task_room("__custom_fin__"))
            self.assertFalse(runtime_state.is_dev_task_room("room-vault-1"))
            self.assertFalse(runtime_state.is_dev_task_room("room-cycle-a"))
            self.assertFalse(runtime_state.is_dev_task_room(None))

    def test_filter_dev_steps_preserves_bypass_for_non_dev(self):
        steps = [
            {"kind": "thinking", "title": "thinking", "detail": "internal"},
            {"kind": "tool_call", "tool": "read_file", "title": "read_file: a.md"},
            {"kind": "subagent_bypass", "tool": "bypass", "childRoomId": "room-sub"},
        ]
        dev_filtered = runtime_state.filter_dev_steps(steps, is_dev_task=True)
        self.assertEqual(len(dev_filtered), 3)

        non_dev_filtered = runtime_state.filter_dev_steps(steps, is_dev_task=False)
        self.assertEqual(len(non_dev_filtered), 1)
        self.assertEqual(non_dev_filtered[0]["kind"], "subagent_bypass")

    def test_serialize_live_run_entry_masks_non_dev_steps_and_feed(self):
        snap_non_dev = {
            "roomId": "__expert_vault__",
            "startTimestamp": time.time() - 5,
            "feed": "read_file: secret.md",
            "steps": [
                {"kind": "thinking", "title": "thinking", "detail": "secret"},
                {"kind": "tool_call", "tool": "read_file", "title": "read_file: secret.md"},
            ],
            "streamText": "",
        }
        snap_dev = {
            "roomId": "__expert_coding__",
            "startTimestamp": time.time() - 5,
            "feed": "read_file: server.py",
            "steps": [{"kind": "tool_call", "tool": "read_file", "title": "read_file: server.py"}],
            "streamText": "",
        }
        with patch.dict(runtime_state._room_live_snapshots, {"__expert_vault__": snap_non_dev, "__expert_coding__": snap_dev}, clear=True), \
             patch("bot.core.chat_db.get_room", return_value=None), \
             patch("bot.core.agent_configs.get_agent_config", return_value=None):
            non_dev_entry = runtime_state._serialize_live_run_entry("__expert_vault__")
            self.assertEqual(non_dev_entry["steps"], [])
            self.assertEqual(non_dev_entry["feed"], "답변을 준비하고 있어요…")

            dev_entry = runtime_state._serialize_live_run_entry("__expert_coding__")
            self.assertEqual(len(dev_entry["steps"]), 1)
            self.assertEqual(dev_entry["feed"], "read_file: server.py")


class TestStreamTailDevGating(unittest.IsolatedAsyncioTestCase):
    async def _run_tail_with_lines(self, room_id: str, is_dev_task: bool, lines: list[dict]) -> tuple[list[dict], list[dict]]:
        broadcast_events: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            broadcast_events.append(payload)

        collected_steps: list[dict] = []
        live_snapshot = {"streamText": "", "feed": ""}
        stop_ev = asyncio.Event()

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
            for obj in lines:
                tf.write(json.dumps(obj, ensure_ascii=False) + "\n")
            out_path = tf.name

        try:
            async def stop_soon():
                await asyncio.sleep(0.12)
                stop_ev.set()

            stopper = asyncio.create_task(stop_soon())
            await stream_watch._run_stream_tail_loop(
                out_file_path=out_path,
                tail_stop_event=stop_ev,
                room_key=room_id,
                room_id=room_id,
                job_id="job-test",
                asst_msg_id=None,
                start_timestamp=time.time() - 2,
                collected_steps=collected_steps,
                live_snapshot=live_snapshot,
                agy_conv_id=None,
                current_broadcast=fake_broadcast,
                current_chat_db=MagicMock(),
                initial_offset=0,
                is_dev_task=is_dev_task,
            )
            await stopper
        finally:
            if os.path.exists(out_path):
                os.remove(out_path)

        return collected_steps, broadcast_events

    async def test_non_dev_tail_suppresses_agent_steps(self):
        lines = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "비밀 추론"},
                        {"type": "tool_use", "name": "read_file", "input": {"path": "/vault/note.md"}},
                    ]
                },
            }
        ]
        steps, events = await self._run_tail_with_lines("__expert_vault__", False, lines)
        # 비개발 턴에서는 thinking 단계와 UI 브로드캐스트(agent_step/agent_step_update)를 억제한다
        # (tool_call 은 내부 오케스트레이터 위임 추출용으로만 수집)
        self.assertFalse(any(s.get("kind") == "thinking" for s in steps))
        self.assertFalse(any(e.get("type") in ("agent_step", "agent_step_update") for e in events))

    async def test_dev_tail_emits_agent_steps(self):
        lines = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "코드 분석"},
                        {"type": "tool_use", "name": "read_file", "input": {"path": "/repo/server.py"}},
                    ]
                },
            }
        ]
        steps, events = await self._run_tail_with_lines("__expert_coding__", True, lines)
        self.assertEqual(len(steps), 2)
        step_events = [e for e in events if e.get("type") == "agent_step"]
        self.assertEqual(len(step_events), 2)


class TestDevOnlyThinkingFrontend(unittest.TestCase):
    def _read(self, *parts: str) -> str:
        with open(os.path.join(_STATIC_DIR, *parts), "r", encoding="utf-8") as f:
            content = f.read()
        if parts == ("css", "chat.css"):
            for extra in ("chat-composer.css", "chat-turns.css"):
                with open(os.path.join(_STATIC_DIR, "css", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        elif parts == ("js", "messages.js"):
            for extra in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js"):
                with open(os.path.join(_STATIC_DIR, "js", extra), "r", encoding="utf-8") as ef:
                    content += "\n" + ef.read()
        return content

    def test_non_dev_dashed_bubble_css_and_gating_hooks(self):
        chat_css = self._read("css", "chat.css")
        self.assertIn("border: 1.5px dashed var(--border-strong);", chat_css)
        self.assertIn(".non-dev-dots", chat_css)
        self.assertIn(".thread-non-dev-loading", chat_css)

        messages_js = self._read("js", "messages.js")
        self.assertIn("buildSlotStepsDetailsDom(toolSteps, targetRoomOrId = null)", messages_js)
        self.assertIn("row.setAttribute('data-task-mode', isDevMsg ? 'dev' : 'non-dev')", messages_js)
        self.assertIn("non-dev-dots", messages_js)

        rooms_ui_js = self._read("js", "rooms-ui.js") + "\n" + self._read("js", "thread-panel.js")
        self.assertIn("const isDevThread = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(room || currentThreadRoomId) : false;", rooms_ui_js)
        self.assertIn("thread-non-dev-loading", rooms_ui_js)

        ws_js = self._read("js", "ws.js") + "\n" + self._read("js", "ws-turn-events.js")
        self.assertIn("if (isDevTask) liveState.steps.push(stepObj);", ws_js)


if __name__ == "__main__":
    unittest.main()
