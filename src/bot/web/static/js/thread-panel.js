// ─── 마스터 에이전트 하위 작업 스레드(Thread) 오케스트레이션 패널 ───
let currentThreadRoomId = null;
let currentThreadTaskId = null;
let _threadReqCounter = 0;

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

async function openThreadPanel(taskId, roomId, title = '') {
  const panel = document.getElementById('thread-slide-panel');
  const backdrop = document.getElementById('thread-drawer-backdrop');
  if (!panel) return;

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

  if (bodyEl) {
    const hasMessages = Boolean(targetRoom && Array.isArray(targetRoom.messages) && targetRoom.messages.length > 0);
    // 로컬에 실시간 이벤트로 쌓인 일부 메시지만 있고 서버 히스토리를 한 번도 못 받은 방은 전체 히스토리를 먼저 동기화
    const needsHistory = Boolean(roomId && (!hasMessages || !(targetRoom && targetRoom.historyLoaded)));
    if (needsHistory) {
      if (!hasMessages) {
        bodyEl.innerHTML = '<div class="thread-loading"><span class="run-spinner"></span> 대화 및 실행 단계 불러오는 중…</div>';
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
    // 다른 칩을 연이어 클릭했으면 이전 요청의 완료 콜백 무시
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
  const statusEl = document.getElementById('thread-panel-status');
  if (statusEl) {
    statusEl.textContent = isRunning ? '실행 중' : '완료';
    statusEl.className = `thread-status-badge ${isRunning ? 'running' : 'done'}`;
  }
  const abortBtn = document.getElementById('btn-thread-abort');
  if (abortBtn) {
    abortBtn.style.display = isRunning ? 'inline-flex' : 'none';
  }

  const modelPillEl = document.getElementById('thread-panel-model-pill');
  const modelNameEl = document.getElementById('thread-panel-model');
  const effortEl = document.getElementById('thread-panel-effort');
  if (modelPillEl && modelNameEl && effortEl) {
    const targetRoom = room !== undefined ? room : (currentThreadRoomId ? getRoomById(currentThreadRoomId) : null);
    const targetLive = live !== undefined ? live : (currentThreadRoomId ? roomLiveStates[currentThreadRoomId] : null);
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
  const panel = document.getElementById('thread-slide-panel');
  const backdrop = document.getElementById('thread-drawer-backdrop');
  if (panel) panel.classList.remove('open');
  if (backdrop) backdrop.classList.remove('open');
  currentThreadRoomId = null;
  currentThreadTaskId = null;
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('thread-panel', options);
  }
}

function expandThreadToFullRoom() {
  if (!currentThreadRoomId) return;
  openOriginalSubRoom(currentThreadRoomId);
}

function renderThreadPanelBody() {
  const bodyEl = document.getElementById('thread-panel-body');
  if (!bodyEl) return;

  // roomId와 taskId가 모두 없는 경우 -> 로딩 제거 후 명확한 안내 표시
  if (!currentThreadRoomId && !currentThreadTaskId) {
    bodyEl.innerHTML = '<div class="thread-empty">하위 대화방 정보를 찾을 수 없습니다.</div>';
    return;
  }

  try {
    const room = currentThreadRoomId ? getRoomById(currentThreadRoomId) : null;
    const msgs = (room && Array.isArray(room.messages)) ? room.messages : [];
    const live = currentThreadRoomId ? roomLiveStates[currentThreadRoomId] : null;
    const isRunning = Boolean(live && live.isRunning);

    _syncThreadPanelHeaderStatus(isRunning, room, live);

    let html = [];

    // 1. [상식적 순서 1단계] 하위 세션이 수신한 '가장 최근' 과업 지시 프롬프트를 최상단에 배치
    // (재사용된 하위 방은 과거 턴이 쌓여 있으므로 첫 user 메시지가 아니라 마지막 user 메시지를 기준 턴으로 삼는다)
    const isUserMsg = m => Boolean(m && (m.role === 'user' || m.sender === 'user' || m.role === 'sub-agent' || m.sender === 'sub-agent'));
    let firstUserIdx = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (isUserMsg(msgs[i])) { firstUserIdx = i; break; }
    }
    const firstUserMsg = firstUserIdx >= 0 ? msgs[firstUserIdx] : null;

    // 과거 턴(기준 지시 이전 메시지)은 접이식으로 보존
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
      html.push(`<details class="thread-earlier-details"><summary class="thread-sec-title" style="cursor:pointer;">이전 대화 ${earlierMsgs.length}건</summary><div class="thread-earlier-list">${earlierItems}</div></details>`);
    }

    if (firstUserMsg) {
      const rawPrompt = firstUserMsg.text || firstUserMsg.content || '';
      const promptHtml = _safeRenderMarkdown(rawPrompt);
      const promptTime = _safeFormatThreadTime(firstUserMsg.timestamp || firstUserMsg.createdAt);
      html.push(`
        <div class="thread-prompt-card">
          <div class="thread-prompt-header">
            <span class="thread-prompt-badge">지시 프롬프트</span>
            ${promptTime ? `<span class="thread-prompt-time">${escapeHtml(promptTime)}</span>` : ''}
          </div>
          <div class="thread-prompt-body md md-compact">${promptHtml}</div>
        </div>
      `);
    }

    const isDevThread = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(room || currentThreadRoomId) : false;
    // 2. [상식적 순서 2단계] 지시 수행을 위한 도구 실행 단계 (Live Steps — 개발 작업 전용)
    let rawSteps = (isDevThread && live && (Array.isArray(live.steps) && live.steps.length > 0 ? live.steps : (Array.isArray(live.activeSteps) ? live.activeSteps : []))) || [];
    // 완료된 상태라면 '기준 지시 이후' 가장 최근 어시스턴트 메시지의 steps 에서 복원 (과거 턴 steps 혼입 방지)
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

    if (steps.length > 0) {
      const openThinkingKeys = new Set();
      bodyEl.querySelectorAll('details.thread-step-thinking[open]').forEach(el => {
        const key = el.getAttribute('data-step-key');
        if (key) openThinkingKeys.add(key);
      });
      html.push('<div class="thread-steps-section"><div class="thread-sec-title">실행 단계 (Live Steps)</div>');
      steps.forEach((s, idx) => {
        if (!s) return;
        const isThinking = Boolean(s.kind === 'thinking' || s.title === 'thinking');
        const isStepDone = Boolean(s.done || s.status === 'done');
        if (isThinking) {
          const rawThink = String(s.detail || s.thought || s.text || s.summary || '').trim();
          const preview = rawThink
            ? (typeof formatThinkingPreview === 'function'
                ? formatThinkingPreview(rawThink, 120)
                : rawThink.replace(/\s+/g, ' ').slice(0, 120))
            : '';
          if (rawThink) {
            const stepKey = `think-${idx}`;
            const isOpen = openThinkingKeys.has(stepKey);
            html.push(`
              <details class="thread-step-item thread-step-thinking ${isStepDone ? 'done' : 'active'}" data-step-key="${stepKey}"${isOpen ? ' open' : ''}>
                <summary class="thread-step-thinking-summary">
                  <span class="thread-step-dot"></span>
                  <span class="thread-step-name">thinking</span>
                  <span class="thread-step-summary thread-step-thinking-preview">${escapeHtml(preview)}</span>
                </summary>
                <pre class="thread-step-thinking-detail">${escapeHtml(rawThink)}</pre>
              </details>
            `);
          } else {
            html.push(`
              <div class="thread-step-item thread-step-thinking ${isStepDone ? 'done' : 'active'}">
                <span class="thread-step-dot"></span>
                <span class="thread-step-name">thinking</span>
                ${!isStepDone ? '<span class="thread-step-summary">추론 중…</span>' : ''}
              </div>
            `);
          }
          return;
        }
        const stepName = escapeHtml(s.title || s.name || s.tool || '도구 실행');
        const stepSummary = escapeHtml(s.summary || s.argPreview || s.outputSummary || '');
        html.push(`
          <div class="thread-step-item ${isStepDone ? 'done' : 'active'}">
            <span class="thread-step-dot"></span>
            <span class="thread-step-name">${stepName}</span>
            ${stepSummary ? `<span class="thread-step-summary">${stepSummary}</span>` : ''}
          </div>
        `);
      });
      html.push('</div>');
    }

    // 3. [상식적 순서 3단계] 하위 에이전트 답변 및 후속 대화 (첫 번째 프롬프트를 제외한 나머지 메시지)
    const remainingMsgs = firstUserMsg ? msgs.slice(firstUserIdx + 1) : msgs;

    if (remainingMsgs.length === 0 && (!live || !live.streamText)) {
      if (!firstUserMsg && steps.length === 0 && !isRunning) {
        html.push('<div class="thread-empty">아직 하위 세션 메시지가 없습니다. 아래 입력창으로 추가 지시를 보낼 수 있습니다.</div>');
      } else if (isRunning) {
        if (isDevThread) {
          html.push(`
            <div class="thread-msg-item assistant streaming">
              <div class="thread-msg-header">
                <span class="thread-msg-role">하위 전문가 (작업 수행 중…)</span>
                <span class="run-spinner" style="width:11px;height:11px;border-width:1.5px;display:inline-block;vertical-align:middle;margin-left:4px;"></span>
              </div>
              <div class="thread-msg-bubble md md-compact" style="color:var(--text-2);">지시 프롬프트에 따른 작업을 진행하고 있습니다…</div>
            </div>
          `);
        } else {
          const simpleThreadFeed = typeof getSimpleLoadingFeed === 'function'
            ? getSimpleLoadingFeed(live && live.feed, false)
            : '답변을 준비하고 있어요…';
          html.push(`
            <div class="thread-non-dev-loading">
              <span class="non-dev-dots" aria-hidden="true"><span></span><span></span><span></span></span>
              <span>${escapeHtml(simpleThreadFeed)}</span>
            </div>
          `);
        }
      }
    } else {
      html.push('<div class="thread-messages-list">');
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

      // 실시간 스트리밍 중인 텍스트 또는 대기 인디케이터 표시 (동시 노출 방지)
      if (isRunning) {
        const hasLiveStream = Boolean(live && live.streamText);
        const roleLabel = hasLiveStream ? '하위 전문가 (작성 중…)' : '하위 전문가 (작업 수행 중…)';
        const bubbleHtml = hasLiveStream
          ? _safeRenderMarkdown(live.streamText)
          : '지시 프롬프트에 따른 작업을 진행하고 있습니다…';
        const bubbleStyle = hasLiveStream ? '' : ' style="color:var(--text-2);"';
        html.push(`
          <div class="thread-msg-item assistant streaming">
            <div class="thread-msg-header">
              <span class="thread-msg-role">${roleLabel}</span>
              <span class="run-spinner" style="width:11px;height:11px;border-width:1.5px;display:inline-block;vertical-align:middle;margin-left:4px;"></span>
            </div>
            <div class="thread-msg-bubble md md-compact"${bubbleStyle}>${bubbleHtml}</div>
          </div>
        `);
      }

      html.push('</div>');
    }

    // 마스터 후속 지시 & 심화 작업 전용 원본 방 열기 버튼
    if (currentThreadRoomId) {
      html.push(`
        <div class="thread-fullscreen-row">
          <button type="button" class="btn sm accent" onclick="followupCurrentThreadInMaster()" title="마스터 입력창에 이 스레드 맥락을 연결해 후속 지시">
            <svg class="i" viewBox="0 0 24 24" style="width:13px;height:13px;"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>
            <span>마스터에서 후속 지시</span>
          </button>
          <button type="button" class="btn sm ghost" onclick="expandThreadToFullRoom()" title="심화 작업 전용: 원본 하위 대화방으로 직접 진입">
            <svg class="i" viewBox="0 0 24 24" style="width:13px;height:13px;"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
            <span>원본 방 열기</span>
          </button>
        </div>
      `);
    }

    const prevScrollHeight = bodyEl.scrollHeight;
    const prevScrollTop = bodyEl.scrollTop;
    const isNearBottom = (prevScrollTop + bodyEl.clientHeight >= prevScrollHeight - 60);

    bodyEl.innerHTML = html.join('');

    if (isNearBottom) {
      bodyEl.scrollTop = bodyEl.scrollHeight;
    } else {
      bodyEl.scrollTop = prevScrollTop;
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

