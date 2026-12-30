// ─── 스마트 스크롤 락 (Smart Scroll Lock) 상태 관리 ───
let isAutoScrollPinned = true;       // 바닥 고정(스트리밍 중 자동 스크롤) 활성 여부
let isProgrammaticScroll = false;     // 코드에 의한 스크롤 이벤트 플래그
let _lastScrollTop = 0;              // 스크롤 방향(위/아래) 감지용 직전 위치
let _scrollRetryTimeout = null;       // 폰트/이미지 렌더링 지연 보정용 타이머
let _programmaticJumpUntil = 0;       // smooth 점프 진행 중 재고정(auto-attach) 방지 만료 시각
let _programmaticJumpTimer = null;    // smooth 점프 가드 해제 타이머

// 스크롤 임계값 상수
const SCROLL_DETACH_THRESHOLD = 80;   // 바닥에서 80px 이상 벗어나면 auto-scroll 해제 (자유 탐색 모드)
const SCROLL_REATTACH_THRESHOLD = 35; // 바닥 35px 이내로 스크롤하면 auto-scroll 재활성화
const SCROLL_BUTTON_THRESHOLD = 120;  // 맨 아래로 버튼 표시 거리
const PROGRAMMATIC_JUMP_GUARD_MS = 1800;

function clearProgrammaticScrollJump() {
  _programmaticJumpUntil = 0;
  if (_programmaticJumpTimer) {
    clearTimeout(_programmaticJumpTimer);
    _programmaticJumpTimer = null;
  }
}

function beginProgrammaticScrollJump(durationMs = PROGRAMMATIC_JUMP_GUARD_MS) {
  if (_scrollRetryTimeout) {
    clearTimeout(_scrollRetryTimeout);
    _scrollRetryTimeout = null;
  }
  clearProgrammaticScrollJump();
  isAutoScrollPinned = false;
  isProgrammaticScroll = true;
  if (durationMs > 0) {
    _programmaticJumpUntil = Date.now() + durationMs;
    _programmaticJumpTimer = setTimeout(() => {
      _programmaticJumpTimer = null;
      _programmaticJumpUntil = 0;
      isProgrammaticScroll = false;
    }, durationMs);
  }
}

function scrollContainerToElement(container, targetEl, options = {}) {
  if (!container || !targetEl) return false;
  const block = options.block || 'start';
  const topOffset = typeof options.topOffset === 'number' ? options.topOffset : 18;
  const cRect = typeof container.getBoundingClientRect === 'function' ? container.getBoundingClientRect() : null;
  const eRect = typeof targetEl.getBoundingClientRect === 'function' ? targetEl.getBoundingClientRect() : null;

  let targetTop = null;
  if (cRect && eRect) {
    const rawOffset = eRect.top - cRect.top;
    if (block === 'center') {
      const centerShift = (container.clientHeight - eRect.height) / 2;
      targetTop = container.scrollTop + rawOffset - Math.max(18, centerShift);
    } else {
      targetTop = container.scrollTop + rawOffset - topOffset;
    }
    const maxScroll = Math.max(0, container.scrollHeight - container.clientHeight);
    targetTop = Math.max(0, Math.min(maxScroll, targetTop));
  }

  const useSmooth = Boolean(options.smooth);
  const guardMs = useSmooth ? PROGRAMMATIC_JUMP_GUARD_MS : 400;

  beginProgrammaticScrollJump(guardMs);

  if (targetTop !== null) {
    if (useSmooth && typeof container.scrollTo === 'function') {
      container.scrollTo({ top: targetTop, behavior: 'smooth' });
    } else if (typeof container.scrollTo === 'function') {
      container.scrollTo({ top: targetTop, behavior: 'auto' });
      // 일부 WebView/모의 DOM에서 scrollTo가 scrollTop을 동기 반영하지 않는 경우 보정
      if (Math.abs(container.scrollTop - targetTop) > 2) {
        container.scrollTop = targetTop;
      }
    } else {
      container.scrollTop = targetTop;
    }
    _lastScrollTop = container.scrollTop;
  } else if (typeof targetEl.scrollIntoView === 'function') {
    targetEl.scrollIntoView({ block, behavior: useSmooth ? 'smooth' : 'auto' });
    _lastScrollTop = container.scrollTop;
  }

  updateScrollBottomButton();
  return true;
}

