// ─── 대화방 & 세션 ───
function getCurrentRoom() {
  const orchIds = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && Array.isArray(ORCHESTRATOR_ROOM_IDS))
    ? ORCHESTRATOR_ROOM_IDS
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__'];
  if (orchIds.includes(currentRoomId)) {
    ensureCoreRoom();
    return chatRooms.find(r => r && r.id === currentRoomId) || null;
  }
  return chatRooms.find(r => r && r.id === currentRoomId) || ensureCoreRoom() || chatRooms[0];
}

function getWorkdirForRoom(room) {
  if (room && room.workdir) return String(room.workdir).trim();
  if (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) return String(serverStatus.vaultDir || serverStatus.workdir).trim();
  return '';
}

function getWorkdirBasename(path) {
  if (!path) return '';
  const clean = String(path).replace(/[/\\]+$/, '');
  const parts = clean.split(/[/\\]/);
  return parts[parts.length - 1] || clean;
}

function getCliCommandForRoom(room) {
  const workdir = getWorkdirForRoom(room);
  const sid = room ? room.sessionId : null;
  return sid ? `agy --conversation ${sid} --add-dir ${workdir}` : `agy -i --add-dir ${workdir}`;
}

function copyCurrentRoomCliCommand() {
  copyToClipboard(getCliCommandForRoom(getCurrentRoom()), 'CLI 명령어가');
}

function copyCurrentRoomWorkdir() {
  const room = getCurrentRoom();
  const workdir = getWorkdirForRoom(room);
  copyToClipboard(workdir, '작업 디렉토리 경로가');
}

function updateRoomWorkdirUI() {
  const room = getCurrentRoom();
  const workdir = getWorkdirForRoom(room);
  const basename = getWorkdirBasename(workdir);

  const pillBtn = document.getElementById('btn-topbar-workdir');
  const pillName = document.getElementById('topbar-pill-workdir');
  const popoverBox = document.getElementById('popover-room-workdir');

  if (pillName) pillName.textContent = basename || 'workdir';
  if (pillBtn) {
    pillBtn.title = `작업 디렉토리(Workdir): ${workdir}\n(클릭하여 경로 복사)`;
  }
  if (popoverBox) {
    popoverBox.textContent = workdir;
    popoverBox.title = workdir;
  }
}

function blurChatInput() {
  const input = document.getElementById('chat-input');
  if (input && document.activeElement === input) {
    try { input.blur(); } catch (_) {}
  }
}

function focusChatInput(options = {}) {
  // isInitialLoad: 앱 첫 실행 시 모바일/터치 기기에서 키보드가 화면 절반을 가리지 않도록 건너뜀
  const isInitial = typeof options === 'boolean' ? options : !!(options && options.isInitialLoad);
  const suppressFocus = Boolean(options && options.suppressFocus);
  if (suppressFocus) {
    blurChatInput();
    return;
  }
  if (isInitial && isTouchOrMobileDevice()) {
    return;
  }
  const isNative = typeof isAndroidNativeApp === 'function' && isAndroidNativeApp();
  if (isInitial && isNative) {
    blurChatInput();
    return;
  }

  const isForce = !!(options && options.force);
  // 모바일/터치 기기에서 사용자가 자동 키보드 표시 설정을 끈 경우(기본값) 포커스 건너뜀
  if (isTouchOrMobileDevice() && !isForce && !getMobileAutofocus()) {
    return;
  }
  if (isNative && !isForce && !getMobileAutofocus()) {
    return;
  }

  const input = document.getElementById('chat-input');
  if (input && document.activeElement !== input) {
    try {
      input.focus({ preventScroll: true });
    } catch (_) {
      input.focus();
    }
  }
}

function syncMasterModeUi(options = {}) {
  const isMaster = applyMasterModeElements();

  if (!isMaster || options.closeSidebar) {
    toggleMasterSidebar(false);
  }
  if (isMaster && (options.loadData || !latestMasterGraph)) {
    loadMasterGraphFromServer();
    loadMasterTasksFromServer();
  }
}

function updateSessionBar(options = {}) {
  const room = getCurrentRoom();
  const btnEl = document.getElementById('btn-copy-cli-cmd');
  if (room && btnEl) {
    btnEl.title = `터미널(CLI)에서 이어하기 명령어 복사: ${getCliCommandForRoom(room)}`;
  }
  const agentCfgBtn = document.getElementById('btn-topbar-agent-config');
  if (agentCfgBtn) {
    const isOrch = Boolean(currentRoomId && isOrchestratorAgentRoomId(currentRoomId));
    const hasParentOrch = Boolean(room && room.parentAgentId && isOrchestratorAgentRoomId(room.parentAgentId));
    if (isOrch || hasParentOrch) {
      agentCfgBtn.style.display = 'inline-flex';
      const targetId = isOrch ? currentRoomId : room.parentAgentId;
      const cfg = getAgentConfigById(targetId);
      const label = (cfg && cfg.name) || targetId;
      agentCfgBtn.title = `${label} 지침 및 하위 채팅 전달 프롬프트 설정 열기`;
    } else {
      agentCfgBtn.style.display = 'none';
    }
  }
  updateTopbarTitle();
  updateRoomConfigBar();
  if (typeof setChatInputPlaceholder === 'function') {
    setChatInputPlaceholder('무엇이든 물어보세요');
  }
  if (typeof updateMasterRouteBanner === 'function') {
    updateMasterRouteBanner(currentRoomId);
  }
  if (!options.skipMasterUi) {
    syncMasterModeUi(options.masterUiOptions);
  }
}

