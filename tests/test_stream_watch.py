import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

from bot.web import stream_watch
from bot.web.stream_watch import (
    _format_tool_step_info,
    _prescan_agy_transcript,
    _read_new_complete_lines,
    _resolve_reattached_reply_text,
    _run_stream_tail_loop,
    _watch_and_finish_web_job,
    extract_stream_events_from_line,
)


class TestStreamWatchTailLoop(unittest.IsolatedAsyncioTestCase):
    async def test_agent_response_done_state_emits_delta(self):
        """agent_response 의 DONE 상태에 포함된 마지막 text_delta 도 누락 없이 브로드캐스트되는지 검증."""
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_path = f.name

        try:
            tail_stop_event = asyncio.Event()
            broadcast_mock = AsyncMock()
            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": ""}

            loop_task = asyncio.create_task(
                _run_stream_tail_loop(
                    out_file_path=temp_path,
                    tail_stop_event=tail_stop_event,
                    room_key="room_test",
                    room_id="room_test",
                    job_id="job_test",
                    asst_msg_id=None,
                    start_timestamp=0.0,
                    collected_steps=collected_steps,
                    live_snapshot=live_snapshot,
                    agy_conv_id=None,
                    current_broadcast=broadcast_mock,
                    current_chat_db=chat_db_mock,
                )
            )

            # 1. ACTIVE 상태의 text_delta 기록
            line1 = json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "ACTIVE",
                    "text_delta": "안녕하세요. ",
                },
            }) + "\n"
            # 2. DONE 상태의 마지막 text_delta 기록
            line2 = json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "DONE",
                    "text_delta": "반갑습니다!\n",
                },
            }) + "\n"

            with open(temp_path, "a", encoding="utf-8") as f:
                f.write(line1)
                f.flush()

            await asyncio.sleep(0.08)

            with open(temp_path, "a", encoding="utf-8") as f:
                f.write(line2)
                f.flush()

            await asyncio.sleep(0.08)
            tail_stop_event.set()
            await loop_task

            # streamText 에 두 델타가 모두 누적되었는지 검증
            self.assertEqual(live_snapshot["streamText"], "안녕하세요. 반갑습니다!\n")

            # 브로드캐스트가 stream_delta 타입으로 2회 호출되었는지 검증
            calls = [call.args[0] for call in broadcast_mock.call_args_list if call.args[0].get("type") == "stream_delta"]
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0]["delta"], "안녕하세요. ")
            self.assertEqual(calls[1]["delta"], "반갑습니다!\n")

        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    async def test_transcript_planner_response_skipped_if_deltas_streamed(self):
        """실시간 text_delta 스트리밍이 이미 이뤄졌다면 transcript 의 PLANNER_RESPONSE 중복 브로드캐스트를 스킵하는지 검증."""
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_out_path = f.name

        t_dir = tempfile.mkdtemp()
        t_file = os.path.join(t_dir, "transcript.jsonl")

        try:
            tail_stop_event = asyncio.Event()
            broadcast_mock = AsyncMock()
            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": ""}

            # transcript 경로가 실제 t_file 을 가리키도록 get_agy_transcript_path 패치
            with mock.patch.object(stream_watch, "get_agy_transcript_path", return_value=t_file):
                loop_task = asyncio.create_task(
                    _run_stream_tail_loop(
                        out_file_path=temp_out_path,
                        tail_stop_event=tail_stop_event,
                        room_key="room_test",
                        room_id="room_test",
                        job_id="job_test",
                        asst_msg_id=None,
                        start_timestamp=0.0,
                        collected_steps=collected_steps,
                        live_snapshot=live_snapshot,
                        agy_conv_id="conv-123",
                        current_broadcast=broadcast_mock,
                        current_chat_db=chat_db_mock,
                    )
                )

                # out_file 에 델타 출력
                delta_line = json.dumps({
                    "event": "step_update",
                    "step_update": {
                        "step_type": "agent_response",
                        "state": "ACTIVE",
                        "text_delta": "실시간 델타 텍스트입니다.",
                    },
                }) + "\n"
                with open(temp_out_path, "a", encoding="utf-8") as f:
                    f.write(delta_line)
                    f.flush()

                await asyncio.sleep(0.08)

                # transcript 에 PLANNER_RESPONSE 기록
                t_line = json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "content": "실시간 델타 텍스트입니다. 최종본",
                }) + "\n"
                with open(t_file, "a", encoding="utf-8") as f:
                    f.write(t_line)
                    f.flush()

                await asyncio.sleep(0.08)
                tail_stop_event.set()
                await loop_task

                # stream_chunk 가 중복 호출되지 않았는지 검증
                chunk_calls = [call.args[0] for call in broadcast_mock.call_args_list if call.args[0].get("type") == "stream_chunk"]
                self.assertEqual(len(chunk_calls), 0)

        finally:
            if os.path.exists(temp_out_path):
                os.remove(temp_out_path)
            if os.path.exists(t_file):
                os.remove(t_file)
            if os.path.exists(t_dir):
                os.rmdir(t_dir)

    async def test_non_dev_room_collects_tool_steps_for_delegation_without_broadcasting_steps(self):
        """비개발 방(__core__)에서도 위임 판별용 tool_call/tool_result 를 수집하되 step WS 브로드캐스트는 억제하는지 검증."""
        from bot.web.orchestrator_dispatch import classify_turn_notification
        from bot.web.push import should_push_for_payload
        from bot.web.runtime_state import filter_dev_steps

        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_out_path = f.name

        try:
            tail_stop_event = asyncio.Event()
            broadcast_mock = AsyncMock()
            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": "답변을 준비하고 있어요…"}

            loop_task = asyncio.create_task(
                _run_stream_tail_loop(
                    out_file_path=temp_out_path,
                    tail_stop_event=tail_stop_event,
                    room_key="__core__",
                    room_id="__core__",
                    job_id="job_core_test",
                    asst_msg_id=101,
                    start_timestamp=0.0,
                    collected_steps=collected_steps,
                    live_snapshot=live_snapshot,
                    agy_conv_id=None,
                    current_broadcast=broadcast_mock,
                    current_chat_db=chat_db_mock,
                    is_dev_task=False,
                )
            )

            active_ev = json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "step_index": 1,
                    "tool_name": "run_command",
                    "tool_info": {
                        "parameters": {
                            "CommandLine": 'session-ctl spawn "봇개발 작업" "코드 확인" --parent __expert_coding__'
                        }
                    },
                },
            }) + "\n"
            done_ev = json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "DONE",
                    "step_index": 1,
                    "tool_name": "run_command",
                    "tool_info": {
                        "output": "🚀 새 채팅방(AGY 세션) [봇개발 작업] (Room ID: room-sub-123) 생성"
                    },
                },
            }) + "\n"

            with open(temp_out_path, "a", encoding="utf-8") as f:
                f.write(active_ev)
                f.write(done_ev)
                f.flush()

            await asyncio.sleep(0.1)
            tail_stop_event.set()
            await loop_task

            # 1. 내부 분석용 steps 는 수집되고 DONE 상태여야 함
            self.assertEqual(len(collected_steps), 1)
            self.assertEqual(collected_steps[0]["kind"], "tool_call")
            self.assertEqual(collected_steps[0]["status"], "done")

            # 2. UI/DB 노출용 filter_dev_steps 에서는 제거되어야 함
            self.assertEqual(filter_dev_steps(collected_steps, is_dev_task=False), [])

            # 3. 비개발 방이므로 agent_step / agent_step_update WS 브로드캐스트는 발송되지 않아야 함
            step_events = [
                call.args[0]
                for call in broadcast_mock.call_args_list
                if call.args[0].get("type") in ("agent_step", "agent_step_update")
            ]
            self.assertEqual(step_events, [])

            # 4. classify_turn_notification 이 delegation_ack / silent 로 판별하고 푸시도 억제되어야 함
            turn_type, notify_level, is_silent, delegated = classify_turn_notification(
                "web",
                collected_steps,
                "봇개발 에이전트에서 첨부 이미지와 코드를 확인 중입니다.",
            )
            self.assertEqual(turn_type, "delegation_ack")
            self.assertEqual(notify_level, "silent")
            self.assertTrue(is_silent)
            self.assertEqual(len(delegated), 1)
            self.assertEqual(delegated[0]["roomId"], "room-sub-123")
            self.assertFalse(
                should_push_for_payload({
                    "type": "result",
                    "roomId": "__core__",
                    "turnType": turn_type,
                    "notifyLevel": notify_level,
                    "silentNotification": is_silent,
                    "delegatedRooms": delegated,
                })
            )

        finally:
            if os.path.exists(temp_out_path):
                os.remove(temp_out_path)

    async def test_post_tool_agent_response_resets_live_stream_text(self):
        """도구 실행 후 최종 답변이 시작되면 중간 진행 문구를 지우고 stream_chunk 로 교체 브로드캐스트한다."""
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_path = f.name

        try:
            tail_stop_event = asyncio.Event()
            broadcast_mock = AsyncMock()
            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": ""}

            loop_task = asyncio.create_task(
                _run_stream_tail_loop(
                    out_file_path=temp_path,
                    tail_stop_event=tail_stop_event,
                    room_key="room_seg",
                    room_id="room_seg",
                    job_id="job_seg",
                    asst_msg_id=None,
                    start_timestamp=0.0,
                    collected_steps=collected_steps,
                    live_snapshot=live_snapshot,
                    agy_conv_id=None,
                    current_broadcast=broadcast_mock,
                    current_chat_db=chat_db_mock,
                )
            )

            events = [
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "테스트 대기 중입니다."}},
                {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "step_index": 1, "tool_name": "run_command"}},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "최종 답변 "}},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "완료!"}},
            ]
            with open(temp_path, "a", encoding="utf-8") as f:
                for ev in events:
                    f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()

            await asyncio.sleep(0.15)
            tail_stop_event.set()
            await loop_task

            self.assertEqual(live_snapshot["streamText"], "최종 답변 완료!")
            chunk_calls = [
                call.args[0] for call in broadcast_mock.call_args_list
                if call.args[0].get("type") == "stream_chunk"
            ]
            self.assertEqual(len(chunk_calls), 1)
            self.assertEqual(chunk_calls[0]["text"], "최종 답변 ")
            self.assertTrue(chunk_calls[0]["isCumulative"])

        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    async def test_transcript_partial_line_and_utf8_split_not_dropped(self):
        """AGY transcript.jsonl 에 개행 전 분할 기록(UTF-8 멀티바이트 포함)이 발생해도 유실 없이 복원한다."""
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_out_path = f.name

        t_dir = tempfile.mkdtemp()
        t_file = os.path.join(t_dir, "transcript.jsonl")
        try:
            tail_stop_event = asyncio.Event()
            broadcast_mock = AsyncMock()
            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": ""}

            with mock.patch.object(stream_watch, "get_agy_transcript_path", return_value=t_file):
                loop_task = asyncio.create_task(
                    _run_stream_tail_loop(
                        out_file_path=temp_out_path,
                        tail_stop_event=tail_stop_event,
                        room_key="room_split",
                        room_id="room_split",
                        job_id="job_split",
                        asst_msg_id=None,
                        start_timestamp=0.0,
                        collected_steps=collected_steps,
                        live_snapshot=live_snapshot,
                        agy_conv_id="conv-split",
                        current_broadcast=broadcast_mock,
                        current_chat_db=chat_db_mock,
                    )
                )

                raw_line = (
                    json.dumps(
                        {
                            "step_index": 7,
                            "type": "PLANNER_RESPONSE",
                            "source": "MODEL",
                            "content": "한글 멀티바이트 분할 응답 복원 성공!",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode("utf-8")
                # UTF-8 한글 문자 중간 바이트에서 일부만 먼저 기록
                split_at = raw_line.index("한글".encode("utf-8")) + 1
                with open(t_file, "wb") as tf:
                    tf.write(raw_line[:split_at])
                    tf.flush()

                await asyncio.sleep(0.08)
                self.assertEqual(live_snapshot["streamText"], "")

                # 나머지 바이트와 개행 기록
                with open(t_file, "ab") as tf:
                    tf.write(raw_line[split_at:])
                    tf.flush()

                await asyncio.sleep(0.1)
                tail_stop_event.set()
                await loop_task

            self.assertEqual(live_snapshot["streamText"], "한글 멀티바이트 분할 응답 복원 성공!")
            chunk_calls = [
                call.args[0]
                for call in broadcast_mock.call_args_list
                if call.args[0].get("type") == "stream_chunk"
            ]
            self.assertEqual(len(chunk_calls), 1)
            self.assertEqual(chunk_calls[0]["text"], "한글 멀티바이트 분할 응답 복원 성공!")
        finally:
            if os.path.exists(temp_out_path):
                os.remove(temp_out_path)
            if os.path.exists(t_file):
                os.remove(t_file)
            if os.path.exists(t_dir):
                os.rmdir(t_dir)

    async def test_single_line_broadcast_error_does_not_drop_following_lines_in_chunk(self):
        """동일 청크 내 앞선 라인 브로드캐스트가 일시 실패해도 뒤따르는 라인은 유실되지 않는다."""
        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            temp_path = f.name

        try:
            tail_stop_event = asyncio.Event()
            delivered: list[dict] = []
            call_count = 0

            async def _flaky_broadcast(payload: dict):
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise RuntimeError("transient ws send error")
                delivered.append(payload)

            chat_db_mock = MagicMock()
            collected_steps = []
            live_snapshot = {"streamText": "", "feed": ""}

            loop_task = asyncio.create_task(
                _run_stream_tail_loop(
                    out_file_path=temp_path,
                    tail_stop_event=tail_stop_event,
                    room_key="room_err",
                    room_id="room_err",
                    job_id="job_err",
                    asst_msg_id=None,
                    start_timestamp=0.0,
                    collected_steps=collected_steps,
                    live_snapshot=live_snapshot,
                    agy_conv_id=None,
                    current_broadcast=_flaky_broadcast,
                    current_chat_db=chat_db_mock,
                )
            )

            ev1 = {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "첫줄 "}}
            ev2 = {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "둘째줄"}}
            with open(temp_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev1, ensure_ascii=False) + "\n")
                f.write(json.dumps(ev2, ensure_ascii=False) + "\n")
                f.flush()

            await asyncio.sleep(0.1)
            tail_stop_event.set()
            await loop_task

            delta_payloads = [p for p in delivered if p.get("type") == "stream_delta"]
            self.assertEqual(len(delta_payloads), 1)
            self.assertEqual(delta_payloads[0]["delta"], "둘째줄")
            self.assertEqual(live_snapshot["streamText"], "첫줄 둘째줄")
            self.assertIsInstance(live_snapshot.get("lastActivityTime"), float)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)


