// ─── 스마트 스크롤 락 (Smart Scroll Lock) 상태 관리 ───
let isAutoScrollPinned = true;       // 바닥 고정(스트리밍 중 자동 스크롤) 활성 여부
let isProgrammaticScroll = false;     // 코드에 의한 스크롤 이벤트 플래그
let _lastScrollTop = 0;              // 스크롤 방향(위/아래) 감지용 직전 위치
let _scrollRetryTimeout = null;       // 폰트/이미지 렌더링 지연 보정용 타이머

// 스크롤 임계값 상수
const SCROLL_DETACH_THRESHOLD = 80;   // 바닥에서 80px 이상 벗어나면 auto-scroll 해제 (자유 탐색 모드)
const SCROLL_REATTACH_THRESHOLD = 35; // 바닥 35px 이내로 스크롤하면 auto-scroll 재활성화
const SCROLL_BUTTON_THRESHOLD = 120;  // 맨 아래로 버튼 표시 거리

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

  if (isProgrammaticScroll) {
    isProgrammaticScroll = false;
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
    return;
  }

  const dist = Math.max(0, container.scrollHeight - container.scrollTop - container.clientHeight);
  const currentScrollTop = container.scrollTop;
  const isScrollingUp = currentScrollTop < _lastScrollTop - 2;
  _lastScrollTop = currentScrollTop;

  // 사용자가 위로 스크롤하거나 바닥에서 임계값 이상 떨어지면 자동 스크롤 락 해제
  if (isScrollingUp || dist > SCROLL_DETACH_THRESHOLD) {
    if (dist > 15) { // 서브픽셀 렌더링 오차 방어
      isAutoScrollPinned = false;
    }
  } else if (dist <= SCROLL_REATTACH_THRESHOLD) {
    // 사용자가 다시 바닥 근처로 돌아오면 자동 스크롤 재개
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
}

