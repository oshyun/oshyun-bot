// ─── 마스터 에이전트 하위 작업 스레드(Thread) 상세 바텀 시트 / 패널 ───
let currentThreadRoomId = null;
let currentThreadTaskId = null;
let _threadReqCounter = 0;
let _threadViewMode = 'overview'; // 'overview' | 'prompt'
const _threadProcessExpandedByRoom = new Map();
const _threadStepGroupExpandedByRoom = new Map();
const _threadEarlierExpandedByRoom = new Map();

function _safeFormatThreadTime(ts) {
  if (!ts) return '';
  if (typeof formatMessageTime === 'function') {
    try { return formatMessageTime(ts); } catch (_) {}
  }
  if (typeof formatTime === 'function') {
    try { return formatTime(ts); } catch (_) {}
  }
  try {
    const num = typeof ts === 'number' ? (ts < 1e11 ? ts * 1000 : ts) : Number(ts);
    const d = new Date(num);
    return isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch (_) {
    return '';
  }
}

// 혹시 전역에서 formatTime을 호출하더라도 절대 ReferenceError가 터지지 않도록 전역 폴백 등록
if (typeof window !== 'undefined' && typeof window.formatTime !== 'function') {
  window.formatTime = _safeFormatThreadTime;
}

function _safeRenderMarkdown(text) {
  if (!text) return '';
  if (typeof formatMarkdown === 'function') {
    try { return formatMarkdown(text); } catch (_) {}
  }
  if (typeof renderMarkdown === 'function') {
    try { return renderMarkdown(text); } catch (_) {}
  }
  return typeof escapeHtml === 'function' ? escapeHtml(text).replace(/\n/g, '<br>') : String(text).replace(/\n/g, '<br>');
}

function closeThreadMoreMenu() {
  const pop = document.getElementById('thread-more-popover');
  const btn = document.getElementById('btn-thread-more');
  if (pop) pop.classList.remove('open');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function toggleThreadMoreMenu(ev) {
  if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation();
  const pop = document.getElementById('thread-more-popover');
  const btn = document.getElementById('btn-thread-more');
  if (!pop) return;
  const nextOpen = !pop.classList.contains('open');
  pop.classList.toggle('open', nextOpen);
  if (btn) btn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('click', (ev) => {
    const pop = document.getElementById('thread-more-popover');
    if (!pop || !pop.classList.contains('open')) return;
    const wrap = pop.closest('.rt-more-wrap');
    if (wrap && ev.target && wrap.contains(ev.target)) return;
    closeThreadMoreMenu();
  });
}

function setThreadViewMode(mode) {
  _threadViewMode = mode === 'prompt' ? 'prompt' : 'overview';
  renderThreadPanelBody();
}

function handleThreadBackClick() {
  closeThreadMoreMenu();
  if (_threadViewMode === 'prompt') {
    _threadViewMode = 'overview';
    renderThreadPanelBody();
    return;
  }
  closeThreadPanel();
}

function toggleThreadProcessSection() {
  const key = currentThreadRoomId || '__default__';
  const cur = _threadProcessExpandedByRoom.has(key) ? _threadProcessExpandedByRoom.get(key) : true;
  _threadProcessExpandedByRoom.set(key, !cur);
  renderThreadPanelBody();
}

function toggleThreadStepGroup() {
  const key = currentThreadRoomId || '__default__';
  const cur = _threadStepGroupExpandedByRoom.has(key) ? _threadStepGroupExpandedByRoom.get(key) : false;
  _threadStepGroupExpandedByRoom.set(key, !cur);
  renderThreadPanelBody();
}

function toggleThreadEarlierSection(ev) {
  if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
  const key = currentThreadRoomId || '__default__';
  const cur = _threadEarlierExpandedByRoom.has(key) ? _threadEarlierExpandedByRoom.get(key) : false;
  _threadEarlierExpandedByRoom.set(key, !cur);
  renderThreadPanelBody();
}

function copyThreadDelegatedPrompt() {
  const room = currentThreadRoomId ? getRoomById(currentThreadRoomId) : null;
  const msgs = (room && Array.isArray(room.messages)) ? room.messages : [];
  const isUserMsg = m => Boolean(m && (m.role === 'user' || m.sender === 'user' || m.role === 'sub-agent' || m.sender === 'sub-agent'));
  let promptText = '';
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (isUserMsg(msgs[i])) {
      promptText = String(msgs[i].text || msgs[i].content || '').trim();
      break;
    }
  }
  if (!promptText) {
    if (typeof showToast === 'function') showToast('복사할 내용이 없습니다.', 'warn');
    return;
  }
  if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(promptText).then(() => {
      if (typeof showToast === 'function') showToast('맡긴 내용을 복사했습니다.', 'success');
    }).catch(() => {});
  }
}

function syncThreadTaskSwitcher() {
  const switcherEl = document.getElementById('thread-task-switcher');
  if (!switcherEl) return;
  const entries = typeof getRunningTaskEntries === 'function' ? getRunningTaskEntries() : [];
  if (entries.length < 2) {
    switcherEl.classList.remove('is-visible');
    switcherEl.innerHTML = '';
    return;
  }
  const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
  switcherEl.innerHTML = entries.map((e) => {
    const isActive = e.roomId === currentThreadRoomId;
    return `
      <button type="button" class="rt-switcher-chip${isActive ? ' active' : ''}" data-task-id="${esc(e.taskId)}" data-room-id="${esc(e.roomId)}" data-title="${esc(e.title)}" onclick="openThreadPanel(this.dataset.taskId, this.dataset.roomId, this.dataset.title)">
        <span class="rt-pulse-dot" aria-hidden="true"></span>
        <span>${esc(e.title)}</span>
      </button>
    `;
  }).join('');
  switcherEl.classList.add('is-visible');
}

