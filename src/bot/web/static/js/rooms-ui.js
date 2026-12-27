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

const TOPIC_COLLAPSE_STORAGE_KEY = 'oshyun_sidebar_collapsed_topics';

function _loadTopicContainerCollapsedMap() {
  try {
    const raw = localStorage.getItem(TOPIC_COLLAPSE_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
  } catch {
    return {};
  }
}

function _saveTopicContainerCollapsedMap() {
  try {
    localStorage.setItem(TOPIC_COLLAPSE_STORAGE_KEY, JSON.stringify(window._topicContainerCollapsedMap || {}));
  } catch {
    // ignore storage errors
  }
}

window._topicContainerCollapsedMap = window._topicContainerCollapsedMap || _loadTopicContainerCollapsedMap();
window._isSidebarTreeHovered = false;
window._deferredSidebarRenderTimer = null;

function scheduleSidebarRenderForContainer() {
  if (window._isSidebarTreeHovered) {
    if (window._deferredSidebarRenderTimer) clearTimeout(window._deferredSidebarRenderTimer);
    window._deferredSidebarRenderTimer = setTimeout(() => {
      window._deferredSidebarRenderTimer = null;
      if (typeof renderRoomList === 'function') renderRoomList();
    }, 1200);
    return;
  }
  if (typeof renderRoomList === 'function') renderRoomList();
}

if (typeof document !== 'undefined') {
  document.addEventListener('DOMContentLoaded', () => {
    const sb = document.querySelector('.sidebar-rooms, #room-list, .sb-scroll-area');
    if (sb) {
      sb.addEventListener('mouseenter', () => { window._isSidebarTreeHovered = true; });
      sb.addEventListener('mouseleave', () => {
        window._isSidebarTreeHovered = false;
        if (window._deferredSidebarRenderTimer) {
          clearTimeout(window._deferredSidebarRenderTimer);
          window._deferredSidebarRenderTimer = null;
          if (typeof renderRoomList === 'function') renderRoomList();
        }
      });
    }
  });
}

function toggleTopicContainerCollapsed(containerKey, defaultCollapsed = true) {
  if (!containerKey) return;
  const hasExplicit = Object.prototype.hasOwnProperty.call(window._topicContainerCollapsedMap, containerKey);
  const currentlyCollapsed = hasExplicit ? Boolean(window._topicContainerCollapsedMap[containerKey]) : Boolean(defaultCollapsed);
  window._topicContainerCollapsedMap[containerKey] = !currentlyCollapsed;
  _saveTopicContainerCollapsedMap();
  renderRoomList();
}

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

  if (!filteredRooms || filteredRooms.length === 0) {
    listEl.innerHTML = `<div class="sb-empty">대화가 없습니다.</div>`;
    return;
  }

  const isRoomRunning = (r) => Boolean(r && roomLiveStates[r.id] && roomLiveStates[r.id].isRunning);
  const isRoomUnread = (r) => {
    if (!r || r.id === currentRoomId) return false;
    const hasPendingTask = Array.isArray(latestMasterTasks) && latestMasterTasks.some(t => t && t.roomId === r.id && isPendingMasterTask(t));
    return Boolean(r.unread || hasPendingTask);
  };

  const justMerged = (typeof window !== 'undefined' && window._justMergedSidebarRoom && (Date.now() - window._justMergedSidebarRoom.at) < 1500)
    ? window._justMergedSidebarRoom
    : null;

  const isRecentLabel = (label) => label === '방금' || /^\d분 전$/.test(label);
  const chevronSvg = '<svg class="sb-topic-chev-svg" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 3.5 10.5 8 6 12.5"/></svg>';
  const folderSvg = '<svg class="sb-topic-folder-svg" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.6l1.3 1.5H12.5A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5z"/></svg>';
  const { pinSvg, unpinSvg } = _getSidebarPinIcons();

  const renderRoomItemHtml = (r, inlineTopicTitle = '', isChildItem = false) => {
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
      isChildItem ? 'is-child-item' : 'is-flat-item',
      r.id === currentRoomId ? 'active' : '',
      isRunning ? 'running' : '',
      isUnread ? 'unread' : '',
      isPinned ? 'is-pinned' : '',
      (typeof selectedRoomIds !== 'undefined' && selectedRoomIds.has(String(r.id))) ? 'selected' : '',
    ].filter(Boolean).join(' ');
    const isMergingRoom = Boolean(justMerged && justMerged.roomId === r.id);
    const wrapCls = ['room-item-wrap', 'sb-tree-item-wrap', isMergingRoom ? 'is-merging-room' : ''].filter(Boolean).join(' ');
    const owner = agentMap.get(resolveOwnerId(r));
    const showOwnerTag = activeFilter === '__all__' && owner && owner.id !== CORE_ROOM_ID;
    const ownerLabel = showOwnerTag ? (owner.shortName || owner.name || '') : '';
    const topicBadge = inlineTopicTitle
      ? `<span class="sb-inline-topic-tag" title="${escapeHtml(inlineTopicTitle)}">${escapeHtml(inlineTopicTitle)}</span>`
      : '';
    const agentBadge = ownerLabel
      ? `<span class="sb-inline-agent-tag" style="color:${escapeHtml(owner.color || 'var(--text-2)')};">${escapeHtml(ownerLabel)}</span>`
      : '';
    const metaRow = (topicBadge || agentBadge)
      ? `<div class="sb-tree-meta">${topicBadge}${agentBadge}</div>`
      : '';
    const timeCls = isRecentLabel(relTime) ? 'sb-tree-time is-recent' : 'sb-tree-time';
    const timeTitle = fullTime ? `최근 활동: ${escapeHtml(fullTime)}` : '';
    const pinBtnLabel = isPinned ? '고정 해제' : '상단 고정';

    return `
      <div class="${wrapCls}" data-room-id="${safeId}">
        <div class="room-swipe-actions">
          <button type="button" class="room-swipe-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="대화 삭제" aria-label="대화 삭제">
            ${ICONS.trash}
          </button>
        </div>
        <div class="${cls}" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')" title="${escapeHtml(r.title || '대화')}${fullTime ? ` (${escapeHtml(fullTime)})` : ''}">
          <div class="sb-tree-main">
            <div class="sb-tree-row-top">
              ${isPinned ? `<button type="button" class="sb-pin-indicator is-pinned" onclick="togglePinRoom(event, '${safeId}')" title="고정됨 (클릭 시 해제)" aria-label="고정됨">${pinSvg}</button>` : ''}
              <span class="sb-tree-title">${escapeHtml(r.title || '대화')}</span>
              <span class="sb-tree-right">
                ${isRunning ? '<span class="run-spinner" role="status" aria-label="실행 중"></span>' : (isUnread ? '<span class="sb-tree-dot"></span>' : '')}
                ${relTime ? `<span class="${timeCls}"${timeTitle ? ` title="${timeTitle}"` : ''}>${escapeHtml(relTime)}</span>` : ''}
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

  // 미분류/단일건은 플랫, 2건 이상 AI 주제 컨테이너는 아코디언 카드로 구성 후 단일 최신 활동 시각(고정 우선) 기준으로 통합 정렬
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

  const visibleRooms = filteredRooms.slice(0, 80);
  const containerBlocks = new Map();
  const rawBlocks = [];

  for (const r of visibleRooms) {
    const cid = r && r.containerId ? String(r.containerId).trim() : '';
    const ctitle = r && r.containerTitle ? String(r.containerTitle).trim() : '';
    const ts = getRoomTs(r);
    const isPinned = Boolean(r && r.pinned);
    if (cid && ctitle) {
      if (!containerBlocks.has(cid)) {
        const blk = { type: 'container', containerId: cid, containerTitle: ctitle, rooms: [], latestTs: ts, hasPinned: isPinned };
        containerBlocks.set(cid, blk);
        rawBlocks.push(blk);
      }
      const blk = containerBlocks.get(cid);
      blk.rooms.push(r);
      if (ts > blk.latestTs) blk.latestTs = ts;
      if (isPinned) blk.hasPinned = true;
    } else {
      rawBlocks.push({ type: 'room', room: r, latestTs: ts, hasPinned: isPinned });
    }
  }

  const unifiedBlocks = [];
  for (const blk of rawBlocks) {
    if (blk.type === 'room') {
      unifiedBlocks.push({ type: 'flat', room: blk.room, inlineTopicTitle: '', sortKey: blk.latestTs, hasPinned: blk.hasPinned });
    } else if (blk.rooms.length === 1) {
      unifiedBlocks.push({ type: 'flat', room: blk.rooms[0], inlineTopicTitle: blk.containerTitle, sortKey: blk.latestTs, hasPinned: blk.hasPinned });
    } else {
      blk.rooms.sort(compareRooms);
      unifiedBlocks.push({ ...blk, sortKey: blk.latestTs });
    }
  }

  unifiedBlocks.sort((a, b) => {
    const pinA = a.hasPinned ? 1 : 0;
    const pinB = b.hasPinned ? 1 : 0;
    if (pinA !== pinB) return pinB - pinA;
    return b.sortKey - a.sortKey;
  });

  const hasAnyPinned = unifiedBlocks.some(b => b.hasPinned);
  const sortLabel = hasAnyPinned ? '고정 우선 · 최신 활동순' : '최신 활동순';
  const sortHeaderHtml = `
    <div class="sb-sort-meta-bar" aria-label="정렬 기준">
      <span class="sb-sort-meta-label">↓ ${sortLabel}</span>
      <span class="sb-sort-meta-count">${visibleRooms.length}건</span>
    </div>
  `;

  let containerIdx = 0;
  const bodyHtml = unifiedBlocks.map((blk) => {
    if (blk.type === 'flat') {
      return renderRoomItemHtml(blk.room, blk.inlineTopicTitle, false);
    }
    const idx = containerIdx++;
    const cKey = `flat__${activeFilter}__${blk.containerId}`;
    const legacyKeyMatch = Object.keys(window._topicContainerCollapsedMap).find(k => k.endsWith(`__${blk.containerId}`));
    const defaultCollapsed = idx >= 3; // 최신 3개 컨테이너 기본 펼침, 나머지는 기본 접힘
    let isCollapsed = defaultCollapsed;
    if (Object.prototype.hasOwnProperty.call(window._topicContainerCollapsedMap, cKey)) {
      isCollapsed = Boolean(window._topicContainerCollapsedMap[cKey]);
    } else if (legacyKeyMatch) {
      isCollapsed = Boolean(window._topicContainerCollapsedMap[legacyKeyMatch]);
    }

    const safeKey = escapeHtml(cKey);
    const safeCid = escapeHtml(blk.containerId);
    const hasRunning = blk.rooms.some(isRoomRunning);
    const unreadCount = blk.rooms.filter(isRoomUnread).length;
    const latestRelTime = formatRelativeTime(blk.latestTs);
    const latestFullTime = (typeof formatMessageFullDateTime === 'function')
      ? formatMessageFullDateTime(blk.latestTs)
      : '';
    const isMergingCtr = Boolean(justMerged && justMerged.containerId === blk.containerId);
    const topicTimeCls = isRecentLabel(latestRelTime) ? 'sb-topic-time is-recent' : 'sb-topic-time';
    const stateLabel = isCollapsed ? '접힘' : '펼침';
    const summaryText = `${blk.rooms.length}건 · ${stateLabel}`;

    return `
      <div class="sb-topic-container ${isCollapsed ? 'is-collapsed' : 'is-expanded'} ${hasRunning ? 'has-running' : ''} ${blk.hasPinned ? 'has-pinned' : ''} ${isMergingCtr ? 'is-merging-container' : ''}" data-container-id="${safeCid}">
        <div class="sb-topic-header" onclick="toggleTopicContainerCollapsed('${safeKey}', ${defaultCollapsed})" title="${escapeHtml(blk.containerTitle)} (${blk.rooms.length}건${latestFullTime ? `, 최근 ${escapeHtml(latestFullTime)}` : ''})" role="button" aria-expanded="${!isCollapsed}">
          <span class="sb-topic-chev" aria-hidden="true">${chevronSvg}</span>
          <span class="sb-topic-icon" aria-hidden="true">${folderSvg}</span>
          <div class="sb-topic-header-main">
            <div class="sb-topic-row-top">
              ${blk.hasPinned ? `<button type="button" class="sb-pin-indicator is-pinned" onclick="togglePinContainer(event, '${safeCid}')" title="고정된 대화 포함 (클릭 시 해제)" aria-label="고정된 대화 포함">${pinSvg}</button>` : ''}
              <span class="sb-topic-title">${escapeHtml(blk.containerTitle)}</span>
            </div>
            <div class="sb-topic-meta">
              <span class="sb-topic-count">${summaryText}</span>
              ${hasRunning ? '<span class="sb-topic-state-running">실행 중</span>' : ''}
            </div>
          </div>
          <span class="sb-topic-right">
            ${hasRunning ? '<span class="sb-topic-running-dot" title="실행 중"></span>' : ''}
            ${unreadCount > 0 ? `<span class="sb-topic-unread-badge">${unreadCount}</span>` : ''}
            ${latestRelTime ? `<span class="${topicTimeCls}"${latestFullTime ? ` title="최근 활동: ${escapeHtml(latestFullTime)}"` : ''}>${escapeHtml(latestRelTime)}</span>` : ''}
            <button type="button" class="sb-topic-pin-btn ${blk.hasPinned ? 'is-pinned' : ''}" onclick="togglePinContainer(event, '${safeCid}')" title="${blk.hasPinned ? '컨테이너 고정 해제' : '컨테이너 상단 고정'}" aria-label="${blk.hasPinned ? '컨테이너 고정 해제' : '컨테이너 상단 고정'}">${blk.hasPinned ? unpinSvg : pinSvg}</button>
          </span>
        </div>
        <div class="sb-topic-items" style="${isCollapsed ? 'display:none;' : ''}">
          ${blk.rooms.map(r => renderRoomItemHtml(r, '', true)).join('')}
        </div>
      </div>
    `;
  }).join('');

  listEl.innerHTML = sortHeaderHtml + bodyHtml;

  const runningRooms = Array.isArray(masterChildRooms) ? masterChildRooms.filter(isRoomRunning) : [];
  const totalCount = Array.isArray(masterChildRooms) ? masterChildRooms.length : 0;
  if (typeof applySidebarAuxHistoryUi === 'function') {
    applySidebarAuxHistoryUi(runningRooms.length, totalCount);
  }
  const peekEl = document.getElementById('sb-running-peek-list');
  if (peekEl) {
    const auxOpen = typeof isSidebarAuxHistoryOpen === 'function' ? isSidebarAuxHistoryOpen() : false;
    if (!auxOpen && runningRooms.length > 0) {
      peekEl.innerHTML = runningRooms.slice(0, 5).map(r => renderRoomItemHtml(r, '')).join('');
      peekEl.style.display = 'flex';
    } else {
      peekEl.innerHTML = '';
      peekEl.style.display = 'none';
    }
  }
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
  const profileHubEl = document.getElementById('btn-sidebar-expert-profiles');
  const auxToggleEl = document.getElementById('sb-aux-history-toggle');
  const auxBodyEl = document.getElementById('sb-aux-history-body');
  const peekEl = document.getElementById('sb-running-peek-list');
  if (pinnedWrapEl) pinnedWrapEl.style.display = isSearching ? 'none' : 'flex';
  if (profileHubEl) profileHubEl.style.display = isSearching ? 'none' : 'flex';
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

  const isIgnoredRoomTarget = (target) => (
    !target || !target.closest ||
    Boolean(target.closest('.room-actions-inline, .room-check, .room-swipe-del-btn, .sb-tree-del-btn, .sb-pin-indicator, .sb-tree-pin-btn, .sb-topic-pin-btn'))
  );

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
    if (isIgnoredRoomTarget(e.target)) return;
    const item = e.target.closest('.room-item, .sb-tree-item');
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
    if (isIgnoredRoomTarget(e.target)) return;
    const item = e.target.closest('.room-item, .sb-tree-item');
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
    const item = e.target.closest('.room-item, .sb-tree-item');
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
      if (openSwipedRoomItem && !e.target.closest('.room-item-wrap')) {
        closeSwipedRoom();
      }
    }, true);
  }
}