function scrollToBottom(smooth = false, retry = false) {
  const container = document.getElementById('messages-container');
  if (!container) return;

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
      if (currentY - touchStartY > 4) {
        isAutoScrollPinned = false;
        updateScrollBottomButton();
      }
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
  const items = currentRoomId === CORE_ROOM_ID
    ? CORE_ORCHESTRATOR_SUGGESTIONS
    : DEFAULT_SUGGESTIONS;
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
  const title = (room && room.title) ? `${room.title} - second-bot` : 'second-bot 답변';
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

// ─── 메시지 말풍선 롱프레스 & 우클릭 액션 메뉴 ───
let _activeMsgContextMenu = null;
let _activeMsgContextBackdrop = null;
let _activeMsgContextTarget = null;
let _msgContextOpenedAt = 0;
let _msgContextOpenVw = 0;
let _msgContextOpenVh = 0;
let _suppressMsgContextMenuUntil = 0;
let _suppressMsgClickUntil = 0;

function closeMessageContextMenu() {
  if (_activeMsgContextMenu) {
    _activeMsgContextMenu.remove();
    _activeMsgContextMenu = null;
  }
  if (_activeMsgContextBackdrop) {
    _activeMsgContextBackdrop.remove();
    _activeMsgContextBackdrop = null;
  }
  if (_activeMsgContextTarget) {
    _activeMsgContextTarget.classList.remove('is-context-active');
    _activeMsgContextTarget = null;
  }
  document.querySelectorAll('.msg-context-menu, .msg-context-backdrop').forEach(el => el.remove());
  document.querySelectorAll('.msg.is-context-active').forEach(el => el.classList.remove('is-context-active'));
}

function _collectMessageActionButtons(msgEl) {
  if (!msgEl) return { buttons: [], metaText: '' };
  const isAndroidNative = document.body.classList.contains('android-native');
  const actionsContainers = Array.from(msgEl.querySelectorAll('.thread-card-action-bar, .msg-actions'))
    .filter(el => el.closest('.msg') === msgEl);

  const buttons = [];
  let hasThreadBtn = false;
  let metaText = '';
  for (const container of actionsContainers) {
    const btns = container.querySelectorAll('button');
    for (const btn of btns) {
      if (btn.classList.contains('android-only-btn') && !isAndroidNative) continue;
      if (btn.classList.contains('is-thread')) hasThreadBtn = true;
      buttons.push(btn);
    }
    if (!metaText) {
      const metaEl = container.querySelector('.msg-meta');
      if (metaEl && metaEl.textContent) {
        metaText = metaEl.textContent.trim();
      }
    }
  }

  if (!hasThreadBtn) {
    const inlineThreadBtn = Array.from(msgEl.querySelectorAll('.btn-open-thread-inline'))
      .find(el => el.closest('.msg') === msgEl);
    if (inlineThreadBtn) {
      buttons.unshift(inlineThreadBtn);
    }
  }
  return { buttons, metaText };
}

function _buildContextMenuItemMeta(srcBtn) {
  const rawText = (srcBtn.textContent || '').trim();
  const titleAttr = (srcBtn.getAttribute('title') || srcBtn.getAttribute('aria-label') || '').trim();
  const svgEl = srcBtn.querySelector('svg');

  if (srcBtn.classList.contains('thread-card-btn')) {
    if (srcBtn.classList.contains('is-followup')) {
      return {
        label: rawText.replace(/^[↩↪]\s*/, '').trim() || '후속 지시',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
      };
    }
    if (srcBtn.classList.contains('is-open-room')) {
      return {
        label: rawText.replace(/\s*[↗]+$/, '').trim() || '원본 방 열기',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
      };
    }
    if (srcBtn.classList.contains('is-thread')) {
      return {
        label: rawText || '스레드 상세',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
      };
    }
  }

  if (srcBtn.classList.contains('btn-open-thread-inline')) {
    return {
      label: '스레드 상세',
      title: titleAttr,
      svgEl,
    };
  }

  return {
    label: titleAttr || rawText || '작업',
    title: titleAttr,
    svgEl,
  };
}

function openMessageContextMenu(msgEl, clientX, clientY) {
  if (!msgEl) return;
  const { buttons, metaText } = _collectMessageActionButtons(msgEl);
  if (!buttons.length && !metaText) return;

  closeMessageContextMenu();

  const backdrop = document.createElement('div');
  backdrop.className = 'msg-context-backdrop';
  let backdropPressed = false;
  backdrop.addEventListener('pointerdown', (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    if (e.isPrimary === false) return;
    if (Date.now() - _msgContextOpenedAt < 80) return;
    backdropPressed = true;
  });
  backdrop.addEventListener('pointercancel', () => {
    backdropPressed = false;
  });
  backdrop.addEventListener('pointerup', (e) => {
    if (!backdropPressed) return;
    e.preventDefault();
    e.stopPropagation();
    backdropPressed = false;
    _suppressMsgClickUntil = Date.now() + 350;
    closeMessageContextMenu();
  });
  backdrop.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!backdropPressed) return;
    backdropPressed = false;
    closeMessageContextMenu();
  });
  backdrop.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (Date.now() < _suppressMsgContextMenuUntil || Date.now() - _msgContextOpenedAt < 400) {
      return;
    }
    closeMessageContextMenu();
  });

  const menu = document.createElement('div');
  menu.className = 'msg-context-menu';
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', '메시지 작업 메뉴');

  buttons.forEach((srcBtn) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'msg-context-item' + (srcBtn.classList.contains('danger') ? ' danger' : '');
    item.setAttribute('role', 'menuitem');

    const { label, title, svgEl, svgHtml } = _buildContextMenuItemMeta(srcBtn);
    if (title) item.title = title;

    if (svgEl) {
      item.appendChild(svgEl.cloneNode(true));
    } else if (svgHtml) {
      item.insertAdjacentHTML('beforeend', svgHtml);
    }
    const labelSpan = document.createElement('span');
    labelSpan.className = 'msg-context-item-label';
    labelSpan.textContent = label || '작업';
    item.appendChild(labelSpan);

    item.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      closeMessageContextMenu();
      srcBtn.click();
    });
    menu.appendChild(item);
  });

  if (metaText) {
    const metaDiv = document.createElement('div');
    metaDiv.className = 'msg-context-meta';
    metaDiv.textContent = metaText;
    metaDiv.title = metaText;
    menu.appendChild(metaDiv);
  }

  document.body.appendChild(backdrop);
  document.body.appendChild(menu);

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const rect = menu.getBoundingClientRect();
  const pad = 12;

  let left = clientX - rect.width / 2;
  left = Math.max(pad, Math.min(left, vw - rect.width - pad));

  let top = clientY - rect.height - 14;
  if (top < pad) {
    top = Math.min(vh - rect.height - pad, clientY + 14);
    menu.style.transformOrigin = 'center top';
  } else {
    menu.style.transformOrigin = 'center bottom';
  }

  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  msgEl.classList.add('is-context-active');
  _msgContextOpenedAt = Date.now();
  _msgContextOpenVw = vw;
  _msgContextOpenVh = vh;
  _activeMsgContextBackdrop = backdrop;
  _activeMsgContextMenu = menu;
  _activeMsgContextTarget = msgEl;

  requestAnimationFrame(() => {
    if (_activeMsgContextMenu === menu) {
      menu.classList.add('open');
    }
  });
}

