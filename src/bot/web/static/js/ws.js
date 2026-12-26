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

function navigateToChatRoom(roomIdOrTitle, preferThreadPanel = true) {
  const query = String(roomIdOrTitle || '').trim();
  if (!query) return;

  const room = findChatRoom(query);
  const targetId = (room && room.id) || (/^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null);
  const targetTitle = (room && room.title) || query;
  const isChild = isSubtaskOrChildRoom(room, targetId || query);

  // 하위 작업/서브세션 룸인 경우 화면 이동 대신 우측 스레드 패널에서 열람하도록 기본 동작 통일
  if (preferThreadPanel && isChild && typeof openThreadPanel === 'function') {
    openThreadPanel(null, targetId, targetTitle);
    return;
  }

  if (room && room.id) {
    selectRoom(room.id);
    showToast(`'${room.title || query}' 채팅방으로 이동했습니다.`);
    return;
  }

  // 만약 query 자체가 room-xxx 형식인 경우
  if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
    if (preferThreadPanel && typeof openThreadPanel === 'function') {
      openThreadPanel(null, query, targetTitle);
      return;
    }
    selectRoom(query);
    showToast(`대화방(${query})으로 이동했습니다.`);
    return;
  }

  // 만약 아직 chatRooms 에 동기화되지 않은 신규 세션일 수 있으므로 서버 동기화 후 재시도
  if (typeof syncRoomsWithServer === 'function') {
    syncRoomsWithServer().then(() => {
      const reRoom = findChatRoom(query);
      const reTargetId = (reRoom && reRoom.id) || (/^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null);
      const reTargetTitle = (reRoom && reRoom.title) || query;
      const reIsChild = isSubtaskOrChildRoom(reRoom, reTargetId || query);

      if (preferThreadPanel && reIsChild && typeof openThreadPanel === 'function') {
        openThreadPanel(null, reTargetId, reTargetTitle);
        return;
      }
      if (reRoom && reRoom.id) {
        selectRoom(reRoom.id);
        showToast(`'${reRoom.title || query}' 채팅방으로 이동했습니다.`);
      } else if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
        selectRoom(query);
        showToast(`대화방(${query})으로 이동했습니다.`);
      } else {
        showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
      }
    }).catch(() => {
      if (preferThreadPanel && isSubtaskOrChildRoom(null, query) && typeof openThreadPanel === 'function') {
        openThreadPanel(null, /^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null, query);
        return;
      }
      if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
        selectRoom(query);
      } else {
        showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
      }
    });
  } else if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
    selectRoom(query);
  } else {
    showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
  }
}

function expandThreadToMainRoom() {
  if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId) {
    const rid = currentThreadRoomId;
    if (typeof closeThreadPanel === 'function') closeThreadPanel();
    selectRoom(rid);
  }
}