async function openThreadPanel(taskId, roomId, title = '') {
  const panel = document.getElementById('thread-slide-panel');
  const backdrop = document.getElementById('thread-drawer-backdrop');
  if (!panel) return;

  _threadViewMode = 'overview';
  closeThreadMoreMenu();

  // 0. 모바일 등에서 열려있던 좌측 사이드바 드로어나 마스터 인스펙터, 팝오버를 닫아서 화면 겹침 및 배경 간섭 방지
  closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  if (typeof closeRoomDrawer === 'function') {
    closeRoomDrawer({ skipHistoryBack: true });
  }
  if (typeof toggleMasterSidebar === 'function') {
    toggleMasterSidebar(false, { skipHistoryBack: true });
  }
  if (typeof closeNoteViewer === 'function') {
    closeNoteViewer({ skipHistoryBack: true });
  }

  const wasAlreadyOpen = panel.classList.contains('open');
  resetThreadSheetDragStyles(panel);
  if (!wasAlreadyOpen) {
    panel.classList.remove('is-fullscreen');
  }
  initThreadSheetDragGesture();

  // 1. 패널과 백드롭을 최우선으로 즉시 열어서 시각적 반응 보장!
  panel.classList.add('open');
  if (backdrop) backdrop.classList.add('open');
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('thread-panel', {
      close: (opts) => closeThreadPanel({ ...(opts || {}), fromManager: true }),
    });
  }

  const reqSeq = ++_threadReqCounter;

  // 2. taskId와 roomId 상호 보완
  if (!roomId && taskId && Array.isArray(latestMasterTasks)) {
    const matchedTask = latestMasterTasks.find(t => t && t.id === taskId);
    if (matchedTask && matchedTask.roomId) {
      roomId = matchedTask.roomId;
    }
  }
  if (roomId && !taskId && Array.isArray(latestMasterTasks)) {
    const matchedTask = latestMasterTasks.find(t => t && t.roomId === roomId);
    if (matchedTask && matchedTask.id) {
      taskId = matchedTask.id;
    }
  }

  // roomId를 여전히 못 찾았고 title이 있다면 chatRooms 및 findChatRoom 검색 (필요 시 서버 동기화 1회 시도)
  if (!roomId && title) {
    let roomByTitle = (typeof findChatRoom === 'function' ? findChatRoom(title) : null) ||
      (Array.isArray(chatRooms) ? chatRooms.find(r => r && (r.title === title || (r.title && r.title.trim().toLowerCase() === title.trim().toLowerCase()))) : null);
    if (!roomByTitle && typeof syncRoomsWithServer === 'function') {
      try {
        await syncRoomsWithServer();
        if (_threadReqCounter !== reqSeq) return;
        roomByTitle = (typeof findChatRoom === 'function' ? findChatRoom(title) : null) ||
          (Array.isArray(chatRooms) ? chatRooms.find(r => r && (r.title === title || (r.title && r.title.trim().toLowerCase() === title.trim().toLowerCase()))) : null);
      } catch (_) {}
    }
    if (roomByTitle && roomByTitle.id) {
      roomId = roomByTitle.id;
    }
  }

  currentThreadRoomId = roomId || null;
  currentThreadTaskId = taskId || null;

  const titleEl = document.getElementById('thread-panel-title');
  const bodyEl = document.getElementById('thread-panel-body');

  const targetRoom = roomId ? getRoomById(roomId) : null;
  const displayTitle = title || (targetRoom ? targetRoom.title : '하위 작업');
  if (titleEl) titleEl.textContent = displayTitle;

  const live = roomId ? roomLiveStates[roomId] : null;
  const isRunning = Boolean(live && live.isRunning);
  _syncThreadPanelHeaderStatus(isRunning, targetRoom, live);
  syncThreadTaskSwitcher();

  if (bodyEl) {
    const hasMessages = Boolean(targetRoom && Array.isArray(targetRoom.messages) && targetRoom.messages.length > 0);
    const needsHistory = Boolean(roomId && (!hasMessages || !(targetRoom && targetRoom.historyLoaded)));
    if (needsHistory) {
      if (!hasMessages) {
        bodyEl.innerHTML = '<div class="thread-loading"><span class="run-spinner"></span> 작업 내용을 불러오는 중…</div>';
      } else {
        renderThreadPanelBody();
      }
      try {
        if (typeof loadChatHistoryFromServer === 'function') {
          await loadChatHistoryFromServer(roomId, targetRoom ? targetRoom.sessionId : null);
        }
      } catch (err) {
        console.warn('스레드 대화 로드 실패:', err);
      }
    }
    if (_threadReqCounter === reqSeq) {
      renderThreadPanelBody();
    }
  }
}

function resolveThreadModelAndEffort(room, live) {
  const defCfg = getRoomEffectiveDefaultConfig(room);
  const roomHasExplicit = Boolean(room && (room.model || room.effort));
  let resolvedModel = '';
  let resolvedEffort = '';

  if (live && live.isRunning && live.model) {
    resolvedModel = live.model;
    resolvedEffort = live.effort || '';
  } else if (roomHasExplicit) {
    resolvedModel = room.model || defCfg.model || '';
    resolvedEffort = room.effort || defCfg.effort || '';
  } else {
    let lastAsstWithModel = null;
    const msgs = (room && Array.isArray(room.messages)) ? room.messages : [];
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i];
      if (m && !m.isSlotPlaceholder && m.role !== 'user' && m.sender !== 'user' && m.model) {
        lastAsstWithModel = m;
        break;
      }
    }
    if (lastAsstWithModel) {
      resolvedModel = lastAsstWithModel.model;
      resolvedEffort = lastAsstWithModel.effort || '';
    } else {
      resolvedModel = defCfg.model || '';
      resolvedEffort = defCfg.effort || '';
    }
  }

  if (resolvedModel && typeof getSupportedEffortsForModel === 'function') {
    const supported = getSupportedEffortsForModel(resolvedModel);
    if (Array.isArray(supported) && supported.length === 0) {
      resolvedEffort = '';
    }
  }

  return {
    model: resolvedModel,
    effort: resolvedEffort,
    customized: roomHasExplicit,
  };
}

