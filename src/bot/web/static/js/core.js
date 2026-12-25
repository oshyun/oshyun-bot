
// ─── 디바이스 및 터치/모바일 환경 감지 (iOS, iPadOS, 태블릿 등) ───
function isTouchOrMobileDevice() {
  try {
    const ua = navigator.userAgent || '';
    // 1. 표준 모바일/태블릿 UA 감지 (iPhone, iPad, iPod, Android 등)
    if (/iPad|iPhone|iPod|Android/i.test(ua)) return true;
    // 2. iPadOS Safari 데스크톱 모드 감지 (MacIntel/Macintosh + 멀티터치)
    //    (Mac iPad 환경에서 하드웨어 키보드가 달려 있어도 navigator.maxTouchPoints > 1 로 정확히 감지됨)
    if ((navigator.platform === 'MacIntel' || ua.includes('Macintosh')) && navigator.maxTouchPoints && navigator.maxTouchPoints > 1) {
      return true;
    }
    // 3. 터치 인터페이스 미디어 쿼리 감지
    if (window.matchMedia && (window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches)) {
      return true;
    }
  } catch (_) {}
  return false;
}

// ─── 보안 게이트웨이 인증 토큰 동기화 및 API fetch 헤더 자동 주입 ───
const _urlParams = new URLSearchParams(window.location.search);
const _queryToken = _urlParams.get('token');
if (_queryToken) {
  try { sessionStorage.setItem('oshyun_gateway_token', _queryToken); } catch (_) {}
}
function getGatewayToken() {
  try {
    return _queryToken || sessionStorage.getItem('oshyun_gateway_token') || '';
  } catch (_) {
    return _queryToken || '';
  }
}

const _nativeFetch = window.fetch;
window.fetch = function(url, options = {}) {
  const token = getGatewayToken();
  if (token && typeof url === 'string' && url.startsWith('/api/')) {
    options = options || {};
    options.headers = options.headers || {};
    if (options.headers instanceof Headers) {
      if (!options.headers.has('Authorization')) options.headers.set('Authorization', 'Bearer ' + token);
    } else if (Array.isArray(options.headers)) {
      if (!options.headers.some(([k]) => String(k).toLowerCase() === 'authorization')) options.headers.push(['Authorization', 'Bearer ' + token]);
    } else if (!options.headers['Authorization'] && !options.headers['authorization']) {
      options.headers['Authorization'] = 'Bearer ' + token;
    }
  }
  return _nativeFetch.call(this, url, options);
};

// ─── 클라이언트 진단 링버퍼 & 에러 원격 수집 ───
const MAX_BREADCRUMBS = 50;
const _clientBreadcrumbs = [];

function addBreadcrumb(category, message, data = null) {
  try {
    const entry = {
      t: new Date().toISOString().slice(11, 23),
      cat: String(category || 'info'),
      msg: String(message || ''),
    };
    if (data !== null && data !== undefined) {
      entry.d = typeof data === 'object' ? JSON.parse(JSON.stringify(data)) : data;
    }
    _clientBreadcrumbs.push(entry);
    if (_clientBreadcrumbs.length > MAX_BREADCRUMBS) {
      _clientBreadcrumbs.shift();
    }
  } catch (_) {}
}
window.addBreadcrumb = addBreadcrumb;
window.getClientBreadcrumbs = () => [..._clientBreadcrumbs];

function reportClientError(type, errorOrMessage, extra = {}) {
  try {
    let msg = '';
    let stack = '';
    if (errorOrMessage instanceof Error) {
      msg = errorOrMessage.message || String(errorOrMessage);
      stack = errorOrMessage.stack || '';
    } else if (typeof errorOrMessage === 'object' && errorOrMessage !== null) {
      msg = errorOrMessage.message || JSON.stringify(errorOrMessage);
      stack = errorOrMessage.stack || '';
    } else {
      msg = String(errorOrMessage || '');
    }

    addBreadcrumb('error_report', `[${type}] ${msg}`);

    const payload = {
      type: type || 'CLIENT_ERROR',
      message: msg,
      stack,
      url: window.location.href,
      userAgent: navigator.userAgent,
      currentRoomId: typeof currentRoomId !== 'undefined' ? currentRoomId : null,
      breadcrumbs: _clientBreadcrumbs.slice(-25),
      ...extra
    };

    const serialized = JSON.stringify(payload);
    if (navigator.sendBeacon) {
      const blob = new Blob([serialized], { type: 'application/json' });
      navigator.sendBeacon('/api/client-errors', blob);
    } else {
      fetch('/api/client-errors', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: serialized,
        keepalive: true
      }).catch(() => {});
    }
  } catch (_) {}
}
window.reportClientError = reportClientError;