function resolveChatRoomStatus(room, roomIdOrDisplay = '') {
  let roomId = room ? (room.id || '') : '';
  if (!roomId && typeof roomIdOrDisplay === 'string') {
    if (roomIdOrDisplay.startsWith('room-')) {
      roomId = roomIdOrDisplay;
    } else if (typeof findChatRoom === 'function') {
      const found = findChatRoom(roomIdOrDisplay);
      if (found && found.id) roomId = found.id;
    }
  }

  // 0. Fail-safe: 현재 대화방 타임라인 내에 해당 하위 작업의 바이패스 보고 메시지가 이미 도착해 있는지 확인
  // 바이패스 완료/오류 메시지가 존재한다는 것은 해당 하위 작업이 이미 끝났음을 나타내는 절대적 증거이다.
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (curRoom && Array.isArray(curRoom.messages) && (roomId || roomIdOrDisplay)) {
    const checkTargetId = roomId;
    const checkTargetTitle = String(roomIdOrDisplay || (room && room.title) || '').trim().toLowerCase();
    // 재사용된 하위 방은 같은 roomId 의 바이패스 보고가 여러 건 쌓이므로,
    // 가장 오래된 건(과거 실패 보고)이 아니라 '가장 최근' 보고를 기준으로 상태를 판정한다.
    // 최신 건이 아직 슬롯 플레이스홀더(미완료)면 아래 실행 중 판정 단계로 넘어간다.
    const isBypassMatch = (m => {
      if (!m) return false;
      if (checkTargetId && m.bypassedFromRoomId === checkTargetId) return true;
      if (Array.isArray(m.steps)) {
        if (checkTargetId && m.steps.some(s => s && (s.roomId === checkTargetId || s.bypassedFromRoomId === checkTargetId))) return true;
        if (checkTargetTitle && checkTargetTitle.length >= 2 && m.steps.some(s => s && s.title && String(s.title).trim().toLowerCase() === checkTargetTitle)) return true;
      }
      if (checkTargetTitle && checkTargetTitle.length >= 2 && m.subagentTitle && String(m.subagentTitle).trim().toLowerCase() === checkTargetTitle) return true;
      return false;
    });
    let bypassMsg = null;
    for (let i = curRoom.messages.length - 1; i >= 0; i--) {
      if (isBypassMatch(curRoom.messages[i])) { bypassMsg = curRoom.messages[i]; break; }
    }
    if (bypassMsg && !bypassMsg.isSlotPlaceholder && String(bypassMsg.text || '').trim()) {
      const checkLive = (checkTargetId && typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[checkTargetId] : null;
      const bypassTid = (typeof bypassMsg.slotTaskId === 'string' && bypassMsg.slotTaskId.trim())
        ? bypassMsg.slotTaskId.trim()
        : ((Array.isArray(bypassMsg.steps) && bypassMsg.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass') && s.taskId) || {}).taskId || '');
      const isLiveForNewerTask = Boolean(
        checkLive && checkLive.isRunning && (
          (typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(checkLive)) ||
          (checkLive.taskId && bypassTid && String(checkLive.taskId) !== String(bypassTid))
        )
      );
      if (isLiveForNewerTask) {
        return 'running';
      }
      const isErr = Boolean(bypassMsg.isError || (typeof bypassMsg.text === 'string' && (bypassMsg.text.startsWith('⚠️') || bypassMsg.text.startsWith('🛑'))));
      return isErr ? 'failed' : 'done';
    }
  }

  // 1. 실시간 실행 중 여부 확인
  if (roomId) {
    const live = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
    const hasServerActive = Boolean(typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns));
    const isActiveInServer = hasServerActive && serverStatus.activeRuns.some(r => r && (r.roomId === roomId || r.id === roomId));

    if (live && live.isRunning) {
      if (hasServerActive && !isActiveInServer) {
        const keepOpt = typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(live);
        if (keepOpt) return 'running';
      } else {
        return 'running';
      }
    }
    if (isActiveInServer) return 'running';
  }

  // 2. masterTasks 확인 (재사용 하위 방은 가장 최근 작업 상태를 기준으로 판정)
  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    let task = null;
    for (let ti = latestMasterTasks.length - 1; ti >= 0; ti--) {
      const candidate = latestMasterTasks[ti];
      if (candidate && (candidate.roomId === roomId || (roomId && candidate.id === roomId))) {
        task = candidate;
        break;
      }
    }
    if (task) {
      const tStatus = String(task.status || '').toLowerCase();
      if (tStatus === 'running' || tStatus === 'in_progress' || tStatus === 'processing') return 'running';
      if (tStatus === 'failed' || tStatus === 'error' || tStatus === 'stalled' || tStatus === 'cancelled') return 'failed';
      if (tStatus === 'done' || tStatus === 'completed' || tStatus === 'success') return 'done';
    }
  }

  // 3. room 객체 자체 상태 확인
  if (room) {
    const rStatus = String(room.status || room.task_status || '').toLowerCase();
    if (rStatus === 'running') return 'running';
    if (rStatus === 'failed' || rStatus === 'error' || rStatus === 'cancelled') return 'failed';
    if (rStatus === 'done' || rStatus === 'completed' || rStatus === 'success') return 'done';

    // 만약 하위 세션/채팅(isSubtaskOrChildRoom)이라면: 실행 중이 아니면 기본적으로 완료
    if (typeof isSubtaskOrChildRoom === 'function' && isSubtaskOrChildRoom(room, roomId || roomIdOrDisplay)) {
      if (room.isFailed || room.hasError) return 'failed';
      return 'done';
    }
  } else if (roomId && /^room-[a-zA-Z0-9_\-]+$/.test(roomId)) {
    if (typeof getRoomById === 'function') {
      const targetRoom = getRoomById(roomId);
      if (targetRoom) return resolveChatRoomStatus(targetRoom, roomId);
    }
  }

  return '';
}

function updateInlineChatChipsStatus(targetRoomId, explicitStatus = null, targetTitle = '') {
  if (!targetRoomId && !targetTitle) return;
  const selectors = [];
  if (targetRoomId) selectors.push(`.md-link-chip[data-room-id="${targetRoomId}"]`);
  if (targetTitle) selectors.push(`.md-link-chip[data-title="${targetTitle}"]`);
  const chips = document.querySelectorAll(selectors.join(','));
  if (!chips || chips.length === 0) return;

  let nextStatus = explicitStatus;
  if (!nextStatus && targetRoomId) {
    const r = typeof getRoomById === 'function' ? getRoomById(targetRoomId) : null;
    nextStatus = resolveChatRoomStatus(r, targetRoomId);
  }

  chips.forEach(chip => {
    if (nextStatus) {
      chip.setAttribute('data-status', nextStatus);
    } else {
      chip.removeAttribute('data-status');
    }
    // title 속성 툴팁도 상태에 맞게 동기화
    const curTitle = chip.getAttribute('title') || '';
    if (curTitle) {
      let updatedTitle = curTitle.replace(/ · 상태: (?:실행 중|완료|실패)/g, '');
      if (nextStatus === 'running') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실행 중$1');
      else if (nextStatus === 'done') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 완료$1');
      else if (nextStatus === 'failed') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실패$1');
      chip.setAttribute('title', updatedTitle);
    }
  });
}

function updateAllInlineChatChips() {
  const chips = document.querySelectorAll('.md-link-chip[data-room-id], .md-link-chip[data-title]');
  if (!chips || chips.length === 0) return;
  chips.forEach(chip => {
    const rId = chip.getAttribute('data-room-id');
    const title = chip.getAttribute('data-title');
    const r = (rId && typeof getRoomById === 'function') ? getRoomById(rId) : null;
    const st = resolveChatRoomStatus(r, rId || title);
    if (st) {
      chip.setAttribute('data-status', st);
    } else {
      chip.removeAttribute('data-status');
    }
    const curTitle = chip.getAttribute('title') || '';
    if (curTitle) {
      let updatedTitle = curTitle.replace(/ · 상태: (?:실행 중|완료|실패)/g, '');
      if (st === 'running') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실행 중$1');
      else if (st === 'done') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 완료$1');
      else if (st === 'failed') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실패$1');
      chip.setAttribute('title', updatedTitle);
    }
  });
}

function buildChatRoomChipHtml(room, explicitLabel = '') {
  const roomId = room ? (room.id || '') : '';
  const roomTitle = room ? (room.title || '') : '';
  const display = String(explicitLabel || roomTitle || roomId || '채팅방').trim();
  const isChild = isSubtaskOrChildRoom(room, roomId || display);
  const status = resolveChatRoomStatus(room, roomId || display);

  let statusText = '';
  if (status === 'running') statusText = ' · 상태: 실행 중';
  else if (status === 'done') statusText = ' · 상태: 완료';
  else if (status === 'failed') statusText = ' · 상태: 실패';

  const titleAttr = roomTitle
    ? `${roomTitle}${statusText} (클릭 시 ${isChild ? '우측 사이드 패널에서 열람' : '해당 채팅방으로 이동'})`
    : `${display}${statusText} (클릭 시 ${isChild ? '우측 사이드 패널에서 열람' : '해당 채팅방으로 이동'})`;

  let iconSvg = ICONS.chat || '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
  let roleClass = 'is-room';
  let metaText = '';

  if (roomId === CORE_ROOM_ID) {
    iconSvg = ICONS.spark;
    roleClass += ' is-core';
    metaText = '마스터';
  } else if (roomId === EXPERT_VAULT_ROOM_ID) {
    iconSvg = ICONS.brain;
    roleClass += ' is-expert-vault';
    metaText = '세컨브레인';
  } else if (roomId === EXPERT_CODING_ROOM_ID) {
    iconSvg = ICONS.terminal;
    roleClass += ' is-expert-coding';
    metaText = '봇개발';
  } else if (display.length < 18) {
    metaText = '채팅';
  }

  const jsTarget = String(roomId || display).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const jsTitle = String(roomTitle || display).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const metaHtml = metaText
    ? `<span class="md-link-meta">· ${escapeHtml(metaText)}</span>`
    : '';

  const clickHandler = isChild
    ? `if(typeof openThreadPanel==='function'){openThreadPanel(null, '${escapeHtml(roomId)}', '${escapeHtml(jsTitle)}');}else{navigateToChatRoom('${escapeHtml(jsTarget)}');}`
    : `navigateToChatRoom('${escapeHtml(jsTarget)}')`;

  const statusHtml = `
    <span class="chip-status-wrap" aria-hidden="true">
      <span class="chip-status-icon is-running" title="실행 중"><span class="chip-spin-wheel"></span></span>
      <span class="chip-status-icon is-done" title="완료"><svg class="i chip-status-svg" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg></span>
      <span class="chip-status-icon is-failed" title="실패"><svg class="i chip-status-svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg></span>
    </span>
  `;

  const statusAttr = status ? ` data-status="${escapeHtml(status)}"` : '';
  const roomIdAttr = roomId ? ` data-room-id="${escapeHtml(roomId)}"` : '';
  const titleAttrProp = display ? ` data-title="${escapeHtml(display)}"` : '';

  return `<button type="button" class="md-link-chip ${roleClass}"${roomIdAttr}${titleAttrProp}${statusAttr} onclick="${clickHandler}" title="${escapeHtml(titleAttr)}">${iconSvg}<span class="md-link-label">${escapeHtml(display)}</span>${metaHtml}${statusHtml}<svg class="i ext-arrow" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg></button>`;
}

function _clearLiveStateSafe(roomId, opts) {
  if (typeof clearRoomLiveState === 'function') return clearRoomLiveState(roomId, opts);
  const st = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
  if (st) Object.assign(st, { isRunning: false, jobId: '', taskId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0, isAdvancingQueue: false });
  return st || null;
}

function ensureRoomLiveState(roomId) {
  if (!roomLiveStates[roomId]) {
    roomLiveStates[roomId] = { isRunning: false, jobId: '', taskId: '', feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, isAdvancingQueue: false };
  }
  return roomLiveStates[roomId];
}

function mergeToolSteps(localSteps, serverSteps) {
  const local = filterToolSteps(Array.isArray(localSteps) ? localSteps : []);
  const server = filterToolSteps(Array.isArray(serverSteps) ? serverSteps : []);
  if (local.length === 0) return [...server];
  if (server.length === 0) return [...local];

  const maxLen = Math.max(local.length, server.length);
  const merged = [];
  for (let i = 0; i < maxLen; i++) {
    const lStep = local[i];
    const sStep = server[i];
    if (lStep && sStep) {
      // 로컬이 이미 완료(done/error) 상태를 수신했다면 로컬 완료 상태 우선
      const isDone = (lStep.status === 'done' || lStep.status === 'error')
        ? lStep.status
        : ((sStep.status === 'done' || sStep.status === 'error') ? sStep.status : (lStep.status || 'running'));
      const sDetailLen = String(sStep.detail || '').length;
      const lDetailLen = String(lStep.detail || '').length;
      const detail = (lDetailLen >= sDetailLen)
        ? (lStep.detail || sStep.detail || '')
        : (sStep.detail || lStep.detail || '');
      merged.push({
        ...sStep,
        ...lStep, // 로컬 프로퍼티를 우선하여 실시간 수신된 도구명·타이틀·스텝인덱스 보존
        status: isDone,
        detail: detail,
        elapsedSeconds: lStep.elapsedSeconds || sStep.elapsedSeconds || '',
        title: lStep.title || sStep.title || '',
        tool: lStep.tool || sStep.tool || '',
        kind: lStep.kind || sStep.kind || 'tool_call'
      });
    } else if (lStep) {
      merged.push(lStep);
    } else if (sStep) {
      merged.push(sStep);
    }
  }
  return merged;
}

function applyActiveRunsSnapshot(activeRuns, isFullSnapshot = true, options = {}) {
  if (!Array.isArray(activeRuns)) return;
  const skipCurrentRoomRender = Boolean(options && options.skipCurrentRoomRender);
  const activeRoomIds = new Set();
  const activeChildSyncEntries = [];
  let currentRoomAffected = false;
  let threadRoomAffected = false;
  const filteredRuns = [];

  for (const run of activeRuns) {
    if (!run || typeof run !== 'object') continue;
    if (run.jobId && typeof isJobTerminal === 'function' && isJobTerminal(run.jobId)) {
      continue;
    }
    if (run.isRunning === false && !(Number(run.queueCount || 0) > 0)) {
      continue;
    }
    filteredRuns.push(run);
    const rawRoomId = String(run.roomId || run.sessionId || '').trim();
    if (!rawRoomId) continue;

    let room = getRoomById(rawRoomId) || (run.sessionId ? getRoomById(run.sessionId) : null);
    if (!room) {
      room = {
        id: rawRoomId,
        title: rawRoomId === CORE_ROOM_ID ? CORE_ROOM_TITLE : ((run.userText || '새 대화').slice(0, 24)),
        preview: run.userText || '',
        messageCount: 1,
        messages: [],
        isNewSession: !run.sessionId,
        sessionId: run.sessionId || null,
        updatedAt: Date.now()
      };
      chatRooms.unshift(room);
    }
    activeRoomIds.add(room.id);
    if (run.sessionId) activeRoomIds.add(String(run.sessionId));
    activeRoomIds.add(rawRoomId);

    if (!Array.isArray(room.messages)) room.messages = [];

    const activeUserText = String(run.userText || '').trim();
    if (activeUserText) {
      const incomingRole = run.channel === 'task_report' ? 'sub-agent' : 'user';
      upsertRoomMessage(room, {
        id: run.userMsgId || undefined,
        clientMsgId: run.clientMsgId || undefined,
        sender: incomingRole,
        role: incomingRole,
        text: activeUserText,
        channel: run.channel || 'web',
        createdAt: run.userCreatedAt || run.startedAt || Date.now()
      }, { clearQueued: true, beforeQueued: true });
    }

    if (Array.isArray(run.queuedMessages)) {
      const nowMs = Date.now();
      const serverQueuedClientIds = new Set(
        run.queuedMessages.map(qm => qm && qm.clientMsgId).filter(Boolean)
      );
      const serverQueuedTexts = new Set(
        run.queuedMessages.map(qm => qm && qm.text ? String(qm.text).trim() : '').filter(Boolean)
      );
      room.messages = room.messages.filter(m => {
        if (!m || !m.queued) return true;
        if (m._localPendingAt && (nowMs - m._localPendingAt) < 3000) return true;
        if (m.clientMsgId && serverQueuedClientIds.has(m.clientMsgId)) return true;
        if (!m.clientMsgId && m.text && serverQueuedTexts.has(String(m.text).trim())) return true;
        return false;
      });
      run.queuedMessages.forEach((qm, idx) => {
        if (qm && qm.text) {
          const qRole = qm.channel === 'task_report' ? 'sub-agent' : 'user';
          upsertRoomMessage(room, {
            id: qm.userMsgId || undefined,
            clientMsgId: qm.clientMsgId || undefined,
            sender: qRole,
            role: qRole,
            text: qm.text,
            channel: qm.channel || 'web',
            queued: true,
            queuePos: qm.queuePos || (idx + 1),
            createdAt: qm.createdAt || Date.now()
          });
        }
      });
    }

    const liveState = ensureRoomLiveState(room.id);
    const sameJob = Boolean(
      (!liveState.jobId || !run.jobId || liveState.jobId === run.jobId)
    );
    if (run.jobId) {
      liveState.jobId = run.jobId;
      liveState.optimisticPendingAt = 0;
      liveState.isAdvancingQueue = false;
    }
    if (run.taskId) {
      liveState.taskId = run.taskId;
    } else if (!sameJob) {
      liveState.taskId = '';
    }
    if (run.asstMsgId && (!sameJob || !liveState.asstMsgId)) {
      liveState.asstMsgId = run.asstMsgId;
    }
    liveState.isRunning = Boolean(run.isRunning !== false);
    if (liveState.isRunning) {
      room.status = 'running';
    }
    liveState.startedAt = sameJob
      ? (run.startedAt || liveState.startedAt || Date.now())
      : (run.startedAt || Date.now());
    if (run.model) liveState.model = run.model;
    if (run.effort) liveState.effort = run.effort;

    const serverSteps = filterToolSteps(run.steps || []);
    // 동일 jobId 내에서는 로컬에 이미 누적된 스텝/스트림을 보존·병합하고, 새 jobId로 전환됐을 때는 이전 작업 잔여 스텝을 교체한다.
    if (sameJob && Array.isArray(liveState.steps) && liveState.steps.length > 0) {
      liveState.steps = mergeToolSteps(liveState.steps, serverSteps);
    } else {
      liveState.steps = serverSteps;
    }

    const serverStream = String(run.streamText || '');
    const localStream = sameJob ? String(liveState.streamText || '') : '';
    if (serverStream.length >= localStream.length && serverStream.length > 0) {
      liveState.streamText = serverStream;
    } else if (!sameJob) {
      liveState.streamText = serverStream;
    } else if (!liveState.streamText && serverStream.length > 0) {
      liveState.streamText = serverStream;
    }

    if (run.feed && (!sameJob || !liveState.feed || liveState.feed === '생각하는 중…' || run.feed !== '생각하는 중…')) {
      liveState.feed = run.feed;
    } else if (!liveState.feed || !sameJob) {
      liveState.feed = liveState.streamText ? '답변 작성 중…' : '생각하는 중…';
    }
    liveState.queueCount = typeof run.queueCount === 'number'
      ? run.queueCount
      : renumberQueuedMessages(room);

    if (room.id === currentRoomId) {
      currentRoomAffected = true;
    } else if (liveState.isRunning) {
      activeChildSyncEntries.push({ roomId: room.id, feed: liveState.feed || '실행 중…', title: room.title || '', taskId: liveState.taskId || run.taskId || '' });
    }
    if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (room.id === currentThreadRoomId || room.sessionId === currentThreadRoomId)) {
      threadRoomAffected = true;
    }
  }

  if (isFullSnapshot && typeof serverStatus !== 'undefined' && serverStatus && typeof serverStatus === 'object') {
    serverStatus.activeRuns = filteredRuns;
  }

  if (isFullSnapshot) {
    for (const [rId, st] of Object.entries(roomLiveStates)) {
      if (!st || !st.isRunning) continue;
      const roomObj = getRoomById(rId);
      const isKnownActive = activeRoomIds.has(rId) || (
        roomObj && (
          activeRoomIds.has(roomObj.id) ||
          (roomObj.sessionId && activeRoomIds.has(String(roomObj.sessionId)))
        )
      );
      if (isKnownActive) continue;

      // 방금 전송 직후(jobId 미할당 & 4초 미만) 서버 스냅샷 반영 전 낙관적 요청만 예외로 유예한다.
      if (typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(st)) {
        continue;
      }

      _clearLiveStateSafe(rId, { markTerminal: true });
      const finishedRoom = getRoomById(rId);
      if (finishedRoom) {
        if (finishedRoom.status === 'running') finishedRoom.status = 'completed';
        if (!finishedRoom.userCreatedEmpty) {
          loadChatHistoryFromServer(finishedRoom.id, finishedRoom.sessionId);
        }
      }
      if (typeof updateSubAgentChipsStatus === 'function') {
        updateSubAgentChipsStatus(rId, 'done', '정상 완료', finishedRoom ? finishedRoom.title : '');
      }
      if (rId === currentRoomId) {
        currentRoomAffected = true;
      }
      if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (rId === currentThreadRoomId || (finishedRoom && finishedRoom.id === currentThreadRoomId))) {
        threadRoomAffected = true;
      }
    }

    // 활성 실행 목록(activeRuns)에 없는 화면 내 모든 실행 중 칩을 완료 상태로 리컨사일
    if (typeof updateSubAgentChipsStatus === 'function') {
      document.querySelectorAll('.sub-agent-chip.is-running').forEach(chip => {
        const rid = chip.getAttribute('data-room-id');
        if (rid && !activeRoomIds.has(rid) && (!roomLiveStates[rid] || !roomLiveStates[rid].isRunning)) {
          updateSubAgentChipsStatus(rid, 'done', '정상 완료');
        }
      });
    }
  }

  syncLiveElapsedTimer();
  renderRoomList();

  const curRoom = getCurrentRoom();
  const curLive = curRoom ? roomLiveStates[curRoom.id] : null;
  if (curLive && curLive.isRunning) {
    setAgentAvatarStatus('working', curLive.feed || '실행 중…');
    setOrbState('thinking', curLive.feed || '생각하는 중…');
  } else if (!Object.values(roomLiveStates).some(s => s && s.isRunning)) {
    setAgentAvatarStatus('idle', '대기 중');
    if (!isVoiceRecording) setOrbState('idle', '준비 완료');
  }

  if (!skipCurrentRoomRender) {
    const liveFeedDomMounted = Boolean(typeof document !== 'undefined' && document.getElementById && document.getElementById('live-feed-text'));
    if (currentRoomAffected || (curLive && curLive.isRunning && !liveFeedDomMounted)) {
      renderMessagesForCurrentRoom(true);
      updateComposerStatusBar();
      updateSendButtonState();
    } else if (activeChildSyncEntries.length > 0 && typeof updateSubAgentChipsStatus === 'function') {
      activeChildSyncEntries.forEach(entry => {
        updateSubAgentChipsStatus(entry.roomId, 'running', entry.feed, entry.title, entry.taskId || '');
      });
    }
  }
  if (threadRoomAffected && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
  }
  if (typeof updateAllInlineChatChips === 'function') {
    updateAllInlineChatChips();
  }
}

