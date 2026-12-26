import subprocess
import unittest
from pathlib import Path


class TestEarlySubagentDoneFix(unittest.TestCase):
    def test_reused_room_dispatch_does_not_flash_completed_before_started(self):
        repo_root = Path(__file__).resolve().parent.parent
        script = r"""
        const assert = require('assert');
        const fs = require('fs');
        const vm = require('vm');

        function createEl(tag) {
          const el = {
            tagName: String(tag || 'DIV').toUpperCase(),
            className: '',
            innerHTML: '',
            textContent: '',
            style: {},
            children: [],
            dataset: {},
            attrs: {},
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k]; },
            addEventListener() {},
            appendChild(c) { if (c) this.children.push(c); return c; },
            querySelectorAll() { return []; },
            querySelector() { return null; },
          };
          el.classList = {
            add(...cls) {
              const set = new Set(String(el.className || '').split(/\s+/).filter(Boolean));
              cls.forEach(c => set.add(c));
              el.className = [...set].join(' ');
            },
            remove(...cls) {
              const set = new Set(String(el.className || '').split(/\s+/).filter(Boolean));
              cls.forEach(c => set.delete(c));
              el.className = [...set].join(' ');
            },
            toggle() {},
            contains(c) {
              return String(el.className || '').split(/\s+/).includes(c);
            }
          };
          return el;
        }

        const masterRoom = {
          id: '__core__',
          title: '마스터',
          messages: [{ id: 100, role: 'user', sender: 'user', text: '코드 수정해줘', createdAt: Date.now() - 1000 }]
        };
        const reusedChild = {
          id: 'room-reused-1',
          title: '봇개발 하위작업',
          status: 'completed',
          parentAgentId: '__expert_coding__',
          messages: []
        };
        const ctx = {
          console, Date, Math, Array, Object, String, Number, Boolean, Set, Map, JSON,
          setTimeout: () => 0, clearTimeout: () => {},
          document: {
            createElement: createEl,
            getElementById: () => createEl('div'),
            querySelectorAll: () => [],
            querySelector: () => null,
          },
          window: {},
          ICONS: { chevDown: 'v', chevRight: '>', tool: '', spark: '', brain: '', copy: '', speak: '', refresh: '', reply: '' },
          AGENT_CONFIGS: { __core__: { name: '마스터', role: 'master' }, __expert_coding__: { name: '봇개발', role: 'expert' } },
          ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__'],
          CORE_ROOM_ID: '__core__',
          EXPERT_VAULT_ROOM_ID: '__expert_vault__',
          EXPERT_CODING_ROOM_ID: '__expert_coding__',
          EXPERT_GENERAL_ROOM_ID: '__expert_general__',
          currentRoomId: '__core__',
          chatRooms: [masterRoom, reusedChild],
          roomLiveStates: {},
          serverStatus: { activeRuns: [] },
          latestMasterTasks: [{ id: 'mt-old', roomId: 'room-reused-1', status: 'done' }],
          getRoomById: (id) => ctx.chatRooms.find(r => r.id === id) || null,
          getCurrentRoom: () => masterRoom,
          ensureCoreRoom: () => masterRoom,
          ensureRoomLiveState: (id) => {
            if (!ctx.roomLiveStates[id]) {
              ctx.roomLiveStates[id] = { isRunning: false, jobId: '', taskId: '', feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 };
            }
            return ctx.roomLiveStates[id];
          },
          clearRoomLiveState: (id) => {
            if (ctx.roomLiveStates[id]) {
              ctx.roomLiveStates[id].isRunning = false;
              ctx.roomLiveStates[id].feed = '';
            }
          },
          isOptimisticRunPending: (st) => Boolean(st && st.isRunning && !st.jobId && st.optimisticPendingAt && (Date.now() - st.optimisticPendingAt < 4000)),
          getAgentDisplayInfo: () => ({ name: '하위 에이전트', role: 'sub', badge: '' }),
          getAssistantDisplayInfo: () => ({ name: '하위 에이전트', role: 'sub', badge: '' }),
          escapeHtml: (s) => String(s || ''),
          formatMarkdown: (s) => String(s || ''),
          formatMessageTime: () => '12:33',
          buildMsgTimeHtml: () => '',
          safeAvatarIcon: (s) => String(s || ''),
          filterToolSteps: (s) => Array.isArray(s) ? s.filter(x => x && x.kind !== 'subagent_bypass' && x.tool !== 'bypass') : [],
          isValidChildRoomId: (id) => String(id || '').startsWith('room-'),
          renumberQueuedMessages: () => 0,
          getQueuedMessagesCount: () => 0,
          sortChatRooms: () => {},
          saveChatRoomsToStorage: () => {},
          renderRoomList: () => {},
          renderMessagesForCurrentRoom: () => {},
          renderMessageFooter: () => createEl('div'),
          updateRoomConfigBar: () => {},
          updateComposerStatusBar: () => {},
          updateSendButtonState: () => {},
          syncLiveElapsedTimer: () => {},
          setAgentAvatarStatus: () => {},
          setOrbState: () => {},
          showToast: () => {},
          isJobTerminal: () => false,
          markJobTerminal: () => {},
          upsertServerActiveRun: () => {},
          isDevTaskRoom: () => false,
        };
        vm.createContext(ctx);
        for (const mf of [
          'src/bot/web/static/js/messages-subagent-parse.js', 'src/bot/web/static/js/messages-subagents.js',
          'src/bot/web/static/js/messages-actions.js',
          'src/bot/web/static/js/messages.js',
          'src/bot/web/static/js/messages-flat-timeline.js', 'src/bot/web/static/js/messages-flat-render.js', 'src/bot/web/static/js/messages-turn-groups.js', 'src/bot/web/static/js/messages-turns.js',
          'src/bot/web/static/js/ws.js',
          'src/bot/web/static/js/ws-turn-events.js',
        ]) {
          vm.runInContext(fs.readFileSync(mf, 'utf8'), ctx);
        }
        ctx.renderMessagesForCurrentRoom = () => {};

        // 1. 재사용 방(room-reused-1, 기존 status='completed', 이전 task mt-old='done')에 새 작업 mt-new 디스패치
        ctx.handleWsEvent({
          type: 'orchestrator_dispatch',
          action: 'continue',
          reused: true,
          roomId: 'room-reused-1',
          title: '봇개발 하위작업',
          text: '새 작업 지시',
          parentAgentId: '__core__',
          originRoomId: '__core__',
          targetUiRoomId: '__core__',
          taskId: 'mt-new',
          slotMsgId: 301,
          slotStatus: 'running',
          slotCreatedAt: (Date.now() - 30000) / 1000, // 클라이언트 시계 오차 30초 시뮬레이션
          wait: false
        });

        assert.strictEqual(reusedChild.status, 'running', 'dispatch 직후 재사용 방 status가 running으로 전환되어야 함');
        assert.strictEqual(ctx.roomLiveStates['room-reused-1'].isRunning, true, 'dispatch 직후 liveState.isRunning이 true여야 함');

        const mountedMsg = masterRoom.messages.find(m => m.id === 301);
        assert.ok(mountedMsg, '슬롯 메시지 301이 마운트되어야 함');
        const row = ctx.buildMessageRowDom(mountedMsg, { isNested: true });
        const serialized = JSON.stringify(row);
        assert.ok(!serialized.includes('하위 작업이 완료되었습니다'), '실행 시작 직후 완료 문구가 먼저 노출되면 안 됨: ' + serialized);
        assert.ok(serialized.includes('spinner sm'), '실행 중 스피너가 렌더링되어야 함: ' + serialized);

        // 2. 별도 케이스: liveState가 아직 비어 있고 subRoom.status='completed' 여도 fresh active slot은 완료 오판 금지
        const coldSlot = {
          id: 302,
          role: 'assistant',
          sender: 'assistant',
          channel: 'thread_bypass',
          text: '',
          isSlotPlaceholder: true,
          bypassedFromRoomId: 'room-cold-1',
          slotTaskId: 'mt-cold',
          createdAt: Date.now() - 30000,
          _localMountedAt: Date.now(),
          steps: [{
            kind: 'subagent_bypass',
            tool: 'bypass',
            isSlotPlaceholder: true,
            roomId: 'room-cold-1',
            taskId: 'mt-cold',
            status: 'running',
            reason: '백그라운드 실행 중…'
          }]
        };
        ctx.chatRooms.push({ id: 'room-cold-1', title: '콜드방', status: 'completed', parentAgentId: '__expert_coding__', messages: [] });
        const coldMeta = ctx.extractSlotMetadata(coldSlot);
        assert.strictEqual(coldMeta.isSlotPending, true, 'fresh running 슬롯은 subRoom.status=completed 여도 pending이어야 함');

        // 3. 실제 완료(task terminal) 케이스는 기존대로 완료 문구 표시
        ctx.latestMasterTasks.push({ id: 'mt-finished', roomId: 'room-cold-1', status: 'done' });
        const doneSlot = {
          ...coldSlot,
          id: 303,
          slotTaskId: 'mt-finished',
          steps: [{ ...coldSlot.steps[0], taskId: 'mt-finished' }]
        };
        const doneRow = ctx.buildMessageRowDom(doneSlot, { isNested: true });
        assert.ok(JSON.stringify(doneRow).includes('하위 작업이 완료되었습니다'), 'task terminal일 때는 완료 문구가 정상 표시되어야 함');
        """
        res = subprocess.run(["node", "-e", script], cwd=str(repo_root), capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"JS regression test failed:\n{res.stderr}\n{res.stdout}")

    def test_resolve_status_and_queue_steer_transitions(self):
        repo_root = Path(__file__).resolve().parent.parent
        script = r"""
        const assert = require('assert');
        const fs = require('fs');
        const vm = require('vm');

        const masterRoom = {
          id: '__core__',
          title: '마스터',
          messages: [
            {
              id: 201,
              role: 'assistant',
              sender: 'assistant',
              channel: 'thread_bypass',
              text: '이전 작업 완료 결과',
              isSlotPlaceholder: false,
              bypassedFromRoomId: 'room-sub-1',
              slotTaskId: 'mt-old',
              steps: [{ kind: 'subagent_bypass', tool: 'bypass', roomId: 'room-sub-1', taskId: 'mt-old', status: 'done' }],
              createdAt: Date.now() - 60000
            }
          ]
        };
        const subRoom = { id: 'room-sub-1', title: '재사용방', status: 'completed', parentAgentId: '__expert_coding__', messages: [] };
        const noop = () => {};
        const ctx = {
          console, Date, Math, Array, Object, String, Number, Boolean, Set, Map, JSON,
          setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
          document: { createElement: () => ({ classList: { add: noop, remove: noop, toggle: noop, contains: () => false }, setAttribute: noop, getAttribute: () => '', appendChild: noop, addEventListener: noop, querySelectorAll: () => [], querySelector: () => null, style: {} }), getElementById: () => null, querySelectorAll: () => [], querySelector: () => null },
          window: {},
          ICONS: {},
          AGENT_CONFIGS: { __core__: { name: '마스터', role: 'master' }, __expert_coding__: { name: '봇개발', role: 'expert' } },
          ORCHESTRATOR_ROOM_IDS: ['__core__', '__expert_coding__'],
          CORE_ROOM_ID: '__core__',
          EXPERT_VAULT_ROOM_ID: '__expert_vault__',
          EXPERT_CODING_ROOM_ID: '__expert_coding__',
          EXPERT_GENERAL_ROOM_ID: '__expert_general__',
          currentRoomId: '__core__',
          chatRooms: [masterRoom, subRoom],
          roomLiveStates: {
            'room-sub-1': { isRunning: true, jobId: '', taskId: 'mt-new', feed: '생각하는 중…', steps: [], streamText: '', startedAt: Date.now(), queueCount: 0, optimisticPendingAt: Date.now() }
          },
          serverStatus: { activeRuns: [] },
          latestMasterTasks: [
            { id: 'mt-old', roomId: 'room-sub-1', status: 'done' },
            { id: 'mt-new', roomId: 'room-sub-1', status: 'running' }
          ],
          getRoomById: (id) => ctx.chatRooms.find(r => r.id === id) || null,
          getCurrentRoom: () => masterRoom,
          ensureCoreRoom: () => masterRoom,
          ensureRoomLiveState: (id) => {
            if (!ctx.roomLiveStates[id]) ctx.roomLiveStates[id] = { isRunning: false, jobId: '', taskId: '', feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 };
            return ctx.roomLiveStates[id];
          },
          clearRoomLiveState: (id) => { if (ctx.roomLiveStates[id]) ctx.roomLiveStates[id].isRunning = false; },
          isOptimisticRunPending: (st) => Boolean(st && st.isRunning && !st.jobId && st.optimisticPendingAt && (Date.now() - st.optimisticPendingAt < 4000)),
          isSubtaskOrChildRoom: () => true,
          filterToolSteps: (s) => Array.isArray(s) ? s : [],
          renumberQueuedMessages: (r) => (r && Array.isArray(r.messages)) ? r.messages.filter(m => m && m.queued).length : 0,
          getQueuedMessagesCount: (r) => (r && Array.isArray(r.messages)) ? r.messages.filter(m => m && m.queued).length : 0,
          sortChatRooms: noop,
          saveChatRoomsToStorage: noop,
          renderRoomList: noop,
          renderMessagesForCurrentRoom: noop,
          updateRoomConfigBar: noop,
          updateComposerStatusBar: noop,
          updateSendButtonState: noop,
          syncLiveElapsedTimer: noop,
          setAgentAvatarStatus: noop,
          setOrbState: noop,
          showToast: noop,
          isJobTerminal: () => false,
          markJobTerminal: noop,
          flushLiveStreamBuffer: noop,
          updateSessionBar: noop,
          getTtsMode: () => 'off',
          isVoiceRecording: false,
          fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
          upsertRoomMessage: (r, msg) => { r.messages.push(msg); return msg; },
          handleAgentResponseNotification: noop,
        };
        vm.createContext(ctx);
        vm.runInContext(fs.readFileSync('src/bot/web/static/js/ws-chips.js', 'utf8'), ctx);
        vm.runInContext(fs.readFileSync('src/bot/web/static/js/ws-live-state.js', 'utf8'), ctx);
        vm.runInContext(fs.readFileSync('src/bot/web/static/js/ws.js', 'utf8'), ctx);
        vm.runInContext(fs.readFileSync('src/bot/web/static/js/ws-turn-events.js', 'utf8'), ctx);

        // 1. 이전 bypassMsg(mt-old done)가 있어도 새 task(mt-new)가 실행 중이면 running 반환 & liveState 유지
        const st1 = ctx.resolveChatRoomStatus(subRoom, 'room-sub-1');
        assert.strictEqual(st1, 'running', '새 작업이 실행 중일 때 이전 bypass 보고로 done 오판하면 안 됨');
        assert.strictEqual(ctx.roomLiveStates['room-sub-1'].isRunning, true, 'liveState.isRunning이 해제되면 안 됨');

        // 2. liveState가 없어도 latestMasterTasks의 최신 작업(mt-new running)을 기준으로 판정
        delete ctx.roomLiveStates['room-sub-1'];
        masterRoom.messages = [];
        const st2 = ctx.resolveChatRoomStatus(subRoom, 'room-sub-1');
        assert.strictEqual(st2, 'running', 'latestMasterTasks에서 최신 작업 상태를 우선해야 함');

        // 3. steer / queued 수신 시 targetRoom.status === 'running'
        subRoom.status = 'completed';
        ctx.handleWsEvent({ type: 'steered', roomId: 'room-sub-1', taskId: 'mt-steer', text: '방향 수정' });
        assert.strictEqual(subRoom.status, 'running', 'steered 수신 시 status가 running이어야 함');

        subRoom.status = 'completed';
        ctx.handleWsEvent({ type: 'queued', roomId: 'room-sub-1', text: '다음 질문', position: 1 });
        assert.strictEqual(subRoom.status, 'running', 'queued 수신 시 status가 running이어야 함');

        // 4. 대기열이 남아있는 상태에서 result / error 수신 시 status는 running 유지
        ctx.handleWsEvent({ type: 'result', roomId: 'room-sub-1', text: '중간 완료', jobId: 'j1' });
        assert.strictEqual(subRoom.status, 'running', 'remainingQueued > 0일 때 result 후에도 status가 running이어야 함');

        ctx.handleWsEvent({ type: 'error', roomId: 'room-sub-1', message: '일시 오류', jobId: 'j2' });
        assert.strictEqual(subRoom.status, 'running', 'remainingQueued > 0일 때 error 후에도 status가 running이어야 함');
        """
        res = subprocess.run(["node", "-e", script], cwd=str(repo_root), capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"JS status/queue/steer regression test failed:\n{res.stderr}\n{res.stdout}")


if __name__ == "__main__":
    unittest.main()