// ─── 전역 비정상 에러 및 비동기 거부 캡처 ───
window.addEventListener('error', (event) => {
  addBreadcrumb('uncaught_error', event.message);
  reportClientError('UNCAUGHT_ERROR', event.error || event.message, {
    filename: event.filename,
    lineno: event.lineno,
    colno: event.colno
  });
});

window.addEventListener('unhandledrejection', (event) => {
  const reasonStr = event.reason ? (event.reason.message || String(event.reason)) : 'unknown';
  addBreadcrumb('unhandled_rejection', reasonStr);
  reportClientError('UNHANDLED_REJECTION', event.reason);
});

// ─── 네트워크 타임아웃 안전망 래퍼 (AbortSignal 기반) ───
function fetchWithTimeout(url, options = {}, timeoutMs = 3000) {
  const controller = new AbortController();
  const timer = setTimeout(() => {
    addBreadcrumb('net_timeout', `${url} (${timeoutMs}ms 초과)`);
    controller.abort(new Error(`Fetch timed out after ${timeoutMs}ms: ${url}`));
  }, timeoutMs);

  const originalSignal = options.signal;
  if (originalSignal) {
    if (originalSignal.aborted) {
      clearTimeout(timer);
      controller.abort(originalSignal.reason);
    } else {
      originalSignal.addEventListener('abort', () => {
        clearTimeout(timer);
        controller.abort(originalSignal.reason);
      }, { once: true });
    }
  }

  const fetchOptions = { ...options, signal: controller.signal };
  return fetch(url, fetchOptions).finally(() => {
    clearTimeout(timer);
  });
}
window.fetchWithTimeout = fetchWithTimeout;

// ─── 브라우저 히스토리 API (?room=<roomId>) 연동 ───
function buildRoomHistoryUrl(roomId) {
  try {
    const url = new URL(window.location.href);
    if (roomId) {
      url.searchParams.set('room', roomId);
    } else {
      url.searchParams.delete('room');
    }
    return url.toString();
  } catch (_) {
    return roomId ? `?room=${encodeURIComponent(roomId)}` : (window.location.pathname || '/');
  }
}

/**
 * 통합 오버레이 & 브라우저 히스토리(popstate) 스택 매니저
 * - 모든 오버레이(스레드 패널, 노트 뷰어, 사이드바 드로어, 이미지 뷰어, 각종 모달, 팝오버, 설정/볼트/자동화 뷰)의
 *   열기/닫기/전환을 단일 스택으로 관리한다.
 * - 브라우저 뒤로가기(popstate) 시 최상위 레이어만 자연스럽게 닫힌다.
 * - X/바깥 클릭/Escape로 닫을 때 history.back() 비동기 완료 전에 후속 pushState/replaceState가
 *   충돌하지 않도록 대기 큐(afterBackCallbacks) 및 슬롯 재사용(reusableSlots)을 제공한다.
 */
