"""STT 도메인 고유명사·오인식 용어 보정 사전 단위 테스트."""

import unittest

from bot.web import server as web_server
from bot.web.speech import (
    DOMAIN_TERM_CORRECTIONS,
    DomainTermRule,
    correct_speech_domain_terms,
)


class TestCorrectSpeechDomainTerms(unittest.TestCase):
    def test_skincare_terms_corrected(self):
        cases = [
            ("저녁 루틴에 레티나 발랐어", "저녁 루틴에 레티날 발랐어"),
            ("피부에 레티나를 바른다", "피부에 레티날를 바른다"),
            ("나이아신 아마이드 세럼 추천", "나이아신아마이드 세럼 추천"),
            ("히아루론산이랑 세라마이드즈 같이 써도 돼?", "히알루론산이랑 세라마이드 같이 써도 돼?"),
            ("살리실 산 토너 사용법", "살리실산 토너 사용법"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(correct_speech_domain_terms(raw), expected)

    def test_health_terms_corrected(self):
        cases = [
            ("오늘 항히스타민즈 먹었어", "오늘 항히스타민제 먹었어"),
            ("항히스타민즈가 필요해", "항히스타민제가 필요해"),
            ("오메가 쓰리랑 이부프로팬 챙겨줘", "오메가3랑 이부프로펜 챙겨줘"),
            ("아세트아미노팬 복용 간격 알려줘", "아세트아미노펜 복용 간격 알려줘"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(correct_speech_domain_terms(raw), expected)

    def test_dev_terms_corrected(self):
        cases = [
            ("옵시디안 노트 열어서 에이투유아이로 정리해줘", "옵시디언 노트 열어서 A2UI로 정리해줘"),
            ("워크트 리 만들고 에이지와이로 테스트 돌려", "워크트리 만들고 agy로 테스트 돌려"),
            ("오션봇 코드 푸시해줘", "oshyun-bot 코드 푸시해줘"),
            ("파스트API 웹소켓트 연결 확인", "FastAPI 웹소켓 연결 확인"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(correct_speech_domain_terms(raw), expected)

    def test_ambiguous_and_everyday_words_not_corrupted(self):
        cases = [
            "맥북 레티나 디스플레이 해상도 어때?",
            "안과에서 망막 레티나 검사 받았어",
            "레티나이트라는 단어는 그대로 유지",
            "가레티나 피부 크림",
            "레티나",
            "오늘 날씨 알려주고 점심 메뉴 추천해줘",
            "레티놀 0.1% 크림 바르고 있어",
            "오션봇",
            "",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(correct_speech_domain_terms(raw), raw)

    def test_none_input_returns_empty(self):
        self.assertEqual(correct_speech_domain_terms(None), "")

    def test_extensible_custom_rules(self):
        custom = (
            DomainTermRule("커스텀오인식", "커스텀정답", "custom"),
            DomainTermRule(
                "문맥단어",
                "보정단어",
                "custom",
                context_any=("테스트",),
                exclude_any=("제외",),
            ),
        )
        self.assertEqual(
            correct_speech_domain_terms("커스텀오인식 확인", rules=DOMAIN_TERM_CORRECTIONS + custom),
            "커스텀정답 확인",
        )
        self.assertEqual(
            correct_speech_domain_terms("테스트 중 문맥단어 입력", rules=custom),
            "테스트 중 보정단어 입력",
        )
        self.assertEqual(
            correct_speech_domain_terms("테스트 제외 문맥단어 입력", rules=custom),
            "테스트 제외 문맥단어 입력",
        )
        self.assertEqual(
            correct_speech_domain_terms("일상 대화 문맥단어 입력", rules=custom),
            "일상 대화 문맥단어 입력",
        )

    def test_server_reexports_domain_glossary(self):
        self.assertIs(web_server.correct_speech_domain_terms, correct_speech_domain_terms)
        self.assertIs(web_server.DOMAIN_TERM_CORRECTIONS, DOMAIN_TERM_CORRECTIONS)


if __name__ == "__main__":
    unittest.main()