let _liveTimerInterval = null;
function syncLiveElapsedTimer() {
  const anyRunning = Object.values(roomLiveStates).some(st => st && st.isRunning);
  if (anyRunning && !_liveTimerInterval) {
    _liveTimerInterval = setInterval(() => {
      const curRoom = getCurrentRoom();
      if (!curRoom) return;
      const st = roomLiveStates[curRoom.id];
      const el = document.getElementById('live-elapsed-timer');
      if (st && st.isRunning && st.startedAt && el) {
        const sec = Math.max(0, Math.floor((Date.now() - st.startedAt) / 1000));
        el.textContent = sec >= 1 ? `${sec}s` : '';
      }
    }, 500);
  } else if (!anyRunning && _liveTimerInterval) {
    clearInterval(_liveTimerInterval);
    _liveTimerInterval = null;
  }
}

function updateLiveFeedDom(feedText) {
  const feedEl = document.getElementById('live-feed-text');
  if (!feedEl) {
    renderMessagesForCurrentRoom();
    return;
  }
  if (feedText) {
    feedEl.textContent = feedText;
  }
  const streamEl = document.getElementById('live-stream-md');
  const hasStream = Boolean(streamEl && streamEl.style.display !== 'none' && streamEl.textContent.trim().length > 0);
  const thinkingEl = document.getElementById('live-thinking-line');
  if (thinkingEl) {
    thinkingEl.style.display = hasStream ? 'none' : '';
  }
}