class TestStreamWatchHelpersAndReattach(unittest.IsolatedAsyncioTestCase):
    def test_format_tool_step_info_and_extract_events(self):
        """도구별 요약 타이틀/상세 포맷과 stream-json 파싱을 검증한다."""
        self.assertEqual(_format_tool_step_info("read_file", {"Path": "/tmp/a/b.py", "StartLine": 1, "EndLine": 5})["title"], "read_file: b.py")
        self.assertEqual(_format_tool_step_info("run_command", {"CommandLine": "session-ctl list"})["title"], "session-ctl list: all")
        self.assertEqual(_format_tool_step_info("run_command", {"CommandLine": 'session-ctl spawn "제목" "지시"'})["title"], "session-ctl spawn: 제목")
        self.assertEqual(_format_tool_step_info("run_command", {"CommandLine": "grep -rn 'needle' src/"})["title"], 'run_command: "needle"')
        self.assertEqual(_format_tool_step_info("grep_search", {"Query": "foo"})["title"], 'grep_search: "foo"')
        self.assertEqual(_format_tool_step_info("Glob", {"pattern": "*.py"})["title"], "Glob: *.py")
        self.assertEqual(_format_tool_step_info("list_dir", {"DirectoryPath": "/tmp/work/"})["title"], "list_dir: work")
        self.assertEqual(_format_tool_step_info("search_web", {"query": "테스트"})["title"], 'search_web: "테스트"')

        self.assertEqual(extract_stream_events_from_line("not-json"), [])
        asst_ev = json.dumps({
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "깊은 사고"},
                    {"type": "tool_use", "name": "edit_file", "input": {"Path": "/tmp/x.py"}},
                ]
            },
        })
        parsed = extract_stream_events_from_line(asst_ev)
        self.assertEqual([p["kind"] for p in parsed], ["thinking", "tool_call"])
        self.assertEqual(parsed[1]["title"], "edit_file: x.py")

        res_ev = json.dumps({
            "type": "user",
            "message": {"content": [{"type": "tool_result", "content": "a\n" * 300}]},
        })
        res_parsed = extract_stream_events_from_line(res_ev)
        self.assertEqual(res_parsed[0]["kind"], "tool_result")
        self.assertTrue(res_parsed[0]["detail"].endswith("…"))

    def test_read_new_complete_lines_truncation_and_prescan_incomplete_tail(self):
        """파일 크기 축소(truncation) 시 오프셋 초기화와 prescan 미완결 줄 보존을 검증한다."""
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "transcript.jsonl")
            complete_line = (json.dumps({"step_index": 1, "content": "ok"}) + "\n").encode("utf-8")
            partial_line = b'{"step_index": 2, "content": "half'
            with open(p, "wb") as f:
                f.write(complete_line + partial_line)

            seen: set[int] = set()
            with mock.patch.object(stream_watch, "get_agy_transcript_path", return_value=p):
                offset = _prescan_agy_transcript("conv-1", seen)
            self.assertEqual(seen, {1})
            self.assertEqual(offset, len(complete_line))

            # 파일이 새로 덮어써져 크기가 줄어들면 오프셋이 0으로 리셋되어 새 내용을 읽음
            with open(p, "wb") as f:
                f.write(b'{"a":1}\n')
            lines, new_off, buf, had = _read_new_complete_lines(p, offset=999, read_buffer=b"stale")
            self.assertTrue(had)
            self.assertEqual(lines, ['{"a":1}'])
            self.assertEqual(buf, b"")
            self.assertEqual(new_off, len(b'{"a":1}\n'))

    def test_resolve_reattached_reply_text_fallbacks(self):
        """재부착 응답 텍스트의 스트림/transcript/도구완료/중단 폴백 규칙을 검증한다."""
        self.assertEqual(
            _resolve_reattached_reply_text({"result": ""}, {"streamText": "스트림 본문"}, None, []),
            "스트림 본문",
        )
        with mock.patch.object(stream_watch, "extract_agy_transcript_final_response", return_value="트랜스크립트 본문"):
            self.assertEqual(
                _resolve_reattached_reply_text({"result": "(빈 출력)"}, {"streamText": ""}, "sid-1", []),
                "트랜스크립트 본문",
            )
        with mock.patch.object(stream_watch, "extract_agy_transcript_final_response", return_value=""):
            self.assertEqual(
                _resolve_reattached_reply_text({"result": ""}, {"streamText": ""}, None, [{"kind": "tool_call"}]),
                "(작업이 완료되었습니다)",
            )
            self.assertEqual(
                _resolve_reattached_reply_text({"result": ""}, {"streamText": ""}, None, []),
                "⚠️ 작업이 중단되었습니다.",
            )
            self.assertEqual(
                _resolve_reattached_reply_text({"result": "부분 답변", "interrupted": True}, {"streamText": ""}, "sid-2", []),
                "부분 답변\n\n⚠️ 작업이 중단되었습니다.",
            )

    async def test_watch_and_finish_web_job_aborted_task_kills_and_cleans_up(self):
        """이미 취소된 태스크의 재부착 감시는 watch_agent 없이 즉시 프로세스 종료·정리한다."""
        kill_mock = MagicMock()
        remove_job_mock = MagicMock()
        remove_files_mock = MagicMock()
        watch_mock = AsyncMock()
        with (
            mock.patch.object(stream_watch.master_tasks, "get_task", return_value={"id": "t-1", "status": "cancelled"}),
            mock.patch.object(stream_watch, "detached_pid_alive", return_value=True),
            mock.patch.object(stream_watch, "_get_mod_attr", side_effect=lambda k, d=None: {"kill_job": kill_mock, "watch_agent": watch_mock}.get(k, d)),
            mock.patch.object(stream_watch, "_remove_web_job", remove_job_mock),
            mock.patch.object(stream_watch, "_remove_job_files", remove_files_mock),
        ):
            await _watch_and_finish_web_job(
                "job-abort",
                {"room_id": "room-1", "task_id": "t-1", "pid": 43210, "out_file": "/tmp/a.jsonl", "err_file": "/tmp/a.err"},
                [],
            )
        kill_mock.assert_called_once_with(43210)
        remove_job_mock.assert_called_once_with("job-abort")
        remove_files_mock.assert_called_once_with("/tmp/a.jsonl", "/tmp/a.err")
        watch_mock.assert_not_awaited()

    async def test_watch_and_finish_web_job_broadcast_failure_still_refreshes_quota(self):
        """재부착 완료 WS 브로드캐스트가 실패해도 쿼터 갱신 예약은 독립적으로 실행된다."""
        quota_mock = MagicMock()
        failing_bcast = AsyncMock(side_effect=RuntimeError("ws closed"))
        fake_db = MagicMock()
        with (
            mock.patch.object(stream_watch, "_get_mod_attr", side_effect=lambda k, d=None: {
                "watch_agent": AsyncMock(return_value={"result": "완료 응답", "session_id": "sid-q"}),
                "chat_db": fake_db,
                "broadcast_ws_json": failing_bcast,
            }.get(k, d)),
            mock.patch.object(stream_watch, "_run_stream_tail_loop", AsyncMock()),
            mock.patch.object(stream_watch, "_finalize_orchestrator_completion", AsyncMock()),
            mock.patch.object(stream_watch, "_remove_web_job"),
            mock.patch.object(stream_watch, "_remove_job_files"),
            mock.patch.object(stream_watch, "schedule_agy_quota_refresh_debounced", quota_mock),
            mock.patch("bot.web.rooms._load_hidden_rooms", return_value=set()),
            mock.patch("bot.web.rooms._update_room_metadata"),
        ):
            await _watch_and_finish_web_job(
                "job-q",
                {"room_id": "room-q", "msg_id": 10, "out_file": "", "err_file": "", "pid": 111},
                [],
            )
        quota_mock.assert_called_once()

    async def test_watch_and_finish_web_job_shutdown_detach_preserves_job(self):
        """서버 종료로 재부착 감시가 취소되면 job 레코드와 파일을 보존하고 태스크 피드를 갱신한다."""
        remove_job_mock = MagicMock()
        remove_files_mock = MagicMock()
        update_task_mock = MagicMock()

        async def _raise_cancel(*args, **kwargs):
            raise asyncio.CancelledError()

        with (
            mock.patch.object(stream_watch, "is_shutting_down", return_value=True),
            mock.patch.object(stream_watch, "_get_mod_attr", side_effect=lambda k, d=None: _raise_cancel if k == "watch_agent" else d),
            mock.patch.object(stream_watch, "_run_stream_tail_loop", AsyncMock()),
            mock.patch.object(stream_watch, "_remove_web_job", remove_job_mock),
            mock.patch.object(stream_watch, "_remove_job_files", remove_files_mock),
            mock.patch.object(stream_watch.master_tasks, "get_task", return_value={"id": "t-det", "status": "running"}),
            mock.patch.object(stream_watch.master_tasks, "update_task", update_task_mock),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await _watch_and_finish_web_job(
                    "job-detach",
                    {"room_id": "room-det", "task_id": "t-det", "msg_id": 1, "out_file": "/tmp/o", "err_file": "/tmp/e", "pid": 222},
                    [],
                )
        remove_job_mock.assert_not_called()
        remove_files_mock.assert_not_called()
        update_task_mock.assert_called_once_with("t-det", feed="서버 재시작 중 (백그라운드 유지)…")


if __name__ == "__main__":
    unittest.main()