function bindMessageLongPressEvents() {
  if (window._msgLongPressBound) return;
  window._msgLongPressBound = true;

  const LONG_PRESS_MS = 440;
  const PRESS_VISUAL_MS = 110;
  const TOUCH_MOVE_TOLERANCE = 10;
  const MOUSE_MOVE_TOLERANCE = 8;

  let pressTimer = null;
  let visualTimer = null;
  let activeMsgEl = null;
  let startX = 0;
  let startY = 0;
  let isMouseDown = false;
  let longPressMenuOpenedThisPress = false;
  let lastTouchTime = 0;

  const clearPressTimers = () => {
    if (pressTimer) {
      clearTimeout(pressTimer);
      pressTimer = null;
    }
    if (visualTimer) {
      clearTimeout(visualTimer);
      visualTimer = null;
    }
    if (activeMsgEl) {
      activeMsgEl.classList.remove('is-pressing');
      activeMsgEl = null;
    }
    isMouseDown = false;
  };

  const isIgnoredPressTarget = (target) => {
    if (!target || !target.closest) return true;
    return Boolean(target.closest(
      '.msg-context-menu, .msg-context-backdrop, button, a, input, textarea, select, summary, .bubble-expand-btn, .thread-card-action-bar'
    ));
  };

  const startLongPress = (msgEl, x, y, fromMouse) => {
    clearPressTimers();
    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText) return;

    activeMsgEl = msgEl;
    startX = x;
    startY = y;
    isMouseDown = fromMouse;
    longPressMenuOpenedThisPress = false;

    visualTimer = setTimeout(() => {
      if (activeMsgEl) activeMsgEl.classList.add('is-pressing');
    }, PRESS_VISUAL_MS);

    pressTimer = setTimeout(() => {
      const targetMsg = activeMsgEl;
      clearPressTimers();
      if (!targetMsg) return;

      longPressMenuOpenedThisPress = true;
      _suppressMsgClickUntil = Date.now() + 800;
      if (!fromMouse) {
        _suppressMsgContextMenuUntil = Date.now() + 1200;
      }
      try {
        window.getSelection()?.removeAllRanges();
      } catch (_) {}
      const isAndroidUa = typeof navigator !== 'undefined' && /Android/i.test(navigator.userAgent || '');
      const isAndroidNative = document.body.classList.contains('android-native');
      // Android Chrome/WebView는 자체 롱프레스(contextmenu) 시스템 햅틱을 1회 발생시키므로 JS 중복 진동 생략
      if (!fromMouse && !isAndroidUa && !isAndroidNative && typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
        try { navigator.vibrate(12); } catch (_) {}
      }
      openMessageContextMenu(targetMsg, x, y);
    }, LONG_PRESS_MS);
  };

  document.addEventListener('touchstart', (e) => {
    lastTouchTime = Date.now();
    _suppressMsgClickUntil = 0;
    longPressMenuOpenedThisPress = false;
    if (!e.touches || e.touches.length !== 1) {
      clearPressTimers();
      return;
    }
    if (isIgnoredPressTarget(e.target)) return;
    const msgEl = e.target.closest('.msg');
    if (!msgEl) return;
    startLongPress(msgEl, e.touches[0].clientX, e.touches[0].clientY, false);
  }, { passive: true });

  document.addEventListener('touchmove', (e) => {
    if (!activeMsgEl || !e.touches || !e.touches[0]) return;
    const dx = e.touches[0].clientX - startX;
    const dy = e.touches[0].clientY - startY;
    if (Math.hypot(dx, dy) > TOUCH_MOVE_TOLERANCE) {
      clearPressTimers();
    }
  }, { passive: true });

  document.addEventListener('touchend', () => {
    lastTouchTime = Date.now();
    if (longPressMenuOpenedThisPress) {
      _suppressMsgClickUntil = Date.now() + 350;
      _suppressMsgContextMenuUntil = Date.now() + 500;
      longPressMenuOpenedThisPress = false;
      try { window.getSelection()?.removeAllRanges(); } catch (_) {}
    }
    clearPressTimers();
  }, { passive: true });

  document.addEventListener('touchcancel', () => {
    lastTouchTime = Date.now();
    if (longPressMenuOpenedThisPress) {
      _suppressMsgClickUntil = Date.now() + 350;
      _suppressMsgContextMenuUntil = Date.now() + 500;
      longPressMenuOpenedThisPress = false;
      try { window.getSelection()?.removeAllRanges(); } catch (_) {}
    }
    clearPressTimers();
  }, { passive: true });

  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    if (Date.now() - lastTouchTime < 700) return;
    _suppressMsgClickUntil = 0;
    longPressMenuOpenedThisPress = false;
    if (isIgnoredPressTarget(e.target)) return;
    const msgEl = e.target.closest('.msg');
    if (!msgEl) return;
    startLongPress(msgEl, e.clientX, e.clientY, true);
  });

  document.addEventListener('mousemove', (e) => {
    if (!isMouseDown || !activeMsgEl) return;
    const dx = e.clientX - startX;
    const dy = e.clientY - startY;
    if (Math.hypot(dx, dy) > MOUSE_MOVE_TOLERANCE) {
      clearPressTimers();
    }
  }, { passive: true });

  document.addEventListener('mouseup', () => {
    if (longPressMenuOpenedThisPress) {
      _suppressMsgClickUntil = Date.now() + 350;
      longPressMenuOpenedThisPress = false;
      try { window.getSelection()?.removeAllRanges(); } catch (_) {}
    }
    if (isMouseDown) clearPressTimers();
  });

  document.addEventListener('selectstart', (e) => {
    if (e.target && e.target.closest && e.target.closest('input, textarea, [contenteditable="true"]')) return;
    if ((!isMouseDown && activeMsgEl) || _activeMsgContextMenu || Date.now() < _suppressMsgClickUntil) {
      e.preventDefault();
    }
  });

  document.addEventListener('contextmenu', (e) => {
    if (Date.now() < _suppressMsgContextMenuUntil || longPressMenuOpenedThisPress) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (e.target && e.target.closest && e.target.closest('.msg-context-backdrop, .msg-context-menu')) {
      return;
    }
    const msgEl = e.target && e.target.closest ? e.target.closest('.msg') : null;
    if (!msgEl) return;
    if (e.target.closest('a, input, textarea, select')) return;

    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && sel.toString().trim().length > 0) return;

    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText) return;

    e.preventDefault();
    clearPressTimers();
    openMessageContextMenu(msgEl, e.clientX, e.clientY);
  }, true);

  document.addEventListener('click', (e) => {
    if (Date.now() < _suppressMsgClickUntil) {
      e.preventDefault();
      e.stopPropagation();
      _suppressMsgClickUntil = 0;
    }
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && _activeMsgContextMenu) {
      e.preventDefault();
      e.stopPropagation();
      closeMessageContextMenu();
    }
  }, true);

  window.addEventListener('resize', () => {
    if (!_activeMsgContextMenu) return;
    if (Date.now() - _msgContextOpenedAt < 250) return;
    if (Math.abs(window.innerWidth - _msgContextOpenVw) <= 20 && Math.abs(window.innerHeight - _msgContextOpenVh) <= 80) {
      return;
    }
    closeMessageContextMenu();
  }, { passive: true });
  document.addEventListener('scroll', (e) => {
    if (_activeMsgContextMenu && Date.now() - _msgContextOpenedAt > 150 && e.target && !e.target.closest?.('.msg-context-menu')) {
      closeMessageContextMenu();
    }
  }, { passive: true, capture: true });
  window.addEventListener('blur', closeMessageContextMenu);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) closeMessageContextMenu();
  });
}