let _roomsRefreshTimer = null;
function scheduleRoomsRefreshFromEvent() {
  if (_roomsRefreshTimer) return;
  _roomsRefreshTimer = setTimeout(() => {
    _roomsRefreshTimer = null;
    loadChatRoomsFromServer(false, true);
  }, 250);
}

function resolveEventRoom(data) {
  if (data && data.roomId) {
    return getRoomById(data.roomId) || (data.sessionId ? getRoomById(data.sessionId) : null) || null;
  }
  const fallbackId = lastRequestedRoomId || currentRoomId;
  return getRoomById(fallbackId) || getCurrentRoom();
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
  const _clearLiveInEvent = (roomId, opts) => {
    if (typeof clearRoomLiveState === 'function') return clearRoomLiveState(roomId, opts);
    const st = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
    if (st) Object.assign(st, { isRunning: false, jobId: '', taskId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0, isAdvancingQueue: false });
    return st || null;
  };
  const _finishLiveInEvent = (roomId, remainingQueued) => {
    if (typeof finishOrAdvanceRoomLiveState === 'function') return finishOrAdvanceRoomLiveState(roomId, remainingQueued);
    if (remainingQueued > 0) {
      const st = roomLiveStates[roomId] || (roomLiveStates[roomId] = {});
      return Object.assign(st, { isRunning: true, jobId: '', taskId: '', asstMsgId: null, replyGroupId: null, feed: '다음 대기열 질문 실행 준비 중…', steps: [], streamText: '', startedAt: Date.now(), queueCount: remainingQueued, optimisticPendingAt: Date.now(), isAdvancingQueue: true });
    }
    return _clearLiveInEvent(roomId, { markTerminal: true });
  };
  const _markSupersededSlotInRooms = (supersededTaskId, supersededSlotMsgId, childRoomId, supersededTitle) => {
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
            m.text = `🔄 **[${titleLabel}]** 후속 지시(steer)로 방향 전환되었습니다.`;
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
  };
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
        if (feedEl) feedEl.textContent = '🔄 후속 지시(steer)로 방향 전환되었습니다.';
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
      targetRoom.unread = false;
      if (Array.isArray(latestMasterTasks)) {
        latestMasterTasks.forEach(t => {
          if (t && t.roomId === targetRoom.id && !t.reviewed) {
            t.reviewed = true;
            t.reviewedAt = Date.now() / 1000;
            if (t.id) {
              fetch('/api/orchestrator/task/update', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ taskId: t.id, reviewed: true })
              }).catch(() => {});
            }
          }
        });
        if (typeof updateMasterTopbarBadge === 'function') updateMasterTopbarBadge();
      }
      fetch('/api/orchestrator/room/mark-read', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ roomId: targetRoom.id })
      }).catch(() => {});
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