function updateScrollBottomButton() {
  const container = document.getElementById('messages-container');
  const btn = document.getElementById('btn-scroll-bottom');
  if (!container || !btn) return;
  const dist = Math.max(0, container.scrollHeight - container.scrollTop - container.clientHeight);
  // 바닥에서 일정 거리 이상 떨어졌거나 자동 스크롤이 풀린 상태면 플로팅 버튼 표시
  btn.classList.toggle('show', dist > SCROLL_BUTTON_THRESHOLD || (!isAutoScrollPinned && dist > 50));
}

function onMessagesScroll() {
  const container = document.getElementById('messages-container');
  if (!container) return;

  const inProgrammaticJump = _programmaticJumpUntil > Date.now();
  if (isProgrammaticScroll || inProgrammaticJump) {
    if (!inProgrammaticJump) {
      isProgrammaticScroll = false;
    } else {
      isAutoScrollPinned = false;
    }
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
    return;
  }

  const dist = Math.max(0, container.scrollHeight - container.scrollTop - container.clientHeight);
  const currentScrollTop = container.scrollTop;
  const prevScrollTop = _lastScrollTop;
  const isScrollingUp = currentScrollTop < prevScrollTop - 2;
  const isScrollingDown = currentScrollTop > prevScrollTop + 1;
  _lastScrollTop = currentScrollTop;

  // 사용자가 위로 스크롤하거나 바닥에서 임계값 이상 떨어지면 자동 스크롤 락 해제
  if (isScrollingUp || dist > SCROLL_DETACH_THRESHOLD) {
    if (dist > 15) { // 서브픽셀 렌더링 오차 방어
      isAutoScrollPinned = false;
    }
  } else if (isScrollingDown && dist <= SCROLL_REATTACH_THRESHOLD) {
    // 사용자가 명시적으로 아래로 스크롤해 바닥 근처로 돌아온 경우에만 자동 스크롤 재개
    isAutoScrollPinned = true;
  }

  // 상단 스크롤 도달 시 과거 메시지 커서 기반 자동 레이지 로딩
  if (currentScrollTop <= 120 && (isScrollingUp || currentScrollTop <= 40)) {
    const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
    if (
      curRoom &&
      curRoom.historyLoaded &&
      curRoom.hasMoreHistory &&
      !curRoom.isLoadingOlderHistory &&
      curRoom.oldestMsgId &&
      typeof loadOlderFlatMessagesFromServer === 'function'
    ) {
      loadOlderFlatMessagesFromServer(curRoom.id);
    }
  }

  updateScrollBottomButton();
  if (typeof syncUserNavActiveFromScroll === 'function') {
    syncUserNavActiveFromScroll();
  }
}

function scrollToBottom(smooth = false, retry = false) {
  const container = document.getElementById('messages-container');
  if (!container) return;

  clearProgrammaticScrollJump();
  if (_scrollRetryTimeout) {
    clearTimeout(_scrollRetryTimeout);
    _scrollRetryTimeout = null;
  }

  isProgrammaticScroll = true;
  if (smooth && typeof container.scrollTo === 'function') {
    container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
  } else {
    container.scrollTop = container.scrollHeight;
  }
  _lastScrollTop = container.scrollTop;
  updateScrollBottomButton();

  // 방 전환/초기 렌더링 시 레이아웃 시프트 지연 보정
  if (retry) {
    _scrollRetryTimeout = setTimeout(() => {
      _scrollRetryTimeout = null;
      if (isAutoScrollPinned && container) {
        isProgrammaticScroll = true;
        container.scrollTop = container.scrollHeight;
        _lastScrollTop = container.scrollTop;
        updateScrollBottomButton();
      }
    }, 100);
  }
}

function scrollToBottomIfNear(force = false, smooth = false) {
  const container = document.getElementById('messages-container');
  if (!container) return;

  if (force) {
    isAutoScrollPinned = true;
    scrollToBottom(smooth, true);
    return;
  }

  // 사용자가 위로 스크롤한 상태(isAutoScrollPinned === false)에서는 절대 강제 스크롤하지 않음
  if (isAutoScrollPinned) {
    scrollToBottom(false, false);
  } else {
    updateScrollBottomButton();
  }
}

