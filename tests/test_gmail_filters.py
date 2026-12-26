"""test_gmail_filters — 항목별 Gmail 검색 필터 레지스트리 및 실행 단위 테스트."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

_SRC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"
)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from bot.google.gmail_filters import (
    build_search_query,
    domain_matches_allowed,
    evaluate_message_safety,
    extract_sender_domain,
    get_filter,
    list_filters,
    load_filter_registry,
)
from bot.google.gmail_manager import GmailManager
from bot.google.google_auth import GoogleAuthManager


class TestGmailFilters(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.auth_mgr = GoogleAuthManager(
            credentials_file=os.path.join(self.temp_dir.name, "credentials.json"),
            token_file=os.path.join(self.temp_dir.name, "token.json"),
        )
        self.gmail_mgr = GmailManager(
            auth_manager=self.auth_mgr,
            vault_file=os.path.join(self.temp_dir.name, "_bot", "메일.md"),
            state_file=os.path.join(self.temp_dir.name, "gmail_sync_state.json"),
        )
        self.registry = load_filter_registry()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_initial_registry_has_three_filters(self):
        filters = list_filters(enabled_only=True)
        ids = [f["id"] for f in filters]
        self.assertEqual(
            ids,
            [
                "notion_doc_updates",
                "finance_openbanking_notice",
                "terms_dormant_notice",
            ],
        )
        notion = get_filter("notion_doc_updates")
        self.assertEqual(notion["action"], "trash")
        self.assertIn("mail.notion.so", notion["allowed_sender_domains"])
        self.assertIn("notion.so", notion["allowed_sender_domains"])
        self.assertIn("makenotion.com", notion["allowed_sender_domains"])

    def test_domain_boundary_matching(self):
        self.assertEqual(extract_sender_domain('Notion Team <notify@mail.notion.so>'), "mail.notion.so")
        self.assertEqual(extract_sender_domain("user@NOTION.SO"), "notion.so")
        self.assertEqual(extract_sender_domain("invalid-header"), "")

        allowed = ["mail.notion.so", "notion.so", "makenotion.com"]
        self.assertTrue(domain_matches_allowed("mail.notion.so", allowed))
        self.assertTrue(domain_matches_allowed("notion.so", allowed))
        self.assertTrue(domain_matches_allowed("sub.makenotion.com", allowed))
        # 스푸핑/타 서비스 차단
        self.assertFalse(domain_matches_allowed("evil-notion.so", allowed))
        self.assertFalse(domain_matches_allowed("notion.so.evil.com", allowed))
        self.assertFalse(domain_matches_allowed("docs.google.com", allowed))
        self.assertFalse(domain_matches_allowed("", allowed))

    def test_build_search_query_guards_trash_and_spam(self):
        fdef = get_filter("notion_doc_updates")
        q = build_search_query(fdef)
        self.assertIn("-in:trash", q)
        self.assertIn("-in:spam", q)
        self.assertIn("from:notify@mail.notion.so", q)

        q_extra = build_search_query(fdef, extra_query="is:unread")
        self.assertIn("(is:unread)", q_extra)

    def test_notion_safety_guard(self):
        fdef = get_filter("notion_doc_updates")
        g_ex = self.registry["global_exclude_terms"]

        # 승인 케이스 (실제 Notion 알림)
        ok, _ = evaluate_message_safety(
            {
                "from": "Notion Team <notify@mail.notion.so>",
                "subject": "o-sh에서 길남 김 님 외 5명이 업데이트했습니다",
            },
            fdef,
            g_ex,
        )
        self.assertTrue(ok)

        # 차단: 타 서비스 문서 업데이트
        ok, reason = evaluate_message_safety(
            {
                "from": "Google Docs <comments-noreply@docs.google.com>",
                "subject": "문서에 새로운 댓글이 달렸습니다",
            },
            fdef,
            g_ex,
        )
        self.assertFalse(ok)
        self.assertIn("발신 도메인", reason)

        # 차단: 도메인 스푸핑
        ok, _ = evaluate_message_safety(
            {
                "from": "Notion <notify@notion.so.evil.com>",
                "subject": "o-sh에서 업데이트했습니다",
            },
            fdef,
            g_ex,
        )
        self.assertFalse(ok)

        # 차단: Notion 결제/보안 메일
        for subj in ["Notion 결제 영수증", "Your Notion invoice", "Notion 보안 알림"]:
            ok, _ = evaluate_message_safety(
                {"from": "Notion <notify@mail.notion.so>", "subject": subj},
                fdef,
                g_ex,
            )
            self.assertFalse(ok, f"차단되어야 함: {subj}")

    def test_finance_and_terms_safety_guards(self):
        g_ex = self.registry["global_exclude_terms"]
        fin = get_filter("finance_openbanking_notice")
        terms = get_filter("terms_dormant_notice")

        # 금융 고지 승인
        for msg in [
            {"from": '"NH농협" <openbanking@nonghyup.com>', "subject": "2026년 2분기 오픈뱅킹 금융거래정보 제공사실 안내(농·축협)"},
            {"from": '"하나은행" <hanamail@hanafn.com>', "subject": "[하나은행]네이버페이머니하나통장 금융거래정보 제공 사실 안내"},
            {"from": '"하나카드" <no-reply@hanacard.co.kr>', "subject": "개인신용정보 전송내역 기록 통지서"},
        ]:
            ok, reason = evaluate_message_safety(msg, fin, g_ex)
            self.assertTrue(ok, f"승인되어야 함: {msg['subject']} ({reason})")

        # 금융 고지 차단 (실제 결제/이체/취소 등)
        for subj in ["오픈뱅킹 출금 승인 안내", "TVING 정기결제 완료 안내"]:
            ok, _ = evaluate_message_safety({"from": "bank@example.com", "subject": subj}, fin, g_ex)
            self.assertFalse(ok, f"차단되어야 함: {subj}")

        # 약관·휴면 승인
        for subj in [
            "[신한은행]슈퍼SOL 모바일 플랫폼 이용약관 개정",
            "[신한카드] 올댓 휴면계정 전환 안내",
            "[삼성카드] 표준전자금융거래 기본약관 변경 안내",
            "Google Play 서비스약관 변경 안내",
        ]:
            ok, reason = evaluate_message_safety({"from": "svc@example.com", "subject": subj}, terms, g_ex)
            self.assertTrue(ok, f"승인되어야 함: {subj} ({reason})")

        # 약관·휴면 차단 (종료/구매/해제/삭제/활성/공유)
        for subj in [
            "KB바이오인증 공항연계 서비스 종료 및 약관변경 안내",
            "구매 확인 안내",
            "[사람인] 개인회원 휴면해제 안내",
            "휴면 회원 정보 삭제 안내",
            "[패션플러스] 활성 계정 전환 안내",
            "Google 계정 데이터 일부를 onorca.dev에 공유하셨습니다",
        ]:
            ok, _ = evaluate_message_safety({"from": "svc@example.com", "subject": subj}, terms, g_ex)
            self.assertFalse(ok, f"차단되어야 함: {subj}")

    def test_apply_filters_dry_run_and_apply_with_dedup(self):
        notion_ok = {
            "id": "m_notion",
            "from": "Notion Team <notify@mail.notion.so>",
            "subject": "o-sh에서 업데이트했습니다",
            "date": "2026-12-26 07:00",
        }
        other_svc = {
            "id": "m_other",
            "from": "Docs <comments@docs.google.com>",
            "subject": "문서 댓글 알림",
            "date": "2026-12-26 07:10",
        }
        terms_ok = {
            "id": "m_terms",
            "from": "card@samsungcard.com",
            "subject": "표준전자금융거래 기본약관 변경 안내",
            "date": "2026-12-25 12:00",
        }

        def fake_meta(query, max_results=50, paginate=False):
            if "mail.notion.so" in query:
                return [notion_ok, other_svc]
            if "오픈뱅킹" in query:
                # 중복 ID 검증용
                return [notion_ok]
            if "약관" in query:
                return [terms_ok]
            return []

        with patch.object(self.gmail_mgr, "list_message_metadata", side_effect=fake_meta), \
             patch.object(self.gmail_mgr, "trash_message", return_value=True) as mock_trash:
            # 1. dry-run: 삭제 호출 없음
            res_dry = self.gmail_mgr.apply_filters(dry_run=True)
            self.assertTrue(res_dry["ok"])
            self.assertTrue(res_dry["dryRun"])
            self.assertEqual(res_dry["totalMatched"], 3)  # m_notion 중복 제거
            self.assertEqual(res_dry["totalApproved"], 2)
            self.assertEqual(res_dry["totalSkipped"], 1)
            self.assertEqual(res_dry["totalTrashed"], 0)
            mock_trash.assert_not_called()

            # 2. apply: 승인 건만 삭제
            res_apply = self.gmail_mgr.apply_filters(dry_run=False)
            self.assertTrue(res_apply["ok"])
            self.assertFalse(res_apply["dryRun"])
            self.assertEqual(res_apply["totalTrashed"], 2)
            trashed_calls = [c.args[0] for c in mock_trash.call_args_list]
            self.assertEqual(trashed_calls, ["m_notion", "m_terms"])

    def test_apply_filter_unknown_id_and_report_action(self):
        with self.assertRaises(KeyError):
            self.gmail_mgr.apply_filter("nonexistent_filter")

        custom_file = os.path.join(self.temp_dir.name, "custom_filters.json")
        with open(custom_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "version": 1,
                    "global_exclude_terms": [],
                    "filters": [
                        {
                            "id": "report_only",
                            "name": "조회 전용",
                            "enabled": True,
                            "action": "report",
                            "query": "subject:리포트",
                            "allowed_sender_domains": [],
                            "subject_include_any": ["리포트"],
                            "subject_exclude_any": [],
                        }
                    ],
                },
                f,
                ensure_ascii=False,
            )

        with patch.object(
            self.gmail_mgr,
            "list_message_metadata",
            return_value=[{"id": "m_rep", "from": "a@b.com", "subject": "주간 리포트", "date": ""}],
        ), patch.object(self.gmail_mgr, "trash_message") as mock_trash:
            res = self.gmail_mgr.apply_filter("report_only", dry_run=False, filters_file=custom_file)
            self.assertEqual(res["totalApproved"], 1)
            self.assertEqual(res["totalTrashed"], 0)
            mock_trash.assert_not_called()

    def test_list_message_metadata_uses_metadata_format(self):
        mock_service = MagicMock()
        mock_messages = mock_service.users.return_value.messages.return_value
        mock_messages.list.return_value.execute.return_value = {"messages": [{"id": "m1"}]}
        mock_messages.get.return_value.execute.return_value = {
            "id": "m1",
            "threadId": "t1",
            "labelIds": ["INBOX", "UNREAD"],
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "테스트 제목"},
                    {"name": "From", "value": "Notion Team <notify@mail.notion.so>"},
                    {"name": "Date", "value": "Sun, 22 Nov 2026 12:00:00 +0900"},
                ]
            },
        }

        with patch.object(self.gmail_mgr, "get_service", return_value=mock_service):
            items = self.gmail_mgr.list_message_metadata("from:mail.notion.so", max_results=10)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["id"], "m1")
            mock_messages.get.assert_called_once_with(
                userId="me",
                id="m1",
                format="metadata",
                metadataHeaders=["Subject", "From", "Date", "To"],
            )


if __name__ == "__main__":
    unittest.main()
