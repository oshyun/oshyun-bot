"""STT 한국어 의문문 어미 기반 물음표(?) 자동 보정 단위 테스트."""

import unittest

from bot.web import server as web_server
from bot.web.speech import ensure_speech_question_mark


class TestEnsureSpeechQuestionMark(unittest.TestCase):
    def test_interrogative_endings_get_question_mark(self):
        cases = [
            ("오늘 일정 뭐야", "오늘 일정 뭐야?"),
            ("내일 회의 몇 시야", "내일 회의 몇 시야?"),
            ("오늘 일정 있어", "오늘 일정 있어?"),
            ("내일 할 일 없어", "내일 할 일 없어?"),
            ("이거 맞아", "이거 맞아?"),
            ("이 루틴 어때", "이 루틴 어때?"),
            ("이 루틴 어때요", "이 루틴 어때요?"),
            ("레티날 발라도 돼", "레티날 발라도 돼?"),
            ("내가 이거 먹어도 돼", "내가 이거 먹어도 돼?"),
            ("오늘 비 올까", "오늘 비 올까?"),
            ("내일 날씨 어떨까요", "내일 날씨 어떨까요?"),
            ("저녁에 뭐 먹을까", "저녁에 뭐 먹을까?"),
            ("같이 갈래", "같이 갈래?"),
            ("밥 먹었니", "밥 먹었니?"),
            ("지금 서버 살아있니", "지금 서버 살아있니?"),
            ("이 방법이 맞는 건가", "이 방법이 맞는 건가?"),
            ("이거 정말 사실인가", "이거 정말 사실인가?"),
            ("배포 완료됐나요", "배포 완료됐나요?"),
            ("오늘 일정 있어.", "오늘 일정 있어?"),
            ("어디야", "어디야?"),
            ("언제야", "언제야?"),
            ("진짜야", "진짜야?"),
            ("그거 가능해", "그거 가능해?"),
            ("혹시 내일 시간 돼", "혹시 내일 시간 돼?"),
            ("왜 에러가 나", "왜 에러가 나?"),
            ("어떻게 고쳐야 해", "어떻게 고쳐야 해?"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(ensure_speech_question_mark(raw), expected)

    def test_commands_and_declaratives_unchanged(self):
        cases = [
            "오늘 일정 알려줘",
            "이 파일 저장해 주세요",
            "어떻게 하는지 알려줘",
            "내일 회의 잡아줘.",
            "지금 할게",
            "내일 확인해볼게요",
            "알겠습니다",
            "반영했습니다.",
            "잘 모르겠어",
            "고마워",
            "할머니",
            "어머니",
            "비 오니까",
            "나는 지금 집에 있어",
            "오늘 일정 있어?",
            "와 대박이다!",
            "오늘 날씨 좋네~",
            "잠깐만...",
            "",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(ensure_speech_question_mark(raw), raw)

    def test_none_input_returns_empty(self):
        self.assertEqual(ensure_speech_question_mark(None), "")

    def test_server_reexports_helper(self):
        self.assertIs(web_server.ensure_speech_question_mark, ensure_speech_question_mark)


if __name__ == "__main__":
    unittest.main()