function initMessagesScrollListeners() {
  const container = document.getElementById('messages-container');
  if (!container || container._hasScrollListeners) return;
  container._hasScrollListeners = true;

  // 1. 마우스/트랙패드 휠: 위로 올리는 휠 입력 시 즉시 auto-scroll 해제
  container.addEventListener('wheel', (e) => {
    clearProgrammaticScrollJump();
    isProgrammaticScroll = false;
    if (e.deltaY < -1) {
      isAutoScrollPinned = false;
      updateScrollBottomButton();
    }
  }, { passive: true });

  // 2. 터치 제스처: 터치로 아래로 당기는(위쪽 내용 확인) 동작 시 즉시 auto-scroll 해제
  let touchStartY = 0;
  container.addEventListener('touchstart', (e) => {
    if (e.touches && e.touches.length > 0) {
      touchStartY = e.touches[0].clientY;
    }
  }, { passive: true });

  container.addEventListener('touchmove', (e) => {
    if (e.touches && e.touches.length > 0) {
      const currentY = e.touches[0].clientY;
      if (Math.abs(currentY - touchStartY) > 4) {
        clearProgrammaticScrollJump();
        isProgrammaticScroll = false;
      }
      if (currentY - touchStartY > 4) {
        isAutoScrollPinned = false;
        updateScrollBottomButton();
      }
    }
  }, { passive: true });

  // 3. smooth 스크롤 종료 시 점프 가드 즉시 정리
  container.addEventListener('scrollend', () => {
    if (_programmaticJumpUntil > 0) {
      clearProgrammaticScrollJump();
      isProgrammaticScroll = false;
      _lastScrollTop = container.scrollTop;
      updateScrollBottomButton();
    }
  }, { passive: true });
}


function startMasterThreadFollowup({
  groupId = '',
  childRoomId = '',
  title = '',
  taskId = '',
  msgIdx = null,
  previewText = '',
} = {}) {
  const coreId = typeof CORE_ROOM_ID !== 'undefined' ? CORE_ROOM_ID : '__core__';
  let resolvedGid = String(groupId || '').trim();
  const resolvedChildId = String(childRoomId || '').trim();
  let resolvedTitle = String(title || '').trim();
  const resolvedTaskId = String(taskId || '').trim();

  if (!resolvedTitle && resolvedChildId && typeof getRoomById === 'function') {
    const subRoom = getRoomById(resolvedChildId);
    if (subRoom && subRoom.title) resolvedTitle = String(subRoom.title).trim();
  }

  // groupId가 비어 있으면 마스터 방(__core__) 메시지에서 childRoomId/taskId와 연결된 최근 groupId를 탐색
  if (!resolvedGid && (resolvedChildId || resolvedTaskId) && typeof getRoomById === 'function') {
    const coreRoom = getRoomById(coreId);
    const coreMsgs = (coreRoom && Array.isArray(coreRoom.messages)) ? coreRoom.messages : [];
    for (let i = coreMsgs.length - 1; i >= 0; i--) {
      const cm = coreMsgs[i];
      if (!cm || typeof cm !== 'object') continue;
      const cmChild = String(cm.bypassedFromRoomId || cm.childRoomId || '').trim();
      const cmTask = String(cm.slotTaskId || cm.taskId || '').trim();
      const stepMatch = Array.isArray(cm.steps) && cm.steps.some(s =>
        s && (
          (resolvedChildId && String(s.roomId || s.bypassedFromRoomId || '').trim() === resolvedChildId) ||
          (resolvedTaskId && String(s.taskId || '').trim() === resolvedTaskId)
        )
      );
      if ((resolvedChildId && cmChild === resolvedChildId) || (resolvedTaskId && cmTask === resolvedTaskId) || stepMatch) {
        resolvedGid = String(cm.groupId || cm.group_id || cm.containerId || '').trim();
        if (resolvedGid) break;
      }
    }
  }

  const displayPreview = String(previewText || resolvedTitle || '선택한 대화').trim();
  const applyContext = () => {
    if (typeof setReplyContext === 'function') {
      setReplyContext(resolvedGid, displayPreview, '', {
        childRoomId: resolvedChildId,
        threadTitle: resolvedTitle || displayPreview,
        taskId: resolvedTaskId,
        msgIdx,
      });
    }
  };

  if (typeof currentRoomId !== 'undefined' && currentRoomId !== coreId && typeof selectRoom === 'function') {
    const maybePromise = selectRoom(coreId);
    if (maybePromise && typeof maybePromise.then === 'function') {
      maybePromise.then(applyContext).catch(applyContext);
    } else {
      applyContext();
    }
    return;
  }
  applyContext();
}