function _syncThreadPanelHeaderStatus(isRunning, room, live) {
  const targetRoom = room !== undefined ? room : (currentThreadRoomId ? getRoomById(currentThreadRoomId) : null);
  const targetLive = live !== undefined ? live : (currentThreadRoomId ? roomLiveStates[currentThreadRoomId] : null);
  const roomSt = targetRoom ? String(targetRoom.status || '').toLowerCase() : '';
  const isError = !isRunning && ['failed', 'error', 'cancelled'].includes(roomSt);

  const statusEl = document.getElementById('thread-panel-status');
  if (statusEl) {
    statusEl.textContent = isRunning ? '작업 중' : (isError ? '중단됨' : '완료');
    statusEl.className = `thread-status-badge ${isRunning ? 'running' : (isError ? 'error' : 'done')}`;
  }

  const subtitleEl = document.getElementById('thread-panel-subtitle');
  if (subtitleEl) {
    subtitleEl.classList.toggle('is-done', !isRunning && !isError);
    subtitleEl.classList.toggle('is-error', isError);
  }

  const elapsedEl = document.getElementById('thread-panel-elapsed');
  const elapsedSepEl = document.getElementById('thread-panel-elapsed-sep');
  if (elapsedEl) {
    const startMs = typeof getTaskStartMs === 'function'
      ? getTaskStartMs(currentThreadRoomId, targetRoom && targetRoom.createdAt)
      : ((targetLive && targetLive.startedAt) || 0);
    if (isRunning && startMs > 0) {
      elapsedEl.setAttribute('data-rt-timer-room', currentThreadRoomId || '');
      elapsedEl.setAttribute('data-rt-start', String(startMs));
      elapsedEl.textContent = typeof formatTaskElapsed === 'function' ? formatTaskElapsed(startMs) : '0:00';
      elapsedEl.style.display = '';
      if (elapsedSepEl) elapsedSepEl.style.display = '';
    } else {
      elapsedEl.removeAttribute('data-rt-timer-room');
      elapsedEl.removeAttribute('data-rt-start');
      elapsedEl.textContent = '';
      elapsedEl.style.display = 'none';
      if (elapsedSepEl) elapsedSepEl.style.display = 'none';
    }
  }

  const abortBtn = document.getElementById('btn-thread-abort');
  if (abortBtn) {
    abortBtn.style.display = isRunning ? 'flex' : 'none';
  }
  const hasRoom = Boolean(currentThreadRoomId);
  const openRoomBtn = document.getElementById('btn-thread-open-room');
  if (openRoomBtn) {
    openRoomBtn.style.display = hasRoom ? 'flex' : 'none';
  }
  const followupBtn = document.getElementById('btn-thread-followup');
  if (followupBtn) {
    followupBtn.style.display = hasRoom ? 'flex' : 'none';
  }

  const modelPillEl = document.getElementById('thread-panel-model-pill');
  const modelNameEl = document.getElementById('thread-panel-model');
  const effortEl = document.getElementById('thread-panel-effort');
  if (modelPillEl && modelNameEl && effortEl) {
    const info = resolveThreadModelAndEffort(targetRoom, targetLive);
    if (info.model) {
      const shortModel = formatShortModelName(info.model) || info.model;
      const fullModelLabel = resolveModelDisplayLabel(info.model) || info.model;
      const effortLower = String(info.effort || '').trim().toLowerCase();
      const shortEffort = formatShortEffort(effortLower);

      modelNameEl.textContent = shortModel;
      modelPillEl.classList.toggle('customized', Boolean(info.customized));
      modelPillEl.style.display = 'inline-flex';
      if (shortEffort) {
        effortEl.textContent = shortEffort;
        effortEl.style.display = 'inline-flex';
        modelPillEl.title = `사용 중인 모델: ${fullModelLabel} [${effortLower.toUpperCase()}]`;
      } else {
        effortEl.textContent = '';
        effortEl.style.display = 'none';
        modelPillEl.title = `사용 중인 모델: ${fullModelLabel}`;
      }
    } else {
      modelPillEl.style.display = 'none';
    }
  }
}

function closeThreadPanel(options = {}) {
  closeThreadMoreMenu();
  _threadViewMode = 'overview';
  const panel = document.getElementById('thread-slide-panel');
  const backdrop = document.getElementById('thread-drawer-backdrop');
  if (panel) {
    resetThreadSheetDragStyles(panel);
    panel.classList.remove('open', 'is-fullscreen');
  }
  if (backdrop) backdrop.classList.remove('open');
  currentThreadRoomId = null;
  currentThreadTaskId = null;
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('thread-panel', options);
  }
}

// ─── 태스크 상세 바텀 시트 드래그 제스처 (아래로 닫기 · 위로 전체화면 확장) ───
const THREAD_SHEET_HANDLE_DEADZONE_PX = 2;
const THREAD_SHEET_HEADER_DEADZONE_PX = 6;
const THREAD_SHEET_DRAG_DEADZONE_PX = 8;
const THREAD_SHEET_DRAG_ANGLE_RATIO = 1.2;

function resetThreadSheetDragStyles(panel) {
  const target = panel || (typeof document !== 'undefined' ? document.getElementById('thread-slide-panel') : null);
  if (!target) return;
  target.classList.remove('is-dragging');
  target.style.transform = '';
  target.style.height = '';
  target.style.maxHeight = '';
  target.style.borderRadius = '';
}

function setThreadPanelFullscreen(fullscreen) {
  const panel = typeof document !== 'undefined' ? document.getElementById('thread-slide-panel') : null;
  if (!panel) return;
  resetThreadSheetDragStyles(panel);
  panel.classList.toggle('is-fullscreen', Boolean(fullscreen));
}