function createNewChat(force = false, options = {}) {
  if (currentView !== 'chat') switchView('chat', { skipHistoryBack: true });
  const cur = getCurrentRoom();
  if (!force && cur && (!cur.messages || cur.messages.length === 0) && !cur.sessionId) {
    focusChatInput();
    selectRoom(cur.id, options);
    return;
  }
  // 새 대화를 생성하기 전 남아있는 다른 미사용 빈 방 정리
  cleanUnusedEmptyRooms();
  const now = Date.now();
  const newId = 'room-' + now;

  // 현재 머물고 있는 에이전트가 있으면 그 에이전트 하위로, 없으면 기본 마스터(__core__) 하위로 생성
  let targetParent = CORE_ROOM_ID;
  if (cur && cur.id && isOrchestratorAgentRoomId(cur.id) && cur.id !== CORE_ROOM_ID) {
    targetParent = cur.id;
  } else if (cur && cur.parentAgentId && cur.parentAgentId !== CORE_ROOM_ID) {
    targetParent = cur.parentAgentId;
  }

  chatRooms.unshift({
    id: newId,
    title: '새 대화',
    messages: [],
    isNewSession: true,
    userCreatedEmpty: true,
    parentAgentId: targetParent,
    sessionId: null,
    updatedAt: now,
    createdAt: now
  });
  sortChatRooms();
  saveChatRoomsToStorage();
  focusChatInput();
  selectRoom(newId, options);
}

async function selectRoom(roomId, options = {}) {
  const { keepDrawerOpen = false, historyMode = 'push', suppressFocus = false } = (options || {});
  const prevRoomId = currentRoomId;
  if (prevRoomId !== roomId && typeof isChatSearchOpen === 'function' && isChatSearchOpen() && typeof closeChatSearch === 'function') {
    closeChatSearch({ skipHistoryBack: true });
  }
  closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  if (typeof closeSwipedRoom === 'function') closeSwipedRoom();
  const closedLightboxDuringNav = (typeof dismissImageLightboxForNavigation === 'function')
    ? dismissImageLightboxForNavigation()
    : false;
  if (typeof window !== 'undefined' && window._replyContext && window._replyContext.roomId && window._replyContext.roomId !== roomId) {
    if (typeof clearReplyContext === 'function') clearReplyContext();
  }
  if (currentView !== 'chat') switchView('chat', { skipHistoryBack: true });
  const dismissedOverlayCount = (typeof OverlayHistoryManager !== 'undefined')
    ? OverlayHistoryManager.dismissAllForNavigation()
    : 0;
  // 방금 띄운 빈 새 대화방에서 아무런 말도 하지 않고 다른 대화방으로 이동할 때 목록에서 제거
  cleanUnusedEmptyRooms(roomId);
  if (typeof resetLiveStreamBuffer === 'function') {
    resetLiveStreamBuffer();
  }
  currentRoomId = roomId;

  // [낙관적 UI] 열람한 대화방의 읽음(unread) 및 연결된 태스크 검토(reviewed) 즉시 해제
  if (typeof markRoomAndTasksReadOptimistic === 'function') {
    markRoomAndTasksReadOptimistic(roomId);
  } else {
    const targetRoom = getRoomById(roomId);
    if (targetRoom) targetRoom.unread = false;
  }
  if (typeof syncRoomHistory === 'function') {
    const hasStaleOverlayHistory = Boolean(closedLightboxDuringNav) || dismissedOverlayCount > 0 || Boolean(window.history && window.history.state && (window.history.state.imageLightbox || window.history.state.overlayId));
    const effectiveMode = (historyMode === 'push' && (prevRoomId === roomId || hasStaleOverlayHistory)) ? 'replace' : historyMode;
    syncRoomHistory(roomId, effectiveMode);
  }
  if (typeof updatePwaManifestForRoom === 'function') {
    updatePwaManifestForRoom(roomId);
  }
  if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp()) {
    try {
      if (typeof window.OshyunAndroid.setActiveRoom === 'function') {
        window.OshyunAndroid.setActiveRoom(roomId || '');
      }
    } catch (_) {}
  }
  saveChatRoomsToStorage();
  renderRoomList();
  updateSessionBar({ skipMasterUi: true });
  focusChatInput({ suppressFocus });

  syncMasterModeUi({ closeSidebar: true, loadData: true });

  // 이전 방의 메시지가 잔상으로 남지 않도록 현재 방 상태(빈 대화창 또는 기존 메시지)로 즉시 렌더링
  renderMessagesForCurrentRoom(true);
  updateSendButtonState();

  const room = getRoomById(roomId);
  if (!room || !room.userCreatedEmpty) {
    await loadChatHistoryFromServer(roomId, room ? room.sessionId : null);
  }
  if (currentRoomId !== roomId) return;

  const liveState = ensureRoomLiveState(roomId);
  if (liveState.isRunning) {
    setOrbState('thinking', liveState.feed || '생각하는 중…');
  } else if (!isVoiceRecording) {
    setOrbState('idle', '준비 완료');
  }
  if (!keepDrawerOpen) {
    closeRoomDrawer();
  }
  focusChatInput({ suppressFocus });
}

