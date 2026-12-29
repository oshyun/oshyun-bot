// ─── 아이콘 SVG 정의 ───
const ICONS = {
  arrowUp: '<svg class="i" viewBox="0 0 24 24"><line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></svg>',
  stop: '<svg class="i" viewBox="0 0 24 24"><rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" stroke="none"/></svg>',
  mic: '<svg class="i" viewBox="0 0 24 24"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg>',
  copy: '<svg class="i" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  volume: '<svg class="i" viewBox="0 0 24 24"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>',
  trash: '<svg class="i" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>',
  chevRight: '<svg class="i chev" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg>',
  chevUp: '<svg class="i chev" viewBox="0 0 24 24"><polyline points="18 15 12 9 6 15"/></svg>',
  chevDown: '<svg class="i chev" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>',
  tool: '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2v3"/><path d="M12 19v3"/><path d="M4.93 4.93l2.12 2.12"/><path d="M16.95 16.95l2.12 2.12"/><path d="M2 12h3"/><path d="M19 12h3"/></svg>',
  folder: '<svg class="i" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>',
  file: '<svg class="i" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
  check: '<svg class="i" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>',
  edit: '<svg class="i" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>',
  search: '<svg class="i" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
  sunrise: '<svg class="i" viewBox="0 0 24 24"><path d="M3 17h18M7 21h10M6 17a6 6 0 0 1 12 0M12 3v4M4 7l2 2m14-2-2 2M2 13h1m18 0h1"/></svg>',
  pulse: '<svg class="i" viewBox="0 0 24 24"><path d="M3 12h4l3-9 4 18 3-9h4"/></svg>',
  terminal: '<svg class="i" viewBox="0 0 24 24"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
  globe: '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>',
  link: '<svg class="i" viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
  externalLink: '<svg class="i ext-arrow" viewBox="0 0 24 24"><line x1="7" y1="17" x2="17" y2="7"/><polyline points="7 7 17 7 17 17"/></svg>',
  close: '<svg class="i" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  refresh: '<svg class="i" viewBox="0 0 24 24"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>',
  steer: '<svg class="i" viewBox="0 0 24 24"><polyline points="15 10 20 15 15 20"/><path d="M4 4v7a4 4 0 0 0 4 4h12"/></svg>',
  brain: '<svg class="i" viewBox="0 0 24 24"><path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 4.44-2.04"/><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-4.44-2.04"/></svg>',
  spark: '<svg class="i" viewBox="0 0 16 16" stroke-width="1.5"><circle cx="8" cy="2" r="0.8"/><line x1="8" y1="2.9" x2="8" y2="5"/><rect x="2.5" y="5" width="11" height="8.5" rx="1.5"/><circle cx="6" cy="9" r="0.8"/><circle cx="10" cy="9" r="0.8"/><line x1="5.5" y1="13.5" x2="5.5" y2="15"/><line x1="10.5" y1="13.5" x2="10.5" y2="15"/></svg>',
  chat: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  bot: '<svg class="i" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="10" rx="2"/><circle cx="12" cy="5" r="2"/><path d="M12 7v4"/><line x1="8" y1="16" x2="8.01" y2="16"/><line x1="16" y1="16" x2="16.01" y2="16"/></svg>',
  shortcut: '<svg class="i" viewBox="0 0 24 24"><rect x="5" y="2" width="14" height="20" rx="3" ry="3"/><line x1="12" y1="18" x2="12.01" y2="18"/><polyline points="9 8 12 5 15 8"/><line x1="12" y1="5" x2="12" y2="13"/></svg>'
};

const CORE_ROOM_ID = '__core__';
const CORE_ROOM_TITLE = '마스터 에이전트';
const EXPERT_GENERAL_ROOM_ID = '__expert_general__';
const EXPERT_GENERAL_TITLE = '일반 대화';
const EXPERT_VAULT_ROOM_ID = '__expert_vault__';
const EXPERT_VAULT_TITLE = '세컨브레인 에이전트';
const EXPERT_CODING_ROOM_ID = '__expert_coding__';
const EXPERT_CODING_TITLE = '봇개발 에이전트';
let ORCHESTRATOR_ROOM_IDS = [
  CORE_ROOM_ID,
  EXPERT_GENERAL_ROOM_ID,
  EXPERT_VAULT_ROOM_ID,
  EXPERT_CODING_ROOM_ID,
];
let agentConfigs = [];
let editingAgentId = null;

