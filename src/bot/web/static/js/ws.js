// ─── WebSocket ───
let wsInitialConnected = false;
let _wsReconnectTimer = null;
let _connBannerTimer = null;
let _wsReconnectDelayMs = 1500;
const WS_RECONNECT_MAX_DELAY_MS = 8000;
const CONN_BANNER_DELAY_MS = 1200;
const pendingChatQueue = [];
let _sseFallbackSource = null;

function _disconnectSseFallback() {
  if (_sseFallbackSource) {
    try { _sseFallbackSource.close(); } catch (_) {}
    _sseFallbackSource = null;
  }
}

function _connectSseFallback() {
  if (_sseFallbackSource || typeof EventSource !== 'function') return;
  if (socket && socket.readyState === WebSocket.OPEN) return;
  try {
    const token = typeof getGatewayToken === 'function' ? getGatewayToken() : '';
    const sseUrl = '/api/stream/events' + (token ? `?token=${encodeURIComponent(token)}` : '');
    const es = new EventSource(sseUrl);
    _sseFallbackSource = es;

    const dispatchSse = (ev) => {
      if (socket && socket.readyState === WebSocket.OPEN) {
        _disconnectSseFallback();
        return;
      }
      try {
        const parsed = JSON.parse(ev.data);
        if (parsed && parsed.type === 'snapshot' && Array.isArray(parsed.activeRuns)) {
          if (typeof applyActiveRunsSnapshot === 'function') {
            applyActiveRunsSnapshot(parsed.activeRuns, true);
          }
          return;
        }
        if (parsed && typeof handleWsEvent === 'function') {
          handleWsEvent(parsed);
        }
      } catch (_) {}
    };

    ['snapshot', 'stream_delta', 'stream_chunk', 'agent_step', 'agent_step_update', 'progress', 'result', 'cancelled'].forEach(evName => {
      es.addEventListener(evName, dispatchSse);
    });
    es.onerror = () => {
      if (socket && socket.readyState === WebSocket.OPEN) {
        _disconnectSseFallback();
      }
    };
  } catch (_) {}
}

function _clearWsTimers() {
  if (_wsReconnectTimer) {
    clearTimeout(_wsReconnectTimer);
    _wsReconnectTimer = null;
  }
  if (_connBannerTimer) {
    clearTimeout(_connBannerTimer);
    _connBannerTimer = null;
  }
}

function connectWs() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  if (_wsReconnectTimer) {
    clearTimeout(_wsReconnectTimer);
    _wsReconnectTimer = null;
  }
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const token = getGatewayToken();
  const wsUrl = `${protocol}//${location.host}/ws` + (token ? `?token=${encodeURIComponent(token)}` : '');
  socket = new WebSocket(wsUrl);

  socket.onopen = () => {
    _disconnectSseFallback();
    if (typeof addBreadcrumb === 'function') addBreadcrumb('ws', 'WebSocket 연결 수립');
    _clearWsTimers();
    _wsReconnectDelayMs = 1500;
    _lastWsStatusSeq = 0;
    Object.keys(_lastWsProgressSeqByRoom).forEach(k => { delete _lastWsProgressSeqByRoom[k]; });
    const banner = document.getElementById('conn-banner');
    if (banner) banner.classList.remove('show');
    if (wsInitialConnected) {
      loadChatRoomsFromServer(false, true);
      if (typeof fetchAgyUsage === 'function') {
        fetchAgyUsage(false);
      }
    }
    wsInitialConnected = true;
    const curRoom = getCurrentRoom();
    const curLive = curRoom ? roomLiveStates[curRoom.id] : null;
    if (curLive && curLive.isRunning) {
      setOrbState('thinking', curLive.feed || '생각하는 중…');
    } else {
      setOrbState('idle', '준비 완료');
    }
    while (pendingChatQueue.length > 0 && socket && socket.readyState === WebSocket.OPEN) {
      const queued = pendingChatQueue.shift();
      sendUserMessage(queued.text, queued.isVoiceTurn, {
        targetRoomId: queued.roomId,
        skipFocus: Boolean(queued.roomId && queued.roomId !== currentRoomId),
        sendOptions: queued.sendOptions || null,
        replyContext: queued.replyContext || null,
        directSubRoom: Boolean(queued.directSubRoom),
      });
    }
  };

  socket.onmessage = (event) => {
    try {
      handleWsEvent(JSON.parse(event.data));
    } catch (_) {}
  };

  socket.onclose = (e) => {
    _connectSseFallback();
    if (typeof addBreadcrumb === 'function') addBreadcrumb('ws_close', `소켓 연결 해제 (code=${e?.code || 'unknown'}, clean=${e?.wasClean})`);
    if (!_connBannerTimer) {
      _connBannerTimer = setTimeout(() => {
        _connBannerTimer = null;
        if (!socket || socket.readyState !== WebSocket.OPEN) {
          const banner = document.getElementById('conn-banner');
          if (banner) banner.classList.add('show');
        }
      }, CONN_BANNER_DELAY_MS);
    }
    setAgentAvatarStatus('offline', '재연결 중…');
    if (!_wsReconnectTimer) {
      const delay = _wsReconnectDelayMs;
      _wsReconnectDelayMs = Math.min(WS_RECONNECT_MAX_DELAY_MS, Math.round(_wsReconnectDelayMs * 1.6));
      _wsReconnectTimer = setTimeout(() => {
        _wsReconnectTimer = null;
        connectWs();
      }, delay);
    }
  };

  socket.onerror = () => {
    if (typeof addBreadcrumb === 'function') addBreadcrumb('ws_error', '소켓 오류 발생');
  };
}