let openSwipedRoomItem = null;

function closeSwipedRoom() {
  if (openSwipedRoomItem) {
    openSwipedRoomItem.classList.remove('swiped-open');
    openSwipedRoomItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
    openSwipedRoomItem.style.transform = '';
    openSwipedRoomItem = null;
    return true;
  }
  return false;
}

function onRoomItemClick(event, roomId) {
  if (awaitingRoomLongPressRelease || Date.now() < suppressRoomClickUntil || suppressNextRoomClick) {
    suppressNextRoomClick = false;
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    return;
  }
  if (closeSwipedRoom()) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    return;
  }
  if (isRoomSelectionMode || (event && (event.metaKey || event.ctrlKey || event.shiftKey))) {
    toggleRoomSelection(roomId, event);
    return;
  }

  // 마스터 단일 창구 원칙:
  // - __core__ 만 직접 진입
  // - 전문가 에이전트 방은 프로필 설정 모달로 연결
  // - 하위 작업/채팅방 클릭 시 우측 스레드 패널로 열어 현재 맥락 유지 (직접 진입은 '원본 방 열기' 전용)
  const clickedRoom = getRoomById(roomId);
  if (roomId === CORE_ROOM_ID) {
    selectRoom(CORE_ROOM_ID);
    return;
  }
  const isExpertAgent = typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(roomId);
  if (isExpertAgent && typeof openExpertProfileModal === 'function') {
    openExpertProfileModal(event, roomId);
    return;
  }
  if (typeof openThreadPanel === 'function') {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    if (typeof closeRoomDrawer === 'function') closeRoomDrawer();
    openThreadPanel(null, roomId, (clickedRoom && clickedRoom.title) || '하위 작업');
    return;
  }

  selectRoom(roomId);
}

function openOriginalSubRoom(roomId) {
  if (!roomId) return;
  if (typeof closeThreadPanel === 'function') closeThreadPanel({ skipHistoryBack: true });
  if (typeof closeAgentConfigModal === 'function') closeAgentConfigModal({ skipHistoryBack: true });
  if (typeof closeModal === 'function') closeModal('modal-all-responses', { skipHistoryBack: true });
  if (typeof selectRoom === 'function') {
    selectRoom(roomId);
  }
}

function isMasterSubtaskRoom(r) {
  if (!r || !r.id || ORCHESTRATOR_ROOM_IDS.includes(r.id)) return false;
  return true; // 모든 대화방이 에이전트 계층 트리(일반대화/세컨브레인/봇개발/마스터/커스텀)에 일원화 렌더링됨
}

window._isSidebarTreeHovered = false;
window._deferredSidebarRenderTimer = null;

function _getSidebarPinIcons() {
  return {
    pinSvg: (typeof PIN_ICON_SVG !== 'undefined')
      ? PIN_ICON_SVG
      : '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><line x1="12" y1="17" x2="12" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/></svg>',
    unpinSvg: (typeof UNPIN_ICON_SVG !== 'undefined')
      ? UNPIN_ICON_SVG
      : '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><line x1="2" y1="2" x2="22" y2="22"/><line x1="12" y1="17" x2="12" y2="22"/><path d="M9 9v1.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V17h12"/><path d="M15 9.34V6h1a2 2 0 0 0 0-4H7.89"/></svg>',
  };
}