function computeThreadSheetDragFrame({ wasFullscreen, dy, startHeight, viewportHeight }) {
  const vh = Math.max(320, Number(viewportHeight) || 800);
  const normalMaxHeight = Math.min(vh * 0.88, 760);
  const sheetHeight = Math.max(160, Number(startHeight) || normalMaxHeight);

  if (!wasFullscreen) {
    if (dy >= 0) {
      return {
        transform: `translate3d(0, ${Math.round(dy)}px, 0)`,
        height: '',
        maxHeight: '',
        borderRadius: '',
      };
    }
    const upDist = -dy;
    const nextH = Math.min(vh, Math.round(sheetHeight + upDist));
    const expandSpan = Math.max(1, vh - sheetHeight);
    const progress = Math.max(0, Math.min(1, upDist / expandSpan));
    const radius = Math.round(22 * (1 - progress));
    return {
      transform: 'translate3d(0, 0, 0)',
      height: `${nextH}px`,
      maxHeight: `${nextH}px`,
      borderRadius: `${radius}px ${radius}px 0 0`,
    };
  }

  if (dy <= 0) {
    return {
      transform: 'translate3d(0, 0, 0)',
      height: `${vh}px`,
      maxHeight: `${vh}px`,
      borderRadius: '0px',
    };
  }

  const radiusRatio = Math.max(0, Math.min(1, dy / 48));
  const radius = Math.round(22 * radiusRatio);
  return {
    transform: `translate3d(0, ${Math.round(dy)}px, 0)`,
    height: `${vh}px`,
    maxHeight: `${vh}px`,
    borderRadius: `${radius}px ${radius}px 0 0`,
  };
}

function evaluateThreadSheetDragOutcome({ wasFullscreen, dy, velocityY, startHeight, viewportHeight }) {
  const vh = Math.max(320, Number(viewportHeight) || 800);
  const normalMaxHeight = Math.min(vh * 0.88, 760);
  const sheetHeight = Math.max(160, Number(startHeight) || normalMaxHeight);
  const vy = Number(velocityY) || 0;

  if (!wasFullscreen) {
    if (dy > 0) {
      const dismissThreshold = Math.min(140, Math.max(84, sheetHeight * 0.24));
      if (dy >= dismissThreshold || (dy >= 36 && vy >= 0.45)) return 'close';
      return 'normal';
    }
    if (dy < 0) {
      const upDist = -dy;
      const expandSpan = Math.max(60, vh - sheetHeight);
      const expandThreshold = Math.min(72, Math.max(40, expandSpan * 0.35));
      if (upDist >= expandThreshold || (upDist >= 24 && vy <= -0.4)) return 'fullscreen';
      return 'normal';
    }
    return 'normal';
  }

  if (dy > 0) {
    const collapseSpan = Math.max(80, vh - normalMaxHeight);
    const directCloseThreshold = collapseSpan + Math.min(120, Math.max(72, normalMaxHeight * 0.22));
    if (dy >= directCloseThreshold || (dy >= collapseSpan + 36 && vy >= 0.65)) return 'close';
    const collapseThreshold = Math.min(64, Math.max(40, collapseSpan * 0.35));
    if (dy >= collapseThreshold || (dy >= 24 && vy >= 0.4)) return 'normal';
    return 'fullscreen';
  }
  return 'fullscreen';
}

function _hasScrolledVerticalAncestor(targetEl, stopEl) {
  let el = targetEl && targetEl.nodeType === 1 ? targetEl : (targetEl && targetEl.parentElement);
  while (el) {
    if (el.scrollHeight > el.clientHeight + 2 && el.scrollTop > 1) {
      return true;
    }
    if (el === stopEl) break;
    el = el.parentElement;
  }
  return false;
}