const OverlayHistoryManager = (() => {
  const _stack = [];
  let _pendingBackCount = 0;
  let _pendingBackTimer = null;
  let _reusableSlots = 0;
  const _afterBackCallbacks = [];

  function _genToken(id) {
    return 'ov-' + String(id) + '-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
  }

  function _flushAfterBack() {
    if (_pendingBackTimer) {
      clearTimeout(_pendingBackTimer);
      _pendingBackTimer = null;
    }
    _pendingBackCount = 0;
    while (_afterBackCallbacks.length > 0) {
      const fn = _afterBackCallbacks.shift();
      try { fn(); } catch (_) {}
    }
  }

  function _scheduleAfterBack(fn) {
    if (_pendingBackCount <= 0) {
      fn();
      return;
    }
    _afterBackCallbacks.push(fn);
  }

  function _triggerHistoryBack(count = 1) {
    if (count <= 0) return;
    if (typeof window === 'undefined' || !window.history || typeof window.history.back !== 'function') {
      return;
    }
    _pendingBackCount += count;
    if (_pendingBackTimer) clearTimeout(_pendingBackTimer);
    _pendingBackTimer = setTimeout(() => {
      _flushAfterBack();
    }, 350);
    try {
      if (count === 1) {
        window.history.back();
      } else if (typeof window.history.go === 'function') {
        window.history.go(-count);
      } else {
        for (let i = 0; i < count; i++) window.history.back();
      }
    } catch (_) {
      _flushAfterBack();
    }
  }

  function _commitHistoryState(fn) {
    _scheduleAfterBack(() => {
      try { fn(); } catch (_) {}
    });
  }

  function _buildStateSnapshot(baseState) {
    const base = (baseState && typeof baseState === 'object') ? { ...baseState } : {};
    if (_stack.length === 0) {
      delete base.overlayId;
      delete base.overlayToken;
      delete base.overlayStack;
      base.imageLightbox = false;
      base.imageLightboxToken = null;
      return base;
    }
    const top = _stack[_stack.length - 1];
    base.overlayId = top.id;
    base.overlayToken = top.token;
    base.overlayStack = _stack.map(item => ({ id: item.id, token: item.token }));
    const lb = _stack.find(item => item.id === 'image-lightbox');
    base.imageLightbox = Boolean(lb);
    base.imageLightboxToken = lb ? lb.token : null;
    return base;
  }

  function open(id, options = {}) {
    if (!id) return null;
    const closeFn = typeof options.close === 'function' ? options.close : null;
    const existingIdx = _stack.findIndex(item => item.id === id);
    if (existingIdx !== -1) {
      if (closeFn) _stack[existingIdx].close = closeFn;
      return _stack[existingIdx].token;
    }

    const token = _genToken(id);
    const entry = {
      id,
      token,
      historyPushed: false,
      close: closeFn,
    };
    _stack.push(entry);

    if (typeof window !== 'undefined' && window.history && typeof window.history.pushState === 'function') {
      if (_reusableSlots > 0) {
        _reusableSlots--;
        entry.historyPushed = true;
        const extra = _reusableSlots;
        _reusableSlots = 0;
        _commitHistoryState(() => {
          const nextState = _buildStateSnapshot(window.history.state);
          window.history.replaceState(nextState, '', window.location.href);
        });
        if (extra > 0) _triggerHistoryBack(extra);
      } else {
        entry.historyPushed = true;
        _commitHistoryState(() => {
          const nextState = _buildStateSnapshot(window.history.state);
          window.history.pushState(nextState, '', window.location.href);
        });
      }
    }
    return token;
  }

  function close(id, options = {}) {
    if (!id) return false;
    const idx = _stack.findIndex(item => item.id === id);
    if (idx === -1) return false;

    const [removed] = _stack.splice(idx, 1);
    const skipHistoryBack = Boolean(options && options.skipHistoryBack);
    const fromHistory = Boolean(options && options.fromHistory);

    if (!fromHistory && removed.historyPushed) {
      if (skipHistoryBack) {
        _reusableSlots++;
      } else {
        _triggerHistoryBack(1);
      }
    }
    return true;
  }

  function closeTop() {
    if (_stack.length === 0) return false;
    const top = _stack[_stack.length - 1];
    if (typeof top.close === 'function') {
      top.close({ fromHistory: false });
    } else {
      close(top.id, { fromHistory: false });
    }
    return true;
  }

  function dismissAllForNavigation() {
    if (_stack.length === 0 && _reusableSlots === 0) return 0;
    let pushedCount = _reusableSlots;
    _reusableSlots = 0;

    while (_stack.length > 0) {
      const entry = _stack.pop();
      if (entry.historyPushed) pushedCount++;
      if (typeof entry.close === 'function') {
        try { entry.close({ fromHistory: true, forNavigation: true }); } catch (_) {}
      }
    }
    if (pushedCount > 1) {
      _triggerHistoryBack(pushedCount - 1);
      return 1;
    }
    return pushedCount;
  }

  function handlePopState(event) {
    if (_pendingBackCount > 0) {
      _pendingBackCount--;
      if (_pendingBackCount === 0) {
        _flushAfterBack();
      }
      return true;
    }

    if (_stack.length > 0) {
      const state = event && event.state;
      const targetStack = (state && Array.isArray(state.overlayStack)) ? state.overlayStack : [];
      const targetTokens = new Set(targetStack.map(s => s && s.token).filter(Boolean));

      let closedAny = false;
      while (_stack.length > 0) {
        const top = _stack[_stack.length - 1];
        if (targetTokens.has(top.token)) break;
        _stack.pop();
        closedAny = true;
        if (typeof top.close === 'function') {
          try { top.close({ fromHistory: true }); } catch (_) {}
        }
      }
      if (closedAny) return true;
    }

    const st = event && event.state;
    if (st && (st.overlayId || st.imageLightbox) && typeof window !== 'undefined' && window.history && typeof window.history.replaceState === 'function') {
      try {
        const cleaned = { ...st, imageLightbox: false, imageLightboxToken: null };
        delete cleaned.overlayId;
        delete cleaned.overlayToken;
        delete cleaned.overlayStack;
        window.history.replaceState(cleaned, '', window.location.href);
      } catch (_) {}
    }
    return false;
  }

  function hasOpen(id) {
    if (id) return _stack.some(item => item.id === id);
    return _stack.length > 0;
  }

  function getStack() {
    return _stack.map(item => item.id);
  }

  function scheduleAfterBack(fn) {
    _commitHistoryState(fn);
  }

  return {
    open,
    close,
    closeTop,
    dismissAllForNavigation,
    handlePopState,
    hasOpen,
    getStack,
    scheduleAfterBack,
    getPendingBackCount: () => _pendingBackCount,
  };
})();