function renderMasterSubtaskTree(masterChildRooms) {
  const listEl = document.getElementById('sb-flat-room-list');
  if (!listEl) return;

  const agents = typeof getAllSidebarAgents === 'function' ? getAllSidebarAgents() : [];
  const agentMap = new Map(agents.map(a => [a.id, a]));
  const activeFilter = typeof getSidebarAgentFilter === 'function' ? getSidebarAgentFilter() : '__all__';

  const resolveOwnerId = (r) => (
    typeof resolveRoomOwnerAgentId === 'function'
      ? resolveRoomOwnerAgentId(r, agentMap)
      : CORE_ROOM_ID
  );

  const filteredRooms = (activeFilter === '__all__')
    ? masterChildRooms
    : masterChildRooms.filter(r => resolveOwnerId(r) === activeFilter);

  const isRoomRunning = (r) => Boolean(r && roomLiveStates[r.id] && roomLiveStates[r.id].isRunning);
  const isRoomUnread = (r) => {
    if (!r || r.id === currentRoomId) return false;
    const hasPendingTask = Array.isArray(latestMasterTasks) && latestMasterTasks.some(t => t && t.roomId === r.id && isPendingMasterTask(t));
    return Boolean(r.unread || hasPendingTask);
  };

  const isRecentLabel = (label) => label === '방금' || /^\d분 전$/.test(label);
  const { pinSvg, unpinSvg } = _getSidebarPinIcons();
  const checkSvg = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

  const renderRoomItemHtml = (r, opts = {}) => {
    const inRunningTray = Boolean(opts && opts.inRunningTray);
    const safeId = escapeHtml(r.id);
    const isRunning = isRoomRunning(r);
    const isUnread = isRoomUnread(r);
    const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
    const fullTime = (typeof formatMessageFullDateTime === 'function')
      ? formatMessageFullDateTime(r.updatedAt || r.createdAt)
      : '';
    const isPinned = Boolean(r && r.pinned);
    const cls = [
      'sb-tree-item',
      'is-flat-item',
      inRunningTray ? 'is-live-card' : '',
      r.id === currentRoomId ? 'active' : '',
      isRunning ? 'running' : '',
      isUnread ? 'unread' : '',
      isPinned ? 'is-pinned' : '',
      (typeof selectedRoomIds !== 'undefined' && selectedRoomIds.has(String(r.id))) ? 'selected' : '',
    ].filter(Boolean).join(' ');
    const wrapCls = 'room-item-wrap sb-tree-item-wrap';
    const owner = agentMap.get(resolveOwnerId(r));
    const showOwnerTag = (inRunningTray || activeFilter === '__all__') && owner && owner.id !== CORE_ROOM_ID;
    const ownerLabel = showOwnerTag ? (owner.shortName || owner.name || '') : '';
    const metaRow = ownerLabel
      ? `<div class="sb-tree-meta"><span class="sb-inline-agent-tag" style="color:${escapeHtml(owner.color || 'var(--text-2)')};">${escapeHtml(ownerLabel)}</span></div>`
      : '';
    const timeCls = isRecentLabel(relTime) ? 'sb-tree-time is-recent' : 'sb-tree-time';
    const timeTitle = fullTime ? `최근 활동: ${escapeHtml(fullTime)}` : '';
    const pinBtnLabel = isPinned ? '고정 해제' : '상단 고정';
    const runningStartMs = (isRunning && typeof getTaskStartMs === 'function')
      ? getTaskStartMs(r.id, r.updatedAt || r.createdAt)
      : 0;
    const runningElapsedHtml = (isRunning && runningStartMs > 0 && typeof formatTaskElapsed === 'function')
      ? `<span class="sb-running-elapsed" data-rt-timer-room="${safeId}" data-rt-start="${runningStartMs}">${escapeHtml(formatTaskElapsed(runningStartMs))}</span>`
      : (relTime ? `<span class="${timeCls}"${timeTitle ? ` title="${timeTitle}"` : ''}>${escapeHtml(relTime)}</span>` : '');

    return `
      <div class="${wrapCls}" data-room-id="${safeId}">
        <div class="room-swipe-actions">
          <button type="button" class="room-swipe-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="대화 삭제" aria-label="대화 삭제">
            ${ICONS.trash}
          </button>
        </div>
        <div class="${cls}" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')" title="${escapeHtml(r.title || '대화')}${fullTime ? ` (${escapeHtml(fullTime)})` : ''}">
          <span class="room-check" aria-hidden="true">${checkSvg}</span>
          <div class="sb-tree-main">
            <div class="sb-tree-row-top">
              ${isPinned ? `<button type="button" class="sb-pin-indicator is-pinned" onclick="togglePinRoom(event, '${safeId}')" title="고정됨 (클릭 시 해제)" aria-label="고정됨">${pinSvg}</button>` : ''}
              <span class="sb-tree-title">${escapeHtml(r.title || '대화')}</span>
              <span class="sb-tree-right">
                ${isRunning ? '<span class="rt-pulse-dot" role="status" aria-label="실행 중"></span>' : (isUnread ? '<span class="sb-tree-dot"></span>' : '')}
                ${runningElapsedHtml}
                <button type="button" class="sb-tree-pin-btn ${isPinned ? 'is-pinned' : ''}" onclick="togglePinRoom(event, '${safeId}')" title="${pinBtnLabel}" aria-label="${pinBtnLabel}">${isPinned ? unpinSvg : pinSvg}</button>
                <button type="button" class="sb-tree-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="삭제">✕</button>
              </span>
            </div>
            ${metaRow}
          </div>
        </div>
      </div>
    `;
  };

  // 고정(핀) 우선 + 최신 활동순 Flat 목록
  const getRoomTs = (r) => (
    typeof getRoomTimestamp === 'function'
      ? getRoomTimestamp(r)
      : (typeof parseTimestampMs === 'function' ? parseTimestampMs(r.updatedAt || r.createdAt) : Number(r.updatedAt || r.createdAt || 0))
  );
  const compareRooms = (a, b) => {
    const pinA = a && a.pinned ? 1 : 0;
    const pinB = b && b.pinned ? 1 : 0;
    if (pinA !== pinB) return pinB - pinA;
    return getRoomTs(b) - getRoomTs(a);
  };

  const runningRooms = Array.isArray(masterChildRooms)
    ? masterChildRooms.filter(isRoomRunning).sort(compareRooms)
    : [];
  const activeBurnJob = (typeof getActiveBurnJob === 'function') ? getActiveBurnJob() : null;
  const totalRunningCount = runningRooms.length + (activeBurnJob ? 1 : 0);
  const peekEl = document.getElementById('sb-running-peek-list');

  // 실행 중 트레이가 DOM에 있으면 실행 중인 대화는 최상단 '실행 중' 영역에 즉시 노출하고 최근 목록과 중복 제거
  const listSourceRooms = peekEl
    ? filteredRooms.filter(r => !isRoomRunning(r))
    : filteredRooms;

  const burnItemHtml = activeBurnJob ? (() => {
    const bTitle = escapeHtml(activeBurnJob.title || '토큰 버닝 자율 개선');
    const bStartMs = Number(activeBurnJob.startedAt || 0);
    const bElapsedHtml = (bStartMs > 0 && typeof formatTaskElapsed === 'function')
      ? `<span class="sb-running-elapsed" data-rt-timer-room="__burn__" data-rt-start="${bStartMs}">${escapeHtml(formatTaskElapsed(bStartMs))}</span>`
      : '';
    const bSub = activeBurnJob.sessionId ? escapeHtml(activeBurnJob.sessionId) : '백그라운드 실행 중';
    return `
      <div class="room-item-wrap" data-burn-job-id="${escapeHtml(activeBurnJob.id || 'burn')}">
        <div class="room-item sb-tree-row in-running-tray" onclick="if (typeof closeRoomDrawer === 'function') closeRoomDrawer({ skipHistoryBack: true }); if (typeof switchView === 'function') switchView('automation');" title="${bTitle} (${bSub})">
          <div class="sb-tree-main">
            <div class="sb-tree-row-top">
              <span class="sb-tree-title">${bTitle}</span>
              <span class="sb-tree-right">
                <span class="rt-pulse-dot" role="status" aria-label="실행 중"></span>
                ${bElapsedHtml}
              </span>
            </div>
            <div class="sb-tree-meta"><span class="sb-inline-agent-tag" style="color:var(--accent-text);">토큰 버닝</span></div>
          </div>
        </div>
      </div>
    `;
  })() : '';

  if (peekEl) {
    if (totalRunningCount > 0) {
      peekEl.innerHTML = `
        <div class="sb-running-header">
          <span class="sb-running-title"><span class="sb-live-pulse-dot" aria-hidden="true"></span>실행 중</span>
          <span class="sb-running-count">${totalRunningCount}</span>
        </div>
        <div class="sb-running-items">
          ${runningRooms.map(r => renderRoomItemHtml(r, { inRunningTray: true })).join('')}
          ${burnItemHtml}
        </div>
      `;
      peekEl.style.display = 'flex';
    } else {
      peekEl.innerHTML = '';
      peekEl.style.display = 'none';
    }
  }

  const visibleRooms = [...listSourceRooms].sort(compareRooms).slice(0, 80);
  if (typeof applySidebarAuxHistoryUi === 'function') {
    applySidebarAuxHistoryUi(totalRunningCount, listSourceRooms.length);
  }

  if (visibleRooms.length === 0) {
    const hasRunningInScope = Boolean(
      peekEl && totalRunningCount > 0 &&
      (activeFilter === '__all__' || runningRooms.some(r => resolveOwnerId(r) === activeFilter))
    );
    listEl.innerHTML = hasRunningInScope
      ? '<div class="sb-empty sb-empty-subtle">다른 최근 대화가 없습니다.</div>'
      : '<div class="sb-empty">대화가 없습니다.</div>';
    return;
  }

  const hasAnyPinned = visibleRooms.some(r => Boolean(r && r.pinned));
  const sortLabel = hasAnyPinned ? '고정 우선 · 최신 활동순' : '최신 활동순';
  const sortHeaderHtml = `
    <div class="sb-sort-meta-bar" aria-label="정렬 기준">
      <span class="sb-sort-meta-label">↓ ${sortLabel}</span>
      <span class="sb-sort-meta-count">${visibleRooms.length}건</span>
    </div>
  `;

  listEl.innerHTML = sortHeaderHtml + visibleRooms.map(r => renderRoomItemHtml(r)).join('');
}