function setOrbState(state, label) {
  const orb = document.getElementById('voice-orb');
  if (orb) {
    orb.className = 'state-dot ' + (state || 'idle');
    if (label) orb.title = label;
  }
  const liveFeedEl = document.getElementById('live-feed-text');
  if (liveFeedEl && label && state === 'thinking') {
    liveFeedEl.innerText = label;
  }
  updateComposerStatusBar(state, label);
}

function getQueuedMessagesCount(room) {
  if (!room || !Array.isArray(room.messages)) return 0;
  return room.messages.filter(m => m && m.queued).length;
}

function insertMessageBeforeQueued(room, msgObj) {
  if (!room) return;
  if (!Array.isArray(room.messages)) room.messages = [];
  const insertIdx = findOrderedInsertIndex(room.messages, msgObj);
  room.messages.splice(insertIdx, 0, msgObj);
}

function getNumericMessageId(msgObj) {
  if (!msgObj || msgObj.id === undefined || msgObj.id === null || msgObj.id === '') return null;
  const num = Number(msgObj.id);
  return Number.isFinite(num) && num > 0 ? num : null;
}

function findOrderedInsertIndex(messages, msgObj) {
  const firstQueuedIdx = messages.findIndex(m => m && m.queued);
  const limit = firstQueuedIdx !== -1 ? firstQueuedIdx : messages.length;
  const newId = getNumericMessageId(msgObj);
  if (newId !== null) {
    for (let i = 0; i < limit; i++) {
      const m = messages[i];
      const existingId = getNumericMessageId(m);
      if (existingId !== null && existingId > newId) {
        return i;
      }
      // 아직 서버 ID를 부여받지 못한 낙관적(in-flight) 전송 메시지는
      // 이미 DB ID가 확정된 이전 턴의 메시지들보다 항상 뒤에 머물러야 점프가 발생하지 않는다.
      if (existingId === null && m && !m.queued && m.clientMsgId && m !== msgObj) {
        return i;
      }
    }
  }
  return limit;
}

function upsertRoomMessage(room, msgObj, options = {}) {
  if (!room || !msgObj || typeof msgObj !== 'object') return null;
  if (!Array.isArray(room.messages)) room.messages = [];
  room._mutatedSeq = (room._mutatedSeq || 0) + 1;

  const incId = (msgObj.id !== undefined && msgObj.id !== null && msgObj.id !== '') ? msgObj.id : null;
  const incClientId = msgObj.clientMsgId ? String(msgObj.clientMsgId).trim() : null;
  const incRole = msgObj.sender || msgObj.role || 'assistant';
  const incText = String(msgObj.text || '').trim();

  let matchIdx = -1;
  if (incId !== null) {
    matchIdx = room.messages.findIndex(m => m && m.id === incId);
  }
  if (matchIdx === -1 && incClientId) {
    matchIdx = room.messages.findIndex(m => m && m.clientMsgId === incClientId);
  }
  if (matchIdx === -1 && incRole !== 'assistant' && incText) {
    for (let i = room.messages.length - 1; i >= 0; i--) {
      const m = room.messages[i];
      if (!m) continue;
      const mRole = m.sender || m.role || 'assistant';
      if (mRole !== incRole) continue;
      const mClientId = m.clientMsgId ? String(m.clientMsgId).trim() : null;
      if (incClientId && mClientId && incClientId !== mClientId) continue;
      const mHasId = (m.id !== undefined && m.id !== null && m.id !== '');
      const sameUnidentified = (!mHasId && !mClientId) || (incId !== null && !mHasId) || Boolean(m.queued && !incClientId);
      if (sameUnidentified && String(m.text || '').trim() === incText) {
        matchIdx = i;
        break;
      }
    }
  }

  if (matchIdx !== -1) {
    const existing = room.messages[matchIdx];
    if (incId !== null) existing.id = incId;
    if (incClientId) existing.clientMsgId = incClientId;
    if (incText && (!String(existing.text || '').trim() || incText.length >= String(existing.text || '').trim().length)) {
      existing.text = msgObj.text;
    }
    if (msgObj.channel) existing.channel = msgObj.channel;
    if (msgObj.role) existing.role = msgObj.role;
    if (msgObj.sender) existing.sender = msgObj.sender;
    if (Array.isArray(msgObj.steps) && msgObj.steps.length > 0) existing.steps = msgObj.steps;
    if (msgObj.summaryText) existing.summaryText = msgObj.summaryText;
    if (Array.isArray(msgObj.attachments) && msgObj.attachments.length > 0) existing.attachments = msgObj.attachments;
    if (msgObj.model) existing.model = msgObj.model;
    if (msgObj.effort !== undefined && msgObj.effort !== null) existing.effort = msgObj.effort;
    if (msgObj.elapsedSeconds !== undefined) existing.elapsedSeconds = msgObj.elapsedSeconds;
    if (msgObj.isError !== undefined) existing.isError = msgObj.isError;
    if (msgObj.isSlotPlaceholder !== undefined) existing.isSlotPlaceholder = msgObj.isSlotPlaceholder;
    if (msgObj.slotTaskId) existing.slotTaskId = msgObj.slotTaskId;
    if (msgObj.bypassedFromRoomId) existing.bypassedFromRoomId = msgObj.bypassedFromRoomId;
    if (msgObj.agentName) existing.agentName = msgObj.agentName;
    if (msgObj.subagentTitle) existing.subagentTitle = msgObj.subagentTitle;
    if (msgObj.groupId && !existing.groupId) existing.groupId = msgObj.groupId;
    if (msgObj.containerId && !existing.containerId) existing.containerId = msgObj.containerId;
    if (msgObj.replyMeta && typeof msgObj.replyMeta === 'object') {
      existing.replyMeta = { ...(existing.replyMeta || {}), ...msgObj.replyMeta };
    }
    if (msgObj.classificationMeta && typeof msgObj.classificationMeta === 'object') {
      existing.classificationMeta = { ...(existing.classificationMeta || {}), ...msgObj.classificationMeta };
    }
    if (Array.isArray(msgObj.delegatedRooms) && msgObj.delegatedRooms.length > 0) {
      existing.delegatedRooms = msgObj.delegatedRooms;
    }
    if (msgObj.turnType) existing.turnType = msgObj.turnType;
    if (msgObj.createdAt && (!existing.createdAt || options.updateTimestamp)) {
      existing.createdAt = msgObj.createdAt;
    }

    if (options.clearQueued) {
      delete existing.queued;
      delete existing.queuePos;
      delete existing._localPendingAt;
    } else if (msgObj.queued === true) {
      existing.queued = true;
      if (msgObj.queuePos) existing.queuePos = msgObj.queuePos;
    }

    if (!existing.queued && (options.beforeQueued || incId !== null)) {
      const targetIdx = findOrderedInsertIndex(room.messages, existing);
      if (targetIdx !== matchIdx && targetIdx !== matchIdx + 1) {
        room.messages.splice(matchIdx, 1);
        const adjustedIdx = targetIdx > matchIdx ? targetIdx - 1 : targetIdx;
        room.messages.splice(adjustedIdx, 0, existing);
      }
    }
    return existing;
  }

  const newMsg = { ...msgObj };
  if (incId === null) delete newMsg.id;
  if (!incClientId) delete newMsg.clientMsgId;
  if (!newMsg.queued && (options.beforeQueued || incId !== null)) {
    insertMessageBeforeQueued(room, newMsg);
  } else {
    room.messages.push(newMsg);
  }
  return newMsg;
}