function getAgentConfigById(agentId) {
  if (!agentId) return null;
  const clean = String(agentId).trim();
  if (Array.isArray(agentConfigs)) {
    const found = agentConfigs.find(a => a && a.id === clean);
    if (found) return found;
  }
  return null;
}

function isOrchestratorAgentRoomId(roomId) {
  if (!roomId) return false;
  const clean = String(roomId).trim();
  if (ORCHESTRATOR_ROOM_IDS.includes(clean)) return true;
  if (clean.startsWith('__custom_') && clean.endsWith('__')) return true;
  return Boolean(getAgentConfigById(clean));
}

function isDevTaskRoom(roomOrId) {
  if (!roomOrId) return false;
  const room = (typeof roomOrId === 'string')
    ? (typeof getRoomById === 'function' ? getRoomById(roomOrId) : { id: roomOrId })
    : roomOrId;
  if (!room) return false;
  const rId = String(room.id || '').trim();
  if (rId === EXPERT_CODING_ROOM_ID) return true;

  const visited = new Set([rId]);
  let curParent = String(room.parentAgentId || room.parentRoomId || '').trim();
  if (!curParent && typeof masterTasksData !== 'undefined' && Array.isArray(masterTasksData)) {
    const t = masterTasksData.find(x => x && x.roomId === rId);
    if (t && t.parentAgentId) curParent = String(t.parentAgentId).trim();
  }
  while (curParent && !visited.has(curParent)) {
    if (curParent === EXPERT_CODING_ROOM_ID) return true;
    visited.add(curParent);
    const parentCfg = getAgentConfigById(curParent);
    const parentRoom = typeof getRoomById === 'function' ? getRoomById(curParent) : null;
    curParent = String(
      (parentCfg && parentCfg.parentAgentId)
      || (parentRoom && (parentRoom.parentAgentId || parentRoom.parentRoomId))
      || ''
    ).trim();
  }
  return false;
}

function getSimpleLoadingFeed(rawFeed, isStreaming = false) {
  if (isStreaming) return '답변 작성 중…';
  const text = String(rawFeed || '').trim();
  if (text === '내용 분석 및 답변 정리 중…' || text === '답변을 정리하고 있어요…') {
    return '답변을 정리하고 있어요…';
  }
  return '답변을 준비하고 있어요…';
}
const CORE_ORCHESTRATOR_SUGGESTIONS = [
  { tag: '오늘 브리핑', title: '일정과 중요 메일 요약', icon: ICONS.sunrise, prompt: '오늘 캘린더 일정과 할 일, 최근 중요 메일을 확인해서 핵심만 간결히 브리핑해줘.' },
  { tag: '노트 정리', title: '최근 메모 한눈에 보기', icon: ICONS.file, prompt: '세컨브레인 볼트에서 최근 수정된 노트와 미정리 메모를 확인해서 요약해줘.' },
  { tag: '작업 현황', title: '에이전트 진행 상황', icon: ICONS.pulse, prompt: '현재 열려 있는 모든 하위 에이전트와 채팅방(AGY 세션) 진행 상황을 조회해 브리핑해줘.' },
  { tag: '코드 점검', title: '저장소와 테스트 확인', icon: ICONS.terminal, prompt: '봇개발 에이전트에 현재 리포지토리 상태와 테스트 점검 작업을 위임해줘.' }
];
const VIEW_TITLES = { chat: '', vault: '볼트', automation: '자동화', settings: '설정' };
const DEFAULT_SUGGESTIONS = [
  { tag: '일정', title: '오늘 일정과 할 일 정리해줘', prompt: '오늘 캘린더 일정과 개인/업무 할 일 노트를 확인해서 우선순위별로 정리해줘.' },
  { tag: '건강 · 보험', title: '진료기록과 보험 청구 현황 점검', prompt: '최근 진료기록과 보험청구 대시보드를 대조해서 미청구 건이나 확인이 필요한 항목을 알려줘.' },
  { tag: '메모 · 드리밍', title: '스크래치패드 정리 및 요약', prompt: '스크래치패드 노트를 읽고 미분류 메모와 최근 맥락을 요약해줘.' },
  { tag: '살림 · 금융', title: '식재료 재고 또는 고정지출 확인', prompt: '식재료 관리 노트와 고정지출 현황 중 최근 업데이트된 내용을 브리핑해줘.' }
];

function isEditableElement(el) {
  return !!(el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable));
}