function startMasterThreadFollowupFromBucket(bucketKey) {
  const bucket = (typeof window !== 'undefined' && window._flatResponseBucketMap) ? window._flatResponseBucketMap[bucketKey] : null;
  if (!bucket) return;
  const userText = bucket.userEntry && bucket.userEntry.m ? String(bucket.userEntry.m.text || '').trim() : '';
  const entries = Array.isArray(bucket.substantiveEntries) && bucket.substantiveEntries.length > 0
    ? bucket.substantiveEntries
    : (Array.isArray(bucket.rawEntries) ? bucket.rawEntries : []);
  let groupId = '';
  let childRoomId = '';
  let title = '';
  let taskId = '';
  for (let i = entries.length - 1; i >= 0; i--) {
    const m = entries[i] && entries[i].entry ? entries[i].entry.m : null;
    if (!m) continue;
    if (!groupId) groupId = String(m.groupId || m.group_id || m.containerId || '').trim();
    if (!childRoomId) {
      childRoomId = (typeof getChildAgentRoomId === 'function' ? getChildAgentRoomId(m) : '') || m.bypassedFromRoomId || m.childRoomId || '';
    }
    if (!taskId) taskId = String(m.slotTaskId || m.taskId || '').trim();
    if (!title && (m.subagentTitle || m.agentName)) title = String(m.subagentTitle || m.agentName).trim();
  }
  if (!groupId && bucket.userEntry && bucket.userEntry.m) {
    groupId = String(bucket.userEntry.m.groupId || bucket.userEntry.m.group_id || bucket.userEntry.m.containerId || '').trim();
  }
  startMasterThreadFollowup({
    groupId,
    childRoomId,
    title: title || (userText ? userText.slice(0, 32) : '하위 작업'),
    taskId,
    previewText: userText || title || '통합 응답',
  });
}

function followupCurrentThreadInMaster() {
  if (typeof currentThreadRoomId === 'undefined' || !currentThreadRoomId) return;
  const targetRoomId = currentThreadRoomId;
  const targetTaskId = (typeof currentThreadTaskId !== 'undefined' && currentThreadTaskId) ? currentThreadTaskId : '';
  const subRoom = typeof getRoomById === 'function' ? getRoomById(targetRoomId) : null;
  const titleEl = document.getElementById('thread-panel-title');
  const title = (subRoom && subRoom.title) || (titleEl && titleEl.textContent) || '하위 작업';
  if (typeof closeThreadPanel === 'function' && (typeof window === 'undefined' || window.innerWidth <= 1024)) {
    closeThreadPanel({ skipHistoryBack: true });
  }
  startMasterThreadFollowup({
    childRoomId: targetRoomId,
    taskId: targetTaskId,
    title,
    previewText: title,
  });
}

function replyToMessageByIndex(idx) {
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  if (!m) return;
  const msgEl = document.querySelector(`.msg[data-msg-idx="${idx}"]`);
  const turnEl = msgEl ? msgEl.closest('.chat-turn-container') : null;
  const turnId = turnEl ? turnEl.getAttribute('data-turn-id') : '';
  const gid = (m.groupId || m.group_id || m.containerId) || (turnEl ? turnEl.getAttribute('data-group-id') : '') || turnId;
  const childRoomId = (typeof getChildAgentRoomId === 'function' ? getChildAgentRoomId(m) : '') || m.bypassedFromRoomId || m.childRoomId || '';
  const subRoom = (childRoomId && typeof getRoomById === 'function') ? getRoomById(childRoomId) : null;
  const threadTitle = (subRoom && subRoom.title) || m.subagentTitle || m.agentName || '';
  const taskId = String(m.slotTaskId || m.taskId || '').trim();
  const preview = (turnEl ? turnEl.getAttribute('data-turn-preview') : '') || threadTitle || String(m.text || '').trim();
  if ((gid || childRoomId) && typeof setReplyContext === 'function') {
    setReplyContext(gid || '', preview, turnId, { childRoomId, threadTitle, taskId, msgIdx: idx });
  }
}


function cancelQueuedMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const targetMsg = room.messages[idx];
  if (!targetMsg || !targetMsg.queued) return;

  let queueIndex = 0;
  for (let i = 0; i < idx; i++) {
    if (room.messages[i] && room.messages[i].queued) queueIndex++;
  }

  const removedText = targetMsg.text || '';
  const clientMsgId = targetMsg.clientMsgId || null;
  const userMsgId = targetMsg.id || null;
  room.messages.splice(idx, 1);

  const liveState = ensureRoomLiveState(room.id);
  liveState.queueCount = renumberQueuedMessages(room);

  saveChatRoomsToStorage();
  renderMessagesForCurrentRoom();
  renderRoomList();
  updateComposerStatusBar();
  updateSendButtonState();

  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({
        type: 'cancel_queued',
        roomId: room.id,
        clientMsgId: clientMsgId,
        userMsgId: userMsgId,
        text: removedText,
        queueIndex: queueIndex
      }));
    } catch (_) {}
  }
  showToast('대기열에서 질문을 취소했습니다.');
}

function cancelAllQueuedMessages(roomId = currentRoomId) {
  const room = getRoomById(roomId) || getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const hadQueued = getQueuedMessagesCount(room);
  if (hadQueued === 0) return;

  room.messages = room.messages.filter(m => !(m && m.queued));
  const liveState = ensureRoomLiveState(room.id);
  liveState.queueCount = 0;

  saveChatRoomsToStorage();
  renderMessagesForCurrentRoom();
  renderRoomList();
  updateComposerStatusBar();
  updateSendButtonState();

  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({
        type: 'cancel_queued',
        roomId: room.id,
        all: true
      }));
    } catch (_) {}
  }
  showToast(`대기열 질문 ${hadQueued}건을 취소했습니다.`);
}

function onSuggestionClick(idx) {
  const isCore = currentRoomId === CORE_ROOM_ID;
  const timeSuggestions = (!isCore && typeof getTimePromptSuggestions === 'function')
    ? getTimePromptSuggestions()
    : null;
  const items = isCore
    ? CORE_ORCHESTRATOR_SUGGESTIONS
    : (timeSuggestions || DEFAULT_SUGGESTIONS);
  const item = items[idx];
  if (item && item.prompt) sendUserMessage(item.prompt, false);
}

function copyMessageText(text) {
  if (!text) return;
  const cleanText = String(text).trim();
  if (!cleanText) return;

  const notifySuccess = () => {
    showToast('메시지가 복사되었습니다');
    triggerHaptic(20);
  };

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cleanText)
      .then(notifySuccess)
      .catch(() => {
        fallbackCopyMessageText(cleanText);
        notifySuccess();
      });
  } else {
    fallbackCopyMessageText(cleanText);
    notifySuccess();
  }
}

function fallbackCopyMessageText(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  ta.style.top = '-9999px';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {
    document.execCommand('copy');
  } catch (_) {}
  document.body.removeChild(ta);
}

function copyMessageByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (m && m.text) copyMessageText(m.text);
}

function shareMessageByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (!m || !m.text) return;
  const title = (room && room.title) ? `${room.title} - Second Bot` : 'Second Bot 답변';
  const cleanText = String(m.text).trim();
  if (!cleanText) return;
  if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp() && typeof window.OshyunAndroid.shareText === 'function') {
    try {
      window.OshyunAndroid.shareText(title, cleanText);
      triggerHaptic('tick');
      return;
    } catch (_) {}
  }
  if (navigator.share) {
    navigator.share({ title, text: cleanText }).catch(() => {});
  } else {
    copyMessageText(cleanText);
  }
}

function speakMessageByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (m && m.text) playTts(m.text);
}

function editMessageToInputByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (!m || !m.text) return;
  const input = document.getElementById('chat-input');
  if (input) {
    setChatInputText(m.text);
    onChatInput();
    try { input.focus({ preventScroll: true }); } catch (_) { input.focus(); }
    showToast('입력창으로 내용을 가져왔습니다.');
  }
}

function retryMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  let targetPrompt = '';
  const m = room.messages[idx];
  if (!m) return;
  if ((m.sender || m.role) === 'user') {
    targetPrompt = m.text || '';
  } else {
    for (let i = idx - 1; i >= 0; i--) {
      const prev = room.messages[i];
      if (prev && (prev.sender || prev.role) === 'user' && prev.text) {
        targetPrompt = prev.text;
        break;
      }
    }
  }
  if (targetPrompt) sendUserMessage(targetPrompt, false, { skipFocus: true });
}