function renumberQueuedMessages(room) {
  if (!room || !Array.isArray(room.messages)) return 0;
  let pos = 1;
  room.messages.forEach(m => {
    if (m && m.queued) m.queuePos = pos++;
  });
  return pos - 1;
}

function updateComposerStatusBar(state, label) {
  const bar = document.getElementById('composer-status-bar');
  const content = document.getElementById('composer-status-content');
  const actionBtn = document.getElementById('composer-status-action');
  if (!bar || !content || !actionBtn) return;

  const curRoom = getCurrentRoom();
  const queuedCount = getQueuedMessagesCount(curRoom);

  if (isVoiceRecording || state === 'listening') {
    const isManualVoice = (typeof getVoiceSendMode === 'function') ? getVoiceSendMode() === 'manual' : true;
    const defaultLabel = isManualVoice
      ? '음성 누적 중… "전송" 말하기 또는 전송 버튼'
      : '음성 인식 중… 말씀이 끝나면 자동 전송됩니다';
    bar.classList.add('show');
    bar.classList.remove('queued-mode');
    content.innerHTML = `<span class="voice-wave"><span></span><span></span><span></span><span></span></span><span>${escapeHtml(label || defaultLabel)}</span>`;
    actionBtn.innerText = isManualVoice ? '전송' : '완료';
    actionBtn.style.display = 'inline-flex';
  } else if (state === 'speaking' || (currentAudio && !currentAudio.paused)) {
    bar.classList.add('show');
    bar.classList.remove('queued-mode');
    const qSuffix = queuedCount > 0 ? ` · 대기열 ${queuedCount}건 대기 중` : '';
    content.innerHTML = `${ICONS.volume}<span>${escapeHtml((label || '음성으로 답변을 읽는 중…') + qSuffix)}</span>`;
    actionBtn.innerText = '중지';
    actionBtn.style.display = 'inline-flex';
  } else if (queuedCount > 0) {
    bar.classList.add('show');
    bar.classList.add('queued-mode');
    content.innerHTML = `<span class="queue-pulse-dot"></span><span>대기열 <strong>${queuedCount}건</strong> 대기 중 · 현재 답변 완료 후 순차 실행됩니다</span>`;
    actionBtn.innerText = '대기 취소';
    actionBtn.style.display = 'inline-flex';
  } else {
    bar.classList.remove('show');
    bar.classList.remove('queued-mode');
  }
}

function onComposerStatusAction() {
  if (isVoiceRecording) {
    if (typeof dispatchCurrentVoiceTranscript === 'function') {
      dispatchCurrentVoiceTranscript();
    } else if (recognition) {
      try { recognition.stop(); } catch (_) { stopVoiceRecording(true); }
    } else {
      stopVoiceRecording(true);
    }
    return;
  }
  if (currentAudio) {
    try { currentAudio.pause(); } catch (_) {}
    currentAudio = null;
    const curRoom = getCurrentRoom();
    const curLive = curRoom ? roomLiveStates[curRoom.id] : null;
    if (curLive && curLive.isRunning) {
      setOrbState('thinking', curLive.feed || '생각하는 중…');
    } else {
      setOrbState('idle', '준비 완료');
    }
    return;
  }
  const curRoom = getCurrentRoom();
  if (getQueuedMessagesCount(curRoom) > 0) {
    cancelAllQueuedMessages(curRoom.id);
  }
}