function renderRoomList() {
  updateCoreAgentSlotUi();
  const uniqueRooms = getFilteredUniqueRooms();
  const activeRooms = uniqueRooms.filter(r => !r.isArchived);
  const archivedRooms = uniqueRooms.filter(r => Boolean(r.isArchived));

  const masterChildRooms = activeRooms.filter(isMasterSubtaskRoom);
  renderMasterSubtaskTree(masterChildRooms);

  const isSearching = Boolean(roomSearchQuery.trim());
  const pinnedWrapEl = document.getElementById('sb-pinned-agent-wrap');
  const auxToggleEl = document.getElementById('sb-aux-history-toggle');
  const auxBodyEl = document.getElementById('sb-aux-history-body');
  const peekEl = document.getElementById('sb-running-peek-list');
  if (pinnedWrapEl) pinnedWrapEl.style.display = isSearching ? 'none' : 'flex';
  if (auxToggleEl) auxToggleEl.style.display = isSearching ? 'none' : 'flex';
  if (auxBodyEl) auxBodyEl.style.display = isSearching ? 'none' : '';
  if (peekEl && isSearching) peekEl.style.display = 'none';

  const listPc = document.getElementById('room-list-pc');
  if (listPc) {
    // 검색어가 있을 때만 통합 검색 결과 리스트로 보여주고, 평소에는 세그먼트 플랫 리스트로 일원화
    if (isSearching) {
      if (activeRooms.length === 0) {
        listPc.innerHTML = `<div class="sb-empty">검색 결과가 없습니다.</div>`;
      } else {
        const html = [
          '<div class="sb-general-header">' +
            '<div class="sb-general-header-left"><span>검색 결과</span></div>' +
          '</div>'
        ];
        const { pinSvg, unpinSvg } = _getSidebarPinIcons();
        for (const r of activeRooms) {
          const safeId = escapeHtml(r.id);
          const isPinned = Boolean(r && r.pinned);
          const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
          html.push(`
            <div class="room-item-wrap" data-room-id="${safeId}">
              <div class="room-item ${r.id === currentRoomId ? 'active' : ''} ${isPinned ? 'is-pinned' : ''}" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')">
                <div class="room-body">
                  <div class="room-row-top">
                    ${isPinned ? `<button type="button" class="sb-pin-indicator is-pinned" onclick="togglePinRoom(event, '${safeId}')" title="고정됨 (클릭 시 해제)" aria-label="고정됨">${pinSvg}</button>` : ''}
                    <span class="room-title">${escapeHtml(r.title || '대화')}</span>
                    ${relTime ? `<span class="room-time">${escapeHtml(relTime)}</span>` : ''}
                    <button type="button" class="sb-tree-pin-btn ${isPinned ? 'is-pinned' : ''}" onclick="togglePinRoom(event, '${safeId}')" title="${isPinned ? '고정 해제' : '상단 고정'}" aria-label="${isPinned ? '고정 해제' : '상단 고정'}">${isPinned ? unpinSvg : pinSvg}</button>
                  </div>
                  ${r._searchSnippet ? `<div class="room-search-snippet">${escapeHtml(r._searchSnippet)}</div>` : ''}
                </div>
              </div>
            </div>
          `);
        }
        listPc.innerHTML = html.join('');
      }
      listPc.style.display = 'block';
    } else {
      listPc.innerHTML = '';
      listPc.style.display = 'none';
    }
  }

  // 보관된 대화 아코디언 렌더링
  const secArchived = document.getElementById('sb-archived-section');
  const listArchived = document.getElementById('sb-archived-list');
  const countArchived = document.getElementById('sb-archived-count');
  if (secArchived && listArchived && countArchived) {
    if (archivedRooms.length === 0) {
      secArchived.style.display = 'none';
    } else {
      secArchived.style.display = 'block';
      countArchived.innerText = String(archivedRooms.length);
      listArchived.innerHTML = archivedRooms.map(r => {
        const safeId = escapeHtml(r.id);
        const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
        return `
          <div class="room-item-wrap" data-room-id="${safeId}">
            <div class="room-swipe-actions">
              <button type="button" class="room-swipe-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="대화 삭제" aria-label="대화 삭제">
                ${ICONS.trash}
              </button>
            </div>
            <div class="room-item ${r.id === currentRoomId ? 'active' : ''}" style="padding:6px 10px;min-height:38px;" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')">
              <div class="room-body">
                <div class="room-row-top">
                  <span class="room-title" style="font-size:12.5px;color:var(--text);font-weight:500;">${escapeHtml(r.title || '보관된 대화')}</span>
                  ${relTime ? `<span class="room-time" style="font-size:10.5px;">${escapeHtml(relTime)}</span>` : ''}
                </div>
              </div>
              <div class="room-actions-inline" style="display:inline-flex;gap:4px;">
                <button type="button" class="room-del" onclick="event.stopPropagation();toggleArchiveRoom('${safeId}', false)" title="보관 해제" aria-label="보관 해제">
                  <svg class="i" viewBox="0 0 24 24" style="width:13px;height:13px;"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>
                </button>
                <button type="button" class="room-del" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="삭제" aria-label="삭제">
                  ${ICONS.trash}
                </button>
              </div>
            </div>
          </div>
        `;
      }).join('');
      if (typeof updateArchivedSectionDom === 'function') {
        updateArchivedSectionDom();
      }
    }
  }

  if (isRoomSelectionMode) updateRoomSelectionUi();
  updateTopbarTitle();
}