// ─── 메시지/턴 삭제 UI 및 컨텍스트 동기화 ───
function applyMessageDeletedLocal(data) {
  if (!data || !data.roomId) return;
  const room = getRoomById(data.roomId);
  if (!room) return;

  const delIdSet = new Set(
    (Array.isArray(data.deletedIds) ? data.deletedIds : [])
      .map(id => Number(id))
      .filter(n => Number.isFinite(n) && n > 0)
  );
  const emptiedGids = new Set(
    (Array.isArray(data.emptiedGroupIds) ? data.emptiedGroupIds : [])
      .map(g => String(g || '').trim())
      .filter(Boolean)
  );
  if (data.groupId) emptiedGids.add(String(data.groupId).trim());

  if (Array.isArray(room.messages)) {
    room.messages = room.messages.filter(m => {
      if (!m) return false;
      const mId = Number(m.id);
      if (Number.isFinite(mId) && delIdSet.has(mId)) return false;
      if (data.groupId) {
        const mCid = String(m.containerId || m.groupId || m.group_id || '').trim();
        if (mCid && mCid === String(data.groupId).trim()) return false;
      }
      return true;
    });
  }

  if (Array.isArray(room.lazyContainers) && emptiedGids.size > 0) {
    room.lazyContainers = room.lazyContainers.filter(
      c => c && !emptiedGids.has(String(c.containerId || c.groupId || '').trim())
    );
  }
  if (room.turnTitles && emptiedGids.size > 0) {
    emptiedGids.forEach(g => { delete room.turnTitles[g]; });
  }
  if (room.loadedContainerIds instanceof Set && emptiedGids.size > 0) {
    emptiedGids.forEach(g => room.loadedContainerIds.delete(g));
  }

  if (typeof data.remainingCount === 'number') {
    room.messageCount = data.remainingCount;
  } else if (Array.isArray(room.messages)) {
    room.messageCount = room.messages.length;
  }
  if (data.preview !== undefined) room.preview = data.preview || '';
  if (data.lastMessageAt !== undefined) room.lastMessageAt = data.lastMessageAt;
  if (data.sessionReset) {
    room.sessionId = null;
    room.isNewSession = (Array.isArray(room.messages) ? room.messages.length === 0 : true);
    if (room.activeGroupId && emptiedGids.has(String(room.activeGroupId))) {
      room.activeGroupId = null;
    }
  }

  room._mutatedSeq = (room._mutatedSeq || 0) + 1;
  saveChatRoomsToStorage(true);
  renderRoomList();
  if (room.id === currentRoomId) {
    renderMessagesForCurrentRoom(false);
    if (typeof updateSessionBar === 'function') updateSessionBar();
    if (typeof updateRoomConfigBar === 'function') updateRoomConfigBar();
  }
  if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === room.id && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
  }
}

function _buildSessionResetExtraHtml(room) {
  const hasActiveSession = Boolean(
    room && (room.sessionId || (typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(room.id)))
  );
  if (!hasActiveSession) return '';
  return `
    <div class="delete-session-warn-box">
      <div class="delete-session-warn-title">⚠️ AI 세션 컨텍스트 오염 방지 안내</div>
      <div class="delete-session-warn-desc">
        메시지를 삭제해도 기존 AI 세션이 유지되면 모델이 이전 답변 맥락을 계속 기억할 수 있습니다.
      </div>
      <label class="delete-session-reset-label">
        <input type="checkbox" id="confirm-reset-session-chk" checked>
        <span>연관된 AI 세션도 함께 초기화 (다음 질문부터 새 세션으로 전환)</span>
      </label>
    </div>
  `;
}