function getRoomById(roomId) {
  if (!roomId) return null;
  const orchIds = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && Array.isArray(ORCHESTRATOR_ROOM_IDS))
    ? ORCHESTRATOR_ROOM_IDS
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__'];
  if (orchIds.includes(roomId)) {
    ensureCoreRoom();
    return chatRooms.find(r => r && (r.id === roomId || r.sessionId === roomId)) || null;
  }
  return chatRooms.find(r => r && (r.id === roomId || r.sessionId === roomId)) || null;
}

function findChatRoom(query) {
  if (!query) return null;
  const raw = String(query).trim();
  if (!raw || raw.length < 2) return null;

  // 1. 접두사(#, room:, chat: 등) 정리
  const clean = raw.replace(/^(?:#|room:\/\/|chat:\/\/|room:|chat:)/i, '').trim();
  if (!clean) return null;
  const lower = clean.toLowerCase();

  // 2. 특수/고정 오케스트레이터 및 전문가 룸 별칭 매칭
  if (/^(?:마스터|마스터\s*에이전트|마스터\s*오케스트레이터|__core__)$/i.test(lower)) {
    ensureCoreRoom();
    return getRoomById(CORE_ROOM_ID);
  }
  if (/^(?:세컨브레인|세컨브레인\s*에이전트|세컨브레인\s*전문가|__expert_vault__)$/i.test(lower)) {
    ensureCoreRoom();
    return getRoomById(EXPERT_VAULT_ROOM_ID);
  }
  if (/^(?:봇개발|봇개발\s*에이전트|봇개발\s*전문가|__expert_coding__)$/i.test(lower)) {
    ensureCoreRoom();
    return getRoomById(EXPERT_CODING_ROOM_ID);
  }

  // 3. ID 또는 sessionId 정확 일치
  let matched = chatRooms.find(r => r && (r.id === clean || (r.sessionId && r.sessionId === clean)));
  if (matched) return matched;

  // 4. 제목 완전 일치 (공백/따옴표/특수문자 트림)
  const stripTitle = s => String(s || '')
    .trim()
    .replace(/^["'`\[\]]|["'`\[\]]$/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase();
  const cleanNorm = stripTitle(clean);
  if (!cleanNorm) return null;

  matched = chatRooms.find(r => r && r.title && stripTitle(r.title) === cleanNorm);
  if (matched) return matched;

  // 4-1. ' 세션', ' 작업', ' 채팅방', ' 대화방' 등의 접미사 제거 후 일치 시도
  const strippedSuffix = cleanNorm.replace(/\s*(?:세션|작업|채팅방|대화방|방)$/, '').trim();
  if (strippedSuffix && strippedSuffix.length >= 2 && strippedSuffix !== cleanNorm) {
    matched = chatRooms.find(r => r && r.title && stripTitle(r.title) === strippedSuffix);
    if (matched) return matched;
  }

  // 5. 제목 포함 관계 (엄격한 규칙 적용)
  // 중요 버그 방지: cleanNorm이 길다고 해서 짧은 방 제목(rNorm)을 포함한다고 매칭하면,
  // 흔한 짧은 단어(예: '스킨케어', '테스트')를 제목으로 가진 엉뚱한 대화방으로 잘못 이동하는 치명적 결함 발생!
  // 따라서 정방향(방 제목 rNorm이 검색어 cleanNorm을 포함)만 허용하되, 최소 4자 이상일 때만 매칭한다.
  if (cleanNorm.length >= 4) {
    matched = chatRooms.find(r => {
      if (!r || !r.title) return false;
      const rNorm = stripTitle(r.title);
      if (rNorm.length < 3) return false;
      if (rNorm.includes(cleanNorm)) return true;
      if (cleanNorm.includes(rNorm)) {
        // 역방향은 길이가 거의 같을 때(85% 이상 일치)만 엄격히 제한
        return (rNorm.length / cleanNorm.length) >= 0.85;
      }
      return false;
    });
    if (matched) return matched;
  }

  // 6. serverStatus.activeRuns 검사 (엄격한 기준 적용)
  // 중요 버그 방지: run.userText는 사용자의 긴 질문 본문이므로 이를 방 제목으로 간주해 매칭하면
  // 그 시점 다른 곳에서 돌고 있던 엉뚱한 세션으로 오연결된다!
  // 따라서 오직 run.roomId 일치 또는 명시적 run.title 일치만 허용한다.
  if (typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns)) {
    const active = serverStatus.activeRuns.find(run => {
      if (!run) return false;
      const rId = String(run.roomId || '').trim();
      if (rId === clean) return true;
      const rTitle = run.title ? stripTitle(run.title) : '';
      return rTitle && (rTitle === cleanNorm || (cleanNorm.length >= 4 && rTitle.includes(cleanNorm)));
    });
    if (active) {
      return {
        id: active.roomId,
        title: active.title || clean,
        isTemporary: true
      };
    }
  }

  return null;
}

function isSubtaskOrChildRoom(room, queryOrTitle = '') {
  const orchIds = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && Array.isArray(ORCHESTRATOR_ROOM_IDS))
    ? ORCHESTRATOR_ROOM_IDS
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__'];

  // 1. room 객체가 명시적으로 존재할 때
  if (room && room.id) {
    if (orchIds.includes(room.id)) return false;
    return true; // 최상위 3대 오케스트레이터가 아닌 모든 방은 서브세션/작업 세션
  }

  // 2. room 객체가 없더라도 문자열 식별자/제목으로 판별
  const q = String(queryOrTitle || '').trim();
  if (!q) return false;
  if (orchIds.includes(q)) return false;
  if (/^room-[a-zA-Z0-9_\-]+$/.test(q)) return true;
  if (/^(마스터|세컨브레인|봇개발|master|second_brain|bot_dev)$/i.test(q)) return false;

  // 대화 본문이나 칩에서 참조된 일반 제목/식별자는 기본적으로 서브세션으로 간주
  return true;
}

let _lastWsStatusSeq = 0;
const _lastWsProgressSeqByRoom = {};

function handleWsEvent(data) {
  if (!data || typeof data !== 'object') return;
  const eventSeq = (typeof data.seq === 'number' && Number.isFinite(data.seq)) ? data.seq : null;
  if (data.type === 'status' && eventSeq !== null) {
    if (eventSeq < _lastWsStatusSeq) return;
    _lastWsStatusSeq = eventSeq;
  }
  if (data.type === 'progress' && eventSeq !== null && data.roomId) {
    const prevSeq = _lastWsProgressSeqByRoom[data.roomId] || 0;
    if (eventSeq < prevSeq) return;
    _lastWsProgressSeqByRoom[data.roomId] = eventSeq;
  }
  if (_handleWsGlobalEvent(data)) return;
  if (_handleWsRoomMetaEvent(data)) return;
  if (data.type === 'orchestrator_dispatch') {
    _handleWsOrchestratorDispatch(data);
    return;
  }
  if (data.type === 'chat_routed') {
    const label = String(data.fromTitle || data.fromRoomId || '선택한 대화').trim();
    if (typeof showToast === 'function') {
      showToast(`"${label}" 대화를 바탕으로 마스터 에이전트에게 요청했습니다.`);
    }
    if (typeof selectRoom === 'function' && currentRoomId !== CORE_ROOM_ID) {
      selectRoom(CORE_ROOM_ID);
    }
    return;
  }

  const targetRoom = resolveEventRoom(data);
  if (!targetRoom) {
    _handleWsMissingTargetRoom(data);
    return;
  }
  const isCurrentRoom = targetRoom.id === currentRoomId;
  const isThreadRoom = Boolean(typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (targetRoom.id === currentThreadRoomId || targetRoom.roomId === currentThreadRoomId));
  const liveState = ensureRoomLiveState(targetRoom.id);

  if (data.type === 'started') {
    _handleWsTurnStarted(data, targetRoom, liveState, isCurrentRoom, isThreadRoom);
  } else if (data.type === 'queued') {
    _handleWsTurnQueued(data, targetRoom, liveState, isCurrentRoom);
  } else if (data.type === 'steered') {
    _handleWsTurnSteered(data, targetRoom, liveState, isCurrentRoom, isThreadRoom);
  } else if (data.type === 'queued_cancelled') {
    if (Array.isArray(data.cancelledClientMsgIds) && data.cancelledClientMsgIds.length > 0) {
      const cancelSet = new Set(data.cancelledClientMsgIds);
      if (Array.isArray(targetRoom.messages)) {
        targetRoom.messages = targetRoom.messages.filter(m => !(m && m.clientMsgId && cancelSet.has(m.clientMsgId)));
      }
    }
    liveState.queueCount = renumberQueuedMessages(targetRoom);
    renderRoomList();
    if (isCurrentRoom) {
      renderMessagesForCurrentRoom();
      updateComposerStatusBar();
      updateSendButtonState();
    }
    if (typeof updateSubAgentChipsStatus === 'function') {
      const remainingQ = (typeof data.queueSize === 'number') ? data.queueSize : (liveState.queueCount || 0);
      if (remainingQ === 0 && !liveState.isRunning) {
        updateSubAgentChipsStatus(targetRoom.id, 'done', '대기열 취소됨', targetRoom.title);
      }
    }
  } else if (_handleWsTurnStreamProgress(data, targetRoom, liveState, isCurrentRoom, isThreadRoom)) {
    // handled
  } else if (data.type === 'cancelled') {
    _handleWsTurnCancelled(data, targetRoom, liveState, isCurrentRoom, isThreadRoom);
  } else if (data.type === 'result') {
    _handleWsTurnResult(data, targetRoom, liveState, isCurrentRoom, isThreadRoom);
  } else if (data.type === 'error') {
    _handleWsTurnError(data, targetRoom, liveState, isCurrentRoom);
  } else {
    _handleWsTurnContainerOrTitle(data);
  }

  if (typeof syncAndroidGenerationState === 'function') {
    syncAndroidGenerationState(data, targetRoom);
  }
}

function _handleWsGlobalEvent(data) {
  if (data.type === 'orchestrator_skill_done') {
    if (data.skill === 'memory-rebalance') {
      const btn = document.getElementById('btn-msb-mem-rebalance');
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = `<svg class="i" viewBox="0 0 24 24" style="width:13px;height:13px;"><path d="m16 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="m2 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="M7 21h10"/><path d="M12 3v18"/><path d="M3 7h2c2 0 5-1 7-2 2 1 5 2 7 2h2"/></svg><span>리밸런싱</span>`;
      }
      if (data.ok && data.memory) {
        latestMasterMemory = data.memory;
        if (latestMasterGraph) latestMasterGraph.memory = data.memory;
        renderMsbMemory(data.memory);
        showToast('메모리 리밸런싱 완료');
      } else if (!data.ok) {
        showToast('리밸런싱 실패: ' + (data.error || '알 수 없는 오류'));
      }
    }
    return true;
  }
  if (data.type === 'usage_updated') {
    if (data.usage && typeof updateAvatarUsageBadge === 'function') {
      updateAvatarUsageBadge(data.usage);
    }
    return true;
  }
  if (data.type === 'automation_updated' || data.type === 'scheduler_notice') {
    if (data.type === 'scheduler_notice' && data.text && data.roomId !== currentRoomId) {
      showToast(data.text, { roomId: data.roomId || CORE_ROOM_ID });
    }
    if (currentView === 'automation' && typeof loadAutomationData === 'function') {
      loadAutomationData();
    }
    return true;
  }
  if (data.type === 'master_graph') {
    if (data.graph) {
      handleMasterGraphWsEvent(data.graph);
    }
    if (typeof updateAllInlineChatChips === 'function') {
      updateAllInlineChatChips();
    }
    return true;
  }
  if (data.type === 'agent_configs_updated') {
    if (Array.isArray(data.agents) && typeof syncAgentConfigsState === 'function') {
      syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
    }
    return true;
  }
  if (data.type === 'prompt_layers_updated') {
    const modal = document.getElementById('modal-prompts-center');
    if (modal && modal.classList.contains('open') && typeof window.selectPromptLayer === 'function') {
      window.selectPromptLayer(data.targetId || 'common', true);
    }
    return true;
  }
  if (data.type === 'session_reset') {
    if (data.roomId && (data.roomId === CORE_ROOM_ID || ORCHESTRATOR_ROOM_IDS.includes(data.roomId))) {
      applyOrchestratorSessionResetLocal(data.roomId, data);
    }
    return true;
  }
  if (data.type === 'status') {
    applyStatusPayload(data);
    return true;
  }
  return false;
}

function _handleWsRoomMetaEvent(data) {
  if (data.type === 'message_deleted') {
    if (typeof applyMessageDeletedLocal === 'function') {
      applyMessageDeletedLocal(data);
    }
    return true;
  }
  if (data.type === 'session_deleted') {
    const delSet = new Set();
    if (data.roomId) delSet.add(String(data.roomId).trim());
    if (data.sessionId) delSet.add(String(data.sessionId).trim());
    if (Array.isArray(data.roomIds)) data.roomIds.forEach(x => { if (x) delSet.add(String(x).trim()); });
    if (Array.isArray(data.sessionIds)) data.sessionIds.forEach(x => { if (x) delSet.add(String(x).trim()); });
    delSet.delete('');
    if (delSet.size > 0) {
      for (const k of delSet) {
        delete roomLiveStates[k];
        selectedRoomIds.delete(k);
      }
      const wasCur = delSet.has(String(currentRoomId));
      const beforeLen = chatRooms.length;
      chatRooms = chatRooms.filter(r => {
        if (!r) return false;
        const rid = String(r.id || '').trim();
        const sid = String(r.sessionId || '').trim();
        return !delSet.has(rid) && (!sid || !delSet.has(sid));
      });
      if (chatRooms.length !== beforeLen || wasCur) {
        saveChatRoomsToStorage(true);
        if (wasCur) {
          if (typeof clearReplyContext === 'function') clearReplyContext();
          if (typeof closeThreadPanel === 'function') closeThreadPanel();
          if (typeof ensureCoreRoom === 'function') ensureCoreRoom();
          selectRoom(CORE_ROOM_ID);
        } else {
          renderRoomList();
        }
      }
    }
    return true;
  }
  if (data.type === 'room_settings_updated') {
    const targetId = String(data.roomId || '').trim();
    const room = getRoomById(targetId);
    if (room) {
      if (data.model !== undefined) room.model = data.model || null;
      if (data.effort !== undefined) room.effort = data.effort || null;
      if (data.workdir !== undefined) room.workdir = data.workdir || null;
      if (data.defaultModel !== undefined) room.defaultModel = data.defaultModel;
      if (data.defaultEffort !== undefined) room.defaultEffort = data.defaultEffort;
      saveChatRoomsToStorage();
      if (targetId === currentRoomId) updateRoomConfigBar();
      if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === targetId && typeof _syncThreadPanelHeaderStatus === 'function') {
        const tLive = typeof roomLiveStates !== 'undefined' ? roomLiveStates[targetId] : null;
        _syncThreadPanelHeaderStatus(Boolean(tLive && tLive.isRunning), room, tLive);
      }
    }
    return true;
  }
  if (data.type === 'container_assigned' && (data.scope === 'room_topic' || (!data.scope && data.containerId && !data.newGroupId && !data.msgIds))) {
    handleRoomTopicContainerAssigned(data);
    return true;
  }
  if (data.type === 'room_container_updated') {
    handleRoomTopicContainerAssigned(data);
    return true;
  }
  if (data.type === 'room_renamed') {
    const targetId = String(data.roomId || data.sessionId || '').trim();
    const newTitle = String(data.title || '').trim();
    if (targetId && newTitle) {
      const room = getRoomById(targetId) || (data.sessionId ? getRoomById(String(data.sessionId).trim()) : null);
      if (room) {
        room.title = newTitle;
        renderRoomList();
        updateTopbarTitle();
      }
    }
    return true;
  }
  if (data.type === 'room_created' && data.room) {
    const sRoom = data.room;
    const rId = String(sRoom.id || sRoom.roomId || '').trim();
    const isChild = Boolean(data.byOrchestrator || sRoom.byOrchestrator || sRoom.isOrchestratorChild || sRoom.channel === 'orchestrator');
    const resolvedParent = sRoom.parentAgentId || data.parentAgentId || (isChild ? CORE_ROOM_ID : null);
    let existing = getRoomById(rId);
    if (!existing && rId) {
      existing = {
        id: rId,
        roomId: rId,
        title: sRoom.title || '새 에이전트 세션',
        preview: sRoom.preview || '',
        messageCount: sRoom.messageCount || 0,
        messages: [],
        isNewSession: true,
        sessionId: sRoom.sessionId || null,
        byOrchestrator: isChild,
        isOrchestratorChild: isChild,
        parentAgentId: resolvedParent,
        containerId: sRoom.containerId || null,
        containerTitle: sRoom.containerTitle || null,
        containerMeta: sRoom.containerMeta || null,
        historyLoaded: false,
        updatedAt: Date.now(),
        createdAt: Date.now(),
        model: sRoom.model || null,
        effort: sRoom.effort || null
      };
      chatRooms.unshift(existing);
    } else if (existing) {
      if (sRoom.title) existing.title = sRoom.title;
      if (sRoom.preview) existing.preview = sRoom.preview;
      if (sRoom.model) existing.model = sRoom.model;
      if (sRoom.effort) existing.effort = sRoom.effort;
      if (resolvedParent) existing.parentAgentId = resolvedParent;
      if (sRoom.containerId) existing.containerId = sRoom.containerId;
      if (sRoom.containerTitle) existing.containerTitle = sRoom.containerTitle;
      if (sRoom.containerMeta) existing.containerMeta = sRoom.containerMeta;
      if (isChild) {
        existing.byOrchestrator = true;
        existing.isOrchestratorChild = true;
      }
      existing.updatedAt = Date.now();
    }
    sortChatRooms();
    saveChatRoomsToStorage();
    renderRoomList();
    return true;
  }
  return false;
}