function syncRoomHistory(roomId, mode = 'push') {
  if (!roomId || mode === 'none' || !window.history) return;
  const runSync = () => {
    try {
      const targetUrl = buildRoomHistoryUrl(roomId);
      const curState = window.history.state;
      const currentStateRoomId = curState && curState.roomId;
      const currentUrlRoomId = new URLSearchParams(window.location.search).get('room');
      const hasStaleOverlay = Boolean(curState && (curState.overlayId || curState.imageLightbox));

      if (mode === 'replace') {
        if (currentStateRoomId === roomId && currentUrlRoomId === roomId && !hasStaleOverlay) return;
        window.history.replaceState({ roomId }, '', targetUrl);
        return;
      }

      // 동일 방 중복 클릭 시 히스토리 스택이 쌓이지 않도록 방지
      if (currentStateRoomId === roomId && currentUrlRoomId === roomId && !hasStaleOverlay) return;
      if (!currentStateRoomId && currentUrlRoomId === roomId && !hasStaleOverlay) {
        window.history.replaceState({ roomId }, '', targetUrl);
        return;
      }
      window.history.pushState({ roomId }, '', targetUrl);
    } catch (_) {}
  };
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.scheduleAfterBack(runSync);
  } else {
    runSync();
  }
}

function updatePwaManifestForRoom(roomId) {
  if (!roomId) return;
  try {
    let title = '새 대화';
    if (typeof getRoomById === 'function') {
      const r = getRoomById(roomId);
      if (r && r.title) title = r.title;
    }
    if (roomId === CORE_ROOM_ID) title = '마스터 오케스트레이터';
    else if (roomId === EXPERT_GENERAL_ROOM_ID) title = '일반 대화';
    else if (roomId === EXPERT_VAULT_ROOM_ID) title = '세컨브레인 볼트';
    else if (roomId === EXPERT_CODING_ROOM_ID) title = '봇 개발';
    else if (typeof agentConfigs !== 'undefined' && Array.isArray(agentConfigs)) {
      const cfg = agentConfigs.find(a => a && a.id === roomId);
      if (cfg && cfg.name) title = cfg.name;
    }

    // 1. 브라우저 document.title 동적 갱신
    document.title = `${title} - second-bot`;

    // 2. iOS Safari 홈 화면 추가 시 타이틀 메타태그 갱신
    const appleTitleMeta = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (appleTitleMeta) {
      appleTitleMeta.setAttribute('content', title.slice(0, 12));
    }

    // 3. PWA Web App Manifest 링크 동적 갱신 (?room=ID)
    let manifestLink = document.getElementById('pwa-manifest-link');
    if (!manifestLink) {
      manifestLink = document.querySelector('link[rel="manifest"]');
    }
    if (manifestLink) {
      const targetHref = `/manifest.json?room=${encodeURIComponent(roomId)}`;
      if (manifestLink.getAttribute('href') !== targetHref) {
        manifestLink.setAttribute('href', targetHref);
      }
    }
  } catch (err) {
    console.warn('PWA manifest 동적 갱신 실패:', err);
  }
}

