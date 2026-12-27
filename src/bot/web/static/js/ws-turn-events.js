// ─── WebSocket 턴 라이프사이클(started/queued/steered/progress/cancelled/result/error) 및 컨테이너 이벤트 핸들러 ───
function _clearLiveInEvent(roomId, opts) {
  if (typeof _clearLiveStateSafe === 'function') return _clearLiveStateSafe(roomId, opts);
  if (typeof clearRoomLiveState === 'function') return clearRoomLiveState(roomId, opts);
  const st = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
  if (st) Object.assign(st, { isRunning: false, jobId: '', taskId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0, isAdvancingQueue: false });
  return st || null;
}

function _finishLiveInEvent(roomId, remainingQueued) {
  if (typeof finishOrAdvanceRoomLiveState === 'function') return finishOrAdvanceRoomLiveState(roomId, remainingQueued);
  if (remainingQueued > 0) {
    const st = roomLiveStates[roomId] || (roomLiveStates[roomId] = {});
    return Object.assign(st, { isRunning: true, jobId: '', taskId: '', asstMsgId: null, replyGroupId: null, feed: '다음 대기열 질문 실행 준비 중…', steps: [], streamText: '', startedAt: Date.now(), queueCount: remainingQueued, optimisticPendingAt: Date.now(), isAdvancingQueue: true });
  }
  return _clearLiveInEvent(roomId, { markTerminal: true });
}