function _handleWsOrchestratorDispatch(data) {
  const targetId = String(data.roomId || data.sessionId || '').trim();
  const dispatchParent = data.parentAgentId || CORE_ROOM_ID;
  let targetRoom = getRoomById(targetId);
  if (!targetRoom && targetId) {
    targetRoom = {
      id: targetId,
      roomId: targetId,
      title: data.title || '에이전트 세션',
      preview: data.text || '',
      messageCount: 1,
      messages: [],
      isNewSession: !data.sessionId,
      sessionId: data.sessionId || null,
      byOrchestrator: true,
      isOrchestratorChild: true,
      parentAgentId: dispatchParent,
      containerId: data.containerId || null,
      containerTitle: data.containerTitle || null,
      historyLoaded: false,
      updatedAt: Date.now(),
      createdAt: Date.now(),
      model: data.model || null,
      effort: data.effort || null
    };
    chatRooms.unshift(targetRoom);
  } else if (targetRoom) {
    if (data.model !== undefined && data.model !== null) targetRoom.model = data.model;
    if (data.effort !== undefined && data.effort !== null) targetRoom.effort = data.effort;
    if (dispatchParent) targetRoom.parentAgentId = dispatchParent;
    if (data.containerId) targetRoom.containerId = data.containerId;
    if (data.containerTitle) targetRoom.containerTitle = data.containerTitle;
    targetRoom.isOrchestratorChild = true;
  }
  if (targetRoom && data.text) {
    const liveState = ensureRoomLiveState(targetRoom.id);
    const isQueuedDispatch = Boolean(!data.steered && (data.queued || liveState.isRunning || getQueuedMessagesCount(targetRoom) > 0));
    upsertRoomMessage(targetRoom, {
      id: data.msgId || undefined,
      clientMsgId: data.clientMsgId || undefined,
      sender: 'user',
      role: 'user',
      text: data.text,
      channel: 'orchestrator',
      queued: isQueuedDispatch,
      createdAt: Date.now()
    }, { beforeQueued: !isQueuedDispatch });
    liveState.queueCount = renumberQueuedMessages(targetRoom);
    targetRoom.preview = String(data.text).slice(0, 60);
    targetRoom.messageCount = targetRoom.messages.length;
    targetRoom.updatedAt = Date.now();
    targetRoom.lastMessageAt = Date.now();
    targetRoom.byOrchestrator = true;
    targetRoom.isOrchestratorChild = true;
    sortChatRooms();
    saveChatRoomsToStorage();
    renderRoomList();
    if (targetRoom.id === currentRoomId) {
      renderMessagesForCurrentRoom(true);
      updateRoomConfigBar();
      updateComposerStatusBar();
      updateSendButtonState();
    }
    if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === targetRoom.id && typeof renderThreadPanelBody === 'function') {
      renderThreadPanelBody();
    }
  }

  // steer 로 이전 슬롯이 방향 전환된 경우 새 슬롯 마운트 직전에 기존 슬롯 상태를 즉시 superseded 로 확정해 위아래 중복 갱신을 차단
  if (data.supersededTaskId || data.supersededSlotMsgId) {
    _markSupersededSlotInRooms(
      data.supersededTaskId,
      data.supersededSlotMsgId,
      targetId,
      data.supersededTitle || data.title || targetId
    );
  }

  const slotStatus = data.queued ? 'queued' : (data.slotStatus || 'running');
  const localMountedAt = Date.now();
  // 재사용 하위 방의 이전 완료(status='completed') 상태 때문에 새 슬롯이 조기 완료로 오판되는 현상 방지
  if (targetRoom && !data.queued && slotStatus === 'running') {
    const dispLive = ensureRoomLiveState(targetRoom.id);
    targetRoom.status = 'running';
    dispLive.isRunning = true;
    dispLive.optimisticPendingAt = localMountedAt;
    if (data.taskId) dispLive.taskId = String(data.taskId);
    dispLive.startedAt = localMountedAt;
    if (!dispLive.feed || data.steered) {
      dispLive.feed = data.steered ? '방향 전환(steer) 실행 중…' : '생각하는 중…';
    }
  }
  if (data.taskId && typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const cleanTid = String(data.taskId);
    const existingTask = latestMasterTasks.find(t => t && t.id === cleanTid);
    if (!existingTask) {
      latestMasterTasks.push({
        id: cleanTid,
        roomId: targetId,
        title: data.title || targetId,
        status: slotStatus,
        createdAt: data.slotCreatedAt || data.createdAt || localMountedAt / 1000
      });
    }
  }
  // 발주처(마스터/전문가) 방 타임라인 하단에 사전 예약 슬롯(slotMsgId)을 즉시 마운트 (패턴 E: 발주 순서 고정 및 기존 방 재사용 시 묻힘 방지)
  const uiRoomId = String(data.targetUiRoomId || data.originRoomId || dispatchParent || '').trim();
  const slotMsgId = (typeof data.slotMsgId === 'number' && data.slotMsgId > 0) ? data.slotMsgId : null;
  if (!data.wait && uiRoomId && slotMsgId) {
    const uiRoom = getRoomById(uiRoomId);
    if (uiRoom) {
      const resolvedAgentName = data.agentName || (Array.isArray(data.slotSteps) && data.slotSteps[0] && data.slotSteps[0].agentName) || undefined;
      const resolvedGroupId = data.groupId || uiRoom.activeGroupId || undefined;
      const slotCreatedAt = data.slotCreatedAt || data.createdAt || localMountedAt;
      const slotSteps = Array.isArray(data.slotSteps) && data.slotSteps.length > 0
        ? data.slotSteps.map((s, idx) => (idx === 0 && s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'))
          ? { ...s, status: slotStatus, isSlotPlaceholder: true }
          : s)
        : [{
            kind: 'subagent_bypass',
            tool: 'bypass',
            isSlotPlaceholder: true,
            title: data.title || targetId,
            roomId: targetId,
            taskId: data.taskId || '',
            agentName: resolvedAgentName,
            status: slotStatus,
            reason: slotStatus === 'queued' ? '대기열 대기 중…' : '백그라운드 실행 중…',
            instructionPreview: data.text ? String(data.text).slice(0, 160) : '',
            reused: Boolean(data.reused),
            bypassedFromRoomId: targetId,
            spawnedAt: slotCreatedAt
          }];
      upsertRoomMessage(uiRoom, {
        id: slotMsgId,
        role: 'assistant',
        sender: 'assistant',
        channel: 'thread_bypass',
        text: '',
        steps: slotSteps,
        isSlotPlaceholder: true,
        slotTaskId: data.taskId || '',
        bypassedFromRoomId: targetId,
        agentName: resolvedAgentName,
        subagentTitle: data.title || targetId,
        groupId: resolvedGroupId,
        model: data.model || null,
        effort: data.effort || null,
        createdAt: slotCreatedAt,
        _localMountedAt: localMountedAt
      }, { beforeQueued: true });
      uiRoom.messageCount = uiRoom.messages.length;
      uiRoom.updatedAt = Date.now();
      uiRoom.lastMessageAt = Date.now();
      saveChatRoomsToStorage();
      if (uiRoom.id === currentRoomId) {
        renderMessagesForCurrentRoom();
      }
    }
  }
}