// ─── 유틸리티 헬퍼 ───
function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function formatMonthDay(d) {
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${m}.${day}`;
}

function formatDate(ts) {
  if (!ts) return '';
  try {
    const d = typeof ts === 'number' ? (ts > 1e11 ? new Date(ts) : new Date(ts * 1000)) : new Date(ts);
    if (isNaN(d.getTime())) return String(ts);
    const h = String(d.getHours()).padStart(2, '0');
    const min = String(d.getMinutes()).padStart(2, '0');
    return `${formatMonthDay(d)} ${h}:${min}`;
  } catch (_) {
    return String(ts);
  }
}

function parseTimestampMs(ts) {
  if (ts === null || ts === undefined || ts === '') return 0;
  if (typeof ts === 'number') {
    if (!Number.isFinite(ts) || ts <= 0) return 0;
    return ts < 1e11 ? ts * 1000 : ts;
  }
  const str = String(ts).trim();
  if (!str) return 0;
  const num = Number(str);
  if (Number.isFinite(num) && num > 0) {
    return num < 1e11 ? num * 1000 : num;
  }
  const parsed = Date.parse(str);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
}

function formatMessageTime(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${hh}:${mm}`;
}

function formatMessageFullDateTime(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const d = new Date(ms);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const ss = String(d.getSeconds()).padStart(2, '0');
  return `${y}-${m}-${day} ${hh}:${mm}:${ss}`;
}

function getMessageDateKey(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

const WEEKDAYS_KO = ['일요일', '월요일', '화요일', '수요일', '목요일', '금요일', '토요일'];
function formatDateDividerLabel(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const d = new Date(ms);
  return `${d.getFullYear()}년 ${d.getMonth() + 1}월 ${d.getDate()}일 ${WEEKDAYS_KO[d.getDay()]}`;
}

function buildMsgTimeHtml(ts) {
  const t = formatMessageTime(ts);
  if (!t) return '';
  const full = formatMessageFullDateTime(ts);
  return `<span class="msg-time" title="${escapeHtml(full)}">${escapeHtml(t)}</span>`;
}

function formatTurnActivityTime(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const d = new Date(ms);
  const now = new Date();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  ) {
    return `${hh}:${mm}`;
  }
  if (d.getFullYear() === now.getFullYear()) {
    return `${formatMonthDay(d)} ${hh}:${mm}`;
  }
  const yy = String(d.getFullYear()).slice(-2);
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  const da = String(d.getDate()).padStart(2, '0');
  return `${yy}.${mo}.${da} ${hh}:${mm}`;
}

function buildTurnActivityTimeHtml(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const label = formatTurnActivityTime(ms);
  if (!label) return '';
  const full = formatMessageFullDateTime(ms);
  const iso = new Date(ms).toISOString();
  return `<time class="turn-last-activity-time" datetime="${escapeHtml(iso)}" title="마지막 활동: ${escapeHtml(full)}">${escapeHtml(label)}</time>`;
}

