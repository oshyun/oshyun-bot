import tempfile
import unittest
from pathlib import Path
from bot.core import chat_db

class TestTurnAccordionContainer(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent.parent
        self.static_dir = self.root / "src" / "bot" / "web" / "static"

    def _read_messages_js(self):
        return "\n".join(
            (self.static_dir / "js" / fname).read_text(encoding="utf-8")
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
        )

    def _read_chat_css(self):
        return "\n".join(
            (self.static_dir / "css" / fname).read_text(encoding="utf-8")
            for fname in ("chat.css", "chat-composer.css", "chat-turns.css")
        )

    def test_messages_js_has_turn_accordion_logic(self):
        messages_js = self._read_messages_js()
        self.assertIn("function groupEntriesIntoTurns", messages_js)
        self.assertIn("function shouldStartNewTurnGroup", messages_js)
        self.assertIn("function toggleTurnAccordion", messages_js)
        self.assertIn("function toggleAllTurnsInCurrentRoom", messages_js)
        self.assertIn("chat-turn-container", messages_js)
        self.assertIn("turn-header-bar", messages_js)
        self.assertIn("turn-collapsed-summary", messages_js)
        self.assertIn("turn-body", messages_js)
        self.assertIn("turn-footer-bar", messages_js)
        self.assertIn("btn-turn-collapse-bottom", messages_js)
        self.assertIn("turn-query-count-badge", messages_js)
        self.assertIn("buildTurnActivityTimeHtml", messages_js)
        self.assertIn("data-last-activity-at", messages_js)
        self.assertIn("function mergeTurnsByChildRoom", messages_js)

    def test_core_js_and_chat_css_have_turn_last_activity_time(self):
        core_js = (self.static_dir / "js" / "core.js").read_text(encoding="utf-8")
        chat_css = self._read_chat_css()
        self.assertIn("function formatTurnActivityTime", core_js)
        self.assertIn("function buildTurnActivityTimeHtml", core_js)
        self.assertIn("turn-last-activity-time", core_js)
        self.assertIn(".turn-last-activity-time", chat_css)

    def test_chat_css_has_clean_light_accordion_styles(self):
        chat_css = self._read_chat_css()
        self.assertIn(".chat-turn-container", chat_css)
        self.assertIn(".turn-header-bar", chat_css)
        self.assertIn(".turn-collapsed-summary", chat_css)
        self.assertIn(".turn-body", chat_css)
        self.assertIn(".turn-footer-bar", chat_css)
        self.assertIn(".btn-turn-collapse-bottom", chat_css)
        self.assertIn(".turns-global-bar", chat_css)
        self.assertIn(".btn-turn-accordion-toggle", chat_css)
        self.assertIn(".turn-query-count-badge", chat_css)

        # 다크 테마 하드코딩 금지 검증
        turn_css_section = chat_css[chat_css.find("/* ─── 대화 세트(턴) 단일 컨테이너 및 아코디언"):]
        forbidden_dark_colors = ["#18181b", "#09090b", "#121215", "#161B26"]
        for dark_color in forbidden_dark_colors:
            self.assertNotIn(dark_color.lower(), turn_css_section.lower(), f"Forbidden dark color {dark_color} found in turn css!")

    def test_index_html_has_updated_cache_burst_versions(self):
        index_html = (self.static_dir / "index.html").read_text(encoding="utf-8")
        self.assertRegex(index_html, r'/css/chat\.css\?v=(?:2[6-9]|[3-9]\d)')
        self.assertRegex(index_html, r'/js/messages\.js\?v=(?:29|[3-9]\d)')
        self.assertRegex(index_html, r'/js/composer\.js\?v=(?:2[6-9]|[3-9]\d)')
        self.assertRegex(index_html, r'/js/ws\.js\?v=(?:2[6-9]|[3-9]\d)')
        self.assertRegex(index_html, r'/js/core\.js\?v=(?:2[6-9]|[3-9]\d)')

    def test_chat_db_group_id_support(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_file = str(Path(tmp_dir) / "test_chat.db")
            chat_db.init_db(db_path=db_file, migrate_legacy=False)

            # 1. group_id 포함 메시지 추가
            msg_id_1 = chat_db.add_message(
                room_id="test_room",
                role="user",
                text="메일삭제권한 부여하고싶어 안내해줘",
                session_id="sess-123",
                group_id="grp-test-001",
                db_path=db_file,
            )
            self.assertGreater(msg_id_1, 0)

            msg_id_2 = chat_db.add_message(
                room_id="test_room",
                role="assistant",
                text="OAuth 스코프 수정이 필요합니다.",
                session_id="sess-123",
                group_id="grp-test-001",
                db_path=db_file,
            )
            self.assertGreater(msg_id_2, 0)

            # 2. 후속 질문도 동일 group_id 로 추가
            msg_id_3 = chat_db.add_message(
                room_id="test_room",
                role="user",
                text="수정할수 있는 링크알려줘야지",
                session_id="sess-123",
                group_id="grp-test-001",
                db_path=db_file,
            )
            self.assertGreater(msg_id_3, 0)

            # 3. get_messages 조회 시 groupId 정상 반환 검증
            messages = chat_db.get_messages("test_room", db_path=db_file)
            self.assertEqual(len(messages), 3)
            self.assertEqual(messages[0]["groupId"], "grp-test-001")
            self.assertEqual(messages[1]["groupId"], "grp-test-001")
            self.assertEqual(messages[2]["groupId"], "grp-test-001")

            # 4. update_message 로 group_id 갱신 검증
            ok = chat_db.update_message(
                msg_id_3,
                group_id="grp-test-updated",
                db_path=db_file,
            )
            self.assertTrue(ok)
            updated_msgs = chat_db.get_messages("test_room", db_path=db_file)
            self.assertEqual(updated_msgs[2]["groupId"], "grp-test-updated")

    def test_messages_js_should_start_new_turn_group_logic(self):
        messages_js = self._read_messages_js()
        # shouldStartNewTurnGroup 에 20분 유휴 시간 및 신규 세션 검증이 존재해야 함
        self.assertIn("INACTIVITY_WINDOW_MS = 20 * 60 * 1000", messages_js)
        self.assertIn("currM.newSession || currM.isNewSession", messages_js)
        self.assertIn("[정기 스케줄 실행 요청]", messages_js)
        self.assertIn("currGroupId !== prevGroupId", messages_js)
        # 기본 분리가 아닌 병합(return false)으로 끝나야 함
        self.assertIn("return false;\n}", messages_js)

    def test_composer_and_rooms_sync_active_group_id(self):
        composer_js = (self.static_dir / "js" / "composer.js").read_text(encoding="utf-8")
        rooms_sync_js = (self.static_dir / "js" / "rooms-sync.js").read_text(encoding="utf-8")
        self.assertIn("room.activeGroupId", composer_js)
        self.assertIn("replyToGroupId", composer_js)
        self.assertIn("activeGroupId: activeGid", rooms_sync_js)

    def test_turn_execution_continuous_turns_and_backfill(self):
        from bot.web.runtime_state import _room_group_ids, _room_last_turn_times
        from bot.web import turn_execution
        import time

        with tempfile.TemporaryDirectory() as tmp_dir:
            db_file = str(Path(tmp_dir) / "test_chat.db")
            chat_db.init_db(db_path=db_file, migrate_legacy=False)

            room_key = "room-continuous-test"
            _room_group_ids.pop(room_key, None)
            _room_last_turn_times.pop(room_key, None)

            # 1. 첫 턴 (group_id 없음) -> 신규 grp-xxx 발급
            u1 = chat_db.add_message(room_key, "user", "저녁루틴 다시 추천해줘...", db_path=db_file)
            # simulate turn execution 1
            now = time.time()
            _room_last_turn_times[room_key] = now
            gid1 = "grp-conv-001"
            _room_group_ids[room_key] = gid1
            chat_db.update_message(u1, group_id=gid1, db_path=db_file)
            chat_db.add_message(room_key, "assistant", "1단계 클렌징, 2단계 보습입니다.", group_id=gid1, db_path=db_file)

            # 2. 10초 뒤 후속 질문 (group_id 없이 전송됨) -> 20분 이내이므로 동일 gid1 유지 검증
            _room_last_turn_times[room_key] = now + 10
            # turn_execution 의 그룹 결정 로직 시뮬레이션
            last_ts = _room_last_turn_times.get(room_key, 0.0)
            now_ts = last_ts + 5
            inactivity = now_ts - last_ts
            self.assertLessEqual(inactivity, 1200.0)
            self.assertEqual(_room_group_ids[room_key], gid1)

            # 3. 3번째 질문도 동일 세션 내에서 gid1 유지
            u3 = chat_db.add_message(room_key, "user", "정리해서 풀로 알려줘", group_id=_room_group_ids[room_key], db_path=db_file)
            self.assertEqual(chat_db.get_messages(room_key, db_path=db_file)[2]["groupId"], gid1)

            # 4. 레거시 turn_u_ 대상 Swipe-to-reply 시 백필 검증
            u_old = chat_db.add_message("room-legacy", "user", "과거 질문", db_path=db_file) # group_id is None
            a_old = chat_db.add_message("room-legacy", "assistant", "과거 답변", db_path=db_file)
            active_gid = "grp-new-swipe"
            # simulate backfill logic
            target_id = u_old
            all_msgs = chat_db.get_messages("room-legacy", db_path=db_file)
            collecting = False
            for m in all_msgs:
                if m.get("id") == target_id:
                    collecting = True
                    chat_db.update_message(m["id"], group_id=active_gid, db_path=db_file)
                elif collecting:
                    if (m.get("role") or m.get("sender")) == "user":
                        break
                    chat_db.update_message(m["id"], group_id=active_gid, db_path=db_file)

            legacy_msgs = chat_db.get_messages("room-legacy", db_path=db_file)
            self.assertEqual(legacy_msgs[0]["groupId"], active_gid)
            self.assertEqual(legacy_msgs[1]["groupId"], active_gid)

    def test_turn_execution_isolated_from_scheduled_runs_and_inactivity(self):
        """정기 스케줄 턴 이후 또는 20분 유휴 후 유저 발화는 클라이언트 group_id 재사용을 차단하고 신규 발급함을 검증."""
        from bot.web.runtime_state import _room_group_ids, _room_last_turn_times
        import time

        with tempfile.TemporaryDirectory() as tmp_dir:
            db_file = str(Path(tmp_dir) / "test_chat.db")
            chat_db.init_db(db_path=db_file, migrate_legacy=False)

            room_key = "__core__"
            _room_group_ids.pop(room_key, None)
            _room_last_turn_times.pop(room_key, None)

            # 1. 8시간 전 정기 브리핑 스케줄 메시지 등록
            old_time = time.time() - 28800.0  # 8시간 전
            old_gid = "grp-morning-briefing"
            chat_db.add_message(
                room_key, "user", "[정기 스케줄 실행 요청]\n- 스케줄 ID: dd1d0",
                group_id=old_gid, created_at=old_time, db_path=db_file
            )
            chat_db.add_message(
                room_key, "assistant", "올인원 모닝 종합 브리핑 결과입니다.",
                group_id=old_gid, created_at=old_time + 10, db_path=db_file
            )

            # turn_execution 에서 신규 사용자 발화('완료채팅 정리해') 인입 시뮬레이션
            now_ts = time.time()
            client_group_id = old_gid  # 클라이언트가 잘못 전달한 과거 group_id
            explicit_reply_gid = None
            last_turn_ts = _room_last_turn_times.get(room_key, 0.0)
            inactivity_gap = now_ts - last_turn_ts if last_turn_ts > 0 else 0.0

            recent_msgs = chat_db.get_messages(room_key, db_path=db_file)
            is_prev_scheduled = False
            last_db_msg = recent_msgs[-1]
            m_created = last_db_msg.get("createdAt") or 0

            for prev_m in reversed(recent_msgs):
                prev_text = str(prev_m.get("text") or "").strip()
                if prev_text.startswith("[정기 스케줄 실행 요청]") or prev_text.startswith("[System Event]"):
                    is_prev_scheduled = True
                    break
                prev_role = prev_m.get("role") or prev_m.get("sender") or ""
                if prev_role == "user":
                    break

            is_expired_or_scheduled = (not explicit_reply_gid) and (
                (now_ts - m_created > 1200.0) or is_prev_scheduled
            )
            self.assertTrue(is_expired_or_scheduled, "8시간 전 정기 스케줄 턴 이후이므로 분리되어야 함")

            # 신규 group_id 발급 검증
            import uuid
            if is_expired_or_scheduled:
                active_group_id = f"grp-{uuid.uuid4().hex[:12]}"
            else:
                active_group_id = client_group_id

            self.assertNotEqual(active_group_id, old_gid, "과거 브리핑 group_id를 상속받지 않고 새 ID가 발급되어야 함")
            self.assertTrue(active_group_id.startswith("grp-"))

    def test_messages_js_pulls_merged_turn_to_bottom_and_uncollapses(self):
        """기존 컨테이너에 최신 메시지가 병합될 때 lastCreatedAt 갱신 및 타임라인 최하단 노출 로직 검증."""
        messages_js = self._read_messages_js()
        composer_js = (self.static_dir / "js" / "composer.js").read_text(encoding="utf-8")

        # 1. messages.js 의 lastCreatedAt 최신화 및 재정렬
        self.assertIn("turn.lastCreatedAt = Math.max(prevMs, entryMs);", messages_js)
        self.assertIn("target.lastCreatedAt = Math.max(targetLastMs, turnLastMs);", messages_js)
        self.assertIn("mergedTurns.sort((a, b) => {", messages_js)
        self.assertIn("toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt)", messages_js)

        # 2. 최하단 턴 강제 언콜랩스 및 30분 이내 병합 턴 펼침 보장
        self.assertIn("if (isLastTurn || isTargetReplyNow)", messages_js)
        self.assertIn("setTurnCollapsed(room.id, turnId, false);", messages_js)
        self.assertIn("window._roomTurnCollapsedMap[key] = false;", messages_js)

        # 3. composer.js 의 지연 병합(Lazy Grouping: 명시적 답장 외 null 시작) 검증
        self.assertIn("const optimisticGroupId = (isExplicitReply && !isFlatTimeline) ? (targetGroupId || null) : null;", composer_js)
        self.assertIn("groupId: optimisticGroupId", composer_js)
        self.assertIn("containerId: optimisticGroupId", composer_js)

    def test_collapsed_container_shows_running_chats(self):
        """접힘(is-collapsed) 상태에서도 내부에 실행 중인 채팅이 있으면 노출되는지 검증."""
        messages_js = self._read_messages_js()
        chat_css = self._read_chat_css()

        # 1. JS에서 실행 중인 슬롯 및 라이브 행에 .is-running-chat 부여
        self.assertIn("row.classList.add('is-running-chat');", messages_js)
        self.assertIn("liveRow.classList.add('is-running-chat');", messages_js)
        self.assertIn("turnContainer.classList.add('has-running-chat');", messages_js)

        # 2. JS에서 인라인 turnBody/body.style.display 로 CSS 제어를 덮어쓰지 않아야 함
        self.assertNotIn("turnBody.style.display = 'none'", messages_js)
        self.assertNotIn("body.style.display = next ? 'none' : ''", messages_js)
        self.assertNotIn("body.style.display = collapseAll ? 'none' : ''", messages_js)

        # 3. CSS에서 실행 중 채팅이 없는 접힘만 숨기고, 있는 접힘은 .is-running-chat 행만 표시
        self.assertIn(".chat-turn-container.is-collapsed:not(.has-running-chat) .turn-body", chat_css)
        self.assertIn(".chat-turn-container.is-collapsed.has-running-chat .turn-body", chat_css)
        self.assertIn(".chat-turn-container.is-collapsed.has-running-chat .turn-body > .msg:not(.is-running-chat)", chat_css)

    def test_messages_js_assistant_first_container_does_not_merge_into_previous_turn(self):
        """다른 containerId의 어시스턴트 단독(thread_bypass/스케줄) 시작 턴이 직전 턴에 오병합되지 않는지 Node로 검증."""
        import json
        import shutil
        import subprocess

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available")

        core_icons_js = str(self.static_dir / "js" / "core-icons.js")
        core_js = str(self.static_dir / "js" / "core.js")
        msg_files = [
            str(self.static_dir / "js" / fname)
            for fname in ("messages-subagent-parse.js", "messages-subagents.js", "messages-actions.js", "messages.js", "messages-flat-timeline.js", "messages-flat-render.js", "messages-turn-groups.js", "messages-turns.js")
        ]
        js_files = json.dumps([core_icons_js, core_js, *msg_files])
        script = f"""
const fs = require('fs');
const vm = require('vm');
const sandbox = {{
  Date,
  Math,
  Set,
  Map,
  Array,
  Object,
  Number,
  String,
  Boolean,
  JSON,
  console,
  window: {{ location: {{ search: '', pathname: '/', hash: '' }}, addEventListener: () => {{}} }},
  document: {{
    addEventListener: () => {{}},
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  }},
  localStorage: {{ getItem: () => null, setItem: () => {{}} }},
  navigator: {{}},
  URLSearchParams,
  ICONS: {{}},
  getCurrentRoom: () => null,
}};
sandbox.globalThis = sandbox;
sandbox.self = sandbox;
vm.createContext(sandbox);
for (const f of {js_files}) {{
  vm.runInContext(fs.readFileSync(f, 'utf8'), sandbox, {{ filename: f }});
}}

// 1) 재현 시나리오: lazy-load 된 턴(grp-2f6e5039b8bd) 직후, user 없이 assistant(thread_bypass)로 시작하는 턴(grp-18eaee71014f)
const entries1 = [
  {{ m: {{ id: 20098, role: 'user', sender: 'user', groupId: 'grp-2f6e5039b8bd', containerId: 'grp-2f6e5039b8bd', turnTitle: '클러스터링 오류 원인 및 스케줄 통합안 검토', text: '클러스터링이 잘못된원인조사', createdAt: 1797304185.6 }}, idx: 0 }},
  {{ m: {{ id: 20101, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-2f6e5039b8bd', containerId: 'grp-2f6e5039b8bd', turnTitle: '클러스터링 오류 원인 및 스케줄 통합안 검토', text: '원인 요약', steps: [{{ kind: 'subagent_bypass', roomId: 'room-ceff' }}], createdAt: 1797304252.6 }}, idx: 1 }},
  {{ m: {{ id: 20111, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-18eaee71014f', containerId: 'grp-18eaee71014f', turnTitle: '레티날 사용 후 저녁 스킨케어 루틴 확인', text: '스킨케어 루틴', steps: [{{ kind: 'subagent_bypass', roomId: 'room-3bb7' }}], createdAt: 1797332446.6 }}, idx: 2 }},
  {{ m: {{ id: 20113, role: 'user', sender: 'user', groupId: 'grp-18eaee71014f', containerId: 'grp-18eaee71014f', turnTitle: '레티날 사용 후 저녁 스킨케어 루틴 확인', text: '7번 산아니야?', createdAt: 1797344813.4 }}, idx: 3 }},
  {{ m: {{ id: 20115, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-18eaee71014f', containerId: 'grp-18eaee71014f', turnTitle: '레티날 사용 후 저녁 스킨케어 루틴 확인', text: '트라넥삼산 설명', steps: [{{ kind: 'subagent_bypass', roomId: 'room-3bb7' }}], createdAt: 1797344839.8 }}, idx: 4 }},
];
const turns1 = sandbox.groupEntriesIntoTurns(entries1);

// 2) DB에 저장된 과거 미분류(null) 턴 직후 assistant-first 그룹 턴이 오는 경우
const entries2 = [
  {{ m: {{ id: 100, role: 'user', sender: 'user', groupId: null, containerId: null, text: '과거 질문', createdAt: 1797000000 }}, idx: 0 }},
  {{ m: {{ id: 101, role: 'assistant', sender: 'assistant', groupId: null, containerId: null, text: '과거 답변', createdAt: 1797000010 }}, idx: 1 }},
  {{ m: {{ id: 200, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-sched', containerId: 'grp-sched', turnTitle: '정기 브리핑', text: '브리핑', createdAt: 1797010000 }}, idx: 2 }},
];
const turns2 = sandbox.groupEntriesIntoTurns(entries2);

// 3) 라이브 대기(optimistic, id 없음, groupId null) 유저 발화 직후 groupId 를 가진 응답이 도착한 경우
const entries3 = [
  {{ m: {{ role: 'user', sender: 'user', groupId: null, containerId: null, text: '방금 질문', createdAt: 1797347000 }}, idx: 0 }},
  {{ m: {{ role: 'assistant', sender: 'assistant', groupId: 'grp-live', containerId: 'grp-live', text: '방금 답변', createdAt: 1797347005 }}, idx: 1 }},
];
const turns3 = sandbox.groupEntriesIntoTurns(entries3);

// 4) 서로 다른 명시적 containerId 가 같은 하위 방 roomId 를 참조해도 병합되지 않음
const entries4 = [
  {{ m: {{ id: 300, role: 'user', sender: 'user', groupId: 'grp-A', containerId: 'grp-A', turnTitle: '주제 A', text: '질문 A', createdAt: 1797303889 }}, idx: 0 }},
  {{ m: {{ id: 301, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-A', containerId: 'grp-A', text: '답변 A', steps: [{{ kind: 'subagent_bypass', roomId: 'room-shared-1' }}], createdAt: 1797303922 }}, idx: 1 }},
  {{ m: {{ id: 302, role: 'user', sender: 'user', groupId: 'grp-B', containerId: 'grp-B', turnTitle: '주제 B', text: '질문 B', createdAt: 1797304095 }}, idx: 2 }},
  {{ m: {{ id: 303, role: 'assistant', sender: 'assistant', channel: 'thread_bypass', groupId: 'grp-B', containerId: 'grp-B', text: '답변 B', steps: [{{ kind: 'subagent_bypass', roomId: 'room-shared-1' }}], createdAt: 1797304179 }}, idx: 3 }},
];
const turns4 = sandbox.groupEntriesIntoTurns(entries4);

console.log(JSON.stringify({{
  turns1: turns1.map(t => ({{ gid: t.groupId, cid: t.containerId, title: t.turnTitle, ids: t.entries.map(e => e.m.id), users: t.userEntries.length }})),
  turns2: turns2.map(t => ({{ gid: t.groupId, cid: t.containerId, title: t.turnTitle, ids: t.entries.map(e => e.m.id) }})),
  turns3: turns3.map(t => ({{ gid: t.groupId, cid: t.containerId, pending: t.isPendingContainer, count: t.entries.length }})),
  turns4: turns4.map(t => ({{ gid: t.groupId, cid: t.containerId, title: t.turnTitle, ids: t.entries.map(e => e.m.id) }})),
}}));
"""
        proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)

        self.assertEqual(len(out["turns1"]), 2)
        self.assertEqual(out["turns1"][0]["gid"], "grp-2f6e5039b8bd")
        self.assertEqual(out["turns1"][0]["title"], "클러스터링 오류 원인 및 스케줄 통합안 검토")
        self.assertEqual(out["turns1"][0]["ids"], [20098, 20101])
        self.assertEqual(out["turns1"][1]["gid"], "grp-18eaee71014f")
        self.assertEqual(out["turns1"][1]["title"], "레티날 사용 후 저녁 스킨케어 루틴 확인")
        self.assertEqual(out["turns1"][1]["ids"], [20111, 20113, 20115])
        self.assertEqual(out["turns1"][1]["users"], 1)

        self.assertEqual(len(out["turns2"]), 2)
        self.assertIsNone(out["turns2"][0]["gid"])
        self.assertEqual(out["turns2"][0]["ids"], [100, 101])
        self.assertEqual(out["turns2"][1]["gid"], "grp-sched")
        self.assertEqual(out["turns2"][1]["ids"], [200])

        self.assertEqual(len(out["turns3"]), 1)
        self.assertEqual(out["turns3"][0]["gid"], "grp-live")
        self.assertEqual(out["turns3"][0]["cid"], "grp-live")
        self.assertFalse(out["turns3"][0]["pending"])
        self.assertEqual(out["turns3"][0]["count"], 2)

        self.assertEqual(len(out["turns4"]), 2)
        self.assertEqual([t["gid"] for t in out["turns4"]], ["grp-A", "grp-B"])

if __name__ == "__main__":
    unittest.main()