function initThreadSheetDragGesture() {
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  const panel = document.getElementById('thread-slide-panel');
  if (!panel || panel.dataset.sheetDragBound === '1') return;
  panel.dataset.sheetDragBound = '1';

  const bodyEl = document.getElementById('thread-panel-body');
  const handleEl = panel.querySelector('.rt-sheet-handle-wrap');

  let eligible = false;
  let isDragging = false;
  let axisLock = null; // null | 'x' | 'y'
  let startedInHandle = false;
  let startedInBody = false;
  let bodyCanScroll = false;
  let wasFullscreen = false;
  let startX = 0;
  let startY = 0;
  let lastY = 0;
  let lastTime = 0;
  let velocityY = 0;
  let startHeight = 0;
  let viewportHeight = 800;

  function isBottomSheetViewport() {
    return window.innerWidth <= 1024;
  }

  function applyFrame(dy) {
    const frame = computeThreadSheetDragFrame({
      wasFullscreen,
      dy,
      startHeight,
      viewportHeight,
    });
    panel.style.transform = frame.transform;
    panel.style.height = frame.height;
    panel.style.maxHeight = frame.maxHeight;
    panel.style.borderRadius = frame.borderRadius;
  }

  function finishDrag(cancelled) {
    const active = isDragging;
    const finalDy = lastY - startY;
    const finalVy = velocityY;
    const prevFullscreen = wasFullscreen;
    const prevHeight = startHeight;
    const prevVh = viewportHeight;

    eligible = false;
    isDragging = false;
    axisLock = null;

    if (!active) return;

    resetThreadSheetDragStyles(panel);
    if (cancelled) {
      panel.classList.toggle('is-fullscreen', prevFullscreen);
      return;
    }

    const outcome = evaluateThreadSheetDragOutcome({
      wasFullscreen: prevFullscreen,
      dy: finalDy,
      velocityY: finalVy,
      startHeight: prevHeight,
      viewportHeight: prevVh,
    });

    if (outcome === 'close') {
      closeThreadPanel();
    } else if (outcome === 'fullscreen') {
      panel.classList.add('is-fullscreen');
    } else {
      panel.classList.remove('is-fullscreen');
    }
  }

  function beginSession(clientX, clientY, targetEl, forceHandle = false) {
    eligible = false;
    isDragging = false;
    axisLock = null;

    if (!isBottomSheetViewport() || !panel.classList.contains('open')) return false;
    const el = targetEl && targetEl.nodeType === 1 ? targetEl : (targetEl && targetEl.parentElement);
    if (!el) return false;
    if (el.closest('.rt-more-popover, input, textarea, select, [contenteditable="true"]')) return false;

    const inHandle = forceHandle || Boolean(el.closest('.rt-sheet-handle-wrap'));
    const inHeader = Boolean(el.closest('.rt-sheet-header'));
    const inBody = !inHandle && !inHeader && Boolean(el.closest('#thread-panel-body'));

    if (!inHandle && !inHeader && !inBody) return false;

    if (inBody && _hasScrolledVerticalAncestor(el, bodyEl)) {
      return false;
    }

    startedInHandle = inHandle;
    startedInBody = inBody;
    bodyCanScroll = Boolean(bodyEl && bodyEl.scrollHeight > bodyEl.clientHeight + 2);
    wasFullscreen = panel.classList.contains('is-fullscreen');
    startX = clientX;
    startY = clientY;
    lastY = clientY;
    lastTime = Date.now();
    velocityY = 0;
    viewportHeight = window.innerHeight || document.documentElement.clientHeight || 800;
    startHeight = panel.getBoundingClientRect().height || Math.min(viewportHeight * 0.88, 760);
    eligible = true;
    return true;
  }

  function updateSession(clientX, clientY, ev) {
    if (!eligible) return;
    const dx = clientX - startX;
    const dy = clientY - startY;
    const absDx = Math.abs(dx);
    const absDy = Math.abs(dy);

    if (!axisLock) {
      const deadzone = startedInHandle
        ? THREAD_SHEET_HANDLE_DEADZONE_PX
        : (startedInBody ? THREAD_SHEET_DRAG_DEADZONE_PX : THREAD_SHEET_HEADER_DEADZONE_PX);
      if (!startedInHandle && absDx >= THREAD_SHEET_DRAG_DEADZONE_PX && absDx > absDy * 1.15) {
        axisLock = 'x';
        eligible = false;
        return;
      }
      if (absDy >= deadzone && (startedInHandle ? absDy >= absDx : absDy > absDx * THREAD_SHEET_DRAG_ANGLE_RATIO)) {
        if (startedInBody) {
          if (bodyEl && bodyEl.scrollTop > 1) {
            eligible = false;
            return;
          }
          if (dy < 0 && (wasFullscreen || bodyCanScroll)) {
            eligible = false;
            return;
          }
        }
        if (wasFullscreen && dy < 0) {
          eligible = false;
          return;
        }
        axisLock = 'y';
        isDragging = true;
        panel.classList.add('is-dragging');
        closeThreadMoreMenu();
      } else {
        return;
      }
    }

    if (!isDragging) return;
    if (ev && ev.cancelable) ev.preventDefault();

    const now = Date.now();
    const dt = now - lastTime;
    if (dt > 0) {
      const instVy = (clientY - lastY) / dt;
      velocityY = velocityY * 0.35 + instVy * 0.65;
    }
    lastY = clientY;
    lastTime = now;

    applyFrame(dy);
  }

  // 1) 모바일/터치 제스처
  panel.addEventListener('touchstart', (e) => {
    if (!e.touches || e.touches.length !== 1) {
      if (isDragging) finishDrag(true);
      eligible = false;
      return;
    }
    beginSession(e.touches[0].clientX, e.touches[0].clientY, e.target, false);
  }, { passive: true });

  panel.addEventListener('touchmove', (e) => {
    if (!eligible) return;
    if (!e.touches || e.touches.length !== 1) {
      finishDrag(true);
      return;
    }
    updateSession(e.touches[0].clientX, e.touches[0].clientY, e);
  }, { passive: false });

  panel.addEventListener('touchend', () => {
    finishDrag(false);
  }, { passive: true });

  panel.addEventListener('touchcancel', () => {
    finishDrag(true);
  }, { passive: true });

  // 2) 좁은 데스크톱 창(<=1024px) 마우스 핸들 드래그 및 클릭 토글
  if (handleEl) {
    let mouseTracking = false;
    let suppressNextHandleClick = false;

    handleEl.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || !isBottomSheetViewport()) return;
      if (!beginSession(e.clientX, e.clientY, handleEl, true)) return;
      mouseTracking = true;
      suppressNextHandleClick = false;
    });

    window.addEventListener('mousemove', (e) => {
      if (!mouseTracking) return;
      updateSession(e.clientX, e.clientY, e);
      if (isDragging) suppressNextHandleClick = true;
    });

    window.addEventListener('mouseup', () => {
      if (!mouseTracking) return;
      mouseTracking = false;
      finishDrag(false);
    });

    handleEl.addEventListener('click', (e) => {
      if (suppressNextHandleClick) {
        suppressNextHandleClick = false;
        e.preventDefault();
        return;
      }
      if (!isBottomSheetViewport() || !panel.classList.contains('open')) return;
      setThreadPanelFullscreen(!panel.classList.contains('is-fullscreen'));
    });
  }

  // 3) 데스크톱 뷰포트(>1024px)로 리사이즈 시 시트 전용 클래스·인라인 스타일 초기화
  window.addEventListener('resize', () => {
    if (!isBottomSheetViewport()) {
      if (isDragging) finishDrag(true);
      resetThreadSheetDragStyles(panel);
      panel.classList.remove('is-fullscreen');
    }
  }, { passive: true });
}

function expandThreadToFullRoom() {
  if (!currentThreadRoomId) return;
  openOriginalSubRoom(currentThreadRoomId);
}