function formatRelativeTime(ts) {
  const ms = parseTimestampMs(ts);
  if (!ms) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
  if (diffSec < 45) return '방금';
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}분 전`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}시간 전`;
  const diffDays = Math.floor(diffSec / 86400);
  if (diffDays <= 7) return `${diffDays}일 전`;
  return formatMonthDay(new Date(ms));
}

function triggerHaptic(msOrStyle = 22) {
  if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp()) {
    try {
      if (typeof window.OshyunAndroid.performHaptic === 'function') {
        let style = 'light';
        if (typeof msOrStyle === 'string') {
          style = msOrStyle;
        } else if (msOrStyle <= 12) {
          style = 'tick';
        } else if (msOrStyle <= 20) {
          style = 'light';
        } else {
          style = 'medium';
        }
        window.OshyunAndroid.performHaptic(style);
        return;
      }
    } catch (_) {}
  }
  if (navigator.vibrate) {
    try { navigator.vibrate(typeof msOrStyle === 'number' ? msOrStyle : 18); } catch (_) {}
  }
}

// ─── 상태 관리 ───
let currentView = 'chat';
let socket = null;
let serverStatus = null;
let chatRooms = [];
let currentRoomId = (typeof CORE_ROOM_ID !== 'undefined' ? CORE_ROOM_ID : '__core__');
let lastRequestedRoomId = null;
const roomLiveStates = {};
const _terminalJobIds = new Set();

function markJobTerminal(jobId) {
  const jid = String(jobId || '').trim();
  if (!jid) return;
  _terminalJobIds.add(jid);
  if (_terminalJobIds.size > 300) {
    const oldest = _terminalJobIds.values().next().value;
    if (oldest) _terminalJobIds.delete(oldest);
  }
}

function isJobTerminal(jobId) {
  const jid = String(jobId || '').trim();
  return Boolean(jid && _terminalJobIds.has(jid));
}

function upsertServerActiveRun(entry) {
  if (!entry || typeof entry !== 'object') return;
  const rid = String(entry.roomId || entry.id || '').trim();
  if (!rid) return;
  if (!serverStatus || typeof serverStatus !== 'object') return;
  if (!Array.isArray(serverStatus.activeRuns)) serverStatus.activeRuns = [];
  const idx = serverStatus.activeRuns.findIndex(r => r && (r.roomId === rid || r.id === rid));
  const normalized = { ...entry, roomId: rid, isRunning: true };
  if (idx !== -1) {
    serverStatus.activeRuns[idx] = { ...serverStatus.activeRuns[idx], ...normalized };
  } else {
    serverStatus.activeRuns.push(normalized);
  }
}

function removeServerActiveRun(roomId) {
  const rid = String(roomId || '').trim();
  if (!rid || !serverStatus || !Array.isArray(serverStatus.activeRuns)) return;
  serverStatus.activeRuns = serverStatus.activeRuns.filter(r => r && r.roomId !== rid && r.id !== rid);
}

function isOptimisticRunPending(liveState, nowMs = Date.now(), maxWaitMs = 4000) {
  if (!liveState || !liveState.isRunning || liveState.jobId) return false;
  const pendingAt = Number(liveState.optimisticPendingAt || 0);
  if (!pendingAt || (nowMs - pendingAt) >= maxWaitMs) return false;
  if (typeof socket !== 'undefined' && socket) {
    return socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING;
  }
  return true;
}

function clearRoomLiveState(roomId, options = {}) {
  const rid = String(roomId || '').trim();
  if (!rid) return null;
  const opts = options || {};
  const st = roomLiveStates[rid];
  if (st) {
    if (opts.markTerminal && st.jobId) {
      markJobTerminal(st.jobId);
    }
    st.isRunning = false;
    st.jobId = '';
    st.taskId = '';
    st.asstMsgId = null;
    st.replyGroupId = null;
    st.feed = '';
    st.steps = [];
    st.streamText = '';
    st.startedAt = 0;
    st.queueCount = 0;
    st.optimisticPendingAt = 0;
    st.isAdvancingQueue = false;
  }
  if (!opts.keepServerActive) {
    removeServerActiveRun(rid);
  }
  return st || null;
}

