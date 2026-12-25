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
        ws_js = (root / "src/bot/web/static/js/ws.js").read_text(encoding="utf-8")

        self.assertNotIn("답변 생성 중입니다. 잠시 후 말씀해 주세요.", voice_js)
        self.assertIn("if (!isRestart && currentAudio)", voice_js)
        self.assertIn("shouldPlayTts && !isVoiceRecording", ws_js)


if __name__ == "__main__":
    unittest.main()