function _confirmAndDeleteRoomMessages({ room, title, desc, messageId = null, messageIds = null, groupId = null, fallbackLocalRemove = null }) {
  if (!room) return;
  const live = roomLiveStates[room.id];
  if (live && live.isRunning) {
    showToast('실행 중인 응답은 먼저 중단한 뒤 삭제해 주세요.', 'warning');
    return;
  }

  const extraHtml = _buildSessionResetExtraHtml(room);
  openConfirmModal(
    title,
    desc,
    '삭제',
    async () => {
      const resetChk = document.getElementById('confirm-reset-session-chk');
      const resetSession = resetChk ? Boolean(resetChk.checked) : true;

      const hasServerTarget = Boolean(
        (typeof messageId === 'number' && messageId > 0)
        || (Array.isArray(messageIds) && messageIds.length > 0)
        || (groupId && String(groupId).trim())
      );
      if (!hasServerTarget) {
        if (typeof fallbackLocalRemove === 'function') fallbackLocalRemove();
        showToast('메시지를 삭제했습니다.');
        return;
      }

      try {
        const res = await fetch('/api/chat/message/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            roomId: room.id,
            messageId: messageId || undefined,
            messageIds: (Array.isArray(messageIds) && messageIds.length > 0) ? messageIds : undefined,
            groupId: groupId || undefined,
            resetSession: resetSession,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          showToast(data.error || '메시지 삭제에 실패했습니다.', 'error');
          return;
        }
        applyMessageDeletedLocal(data);
        if (data.sessionReset) {
          showToast('삭제 완료 · AI 세션 컨텍스트도 함께 초기화되었습니다.');
        } else if (data.sessionPollutionWarning) {
          showToast(data.sessionPollutionWarning, 'warning');
        } else {
          showToast(data.deletedCount > 1 ? `메시지 ${data.deletedCount}건을 삭제했습니다.` : '메시지를 삭제했습니다.');
        }
      } catch (err) {
        showToast('메시지 삭제 중 오류가 발생했습니다.', 'error');
      }
    },
    extraHtml
  );
}

function deleteMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  if (!m) return;
  if (m.queued) {
    cancelQueuedMessageByIndex(idx);
    return;
  }
  const numId = Number(m.id);
  const validId = Number.isFinite(numId) && numId > 0 ? numId : null;
  const preview = String(m.text || '').trim().replace(/\s+/g, ' ').slice(0, 48);
  const desc = preview
    ? `'${preview}${String(m.text || '').trim().length > 48 ? '…' : ''}' 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?`
    : '이 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?';

  _confirmAndDeleteRoomMessages({
    room,
    title: '메시지 삭제',
    desc,
    messageId: validId,
    fallbackLocalRemove: () => {
      room.messages.splice(idx, 1);
      room.messageCount = room.messages.length;
      saveChatRoomsToStorage(true);
      renderMessagesForCurrentRoom(false);
      renderRoomList();
    },
  });
}

function deleteTurnContainer(roomId, turnId, groupId = '') {
  const room = getRoomById(roomId) || getCurrentRoom();
  if (!room) return;
  const cleanGid = String(groupId || '').trim();
  const realGroupId = (cleanGid && !cleanGid.startsWith('turn_u_') && !cleanGid.startsWith('turn_a_') && !cleanGid.startsWith('turn_init_'))
    ? cleanGid
    : '';

  const turnEl = document.getElementById(`turn-${turnId}`);
  const turnPreview = (turnEl && turnEl.getAttribute('data-turn-preview')) || '이 대화 세트';
  let turnMsgIds = [];
  let turnIndices = [];
  if (!realGroupId && Array.isArray(room.messages)) {
    const activeEntries = [];
    room.messages.forEach((m, idx) => {
      if (m && !m.queued) activeEntries.push({ m, idx });
    });
    const turns = groupEntriesIntoTurns(activeEntries);
    const targetTurn = turns.find(t => t && t.turnId === turnId);
    if (targetTurn && Array.isArray(targetTurn.entries)) {
      turnMsgIds = targetTurn.entries
        .map(e => Number(e && e.m && e.m.id))
        .filter(n => Number.isFinite(n) && n > 0);
      turnIndices = targetTurn.entries
        .map(e => e.idx)
        .filter(i => typeof i === 'number' && i >= 0)
        .sort((a, b) => b - a);
    }
  }

  _confirmAndDeleteRoomMessages({
    room,
    title: '대화 세트 삭제',
    desc: `'${turnPreview}' 대화 세트의 모든 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?`,
    messageIds: turnMsgIds.length > 0 ? turnMsgIds : null,
    groupId: realGroupId || null,
    fallbackLocalRemove: turnIndices.length > 0 ? () => {
      turnIndices.forEach(i => room.messages.splice(i, 1));
      room.messageCount = room.messages.length;
      saveChatRoomsToStorage(true);
      renderMessagesForCurrentRoom(false);
      renderRoomList();
    } : null,
  });
}