function bindRoomLongPressEvents() {
  const sidebarEl = document.getElementById('room-sidebar') || document.getElementById('room-list-pc');
  if (!sidebarEl || sidebarEl._gesturesBound) return;
  const lpApi = window.OshyunLongPress;
  if (!lpApi) return;
  sidebarEl._gesturesBound = true;
  let startX = 0;
  let startY = 0;
  let targetItem = null;
  let isSwiping = false;
  let swipeDirectionDecided = false;
  let isDraggingMouse = false;

  const resetSwipeState = () => {
    if (targetItem) {
      targetItem.classList.remove('pressing', 'swiping');
      if (!targetItem.classList.contains('swiped-open')) {
        targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
      }
      targetItem.style.transform = '';
    }
    targetItem = null;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = false;
  };

  const ABORT_CANCEL_REASONS = new Set(['scroll', 'multitouch', 'blur', 'visibility', 'pagehide', 'pointercancel', 'touchcancel']);
  const pressCtrl = lpApi.createController({
    holdMs: lpApi.DEFAULTS.LONG_PRESS_MS,
    visualDelayMs: lpApi.DEFAULTS.VISUAL_DELAY_MS,
    moveTolerance: lpApi.DEFAULTS.MOVE_TOLERANCE_PX,
    haptic: true,
    hapticMs: 12,
    clearSelection: true,
    onVisualStart: (ctx) => {
      if (ctx && ctx.target && !isSwiping) ctx.target.classList.add('pressing');
    },
    onVisualEnd: (ctx) => {
      if (ctx && ctx.target && !isSwiping) ctx.target.classList.remove('pressing');
    },
    onLongPress: (ctx) => {
      const roomId = ctx && ctx.data && ctx.data.roomId;
      if (!roomId || isSwiping) return;
      awaitingRoomLongPressRelease = true;
      lastRoomLongPressTime = Date.now();
      suppressRoomClickUntil = Date.now() + 2000;
      suppressNextRoomClick = true;
      enterRoomSelectionMode(roomId);
      targetItem = null;
    },
    onCancel: (_ctx, reason) => {
      if (ABORT_CANCEL_REASONS.has(reason) && !isSwiping) resetSwipeState();
    },
  });

  const clearTimers = () => {
    pressCtrl.cancel('manual');
    if (targetItem && !isSwiping) {
      targetItem.classList.remove('pressing');
    }
  };

  const resetClickSuppression = () => {
    awaitingRoomLongPressRelease = false;
    suppressRoomClickUntil = 0;
    suppressNextRoomClick = false;
    pressCtrl.resetSuppression();
  };

  const finishLongPressRelease = () => {
    pressCtrl.finish();
    if (awaitingRoomLongPressRelease) {
      awaitingRoomLongPressRelease = false;
      suppressRoomClickUntil = Date.now() + 600;
    }
  };

  const asRoomElement = (target) => {
    if (!target) return null;
    if (target.nodeType === 1) return target;
    return target.parentElement || null;
  };

  const isIgnoredRoomTarget = (target) => {
    const el = asRoomElement(target);
    return (
      !el || !el.closest ||
      Boolean(el.closest('.room-actions-inline, .room-check, .room-swipe-del-btn, .sb-tree-del-btn, .sb-pin-indicator, .sb-tree-pin-btn'))
    );
  };

  const startGesture = (itemEl, clientX, clientY, isMouse = false) => {
    clearTimers();
    const roomId = itemEl.getAttribute('data-room-id');
    if (!roomId) return;

    // 다른 아이템이 열려있다면 닫기
    if (openSwipedRoomItem && openSwipedRoomItem !== itemEl) {
      closeSwipedRoom();
      suppressNextRoomClick = true;
      setTimeout(() => { suppressNextRoomClick = false; }, 250);
    }

    targetItem = itemEl;
    startX = clientX;
    startY = clientY;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = isMouse;

    if (!isRoomSelectionMode) {
      pressCtrl.start({
        clientX,
        clientY,
        fromMouse: isMouse,
        target: itemEl,
        data: { roomId },
      });
    }
  };

  const moveGesture = (clientX, clientY) => {
    if (!targetItem) return;
    const dx = clientX - startX;
    const dy = clientY - startY;

    if (isRoomSelectionMode) {
      pressCtrl.move(clientX, clientY);
      return;
    }

    const tol = lpApi.DEFAULTS.MOVE_TOLERANCE_PX;
    if (!swipeDirectionDecided) {
      if (Math.abs(dy) >= tol && Math.abs(dy) >= Math.abs(dx)) {
        swipeDirectionDecided = true;
        clearTimers();
        resetSwipeState();
        return;
      }
      if (Math.abs(dx) >= tol && Math.abs(dx) > Math.abs(dy)) {
        swipeDirectionDecided = true;
        isSwiping = true;
        clearTimers();
        targetItem.classList.remove('pressing');
        targetItem.classList.add('swiping');
        targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
      } else {
        pressCtrl.move(clientX, clientY);
      }
    }

    if (isSwiping && targetItem) {
      const isAlreadyOpen = targetItem.classList.contains('swiped-open');
      let currentOffset = isAlreadyOpen ? -72 + dx : dx;
      if (currentOffset > 0) currentOffset = Math.min(10, currentOffset * 0.2);
      if (currentOffset < -72) currentOffset = -72 + (currentOffset + 72) * 0.25;
      targetItem.style.transform = `translateX(${currentOffset}px)`;
    }
  };

  const endGesture = (clientX) => {
    pressCtrl.cancel('end');
    if (targetItem) {
      targetItem.classList.remove('pressing');
      if (isSwiping) {
        targetItem.classList.remove('swiping');
        const dx = clientX - startX;
        const isAlreadyOpen = targetItem.classList.contains('swiped-open');

        if (isAlreadyOpen) {
          if (dx > 20) {
            targetItem.classList.remove('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
            targetItem.style.transform = '';
            if (openSwipedRoomItem === targetItem) openSwipedRoomItem = null;
          } else {
            targetItem.classList.add('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
            targetItem.style.transform = '';
            openSwipedRoomItem = targetItem;
          }
        } else {
          if (dx < -32) {
            targetItem.classList.add('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
            targetItem.style.transform = '';
            openSwipedRoomItem = targetItem;
          } else {
            targetItem.classList.remove('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
            targetItem.style.transform = '';
          }
        }
        suppressNextRoomClick = true;
        suppressRoomClickUntil = Date.now() + 350;
        setTimeout(() => { suppressNextRoomClick = false; }, 350);
      }
    }
    finishLongPressRelease();
    targetItem = null;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = false;
  };

  const abortGesture = () => {
    clearTimers();
    resetSwipeState();
    finishLongPressRelease();
  };

  sidebarEl.addEventListener('touchstart', (e) => {
    pressCtrl.markTouch();
    if (!e.touches || e.touches.length !== 1) {
      abortGesture();
      return;
    }
    resetClickSuppression();
    const targetEl = asRoomElement(e.target);
    if (!targetEl || isIgnoredRoomTarget(targetEl)) return;
    const item = targetEl.closest('.room-item, .sb-tree-item');
    if (!item) return;

    if (isEditableElement(document.activeElement)) {
      try { document.activeElement.blur(); } catch (_) {}
    }
    startGesture(item, e.touches[0].clientX, e.touches[0].clientY, false);
  }, { passive: true });

  sidebarEl.addEventListener('touchmove', (e) => {
    if (!e.touches || e.touches.length !== 1) {
      abortGesture();
      return;
    }
    moveGesture(e.touches[0].clientX, e.touches[0].clientY);
  }, { passive: true });

  sidebarEl.addEventListener('touchend', (e) => {
    pressCtrl.markTouch();
    const clientX = (e.changedTouches && e.changedTouches[0]) ? e.changedTouches[0].clientX : startX;
    endGesture(clientX);
  }, { passive: true });

  sidebarEl.addEventListener('touchcancel', () => {
    pressCtrl.markTouch();
    abortGesture();
  }, { passive: true });

  sidebarEl.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || pressCtrl.isRecentTouch()) return;
    resetClickSuppression();
    const targetEl = asRoomElement(e.target);
    if (!targetEl || isIgnoredRoomTarget(targetEl)) return;
    const item = targetEl.closest('.room-item, .sb-tree-item');
    if (!item) return;
    startGesture(item, e.clientX, e.clientY, true);
  });

  window.addEventListener('mousemove', (e) => {
    if (!isDraggingMouse) return;
    moveGesture(e.clientX, e.clientY);
  });

  window.addEventListener('mouseup', (e) => {
    if (!isDraggingMouse) return;
    endGesture(e.clientX);
  });

  sidebarEl.addEventListener('scroll', () => {
    if (pressCtrl.isPending() || (targetItem && !isSwiping)) {
      abortGesture();
    }
  }, { passive: true, capture: true });

  sidebarEl.addEventListener('contextmenu', (e) => {
    const targetEl = asRoomElement(e.target);
    const item = targetEl && targetEl.closest ? targetEl.closest('.room-item, .sb-tree-item') : null;
    if (!item) return;
    e.preventDefault();
    clearTimers();
    if (
      awaitingRoomLongPressRelease ||
      Date.now() < suppressRoomClickUntil ||
      pressCtrl.shouldSuppressContextMenu() ||
      (Date.now() - lastRoomLongPressTime < 1200) ||
      pressCtrl.isRecentTouch(1000)
    ) {
      return;
    }
    const roomId = item.getAttribute('data-room-id');
    if (!roomId) return;
    if (!isRoomSelectionMode) enterRoomSelectionMode(roomId);
    else toggleRoomSelection(roomId);
  });

  if (!window._roomSwipeDocListenerBound) {
    window._roomSwipeDocListenerBound = true;
    document.addEventListener('click', (e) => {
      const targetEl = asRoomElement(e.target);
      if (openSwipedRoomItem && (!targetEl || !targetEl.closest || !targetEl.closest('.room-item-wrap'))) {
        closeSwipedRoom();
      }
    }, true);
  }
}

