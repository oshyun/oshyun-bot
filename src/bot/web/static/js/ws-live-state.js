// ─── 실시간 실행 상태(roomLiveStates)·activeRuns 스냅샷·진행 피드 동기화 (ws.js에서 분리) ───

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
      renderMessagesForCurrentRoom(false);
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
  if (typeof syncRunningTasksUi === 'function') {
    syncRunningTasksUi();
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