function _buildThreadStepsInnerHtml(steps, openThinkingKeys) {
  return steps.map((s, idx) => {
    if (!s) return '';
    const isThinking = Boolean(s.kind === 'thinking' || s.title === 'thinking');
    const isStepDone = Boolean(s.done || s.status === 'done');
    if (isThinking) {
      const rawThink = String(s.detail || s.thought || s.text || s.summary || '').trim();
      const preview = rawThink
        ? (typeof formatThinkingPreview === 'function'
            ? formatThinkingPreview(rawThink, 110)
            : rawThink.replace(/\s+/g, ' ').slice(0, 110))
        : '';
      if (rawThink) {
        const stepKey = `think-${idx}`;
        const isOpen = openThinkingKeys.has(stepKey);
        return `
          <details class="thread-step-item thread-step-thinking ${isStepDone ? 'done' : 'active'}" data-step-key="${stepKey}"${isOpen ? ' open' : ''}>
            <summary class="thread-step-thinking-summary">
              <span class="thread-step-dot"></span>
              <span class="thread-step-name">thinking</span>
              <span class="thread-step-summary thread-step-thinking-preview">${escapeHtml(preview)}</span>
            </summary>
            <pre class="thread-step-thinking-detail">${escapeHtml(rawThink)}</pre>
          </details>
        `;
      }
      return `
        <div class="thread-step-item thread-step-thinking ${isStepDone ? 'done' : 'active'}">
          <span class="thread-step-dot"></span>
          <span class="thread-step-name">thinking</span>
          ${!isStepDone ? '<span class="thread-step-summary">추론 중…</span>' : ''}
        </div>
      `;
    }
    const stepName = escapeHtml(s.title || s.name || s.tool || '도구 실행');
    const stepSummary = escapeHtml(s.summary || s.argPreview || s.outputSummary || '');
    return `
      <div class="thread-step-item ${isStepDone ? 'done' : 'active'}">
        <span class="thread-step-dot"></span>
        <span class="thread-step-name">${stepName}</span>
        ${stepSummary ? `<span class="thread-step-summary">${stepSummary}</span>` : ''}
      </div>
    `;
  }).join('');
}