function finishOrAdvanceRoomLiveState(roomId, remainingQueued) {
  const rid = String(roomId || '').trim();
  if (!rid) return null;
  if (remainingQueued > 0) {
    const st = roomLiveStates[rid] || (roomLiveStates[rid] = {});
    st.isRunning = true;
    st.jobId = '';
    st.taskId = '';
    st.asstMsgId = null;
    st.replyGroupId = null;
    st.feed = '다음 대기열 질문 실행 준비 중…';
    st.steps = [];
    st.streamText = '';
    st.startedAt = Date.now();
    st.queueCount = remainingQueued;
    st.optimisticPendingAt = Date.now();
    st.isAdvancingQueue = true;
    return st;
  }
  return clearRoomLiveState(rid, { markTerminal: true });
}
let isVoiceRecording = false;
let recognition = null;
let currentEditingPath = '';
let vaultDirty = false;
let vaultTreeCache = [];
let currentAudio = null;
let currentSpeechTranscript = '';
let voiceCommittedBuffer = '';
let hasDispatchedSpeech = false;
let toastTimer = null;

// ─── 대화방 다중 선택 & 모바일 액션 상태 ───
let isRoomSelectionMode = false;
const selectedRoomIds = new Set();
let roomSearchQuery = '';
let roomServerSearchResults = null;
let roomSearchDebounceTimer = null;
let roomSearchSeq = 0;
let renamingRoomId = null;
let confirmModalCallback = null;
let suppressNextRoomClick = false;
let awaitingRoomLongPressRelease = false;
let suppressRoomClickUntil = 0;
let lastRoomLongPressTime = 0;

// ─── 로컬 스토리지 영속화 ───
const STORAGE_KEY_ROOMS = 'oshyun_chat_rooms_v1';
const STORAGE_KEY_CURRENT_ROOM = 'oshyun_current_room_id';
const STORAGE_KEY_DELETED_ROOMS = 'oshyun_deleted_rooms_v1';
const STORAGE_KEY_TTS_MODE = 'oshyun_tts_mode_v2';
const STORAGE_KEY_TTS_VOICE = 'oshyun_tts_voice_v1';
const STORAGE_KEY_VOICE_SEND_MODE = 'oshyun_voice_send_mode_v1';
const STORAGE_KEY_STT_TIMEOUT = 'oshyun_stt_timeout_ms_v1';
const STORAGE_KEY_MOBILE_AUTOFOCUS = 'oshyun_mobile_autofocus_v1';
const STORAGE_KEY_SHOW_RAW_PROMPT = 'oshyun_show_raw_prompt_v1';
const STORAGE_KEY_UI_FONT_SIZE = 'oshyun_ui_font_size_v1';
const STORAGE_KEY_FONT_SIZE = 'oshyun_font_size_v1';

function getTtsMode() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_TTS_MODE);
    if (saved && ['voice_only', 'always', 'off'].includes(saved)) return saved;
  } catch (_) {}
  return (serverStatus && serverStatus.ttsMode) ? serverStatus.ttsMode : 'off';
}

function setTtsMode(mode, saveToServer = true) {
  if (!['voice_only', 'always', 'off'].includes(mode)) mode = 'off';
  try { localStorage.setItem(STORAGE_KEY_TTS_MODE, mode); } catch (_) {}
  updateTtsUi(mode);
  if (saveToServer) saveSettings();
}

function updateTtsUi(mode) {
  const current = mode || getTtsMode();
  const selectEl = document.getElementById('select-tts-mode');
  if (selectEl && selectEl.value !== current) selectEl.value = current;
}

function onTtsModeChange() {
  const selectEl = document.getElementById('select-tts-mode');
  if (selectEl) {
    setTtsMode(selectEl.value, true);
    showToast('TTS 설정이 변경되었습니다.');
  }
}