function _markSupersededSlotInRooms(supersededTaskId, supersededSlotMsgId, childRoomId, supersededTitle) {
  const cleanSupTid = String(supersededTaskId || '').trim();
  const numSupSlotId = (typeof supersededSlotMsgId === 'number' && supersededSlotMsgId > 0) ? supersededSlotMsgId : null;
  if (!cleanSupTid && !numSupSlotId) return false;
  let currentRoomChanged = false;
  if (typeof chatRooms !== 'undefined' && Array.isArray(chatRooms)) {
    chatRooms.forEach(rm => {
      if (!rm || !Array.isArray(rm.messages)) return;
      let rmChanged = false;
      rm.messages.forEach(m => {
        if (!m || typeof m !== 'object') return;
        const matchesSlot = Boolean(
          (numSupSlotId && m.id === numSupSlotId) ||
          (cleanSupTid && m.slotTaskId === cleanSupTid) ||
          (cleanSupTid && Array.isArray(m.steps) && m.steps.some(s => s && String(s.taskId || '') === cleanSupTid))
        );
        if (!matchesSlot) return;
        const titleLabel = supersededTitle || m.subagentTitle || childRoomId || '하위 작업';
        m.isSlotPlaceholder = false;
        if (!String(m.text || '').trim()) {
          m.text = `**[${titleLabel}]** 후속 지시(steer)로 방향 전환되었습니다.`;
        }
        if (Array.isArray(m.steps)) {
          m.steps = m.steps.map(s => (s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'))
            ? { ...s, isSlotPlaceholder: false, status: 'superseded', reason: '후속 지시(steer)로 방향 전환되었습니다.' }
            : s);
        }
        rmChanged = true;
      });
      if (rmChanged && rm.id === currentRoomId) currentRoomChanged = true;
    });
  }
  if (currentRoomChanged) saveChatRoomsToStorage();
  return currentRoomChanged;
}

function _handleWsTurnStarted(data, targetRoom, liveState, isCurrentRoom, isThreadRoom) {
  if (data.jobId && typeof isJobTerminal === 'function' && isJobTerminal(data.jobId)) {
    return;
  }
  if (Array.isArray(targetRoom.messages)) {
    const incomingRole = data.channel === 'task_report' ? 'sub-agent' : 'user';
    if (data.userText) {
      upsertRoomMessage(targetRoom, {
        id: data.userMsgId || undefined,
        clientMsgId: data.clientMsgId || undefined,
        sender: incomingRole,
        role: incomingRole,
        text: data.userText,
        channel: data.channel || 'web',
        groupId: data.groupId || targetRoom.activeGroupId || undefined,
        replyMeta: data.replyMeta || undefined,
        classificationMeta: data.classificationMeta || undefined,
        sessionId: data.sessionId || undefined,
        rawPrompt: data.rawPrompt || undefined,
        createdAt: data.userCreatedAt || Date.now()
      }, { clearQueued: true, beforeQueued: true });
    } else {
      let qIdx = data.clientMsgId
        ? targetRoom.messages.findIndex(m => m && m.clientMsgId === data.clientMsgId)
        : -1;
      if (qIdx === -1) qIdx = targetRoom.messages.findIndex(m => m && m.queued);
      if (qIdx !== -1) {
        if (data.userMsgId) targetRoom.messages[qIdx].id = data.userMsgId;
        if (data.rawPrompt) targetRoom.messages[qIdx].rawPrompt = data.rawPrompt;
        if (data.replyMeta && typeof data.replyMeta === 'object') targetRoom.messages[qIdx].replyMeta = data.replyMeta;
        if (data.classificationMeta && typeof data.classificationMeta === 'object') targetRoom.messages[qIdx].classificationMeta = data.classificationMeta;
        delete targetRoom.messages[qIdx].queued;
        delete targetRoom.messages[qIdx].queuePos;
        delete targetRoom.messages[qIdx]._localPendingAt;
      }
    }
    if (data.channel === 'orchestrator') targetRoom.isOrchestratorChild = true;
    if (data.groupId) targetRoom.activeGroupId = data.groupId;
    targetRoom.messageCount = Math.max(targetRoom.messageCount || 0, targetRoom.messages.length);
    liveState.queueCount = renumberQueuedMessages(targetRoom);
    saveChatRoomsToStorage();
  }
  liveState.isRunning = true;
  liveState.optimisticPendingAt = 0;
  liveState.isAdvancingQueue = false;
  targetRoom.status = 'running';
  if (typeof updateInlineChatChipsStatus === 'function') updateInlineChatChipsStatus(targetRoom.id, 'running');
  if (data.jobId) liveState.jobId = data.jobId;
  liveState.taskId = data.taskId || '';
  if (data.asstMsgId) liveState.asstMsgId = data.asstMsgId;
  if (typeof upsertServerActiveRun === 'function') {
    upsertServerActiveRun({ roomId: targetRoom.id, id: targetRoom.id, jobId: data.jobId || '', taskId: data.taskId || undefined, isRunning: true });
  }
  liveState.feed = '생각하는 중…';
  liveState.steps = [];
  liveState.streamText = '';
  liveState.startedAt = data.startedAt || Date.now();
  if (data.model) liveState.model = data.model;
  if (data.effort) liveState.effort = data.effort;
  syncLiveElapsedTimer();
  setAgentAvatarStatus('thinking', '생각하는 중…');
  renderRoomList();
  if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
  if (isCurrentRoom) {
    setOrbState('thinking', liveState.feed);
    renderMessagesForCurrentRoom();
    updateSendButtonState();
  }
  if (typeof updateSubAgentChipsStatus === 'function') {
    updateSubAgentChipsStatus(targetRoom.id, 'running', liveState.feed || '생각하는 중…', targetRoom.title, liveState.taskId || '');
  }
}

function _handleWsTurnQueued(data, targetRoom, liveState, isCurrentRoom) {
  const qPos = data.position || data.queueSize || 1;
  liveState.isRunning = true;
  targetRoom.status = 'running';
  if (!liveState.startedAt) liveState.startedAt = Date.now();
  syncLiveElapsedTimer();
  if (typeof updateSubAgentChipsStatus === 'function') {
    updateSubAgentChipsStatus(targetRoom.id, 'running', '대기열 등록됨', targetRoom.title);
  }
  if (Array.isArray(targetRoom.messages)) {
    const qRole = data.channel === 'task_report' ? 'sub-agent' : 'user';
    if (data.text || data.clientMsgId || data.userMsgId) {
      upsertRoomMessage(targetRoom, {
        id: data.userMsgId || undefined,
        clientMsgId: data.clientMsgId || undefined,
        sender: qRole,
        role: qRole,
        text: data.text || '',
        channel: data.channel || 'web',
        queued: true,
        queuePos: qPos,
        createdAt: data.createdAt || Date.now()
      });
    } else {
      for (let i = targetRoom.messages.length - 1; i >= 0; i--) {
        const m = targetRoom.messages[i];
        if (m && (m.sender === 'user' || m.role === 'user' || m.sender === 'sub-agent' || m.role === 'sub-agent')) {
          m.queued = true;
          m.queuePos = qPos;
          break;
        }
      }
    }
    liveState.queueCount = renumberQueuedMessages(targetRoom);
    saveChatRoomsToStorage();
  }
  showToast(`대기열에 추가되었습니다 (${qPos}번째)`);
  renderRoomList();
  if (isCurrentRoom) {
    if (!liveState.feed) liveState.feed = `답변 생성 중 (대기열 ${qPos}건)`;
    setOrbState('thinking', liveState.feed);
    renderMessagesForCurrentRoom(true);
    updateSendButtonState();
  }
}

function _handleWsTurnSteered(data, targetRoom, liveState, isCurrentRoom, isThreadRoom) {
  if (isCurrentRoom && typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer(targetRoom.id);
  const oldJobId = liveState.jobId ? String(liveState.jobId) : '';
  if (oldJobId && typeof markJobTerminal === 'function') {
    markJobTerminal(oldJobId);
  }
  const steerNow = Date.now();
  liveState.jobId = '';
  liveState.isRunning = true;
  liveState.optimisticPendingAt = steerNow;
  liveState.isAdvancingQueue = false;
  liveState.taskId = data.taskId || '';
  liveState.feed = '방향 전환(steer) 실행 중…';
  liveState.steps = [];
  liveState.streamText = '';
  targetRoom.status = 'running';
  liveState.startedAt = steerNow;
  syncLiveElapsedTimer();
  if (Array.isArray(targetRoom.messages) && (data.text || data.clientMsgId || data.userMsgId)) {
    const sRole = data.channel === 'task_report' ? 'sub-agent' : 'user';
    upsertRoomMessage(targetRoom, {
      id: data.userMsgId || undefined,
      clientMsgId: data.clientMsgId || undefined,
      sender: sRole,
      role: sRole,
      text: data.text || '',
      channel: data.channel || 'web',
      queued: false,
      createdAt: data.createdAt || Date.now()
    }, { clearQueued: true, beforeQueued: true });
    liveState.queueCount = renumberQueuedMessages(targetRoom);
    saveChatRoomsToStorage();
  }
  const supersededAffectedCurrent = _markSupersededSlotInRooms(
    data.supersededTaskId,
    data.supersededSlotMsgId,
    targetRoom ? targetRoom.id : '',
    data.supersededTitle || (targetRoom ? targetRoom.title : '')
  );
  if (data.supersededTaskId) {
    document.querySelectorAll(`.msg-slot-placeholder[data-task-id="${data.supersededTaskId}"]`).forEach(slotCard => {
      const feedEl = slotCard.querySelector('.slot-live-feed-text');
      if (feedEl) feedEl.textContent = '후속 지시(steer)로 방향 전환되었습니다.';
      const spinner = slotCard.querySelector('.spinner');
      if (spinner) spinner.style.display = 'none';
    });
  }
  renderRoomList();
  if (isCurrentRoom || supersededAffectedCurrent) {
    if (isCurrentRoom) {
      setOrbState('thinking', liveState.feed);
      updateSendButtonState();
    }
    renderMessagesForCurrentRoom(isCurrentRoom);
  }
  if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
}

function _handleWsStreamTextUpdate(targetRoom, liveState, isCurrentRoom, isThreadRoom, nextText, activeTaskId = '') {
  const hadStream = Boolean(liveState.streamText && liveState.streamText.trim());
  liveState.isRunning = true;
  if (activeTaskId) liveState.taskId = activeTaskId;
  liveState.streamText = nextText;
  liveState.feed = '답변 작성 중…';
  setAgentAvatarStatus('working', liveState.feed);
  const resolvedTaskId = activeTaskId || liveState.taskId || '';
  if (!hadStream && typeof updateSubAgentChipsStatus === 'function') {
    updateSubAgentChipsStatus(targetRoom.id, 'running', liveState.feed, targetRoom.title, resolvedTaskId);
  } else if (typeof scheduleSubAgentSlotLiveUpdate === 'function') {
    scheduleSubAgentSlotLiveUpdate(targetRoom.id, resolvedTaskId);
  } else if (typeof updateSubAgentChipsStatus === 'function') {
    updateSubAgentChipsStatus(targetRoom.id, 'running', liveState.feed, targetRoom.title, resolvedTaskId);
  }
  if (isCurrentRoom) {
    setOrbState('thinking', liveState.feed);
    updateLiveStreamMarkdownDom(liveState.streamText, targetRoom.id);
    updateLiveFeedDom(liveState.feed);
  }
  if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
}

function _handleWsTurnStreamProgress(data, targetRoom, liveState, isCurrentRoom, isThreadRoom) {
  if (data.jobId && typeof isJobTerminal === 'function' && isJobTerminal(data.jobId)) {
    return true;
  }
  if (data.jobId && liveState.jobId && data.jobId !== liveState.jobId) {
    return true;
  }
  const activeTaskId = String(data.taskId || liveState.taskId || '').trim();
  if (activeTaskId) liveState.taskId = activeTaskId;
  const isDevTask = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(targetRoom) : false;
  const toDisplayFeed = (raw, streaming = false) => (
    isDevTask
      ? raw
      : (typeof getSimpleLoadingFeed === 'function' ? getSimpleLoadingFeed(raw, streaming) : '답변을 준비하고 있어요…')
  );
  if (data.type === 'agent_step') {
    const stepObj = data.step || data;
    liveState.isRunning = true;
    if (!liveState.startedAt) liveState.startedAt = Date.now();
    syncLiveElapsedTimer();
    if (isDevTask) liveState.steps.push(stepObj);
    const isThinking = (stepObj.kind === 'thinking');
    const rawFeed = stepObj.title || (isThinking ? '생각하는 중…' : (stepObj.tool || '도구 실행 중…'));
    liveState.feed = toDisplayFeed(rawFeed, Boolean(liveState.streamText));
    setAgentAvatarStatus(isThinking ? 'thinking' : 'working', liveState.feed);
    if (typeof updateSubAgentChipsStatus === 'function') {
      updateSubAgentChipsStatus(targetRoom.id, 'running', liveState.feed, targetRoom.title, activeTaskId);
    }
    if (isCurrentRoom) {
      setOrbState('thinking', liveState.feed);
      if (isDevTask) appendLiveAgentStepToDom(stepObj);
      updateLiveFeedDom(liveState.feed);
    }
    if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
    return true;
  }
  if (data.type === 'agent_step_update') {
    const stepObj = data.step || {};
    const sIdx = typeof data.stepIndex === 'number' ? data.stepIndex : (liveState.steps.length - 1);
    if (isDevTask && sIdx >= 0 && sIdx < liveState.steps.length) liveState.steps[sIdx] = stepObj;
    if (!liveState.streamText) {
      liveState.feed = isDevTask ? '내용 분석 및 답변 정리 중…' : '답변을 정리하고 있어요…';
    }
    setAgentAvatarStatus('working', liveState.feed);
    if (typeof updateSubAgentChipsStatus === 'function') {
      updateSubAgentChipsStatus(targetRoom.id, 'running', liveState.feed, targetRoom.title, activeTaskId);
    }
    if (isCurrentRoom) {
      setOrbState('thinking', liveState.feed);
      if (isDevTask) updateLiveAgentStepInDom(sIdx, stepObj, liveState.steps);
      updateLiveFeedDom(liveState.feed);
    }
    if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
    return true;
  }
  if (data.type === 'stream_delta') {
    const delta = data.delta || '';
    if (delta) _handleWsStreamTextUpdate(targetRoom, liveState, isCurrentRoom, isThreadRoom, (liveState.streamText || '') + delta, activeTaskId);
    return true;
  }
  if (data.type === 'stream_chunk') {
    const chunkText = data.text || '';
    if (chunkText) _handleWsStreamTextUpdate(targetRoom, liveState, isCurrentRoom, isThreadRoom, chunkText, activeTaskId);
    return true;
  }
  if (data.type === 'progress') {
    liveState.isRunning = true;
    const nextFeed = data.feed || data.text || '';
    if (nextFeed && !liveState.streamText) {
      liveState.feed = toDisplayFeed(nextFeed, false);
    }
    const activeFeed = liveState.feed || '답변을 준비하고 있어요…';
    setAgentAvatarStatus('working', activeFeed);
    if (typeof updateSubAgentChipsStatus === 'function') {
      updateSubAgentChipsStatus(targetRoom.id, 'running', activeFeed, targetRoom.title, activeTaskId);
    }
    if (isCurrentRoom) {
      setOrbState('thinking', activeFeed);
      updateLiveFeedDom(liveState.feed);
    }
    if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
    return true;
  }
  return false;
}

function _handleWsTurnCancelled(data, targetRoom, liveState, isCurrentRoom, isThreadRoom) {
  if (data.steered) {
    if (isCurrentRoom && typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer(targetRoom.id);
    liveState.steps = [];
    liveState.streamText = '';
    if (isCurrentRoom) {
      setOrbState('thinking', liveState.feed || '방향 전환(steer) 실행 중…');
      renderMessagesForCurrentRoom();
    }
    if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
    return;
  }
  const isStaleJob = Boolean(data.jobId && liveState.jobId && data.jobId !== liveState.jobId);
  if (isStaleJob) {
    if (typeof markJobTerminal === 'function') markJobTerminal(data.jobId);
    return;
  }
  if (isCurrentRoom && typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer(targetRoom.id);
  if (data.jobId && typeof markJobTerminal === 'function') {
    markJobTerminal(data.jobId);
  }
  _clearLiveInEvent(targetRoom.id, { markTerminal: true });
  targetRoom.status = 'failed';
  if (typeof updateInlineChatChipsStatus === 'function') updateInlineChatChipsStatus(targetRoom.id, 'failed');
  syncLiveElapsedTimer();
  if (Array.isArray(targetRoom.messages)) {
    targetRoom.messages = targetRoom.messages.filter(m => !(m && m.queued));
    if (data.text || data.msgId) {
      const cancelMsgText = String(data.text || '🛑 사용자에 의해 실행이 중단되었습니다.');
      upsertRoomMessage(targetRoom, {
        id: data.msgId || undefined,
        sender: 'assistant',
        role: 'assistant',
        text: cancelMsgText,
        steps: Array.isArray(data.steps) ? data.steps : [],
        model: data.model || liveState.model || undefined,
        effort: data.effort || liveState.effort || undefined,
        isError: true,
        createdAt: data.createdAt || Date.now()
      }, { beforeQueued: true, updateTimestamp: true });
      targetRoom.preview = cancelMsgText.slice(0, 60);
      targetRoom.messageCount = targetRoom.messages.length;
      targetRoom.updatedAt = data.createdAt || Date.now();
      targetRoom.lastMessageAt = data.createdAt || Date.now();
    }
    saveChatRoomsToStorage();
  }
  setAgentAvatarStatus('idle', '대기 중');
  if (data.sessionTerminated && targetRoom) targetRoom.sessionId = null;
  renderRoomList();
  if (isThreadRoom && typeof renderThreadPanelBody === 'function') renderThreadPanelBody();
  if (isCurrentRoom) {
    setOrbState('idle', '취소됨');
    renderMessagesForCurrentRoom();
    updateSendButtonState();
  }
  const cancelTaskId = String(data.taskId || liveState.taskId || '').trim();
  if (typeof updateSubAgentChipsStatus === 'function') {
    updateSubAgentChipsStatus(targetRoom.id, 'error', '작업 취소됨', targetRoom.title, cancelTaskId);
  }
  if (typeof updateInlineChatChipsStatus === 'function') {
    updateInlineChatChipsStatus(targetRoom.id, 'failed', targetRoom.title);
    if (typeof updateAllInlineChatChips === 'function') updateAllInlineChatChips();
  }
  if (targetRoom && targetRoom.id) {
    document.querySelectorAll(`.msg-slot-placeholder[data-child-room-id="${targetRoom.id}"]`).forEach(slotCard => {
      const cardTid = String(slotCard.getAttribute('data-task-id') || '').trim();
      if (cancelTaskId && cardTid && cardTid !== cancelTaskId) return;
      const feedEl = slotCard.querySelector('.slot-live-feed-text');
      if (feedEl) feedEl.textContent = '🛑 사용자에 의해 실행이 중단되었습니다.';
      const spinner = slotCard.querySelector('.spinner');
      if (spinner) spinner.style.display = 'none';
      const parentCard = slotCard.closest('.nested-sub-agent-card, .sub-agent-slot-row');
      const badgeEl = slotCard.querySelector('.slot-status-pill') || (parentCard ? parentCard.querySelector('.slot-status-pill') : null);
      if (badgeEl) {
        badgeEl.classList.remove('is-running', 'is-queued', 'is-done');
        badgeEl.classList.add('is-error');
        const labelEl = badgeEl.querySelector('.slot-status-label');
        if (labelEl) labelEl.textContent = '중단/취소';
      }
    });
    if (typeof chatRooms !== 'undefined' && Array.isArray(chatRooms)) {
      let anySlotUpdated = false;
      chatRooms.forEach(rm => {
        if (rm && Array.isArray(rm.messages)) {
          rm.messages.forEach(m => {
            if (!m || (!m.isSlotPlaceholder && String(m.text || '').trim())) return;
            const mTid = _getSlotMessageTaskId(m);
            if (cancelTaskId && mTid && mTid !== cancelTaskId) return;
            const matchesTarget = m.bypassedFromRoomId === targetRoom.id ||
              (Array.isArray(m.steps) && m.steps.some(s => s && (s.roomId === targetRoom.id || s.bypassedFromRoomId === targetRoom.id)));
            if (matchesTarget) {
              m.isSlotPlaceholder = false;
              m.isError = true;
              if (!String(m.text || '').trim()) {
                m.text = `🛑 **[${targetRoom.title || targetRoom.id}]** 하위 작업이 취소되었습니다.`;
              }
              if (Array.isArray(m.steps)) {
                m.steps = m.steps.map(s => (s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'))
                  ? { ...s, isSlotPlaceholder: false, status: 'cancelled', reason: '작업 취소됨' }
                  : s);
              }
              anySlotUpdated = true;
            }
          });
        }
      });
      if (anySlotUpdated) {
        saveChatRoomsToStorage();
        if (currentRoomId && currentRoomId !== targetRoom.id) renderMessagesForCurrentRoom();
      }
    }
  }
}

function _getSlotMessageTaskId(m) {
  if (!m || typeof m !== 'object') return '';
  if (m.slotTaskId) return String(m.slotTaskId).trim();
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass') && s.taskId);
    if (bStep && bStep.taskId) return String(bStep.taskId).trim();
  }
  return '';
}

function _reconcileParentSlotsForChild(childRoomId, taskId, replyText, isErr) {
  if (!childRoomId || typeof chatRooms === 'undefined' || !Array.isArray(chatRooms)) return;
  const cleanTaskId = String(taskId || '').trim();
  const fallbackSlotText = replyText || (isErr ? '⚠️ 작업이 중단되었습니다.' : '작업이 정상적으로 완료되었습니다.');
  let hydratedCurrentRoom = false;
  chatRooms.forEach(rm => {
    if (!rm || rm.id === childRoomId || !Array.isArray(rm.messages)) return;
    let rmChanged = false;
    rm.messages.forEach(m => {
      if (!m) return;
      const mTaskId = _getSlotMessageTaskId(m);
      // 동일 하위 방을 재사용하는 다중 슬롯(후속 지시/대기열/steer)에서 taskId가 다르면 절대 다른 슬롯을 덮어쓰지 않는다.
      if (cleanTaskId && mTaskId && mTaskId !== cleanTaskId) return;
      const bypassStep = Array.isArray(m.steps)
        ? m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'))
        : null;
      if (bypassStep && (bypassStep.status === 'superseded' || bypassStep.status === 'cancelled')) return;
      if (bypassStep && bypassStep.status === 'queued' && !cleanTaskId) return;
      const matchesChild = (cleanTaskId && mTaskId === cleanTaskId) ||
        m.bypassedFromRoomId === childRoomId ||
        (Array.isArray(m.steps) && m.steps.some(s => s && (s.roomId === childRoomId || s.bypassedFromRoomId === childRoomId)));
      if (matchesChild && (m.isSlotPlaceholder || !String(m.text || '').trim())) {
        m.isSlotPlaceholder = false;
        m.isError = Boolean(isErr);
        if (!String(m.text || '').trim()) m.text = fallbackSlotText;
        if (Array.isArray(m.steps)) {
          m.steps = m.steps.map(s => (s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'))
            ? { ...s, isSlotPlaceholder: false, status: isErr ? 'error' : 'done', reason: isErr ? '작업 중단' : '정상 완료' }
            : s);
        }
        rmChanged = true;
      }
    });
    if (rmChanged && rm.id === currentRoomId) hydratedCurrentRoom = true;
  });
  if (hydratedCurrentRoom && typeof renderMessagesForCurrentRoom === 'function') {
    renderMessagesForCurrentRoom();
  }
}

function _finalizeSubagentLiveState(subRoomId, taskId, finalStatus) {
  if (!subRoomId) return;
  if (finalStatus !== 'running') {
    _clearLiveInEvent(subRoomId, { markTerminal: true });
    const subRoomObj = typeof getRoomById === 'function' ? getRoomById(subRoomId) : null;
    if (subRoomObj) {
      subRoomObj.status = finalStatus === 'failed' ? 'failed' : 'completed';
    }
  }
  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const cleanTaskId = taskId ? String(taskId).trim() : '';
    latestMasterTasks.forEach(t => {
      if (!t) return;
      const matched = cleanTaskId ? (t.id === cleanTaskId) : (t.roomId === subRoomId);
      if (matched) {
        t.status = finalStatus;
        if (finalStatus !== 'running') t.finishedAt = Date.now() / 1000;
      }
    });
  }
}

function _handleWsTurnResult(data, targetRoom, liveState, isCurrentRoom, isThreadRoom) {
  const isDelegationResult = data.turnType === 'delegation_result';
  const isStaleJobResult = Boolean(
    !isDelegationResult &&
    liveState.isRunning &&
    liveState.jobId &&
    data.jobId &&
    data.jobId !== liveState.jobId
  );
  if (isStaleJobResult) {
    if (data.jobId && typeof markJobTerminal === 'function') {
      markJobTerminal(data.jobId);
    }
    return;
  }
  if (isCurrentRoom && typeof flushLiveStreamBuffer === 'function') flushLiveStreamBuffer(targetRoom.id);
  const replyText = data.text || data.result || '';
  const finalSteps = filterToolSteps((Array.isArray(data.steps) && data.steps.length > 0) ? data.steps : (isDelegationResult ? [] : [...liveState.steps]));
  const remainingQueued = getQueuedMessagesCount(targetRoom);

  if (!isDelegationResult && data.jobId && typeof markJobTerminal === 'function') {
    markJobTerminal(data.jobId);
  }

  if (typeof updateSubAgentChipsStatus === 'function') {
    const isErr = Boolean(data.error || (replyText && (replyText.startsWith('⚠️ 오류') || replyText.includes('도구 실행 실패'))));
    const resTaskId = String(data.taskId || liveState.taskId || '').trim();
    if (!isDelegationResult) {
      const resStatus = isErr ? 'error' : (remainingQueued > 0 ? 'running' : 'done');
      const resReason = isErr ? (data.error || '오류 발생') : (remainingQueued > 0 ? '다음 질문 실행 중...' : '정상 완료');
      updateSubAgentChipsStatus(targetRoom.id, resStatus, resReason, targetRoom.title, resTaskId);
    }
    if (data.bypassedFromRoomId) {
      updateSubAgentChipsStatus(
        data.bypassedFromRoomId,
        data.isSuccess === false ? 'error' : 'done',
        data.isSuccess === false ? (data.error || '오류 발생') : '정상 완료',
        data.subagentTitle || '',
        resTaskId
      );
    }
    if (Array.isArray(data.delegatedRooms)) {
      data.delegatedRooms.forEach(item => {
        if (item) updateSubAgentChipsStatus(item.roomId, item.status || 'done', item.reason || '정상 완료', item.title, item.taskId);
      });
    }
  }

  if (!isDelegationResult) {
    targetRoom.status = remainingQueued > 0 ? 'running' : (data.interrupted ? 'failed' : 'completed');
    _finishLiveInEvent(targetRoom.id, remainingQueued);
  }

  if (data.bypassedFromRoomId) {
    _finalizeSubagentLiveState(data.bypassedFromRoomId, data.taskId, data.isSuccess === false ? 'failed' : 'done');
  }
  if (Array.isArray(data.delegatedRooms)) {
    data.delegatedRooms.forEach(item => {
      if (item && item.roomId) {
        const st = (item.status === 'error' || item.status === 'failed') ? 'failed' : (item.status || 'done');
        _finalizeSubagentLiveState(item.roomId, item.taskId, st);
      }
    });
  }

  if (typeof updateInlineChatChipsStatus === 'function') {
    if (!isDelegationResult) {
      updateInlineChatChipsStatus(targetRoom.id, remainingQueued > 0 ? 'running' : 'done');
    }
    if (data.bypassedFromRoomId) {
      updateInlineChatChipsStatus(data.bypassedFromRoomId, data.isSuccess === false ? 'failed' : 'done', data.subagentTitle || '');
    }
    if (Array.isArray(data.delegatedRooms)) {
      data.delegatedRooms.forEach(item => {
        if (item && item.roomId) {
          const st = (item.status === 'error' || item.status === 'failed') ? 'failed' : (item.status || 'done');
          updateInlineChatChipsStatus(item.roomId, st, item.title || '');
        }
      });
    }
    if (typeof updateAllInlineChatChips === 'function') updateAllInlineChatChips();
    if (Array.isArray(data.activeRuns) && typeof applyActiveRunsSnapshot === 'function') {
      applyActiveRunsSnapshot(data.activeRuns, true, { skipCurrentRoomRender: targetRoom.id === currentRoomId });
    }
    if (typeof loadMasterTasksFromServer === 'function') loadMasterTasksFromServer();
  }

  if (!isDelegationResult && targetRoom && targetRoom.id) {
    const childIsErr = Boolean(data.interrupted || data.isSuccess === false || data.error || (replyText && (replyText.startsWith('⚠️') || replyText.startsWith('🛑'))));
    _reconcileParentSlotsForChild(targetRoom.id, data.taskId, replyText, childIsErr);
  }
  syncLiveElapsedTimer();
  const isTargetStillRunning = Boolean(liveState.isRunning);
  setAgentAvatarStatus(isTargetStillRunning ? 'thinking' : 'idle', isTargetStillRunning ? (liveState.feed || '실행 중…') : '대기 중');

  const wasCurrentRoom = (targetRoom.id === currentRoomId);
  if (data.groupId) targetRoom.activeGroupId = data.groupId;
  if (data.sessionId) {
    const oldRoomId = targetRoom.id;
    targetRoom.sessionId = data.sessionId;
    targetRoom.isNewSession = false;
    if (data.parentAgentId) targetRoom.parentAgentId = data.parentAgentId;
    const isOrchRoom = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined')
      ? ORCHESTRATOR_ROOM_IDS.includes(oldRoomId)
      : (oldRoomId === CORE_ROOM_ID || oldRoomId === '__expert_vault__' || oldRoomId === '__expert_coding__');
    if (!isOrchRoom) {
      if (!String(oldRoomId || '').startsWith('room-')) {
        targetRoom.id = data.sessionId;
        if (wasCurrentRoom) {
          currentRoomId = data.sessionId;
          if (typeof syncRoomHistory === 'function') syncRoomHistory(currentRoomId, 'replace');
        }
      }
      if (oldRoomId !== data.sessionId && roomLiveStates[oldRoomId]) {
        roomLiveStates[data.sessionId] = roomLiveStates[oldRoomId];
        delete roomLiveStates[oldRoomId];
      }
    }
  }

  if (Array.isArray(targetRoom.messages) && targetRoom.messages.length > 0) {
    const lastMsg = targetRoom.messages[targetRoom.messages.length - 1];
    const lastRole = lastMsg ? (lastMsg.sender || lastMsg.role || '') : '';
    const isLastSlot = Boolean(
      lastMsg && (
        lastMsg.channel === 'thread_bypass' ||
        lastMsg.isSlotPlaceholder ||
        (Array.isArray(lastMsg.steps) && lastMsg.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
      )
    );
    if (lastRole === 'assistant' && !String(lastMsg.text || '').trim() && !isLastSlot) {
      targetRoom.messages.pop();
    }
  }

  const resolvedMsgId = data.msgId || data.slotMsgId || undefined;
  if (!resolvedMsgId && data.taskId && Array.isArray(targetRoom.messages)) {
    const slotByTask = targetRoom.messages.find(m => m && (m.slotTaskId === data.taskId || (Array.isArray(m.steps) && m.steps.some(s => s && s.taskId === data.taskId))));
    if (slotByTask && slotByTask.id) data.msgId = slotByTask.id;
  }

  upsertRoomMessage(targetRoom, {
    id: data.msgId || data.slotMsgId || undefined,
    role: 'assistant',
    sender: 'assistant',
    channel: data.turnType === 'delegation_result' ? 'thread_bypass' : (data.channel || undefined),
    text: replyText,
    steps: finalSteps,
    isSlotPlaceholder: false,
    slotTaskId: data.taskId || undefined,
    bypassedFromRoomId: data.bypassedFromRoomId || undefined,
    agentName: data.agentName || undefined,
    subagentTitle: data.subagentTitle || undefined,
    turnType: data.turnType || undefined,
    delegatedRooms: Array.isArray(data.delegatedRooms) ? data.delegatedRooms : undefined,
    model: data.model,
    effort: data.effort,
    groupId: data.groupId || targetRoom.activeGroupId || undefined,
    sessionId: data.sessionId || undefined,
    elapsedSeconds: data.elapsedSeconds,
    createdAt: data.createdAt || Date.now()
  }, { beforeQueued: true, updateTimestamp: true });
  targetRoom.messageCount = targetRoom.messages.length;
  targetRoom.updatedAt = Date.now();
  targetRoom.lastMessageAt = data.createdAt || Date.now();
  const notifyLevel = data.notifyLevel || (data.silentNotification ? 'silent' : 'alert');
  const isSilent = notifyLevel === 'silent' || Boolean(data.silentNotification);
  const isChildRoom = Boolean(targetRoom && (targetRoom.isOrchestratorChild || targetRoom.parentAgentId));

  if (targetRoom.id === currentRoomId) {
    if (typeof markRoomAndTasksReadOptimistic === 'function') {
      markRoomAndTasksReadOptimistic(targetRoom.id);
    } else {
      targetRoom.unread = false;
    }
  } else if (!isSilent && (!isChildRoom || isDelegationResult)) {
    targetRoom.unread = true;
  }
  sortChatRooms();
  saveChatRoomsToStorage();
  renderRoomList();
  if (isThreadRoom && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
    if (!targetRoom.historyLoaded && typeof loadChatHistoryFromServer === 'function') {
      loadChatHistoryFromServer(targetRoom.id, targetRoom.sessionId || null).catch(() => {});
    }
  }

  if (targetRoom.id === currentRoomId) {
    const keepThinking = Boolean(liveState.isRunning);
    setOrbState(keepThinking ? 'thinking' : 'idle', keepThinking ? (liveState.feed || '생각하는 중…') : '답변 완료');
    renderMessagesForCurrentRoom();
    updateSessionBar();
    updateSendButtonState();
  } else if (!isSilent && (!isChildRoom || isDelegationResult)) {
    const cleanTitle = typeof _extractCleanNotificationName === 'function'
      ? (_extractCleanNotificationName(targetRoom.title) || targetRoom.title)
      : targetRoom.title;
    const toastTitle = isDelegationResult
      ? `${cleanTitle} · 하위 작업 완료`
      : `${cleanTitle} · 답변 도착`;
    showToast(toastTitle, { roomId: targetRoom.id });
  }

  if (!isSilent && (!isChildRoom || isDelegationResult) && typeof handleAgentResponseNotification === 'function') {
    handleAgentResponseNotification(targetRoom, replyText, {
      turnType: data.turnType,
      agentName: data.agentName,
      subagentTitle: data.subagentTitle,
      isBypass: Boolean(data.bypassedFromRoomId || isDelegationResult),
      msgId: data.msgId || data.slotMsgId || '',
    });
  }

  const ttsMode = getTtsMode();
  const wasVoiceTurn = Boolean(data.voiceMode);
  const shouldPlayTts = !isSilent && (ttsMode === 'always' || (ttsMode === 'voice_only' && wasVoiceTurn));
  // STT가 활성화된 상태에서는 하울링/에코로 입력 버퍼가 오염되지 않도록 자동 TTS 낭독을 건너뜀
  if (isCurrentRoom && data.speechText && shouldPlayTts && !isVoiceRecording) {
    playTts(data.speechText);
  }
}

function _handleWsTurnError(data, targetRoom, liveState, isCurrentRoom) {
  const isStaleJob = Boolean(data.jobId && liveState.jobId && data.jobId !== liveState.jobId);
  if (isStaleJob) {
    if (typeof markJobTerminal === 'function') markJobTerminal(data.jobId);
    return;
  }
  const errMsg = '⚠️ ' + (data.message || data.error || '실행 중 오류가 발생했습니다.');
  const remainingQueued = getQueuedMessagesCount(targetRoom);
  if (data.jobId && typeof markJobTerminal === 'function') markJobTerminal(data.jobId);
  targetRoom.status = remainingQueued > 0 ? 'running' : 'failed';
  if (typeof updateInlineChatChipsStatus === 'function') {
    updateInlineChatChipsStatus(targetRoom.id, remainingQueued > 0 ? 'running' : 'failed');
  }
  _finishLiveInEvent(targetRoom.id, remainingQueued);

  if (targetRoom && targetRoom.id) {
    _reconcileParentSlotsForChild(targetRoom.id, data.taskId, errMsg, true);
  }
  syncLiveElapsedTimer();
  setAgentAvatarStatus(remainingQueued > 0 ? 'thinking' : 'idle', remainingQueued > 0 ? '다음 질문 준비 중…' : '오류 발생');

  upsertRoomMessage(targetRoom, {
    id: data.msgId || undefined,
    sender: 'assistant',
    role: 'assistant',
    text: errMsg,
    steps: [],
    isError: true,
    createdAt: data.createdAt || Date.now()
  }, { beforeQueued: true, updateTimestamp: true });
  saveChatRoomsToStorage();
  renderRoomList();
  if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (targetRoom.id === currentThreadRoomId || targetRoom.sessionId === currentThreadRoomId) && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
  }

  const notifyLevel = data.notifyLevel || (data.silentNotification ? 'silent' : 'alert');
  const isSilent = notifyLevel === 'silent' || Boolean(data.silentNotification);
  const isDelegationResult = data.turnType === 'delegation_result';
  const isChildRoom = Boolean(targetRoom && (targetRoom.isOrchestratorChild || targetRoom.parentAgentId));

  if (isCurrentRoom) {
    setOrbState('idle', '오류 발생');
    renderMessagesForCurrentRoom();
    updateSendButtonState();
  } else if (!isSilent && (!isChildRoom || isDelegationResult)) {
    const cleanTitle = typeof _extractCleanNotificationName === 'function'
      ? (_extractCleanNotificationName(targetRoom.title) || targetRoom.title)
      : targetRoom.title;
    showToast(`${cleanTitle} · 실행 오류`, { roomId: targetRoom.id, isError: true });
  }
  if (!isSilent && (!isChildRoom || isDelegationResult) && typeof handleAgentResponseNotification === 'function') {
    handleAgentResponseNotification(targetRoom, errMsg, {
      isError: true,
      turnType: data.turnType,
      agentName: data.agentName,
      subagentTitle: data.subagentTitle,
      isBypass: Boolean(data.bypassedFromRoomId || isDelegationResult),
      msgId: data.msgId || '',
    });
  }
}

function _handleWsTurnContainerOrTitle(data) {
  if (data.type === 'turn_title' && data.roomId && data.groupId && data.title) {
    const tRoom = getRoomById(data.roomId);
    if (tRoom) {
      if (!tRoom.turnTitles) tRoom.turnTitles = {};
      tRoom.turnTitles[data.groupId] = data.title;
      if (Array.isArray(tRoom.messages)) {
        tRoom.messages.forEach(m => {
          if (m && (m.groupId === data.groupId || m.group_id === data.groupId)) m.turnTitle = data.title;
        });
      }
      saveChatRoomsToStorage();
    }
    if (data.roomId === currentRoomId) {
      document.querySelectorAll(`.chat-turn-container[data-group-id="${data.groupId}"]`).forEach(el => {
        el.setAttribute('data-turn-preview', data.title);
        const previewEl = el.querySelector('.turn-query-preview');
        if (previewEl) previewEl.textContent = data.title;
      });
    }
  } else if (data.type === 'subagent_bypass_summary' && data.roomId && data.summaryText) {
    const tRoom = getRoomById(data.roomId);
    let targetMsg = null;
    if (tRoom && Array.isArray(tRoom.messages)) {
      if (data.msgId) {
        targetMsg = tRoom.messages.find(m => m && m.id === data.msgId) || null;
      }
      if (!targetMsg && data.taskId) {
        targetMsg = tRoom.messages.find(m => m && (m.slotTaskId === data.taskId || (Array.isArray(m.steps) && m.steps.some(s => s && s.taskId === data.taskId)))) || null;
      }
      if (targetMsg) {
        targetMsg.summaryText = data.summaryText;
        if (Array.isArray(data.steps) && data.steps.length > 0) {
          targetMsg.steps = data.steps;
        } else if (Array.isArray(targetMsg.steps)) {
          const bStep = targetMsg.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
          if (bStep) bStep.summaryText = data.summaryText;
        }
      }
    }
    if (data.roomId === currentRoomId && targetMsg) {
      const msgRow = targetMsg.id ? document.querySelector(`.msg[data-msg-id="${targetMsg.id}"]`) : null;
      const mdEl = msgRow ? msgRow.querySelector('.md.sub-agent-md') : null;
      if (mdEl && typeof populateCollapsibleSubAgentMarkdownDom === 'function') {
        populateCollapsibleSubAgentMarkdownDom(mdEl, targetMsg, targetMsg.text || '');
      } else if (typeof renderMessagesForCurrentRoom === 'function') {
        renderMessagesForCurrentRoom();
      }
    }
  } else if (data.type === 'container_assigned' && data.roomId && (data.scope === 'turn' || data.newContainerId || data.newGroupId || data.msgIds)) {
    handleTurnContainerAssigned(data);
  } else if (data.type === 'turn_reanchored' && data.roomId && (data.newGroupId || data.newContainerId)) {
    handleTurnContainerAssigned(data);
  }
}

function handleRoomTopicContainerAssigned(data) {
  const targetId = String(data.roomId || '').trim();
  const room = targetId ? getRoomById(targetId) : null;
  if (!room) return;
  const newCid = data.containerId || null;
  room.containerId = newCid;
  room.containerTitle = data.containerTitle || null;
  room.containerMeta = data.containerMeta || data.classificationMeta || null;
  if (newCid && data.containerTitle && Array.isArray(chatRooms)) {
    chatRooms.forEach(r => {
      if (r && r.id !== targetId && r.containerId === newCid) {
        r.containerTitle = data.containerTitle;
      }
    });
  }

  // 접혀 있던 주제 컨테이너로 병합 시 자동 펼침 + 하이라이트 표시
  if (newCid && typeof window !== 'undefined') {
    if (window._topicContainerCollapsedMap) {
      Object.keys(window._topicContainerCollapsedMap).forEach(k => {
        if (k.endsWith(`__${newCid}`)) {
          window._topicContainerCollapsedMap[k] = false;
        }
      });
    }
    window._justMergedSidebarRoom = {
      roomId: targetId,
      containerId: newCid,
      isMerge: Boolean(data.isMerge),
      at: Date.now(),
    };
  }
  saveChatRoomsToStorage();
  if (typeof scheduleSidebarRenderForContainer === 'function') {
    scheduleSidebarRenderForContainer();
  } else {
    renderRoomList();
  }
}

function handleTurnContainerAssigned(data) {
  const newCid = data.newContainerId || data.newGroupId || data.containerId;
  if (!data.roomId || !newCid) return;
  const oldCid = data.oldContainerId || data.oldGroupId || null;
  const resolvedTitle = data.containerTitle || data.turnTitle || null;
  const tRoom = getRoomById(data.roomId);
  const msgIdSet = new Set(Array.isArray(data.msgIds) ? data.msgIds : []);

  let firstTop = null;
  let hasExistingTarget = false;
  if (data.roomId === currentRoomId && typeof document !== 'undefined') {
    const existingTarget = document.querySelector(`.chat-turn-container[data-container-id="${newCid}"]`);
    hasExistingTarget = Boolean(existingTarget);
    let sourceEl = null;
    if (msgIdSet.size > 0) {
      for (const mid of msgIdSet) {
        const msgNode = document.querySelector(`.msg[data-msg-id="${mid}"]`);
        if (msgNode) {
          sourceEl = msgNode;
          break;
        }
      }
    }
    if (!sourceEl && oldCid) {
      sourceEl = document.querySelector(`.chat-turn-container[data-container-id="${oldCid}"]`);
    }
    if (!sourceEl) {
      sourceEl = document.querySelector('.chat-turn-container.is-pending-container:last-of-type');
    }
    if (sourceEl) {
      firstTop = sourceEl.getBoundingClientRect().top;
    }
  }

  if (tRoom) {
    if (Array.isArray(tRoom.messages)) {
      tRoom.messages.forEach(m => {
        if (!m) return;
        const mCid = m.containerId || m.groupId || m.group_id || null;
        const matchById = Boolean(m.id && msgIdSet.has(m.id));
        const matchByOldCid = Boolean(oldCid && mCid === oldCid);
        const matched = Boolean(matchById || matchByOldCid);
        if (matched || (resolvedTitle && mCid === newCid)) {
          if (matched) {
            m.groupId = newCid;
            m.containerId = newCid;
            if (data.classificationMeta) m.classificationMeta = data.classificationMeta;
          }
          if (resolvedTitle) {
            m.turnTitle = resolvedTitle;
            m.containerTitle = resolvedTitle;
          }
        }
      });
    }
    if (resolvedTitle) {
      if (!tRoom.turnTitles) tRoom.turnTitles = {};
      tRoom.turnTitles[newCid] = resolvedTitle;
    }
    if (!tRoom.activeGroupId || tRoom.activeGroupId === oldCid) {
      tRoom.activeGroupId = newCid;
    }
    const tLive = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[tRoom.id] : null;
    if (tLive && (!tLive.replyGroupId || tLive.replyGroupId === oldCid)) {
      tLive.replyGroupId = newCid;
    }
    if (typeof setTurnCollapsed === 'function') {
      setTurnCollapsed(tRoom.id, `turn_g_${newCid}`, false);
    }
    saveChatRoomsToStorage();
  }
  if (data.roomId === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
    if (typeof window !== 'undefined') {
      window._pendingContainerMergeAnim = {
        roomId: data.roomId,
        containerId: newCid,
        msgIds: Array.from(msgIdSet),
        firstTop,
        isMerge: Boolean(data.isMerge || hasExistingTarget),
      };
    }
    renderMessagesForCurrentRoom(false);
    if (resolvedTitle && typeof document !== 'undefined') {
      const turnEls = document.querySelectorAll(`.chat-turn-container[data-group-id="${newCid}"]`);
      turnEls.forEach(el => {
        el.setAttribute('data-turn-preview', resolvedTitle);
        const previewEl = el.querySelector('.turn-query-preview');
        if (previewEl) previewEl.textContent = resolvedTitle;
      });
    }
  }
}
