"""test_stream_parser — stream-json 파서 및 AGY 트랜스크립트 복구 단위 테스트."""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import bot.engine.stream_parser as stream_parser


class TestStreamParser(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.patch_session_log = patch(
            'bot.engine.stream_parser._SESSION_LOG_FILE',
            os.path.join(self.temp_dir, "session_log.jsonl"),
        )
        self.patch_session_log.start()

    def tearDown(self):
        self.patch_session_log.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_extract_agy_transcript_final_response(self):
        """AGY 세션 transcript.jsonl 에서 최종 PLANNER_RESPONSE 의 텍스트가 정상 추출되는지 검증."""
        conv_id = "test-conv-1234"
        brain_dir = os.path.join(self.temp_dir, "brain", conv_id, ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "질문"}) + "\n")
            f.write(json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "", "tool_calls": [{"name": "read"}]}) + "\n")
            f.write(json.dumps({"step_index": 2, "type": "GENERIC", "content": "도구 결과"}) + "\n")
            f.write(json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "content": "최종 완성된 답변입니다."}) + "\n")

        with patch("os.path.expanduser", return_value=transcript_path):
            res = stream_parser.extract_agy_transcript_final_response(conv_id)
            self.assertEqual(res, "최종 완성된 답변입니다.")

    def test_extract_agy_transcript_ignores_system_messages_and_generic(self):
        """시스템 메시지(SYSTEM_MESSAGE)나 도구 결과(GENERIC)가 최종 답변으로 추출되지 않고 모델 응답만 추출되는지 검증."""
        conv_id = "test-conv-system-filter"
        brain_dir = os.path.join(self.temp_dir, "brain", conv_id, ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "질문"}) + "\n")
            f.write(json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "진짜 모델 응답입니다."}) + "\n")
            f.write(json.dumps({"step_index": 2, "source": "MODEL", "type": "GENERIC", "content": "Created At: 2026-11-13 ... Command output:"}) + "\n")
            f.write(json.dumps({"step_index": 3, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "<SYSTEM_MESSAGE>All your subagents have been stopped</SYSTEM_MESSAGE>"}) + "\n")
            f.write(json.dumps({"step_index": 4, "source": "SYSTEM", "type": "PLANNER_RESPONSE", "content": "<SYSTEM_MESSAGE>위장된 시스템 메시지</SYSTEM_MESSAGE>"}) + "\n")

        with patch("os.path.expanduser", return_value=transcript_path):
            res = stream_parser.extract_agy_transcript_final_response(conv_id)
            self.assertEqual(res, "진짜 모델 응답입니다.")

    def test_agy_stream_with_text_deltas_fallback(self):
        """result.response 가 비어있을 때 스트리밍 text_delta 누적본으로 폴백 복구되는지 검증."""
        lines = [
            json.dumps({"event": "init", "conversation_id": "conv-test"}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "안녕"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "하세요!"}}),
            json.dumps({"event": "result", "result": {"conversation_id": "conv-test", "status": "SUCCESS", "response": ""}}),
        ]
        out = "\n".join(lines)
        parsed = stream_parser._parse_stream(out)
        self.assertEqual(parsed["result"], "안녕하세요!")
        self.assertEqual(parsed["session_id"], "conv-test")

    def test_agy_stream_interrupted_with_transcript_fallback(self):
        """result 이벤트 없이 스트림이 끊겼을 때 transcript.jsonl 로부터 최종 답변이 복구되는지 검증."""
        conv_id = "conv-interrupted"
        transcript_path = os.path.join(self.temp_dir, "transcript.jsonl")
        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "질문"}) + "\n")
            f.write(json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "복원된 온전한 답변입니다."}) + "\n")

        lines = [
            json.dumps({"event": "init", "conversation_id": conv_id}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "cmd"}}),
        ]
        out = "\n".join(lines)
        with patch.object(stream_parser, "extract_agy_transcript_final_response", return_value="복원된 온전한 답변입니다."):
            parsed = stream_parser._parse_stream(out, fallback_session_id=conv_id)
            self.assertEqual(parsed["result"], "복원된 온전한 답변입니다.")
            self.assertEqual(parsed["session_id"], conv_id)

    def test_agy_stale_trajectory_error_ignored_when_turn_succeeds(self):
        """과거 턴 에러로 result.status=='ERROR' 여도 현재 턴이 정상 응답하면 에러로 덮어쓰지 않는다."""
        conv_id = "conv-stale-err"
        lines = [
            json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "gemini-3.8-flash"}}),
            json.dumps({"event": "step_update", "step_update": {"step_index": 236, "step_type": "user_input", "state": "DONE"}}),
            json.dumps({"event": "step_update", "step_update": {"step_index": 237, "step_type": "agent_response", "state": "ACTIVE", "text_delta": "정상 답변입니다."}}),
            json.dumps({"event": "step_update", "step_update": {"step_index": 237, "step_type": "agent_response", "state": "DONE"}}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": conv_id,
                    "status": "ERROR",
                    "response": "정상 답변입니다.",
                    "error": "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 123h54m59s.",
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertEqual(parsed["result"], "정상 답변입니다.")
        self.assertEqual(parsed["session_id"], conv_id)

    def test_agy_current_turn_error_step_reported_as_error(self):
        """현재 턴에 error_message 스텝이 발생하고 result.status=='ERROR' 이면 에러 문구를 반환한다."""
        conv_id = "conv-cur-err"
        err_msg = "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 123h54m59s."
        lines = [
            json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "claude-sonnet-5-5"}}),
            json.dumps({"event": "step_update", "step_update": {"step_index": 228, "step_type": "user_input", "state": "DONE"}}),
            json.dumps({"event": "step_update", "step_update": {"step_index": 232, "step_type": "error_message", "state": "DONE"}}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": conv_id,
                    "status": "ERROR",
                    "response": "",
                    "error": err_msg,
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertEqual(parsed["result"], f"⚠️ {err_msg}")
        self.assertTrue(parsed["is_error"])
        self.assertEqual(parsed["session_id"], conv_id)

    def test_agy_empty_response_with_error_status_reported_as_error(self):
        """error_message 스텝 없이 즉시 result.status=='ERROR' 및 빈 response 가 오면 에러를 반환한다."""
        err_msg = "Individual quota reached. Resets in 10h."
        lines = [
            json.dumps({"event": "init", "conversation_id": "conv-imm-err"}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-imm-err",
                    "status": "ERROR",
                    "response": "",
                    "error": err_msg,
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertEqual(parsed["result"], f"⚠️ {err_msg}")
        self.assertTrue(parsed["is_error"])

    def test_agy_legacy_cancel_error_with_partial_text_not_swallowed(self):
        """turn_error 필드가 없는 구버전 ACP 스트림이라도 작업 취소/데몬 재시작 에러는 완료로 오판하지 않는다."""
        lines = [
            json.dumps({"event": "init", "conversation_id": "conv-mt-7d7cdf79"}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "회귀 실패 테스트들의 상세 트레이스백을 수집 중입니다."}}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-mt-7d7cdf79",
                    "status": "ERROR",
                    "response": "회귀 실패 테스트들의 상세 트레이스백을 수집 중입니다.",
                    "error": "작업이 취소되었습니다.",
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertEqual(parsed["result"], "⚠️ 작업이 취소되었습니다.")
        self.assertTrue(parsed["is_error"])

        lines_daemon = [
            json.dumps({"event": "init", "conversation_id": "conv-daemon-restart"}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-daemon-restart",
                    "status": "ERROR",
                    "response": "진행 중 중간 텍스트",
                    "error": "ACP 데몬 재시작으로 작업이 중단되었습니다.",
                },
            }),
        ]
        parsed_daemon = stream_parser._parse_stream("\n".join(lines_daemon))
        self.assertEqual(parsed_daemon["result"], "⚠️ ACP 데몬 재시작으로 작업이 중단되었습니다.")
        self.assertTrue(parsed_daemon["is_error"])

    def test_extract_agy_transcript_multi_turn_isolation(self):
        """다중 턴 세션에서 이전 턴 답변이 새 턴으로 누출되지 않고 마지막 USER_INPUT 이후의 답변만 격리 추출되는지 검증."""
        conv_id = "test-conv-multi-turn"
        brain_dir = os.path.join(self.temp_dir, "brain", conv_id, ".system_generated", "logs")
        os.makedirs(brain_dir, exist_ok=True)
        transcript_path = os.path.join(brain_dir, "transcript.jsonl")

        # 턴 1: 질문1 -> 답변1
        with open(transcript_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "질문 1"}) + "\n")
            f.write(json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "답변 1입니다."}) + "\n")

        with patch("os.path.expanduser", return_value=transcript_path):
            res1 = stream_parser.extract_agy_transcript_final_response(conv_id)
            self.assertEqual(res1, "답변 1입니다.")

        # 턴 2: 질문2 진입 후 도구만 실행하고 아직 모델 텍스트 답변이 없거나 프로세스가 조기 종료된 상태
        with open(transcript_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 2, "type": "USER_INPUT", "content": "질문 2"}) + "\n")
            f.write(json.dumps({"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": None, "tool_calls": [{"name": "cmd"}]}) + "\n")
            f.write(json.dumps({"step_index": 4, "source": "MODEL", "type": "GENERIC", "content": "도구 실행 결과"}) + "\n")

        with patch("os.path.expanduser", return_value=transcript_path):
            # 질문2 이후에 텍스트 응답이 없으므로 이전 턴의 '답변 1입니다.'가 누출되지 않고 None이어야 함!
            res2 = stream_parser.extract_agy_transcript_final_response(conv_id)
            self.assertIsNone(res2)

        # 턴 2 완성: 답변 2가 정상 기록된 상태
        with open(transcript_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "답변 2입니다."}) + "\n")

        with patch("os.path.expanduser", return_value=transcript_path):
            res3 = stream_parser.extract_agy_transcript_final_response(conv_id)
            self.assertEqual(res3, "답변 2입니다.")

    def test_agy_stream_strips_intermediate_progress_on_success(self):
        """정상 완료 시 도구/사고 경계 이전 중간 진행 문구가 result.response 에 합쳐져 있어도 최종 세그먼트만 남긴다."""
        intermediate = "단위 테스트(`task-52`) 실행 결과를 대기 중입니다. 완료되면 마무리하겠습니다."
        final = "\n\n최종 완료 보고입니다."
        lines = [
            json.dumps({"event": "init", "conversation_id": "conv-seg-1"}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "step_index": 33, "tool_name": "run_command"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": intermediate}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "step_index": 33, "tool_name": "run_command"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": final}}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-seg-1",
                    "status": "OK",
                    "response": (intermediate + final).strip(),
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertEqual(parsed["result"], "최종 완료 보고입니다.")
        self.assertFalse(parsed["is_error"])

    def test_agy_stream_preserves_intermediate_progress_on_error_cancel(self):
        """오류/취소로 최종 답변 없이 종료되면 중간 진행 문구를 보존한다."""
        intermediate = "단위 테스트(`task-52`) 실행 결과를 대기 중입니다."
        lines = [
            json.dumps({"event": "init", "conversation_id": "conv-seg-err"}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "step_index": 1, "tool_name": "run_command"}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": intermediate}}),
            json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "conv-seg-err",
                    "status": "ERROR",
                    "turn_error": True,
                    "response": intermediate,
                    "error": "사용자에 의해 작업이 취소되었습니다.",
                },
            }),
        ]
        parsed = stream_parser._parse_stream("\n".join(lines))
        self.assertTrue(parsed["is_error"])
        self.assertIn("취소", parsed["result"])


if __name__ == "__main__":
    unittest.main()