function _handleWsMissingTargetRoom(data) {
  if (!data.roomId || !['started', 'queued', 'result', 'cancelled', 'error'].includes(data.type)) return;
  if ((data.type === 'result' && data.turnType !== 'delegation_result') || data.type === 'cancelled' || data.type === 'error') {
    if (data.jobId && typeof markJobTerminal === 'function') markJobTerminal(data.jobId);
    if (typeof clearRoomLiveState === 'function') clearRoomLiveState(data.roomId, { markTerminal: true });
  }
  scheduleRoomsRefreshFromEvent();
  if (typeof updateInlineChatChipsStatus !== 'function') return;
  const fallbackStatus = data.type === 'result' ? (data.interrupted ? 'failed' : 'done') : (data.type === 'started' ? 'running' : null);
  updateInlineChatChipsStatus(data.roomId, fallbackStatus);
  if (data.bypassedFromRoomId) {
    if (data.type === 'result' && typeof roomLiveStates !== 'undefined' && roomLiveStates && roomLiveStates[data.bypassedFromRoomId]) {
      roomLiveStates[data.bypassedFromRoomId].isRunning = false;
      roomLiveStates[data.bypassedFromRoomId].feed = '';
    }
    updateInlineChatChipsStatus(data.bypassedFromRoomId, data.isSuccess === false ? 'failed' : 'done', data.subagentTitle || '');
  }
  if (Array.isArray(data.delegatedRooms)) {
    data.delegatedRooms.forEach(item => {
      if (item && item.roomId) {
        const st = (item.status === 'error' || item.status === 'failed') ? 'failed' : (item.status || 'done');
        if (st !== 'running' && typeof roomLiveStates !== 'undefined' && roomLiveStates && roomLiveStates[item.roomId]) {
          roomLiveStates[item.roomId].isRunning = false;
          roomLiveStates[item.roomId].feed = '';
        }
        updateInlineChatChipsStatus(item.roomId, st, item.title || '');
      }
    });
  }
  if (typeof updateAllInlineChatChips === 'function') updateAllInlineChatChips();
}