async function testTtsVoice() {
  const voiceEl = document.getElementById('select-tts-voice');
  const selectedVoice = voiceEl ? voiceEl.value : 'ko-KR-SunHiNeural';
  showToast('음성 미리듣기를 재생합니다.');
  await playTts('안녕하세요! oshyun 개인 비서입니다. 음성 합성이 정상 작동 중입니다.', selectedVoice);
}

// ─── 음성 전송 방식 (수동 누적 / 자동 침묵 감지) ───
function getVoiceSendMode() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_VOICE_SEND_MODE);
    if (saved && ['manual', 'auto'].includes(saved)) return saved;
  } catch (_) {}
  return 'manual';
}

function setVoiceSendMode(mode) {
  const normalized = (mode === 'auto') ? 'auto' : 'manual';
  try { localStorage.setItem(STORAGE_KEY_VOICE_SEND_MODE, normalized); } catch (_) {}
  updateVoiceSendModeUi();
}

function onVoiceSendModeChange() {
  const selectEl = document.getElementById('select-voice-send-mode');
  if (!selectEl) return;
  setVoiceSendMode(selectEl.value);
  if (selectEl.value === 'manual') {
    showToast("수동 전송 모드('전송' 말하기 또는 버튼)로 설정되었습니다.");
  } else {
    showToast('자동 전송 모드(말 끝 침묵 감지)로 설정되었습니다.');
  }
}

function updateVoiceSendModeUi() {
  const mode = getVoiceSendMode();
  const selectEl = document.getElementById('select-voice-send-mode');
  if (selectEl && selectEl.value !== mode) selectEl.value = mode;
  const timeoutRow = document.getElementById('stt-timeout-group');
  if (timeoutRow) {
    timeoutRow.style.display = (mode === 'auto') ? '' : 'none';
  }
}

// ─── STT 침묵 대기 시간 ───
function getSttSilenceTimeout() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_STT_TIMEOUT);
    if (saved) {
      const parsed = parseInt(saved, 10);
      if (!isNaN(parsed) && parsed >= 1000 && parsed <= 10000) return parsed;
    }
  } catch (_) {}
  return 3000;
}

function setSttSilenceTimeout(timeoutMs) {
  const val = parseInt(timeoutMs, 10) || 3000;
  try { localStorage.setItem(STORAGE_KEY_STT_TIMEOUT, String(val)); } catch (_) {}
  updateSttTimeoutUi();
}

function onSttTimeoutChange() {
  const selectEl = document.getElementById('select-stt-timeout');
  if (selectEl) {
    setSttSilenceTimeout(selectEl.value);
    const sec = (parseInt(selectEl.value, 10) / 1000).toFixed(1);
    showToast(`말 끝 감지 대기 시간이 ${sec}초로 설정되었습니다.`);
  }
}

function updateSttTimeoutUi() {
  const selectEl = document.getElementById('select-stt-timeout');
  if (selectEl) selectEl.value = String(getSttSilenceTimeout());
}

// ─── 모바일 대화창 선택 시 키보드(자동 포커스) 설정 ───
function getMobileAutofocus() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_MOBILE_AUTOFOCUS);
    if (saved !== null) return saved === 'true';
  } catch (_) {}
  return false; // 기본값: 모바일에서는 화면 가림 방지를 위해 키보드 자동 팝업 비활성화
}

function setMobileAutofocus(enabled) {
  try {
    localStorage.setItem(STORAGE_KEY_MOBILE_AUTOFOCUS, enabled ? 'true' : 'false');
  } catch (_) {}
  updateMobileAutofocusUi();
}

function updateMobileAutofocusUi() {
  const selectEl = document.getElementById('select-mobile-autofocus');
  if (selectEl) selectEl.value = getMobileAutofocus() ? 'true' : 'false';
}

function onMobileAutofocusChange() {
  const selectEl = document.getElementById('select-mobile-autofocus');
  if (selectEl) {
    const enabled = selectEl.value === 'true';
    setMobileAutofocus(enabled);
    showToast(enabled ? '모바일 대화창 선택 시 키보드가 자동으로 올라옵니다.' : '모바일 대화창 선택 시 키보드가 올라오지 않도록 설정되었습니다.');
  }
}