function renderThreadPanelBody() {
  const bodyEl = document.getElementById('thread-panel-body');
  if (!bodyEl) return;

  if (!currentThreadRoomId && !currentThreadTaskId) {
    bodyEl.innerHTML = '<div class="thread-empty">하위 대화방 정보를 찾을 수 없습니다.</div>';
    return;
  }

  try {
    const room = currentThreadRoomId ? getRoomById(currentThreadRoomId) : null;
    const msgs = (room && Array.isArray(room.messages)) ? room.messages : [];
    const live = currentThreadRoomId ? roomLiveStates[currentThreadRoomId] : null;
    const isRunning = Boolean(live && live.isRunning);
    const roomSt = room ? String(room.status || '').toLowerCase() : '';
    const isError = !isRunning && ['failed', 'error', 'cancelled'].includes(roomSt);

    _syncThreadPanelHeaderStatus(isRunning, room, live);
    syncThreadTaskSwitcher();

    const isUserMsg = m => Boolean(m && (m.role === 'user' || m.sender === 'user' || m.role === 'sub-agent' || m.sender === 'sub-agent'));
    let firstUserIdx = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (isUserMsg(msgs[i])) { firstUserIdx = i; break; }
    }
    const firstUserMsg = firstUserIdx >= 0 ? msgs[firstUserIdx] : null;

    // ─── 서브뷰: 맡긴 내용 보기 ───
    if (_threadViewMode === 'prompt') {
      const rawPrompt = firstUserMsg ? String(firstUserMsg.text || firstUserMsg.content || '') : '';
      const promptTime = firstUserMsg ? _safeFormatThreadTime(firstUserMsg.timestamp || firstUserMsg.createdAt) : '';
      bodyEl.innerHTML = `
        <div class="rt-prompt-subview">
          <div class="rt-prompt-subview-bar">
            <span class="rt-prompt-subview-title">맡긴 내용${promptTime ? ` · ${escapeHtml(promptTime)}` : ''}</span>
            ${rawPrompt ? '<button type="button" class="btn sm ghost" onclick="copyThreadDelegatedPrompt()">복사</button>' : ''}
          </div>
          <div class="thread-prompt-card">
            <div class="thread-prompt-body md md-compact">${rawPrompt ? _safeRenderMarkdown(rawPrompt) : '<span style="color:var(--text-3);">기록된 지시 내용이 없습니다.</span>'}</div>
          </div>
        </div>
      `;
      bodyEl.scrollTop = 0;
      return;
    }

    const openThinkingKeys = new Set();
    bodyEl.querySelectorAll('details.thread-step-thinking[open]').forEach(el => {
      const key = el.getAttribute('data-step-key');
      if (key) openThinkingKeys.add(key);
    });

    const isDevThread = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(room || currentThreadRoomId) : false;
    let rawSteps = (isDevThread && live && (Array.isArray(live.steps) && live.steps.length > 0 ? live.steps : (Array.isArray(live.activeSteps) ? live.activeSteps : []))) || [];
    if (isDevThread && rawSteps.length === 0 && Array.isArray(msgs)) {
      for (let i = msgs.length - 1; i > firstUserIdx; i--) {
        const m = msgs[i];
        if (m && !m.isSlotPlaceholder && Array.isArray(m.steps) && m.steps.length > 0) {
          rawSteps = m.steps;
          break;
        }
      }
    }
    const steps = isDevThread ? ((typeof filterToolSteps === 'function') ? filterToolSteps(rawSteps) : rawSteps) : [];
    const remainingMsgs = firstUserMsg ? msgs.slice(firstUserIdx + 1) : msgs;
    const hasLiveStream = Boolean(live && live.streamText);

    const startMs = typeof getTaskStartMs === 'function'
      ? getTaskStartMs(currentThreadRoomId, (firstUserMsg && firstUserMsg.createdAt) || (room && room.createdAt))
      : ((live && live.startedAt) || 0);
    const elapsedLabel = (isRunning && startMs > 0 && typeof formatTaskElapsed === 'function')
      ? formatTaskElapsed(startMs)
      : '';

    const html = ['<div class="rt-sheet-stack">'];

    // ─── Card 1: 지금 하는 일 (Now Card) ───
    const headline = typeof deriveFriendlyPhaseHeadline === 'function'
      ? deriveFriendlyPhaseHeadline(live, isRunning, false, isError)
      : (isRunning ? '작업을 진행하고 있어요.' : (isError ? '작업이 중단되었어요.' : '작업을 마쳤어요.'));
    let detailLine = '';
    if (isRunning) {
      if (isDevThread) {
        detailLine = (live && live.feed) ? String(live.feed) : '실행 상태를 확인하고 있어요…';
      } else {
        detailLine = typeof getSimpleLoadingFeed === 'function'
          ? getSimpleLoadingFeed(live && live.feed, hasLiveStream)
          : ((live && live.feed) || '답변을 준비하고 있어요…');
      }
    } else if (isError) {
      detailLine = '실행 중 중단되거나 오류가 발생했습니다.';
    } else {
      detailLine = remainingMsgs.length > 0 ? '아래에서 완료된 결과를 확인할 수 있습니다.' : '작업이 완료되었습니다.';
    }

    const nowCardCls = isRunning ? 'is-running' : (isError ? 'is-error' : 'is-done');
    const nowLabelText = isRunning ? '지금 하는 일' : (isError ? '작업 상태' : '완료된 작업');
    const nowDotHtml = isRunning
      ? '<span class="rt-pulse-dot" aria-hidden="true"></span>'
      : (isError ? '<span class="rt-tl-solid-err" aria-hidden="true"></span>' : '<span class="rt-tl-solid-done" aria-hidden="true">✓</span>');

    const nowDetailHtml = detailLine
      ? (isRunning && !isDevThread
        ? `<div class="rt-now-detail thread-non-dev-loading"><span class="non-dev-dots" aria-hidden="true"><span></span><span></span><span></span></span><span>${escapeHtml(detailLine)}</span></div>`
        : `<div class="rt-now-detail">${escapeHtml(detailLine)}</div>`)
      : '';

    html.push(`
      <section class="rt-now-card ${nowCardCls}">
        <div class="rt-now-label">${nowDotHtml}<span>${nowLabelText}</span></div>
        <div class="rt-now-headline">${escapeHtml(headline)}</div>
        ${nowDetailHtml}
      </section>
    `);

    // ─── Card 2: 과정 보기 아코디언 + 세로 스테퍼 타임라인 ───
    const roomKey = currentThreadRoomId || '__default__';
    const isProcessExpanded = _threadProcessExpandedByRoom.has(roomKey)
      ? _threadProcessExpandedByRoom.get(roomKey)
      : isRunning;
    const isStepGroupExpanded = _threadStepGroupExpandedByRoom.has(roomKey)
      ? _threadStepGroupExpandedByRoom.get(roomKey)
      : false;
    const stepCountBadge = steps.length > 0 ? `${steps.length}단계` : (isRunning ? '진행 중' : '완료');
    const promptTime = firstUserMsg ? _safeFormatThreadTime(firstUserMsg.timestamp || firstUserMsg.createdAt) : '';

    const timelineNodes = [];
    timelineNodes.push(`
      <div class="rt-tl-node">
        <span class="rt-tl-marker"><span class="rt-tl-hollow"></span></span>
        <div class="rt-tl-content">
          <div class="rt-tl-text">마스터가 일을 맡겼어요${promptTime ? `<span class="rt-tl-time">${escapeHtml(promptTime)}</span>` : ''}</div>
        </div>
      </div>
    `);
    timelineNodes.push(`
      <div class="rt-tl-node">
        <span class="rt-tl-marker"><span class="rt-tl-hollow"></span></span>
        <div class="rt-tl-content">
          <div class="rt-tl-text">일을 시작했어요</div>
        </div>
      </div>
    `);

    if (steps.length > 0) {
      const stepsInnerHtml = _buildThreadStepsInnerHtml(steps, openThinkingKeys);
      timelineNodes.push(`
        <div class="rt-tl-node">
          <span class="rt-tl-marker">
            <span class="rt-tl-group-badge" aria-hidden="true">
              <svg class="i" viewBox="0 0 24 24"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>
            </span>
          </span>
          <div class="rt-tl-content">
            <button type="button" class="rt-tl-steps-toggle" aria-expanded="${isStepGroupExpanded ? 'true' : 'false'}" onclick="toggleThreadStepGroup()">
              <span>준비 ${steps.length}단계 ${isRunning ? '중' : '완료'}</span>
              <svg class="i" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
            </button>
            <div class="rt-tl-substeps thread-steps-section${isStepGroupExpanded ? '' : ' is-collapsed'}">
              ${stepsInnerHtml}
            </div>
          </div>
        </div>
      `);
    }

    if (isRunning) {
      timelineNodes.push(`
        <div class="rt-tl-node">
          <span class="rt-tl-marker"><span class="rt-pulse-dot" aria-hidden="true"></span></span>
          <div class="rt-tl-content">
            <div class="rt-tl-text is-active">작업 중</div>
          </div>
        </div>
      `);
    } else if (isError) {
      timelineNodes.push(`
        <div class="rt-tl-node">
          <span class="rt-tl-marker"><span class="rt-tl-solid-err" aria-hidden="true"></span></span>
          <div class="rt-tl-content">
            <div class="rt-tl-text is-error">작업이 중단되었어요</div>
          </div>
        </div>
      `);
    } else {
      timelineNodes.push(`
        <div class="rt-tl-node">
          <span class="rt-tl-marker"><span class="rt-tl-solid-done" aria-hidden="true">✓</span></span>
          <div class="rt-tl-content">
            <div class="rt-tl-text is-active">작업을 마쳤어요</div>
          </div>
        </div>
      `);
    }

    html.push(`
      <section class="rt-process-wrap">
        <button type="button" class="rt-process-header" aria-expanded="${isProcessExpanded ? 'true' : 'false'}" onclick="toggleThreadProcessSection()">
          <span class="rt-process-header-left">
            <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>
            <span>과정 보기</span>
          </span>
          <span class="rt-process-header-right">
            <span>${escapeHtml(stepCountBadge)}</span>
            ${elapsedLabel ? `<span aria-hidden="true">·</span><span data-rt-timer-room="${escapeHtml(currentThreadRoomId || '')}" data-rt-start="${startMs}">${escapeHtml(elapsedLabel)}</span>` : ''}
            <svg class="i rt-process-chev" viewBox="0 0 24 24" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
          </span>
        </button>
        <div class="rt-timeline${isProcessExpanded ? '' : ' is-collapsed'}">
          ${timelineNodes.join('')}
        </div>
      </section>
    `);

    // ─── Card 3: 맡긴 내용 보기 버튼 카드 ───
    if (firstUserMsg) {
      html.push(`
        <button type="button" class="rt-prompt-trigger-card" onclick="setThreadViewMode('prompt')">
          <span class="rt-prompt-trigger-left">
            <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1" ry="1"/></svg>
            <span>맡긴 내용 보기</span>
          </span>
          <svg class="i rt-prompt-trigger-chev" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
        </button>
      `);
    }

    // ─── 실시간 응답 / 완료 응답 본문 ───
    if (remainingMsgs.length > 0 || hasLiveStream) {
      html.push('<div class="rt-result-section"><div class="rt-result-section-head">응답 내용</div><div class="thread-messages-list">');
      remainingMsgs.forEach(m => {
        if (!m) return;
        const role = (m.role === 'user' || m.sender === 'user') ? 'user' : 'assistant';
        const rawText = m.text || m.content || '';
        const textHtml = (role === 'assistant')
          ? _safeRenderMarkdown(rawText)
          : escapeHtml(rawText).replace(/\n/g, '<br>');
        const time = _safeFormatThreadTime(m.timestamp || m.createdAt);
        const senderName = role === 'user' ? '추가 지시' : (m.agentName || (room ? room.title : '하위 전문가'));
        html.push(`
          <div class="thread-msg-item ${role}">
            <div class="thread-msg-header">
              <span class="thread-msg-role">${escapeHtml(senderName)}</span>
              ${time ? `<span class="thread-msg-time">${time}</span>` : ''}
            </div>
            <div class="thread-msg-bubble ${role === 'assistant' ? 'md md-compact' : ''}">${textHtml}</div>
          </div>
        `);
      });

      if (isRunning && hasLiveStream) {
        html.push(`
          <div class="thread-msg-item assistant streaming">
            <div class="thread-msg-header">
              <span class="thread-msg-role">작성 중…</span>
              <span class="run-spinner" style="width:11px;height:11px;border-width:1.5px;display:inline-block;vertical-align:middle;margin-left:4px;"></span>
            </div>
            <div class="thread-msg-bubble md md-compact">${_safeRenderMarkdown(live.streamText)}</div>
          </div>
        `);
      }
      html.push('</div></div>');
    }

    // 과거 턴(재사용 방) 접이식 보존
    const earlierMsgs = firstUserIdx > 0 ? msgs.slice(0, firstUserIdx).filter(m => m && !m.isSlotPlaceholder) : [];
    if (earlierMsgs.length > 0) {
      const earlierItems = earlierMsgs.map(m => {
        const role = isUserMsg(m) ? 'user' : 'assistant';
        const rawText = m.text || m.content || '';
        const body = role === 'assistant' ? _safeRenderMarkdown(rawText) : escapeHtml(rawText).replace(/\n/g, '<br>');
        const time = _safeFormatThreadTime(m.timestamp || m.createdAt);
        const name = role === 'user' ? '이전 지시' : (m.agentName || (room ? room.title : '하위 전문가'));
        return `<div class="thread-msg-item ${role}"><div class="thread-msg-header"><span class="thread-msg-role">${escapeHtml(name)}</span>${time ? `<span class="thread-msg-time">${time}</span>` : ''}</div><div class="thread-msg-bubble ${role === 'assistant' ? 'md md-compact' : ''}">${body}</div></div>`;
      }).join('');
      const isEarlierExpanded = _threadEarlierExpandedByRoom.has(roomKey)
        ? _threadEarlierExpandedByRoom.get(roomKey)
        : false;
      html.push(`<details class="thread-earlier-details"${isEarlierExpanded ? ' open' : ''}><summary class="thread-sec-title" style="cursor:pointer;" onclick="toggleThreadEarlierSection(event)">이전 대화 ${earlierMsgs.length}건</summary><div class="thread-earlier-list">${earlierItems}</div></details>`);
    }

    html.push('</div>');

    const prevScrollHeight = bodyEl.scrollHeight;
    const prevScrollTop = bodyEl.scrollTop;
    const isNearBottom = (prevScrollTop + bodyEl.clientHeight >= prevScrollHeight - 60);

    bodyEl.innerHTML = html.join('');

    if (isNearBottom) {
      bodyEl.scrollTop = bodyEl.scrollHeight;
    } else {
      bodyEl.scrollTop = prevScrollTop;
    }

    if (typeof ensureRunningTasksTimer === 'function') {
      ensureRunningTasksTimer();
    }
  } catch (err) {
    console.error('스레드 패널 렌더링 실패:', err);
    bodyEl.innerHTML = `
      <div class="thread-empty" style="color:var(--text-3);padding:24px 16px;text-align:center;">
        <p style="margin-bottom:10px;font-size:13px;">대화 및 실행 단계를 표시하는 중 문제가 발생했습니다.</p>
        <button type="button" class="btn sm ghost" onclick="renderThreadPanelBody()">다시 시도</button>
      </div>
    `;
  }
}
