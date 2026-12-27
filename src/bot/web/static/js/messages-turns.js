// ─── 메시지 스레드·턴 컨테이너 DOM 렌더링 (턴 그룹핑은 messages-turn-groups.js) ───

function buildLiveRowDom(liveState, room, queuedEntries) {
  const prevDetails = document.getElementById('live-steps-details');
  const wasStepsOpen = prevDetails ? prevDetails.hasAttribute('open') : false;
  const openStepIndices = new Set();
  const prevStepEls = document.querySelectorAll('#live-steps-list > details.step');
  prevStepEls.forEach((el, idx) => {
    if (el.hasAttribute('open')) openStepIndices.add(idx);
  });
  const liveRow = document.createElement('div');
  liveRow.className = 'msg assistant live-generating';
  liveRow.classList.add('is-running-chat');
  const isDevTask = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(room) : false;
  if (typeof liveRow.setAttribute === 'function') {
    liveRow.setAttribute('data-task-mode', isDevTask ? 'dev' : 'non-dev');
  }
  if (!isDevTask) {
    liveRow.classList.add('is-non-dev-live');
  }
  const stepsArr = filterToolSteps(liveState.steps);
  const queueBadgeHtml = `<span class="live-queue-badge" id="live-queue-badge" style="display:none"></span>`;
  const liveEffort = liveState.effort || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.effort ? serverStatus.effort : '');
  const liveModelName = liveState.model || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.model) || '';
  const liveTagText = liveModelName ? `${liveModelName}${liveEffort ? ` (${liveEffort})` : ''}` : '';
  const modelBadgeHtml = liveTagText ? `<span class="model-tag">${escapeHtml(liveTagText)}</span>` : '';
  const elapsedSec = liveState.startedAt ? Math.max(0, Math.floor((Date.now() - liveState.startedAt) / 1000)) : 0;
  const elapsedText = elapsedSec >= 1 ? `${elapsedSec}s` : '';
  const streamHtml = liveState.streamText ? formatMarkdown(liveState.streamText) : '';
  const hasStream = Boolean(streamHtml);
  const displayFeed = isDevTask
    ? (liveState.feed || '생각하는 중…')
    : (typeof getSimpleLoadingFeed === 'function' ? getSimpleLoadingFeed(liveState.feed, hasStream) : '답변을 준비하고 있어요…');
  const liveAgentInfo = getAssistantDisplayInfo(room, null);
  liveRow.innerHTML = `
    <div class="assistant-head">
      <span class="assistant-avatar ${liveAgentInfo.avatarCls || ''}">${safeAvatarIcon(liveAgentInfo.avatarIcon)}</span>
      <span class="assistant-name" title="${escapeHtml(liveAgentInfo.fullName)}">${escapeHtml(liveAgentInfo.name)}</span>
      ${liveAgentInfo.roleBadgeHtml}
      ${modelBadgeHtml}
      ${queueBadgeHtml}
      ${buildMsgTimeHtml(liveState.startedAt)}
      <button type="button" class="btn sm ghost btn-live-abort" onclick="handleAbortButtonClick(event, '${escapeHtml(room.id)}')" title="응답 생성 중단" aria-label="응답 생성 중단">${ICONS.stop}<span>중단</span></button>
    </div>
    <details class="steps" id="live-steps-details" ${wasStepsOpen && isDevTask ? 'open' : ''} ${isDevTask && stepsArr.length > 0 ? '' : 'style="display:none"'}>
      <summary><span class="steps-icon">${ICONS.tool}</span>${ICONS.chevRight}<span id="live-steps-count">${formatLiveStepsSummaryLabel(stepsArr)}</span></summary>
      <div class="steps-list" id="live-steps-list">${stepsArr.map((s, sIdx) => `<details class="step" ${openStepIndices.has(sIdx) ? 'open' : ''}>${buildStepItemHtml(s, false)}</details>`).join('')}</div>
    </details>
    <div class="live-bubble-shell">
      <div class="md live-stream-md${hasStream ? ' is-streaming' : ''}" id="live-stream-md" ${hasStream ? '' : 'style="display:none"'}>${streamHtml}</div>
      <div class="thinking-line" id="live-thinking-line" ${hasStream ? 'style="display:none"' : ''}>
        ${isDevTask ? '<span class="spinner"></span>' : '<span class="non-dev-dots" aria-hidden="true"><span></span><span></span><span></span></span>'}
        <span class="feed shimmer" id="live-feed-text">${escapeHtml(displayFeed)}</span>
        <span class="live-elapsed" id="live-elapsed-timer">${isDevTask ? (elapsedSec >= 1800 ? `${elapsedText} ⚠️` : elapsedText) : ''}</span>
      </div>
      <div class="sub-agent-dock" id="live-sub-agent-dock"></div>
    </div>
    ${elapsedSec >= 1800 ? `
      <div class="timeout-warning-banner" style="margin-top:8px;padding:8px 12px;border-radius:8px;background:var(--danger-soft);border:1px solid rgba(229,72,77,0.28);color:var(--danger);font-size:13px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <span>⚠️ 30분 이상 경과되었습니다. 프로세스가 중단되었거나 비정상 종료되었을 수 있습니다.</span>
        <button type="button" class="btn-abort-inline" style="padding:4px 8px;border-radius:6px;background:var(--danger);color:#fff;border:none;cursor:pointer;font-size:12px;" onclick="handleAbortButtonClick(event, '${escapeHtml(room.id)}')">중단하기</button>
      </div>
    ` : ''}
  `;
  return liveRow;
}

function renderMessagesSkeleton() {
  return `
    <div class="thread chat-skeleton-thread" id="chat-loading-skeleton" aria-hidden="true">
      <div class="msg assistant skeleton-msg">
        <div class="assistant-head">
          <div class="skeleton-shimmer skeleton-avatar"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 75px; height: 14px;"></div>
        </div>
        <div class="skeleton-bubble skeleton-bot">
          <div class="skeleton-shimmer skeleton-line" style="width: 92%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 80%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 48%; height: 15px;"></div>
        </div>
      </div>
      <div class="msg user skeleton-msg">
        <div class="skeleton-shimmer skeleton-user-bubble" style="width: 200px; height: 38px;"></div>
      </div>
      <div class="msg assistant skeleton-msg">
        <div class="assistant-head">
          <div class="skeleton-shimmer skeleton-avatar"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 95px; height: 14px;"></div>
        </div>
        <div class="skeleton-bubble skeleton-bot">
          <div class="skeleton-shimmer skeleton-line" style="width: 98%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 86%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 65%; height: 15px;"></div>
        </div>
      </div>
    </div>
  `;
}

function renderMessagesForCurrentRoom(forceScroll = false, options = {}) {
  const container = document.getElementById('messages-container');
  let room = getCurrentRoom();
  if (!container) return;
  if (!room) {
    if ((currentRoomId && /^room-[a-zA-Z0-9_\-]+$/.test(currentRoomId)) || (typeof isInitialRoomsLoading !== 'undefined' && isInitialRoomsLoading)) {
      if (!container.querySelector('.chat-skeleton-thread')) container.innerHTML = renderMessagesSkeleton();
      return;
    }
    if (typeof ensureCoreRoom === 'function') ensureCoreRoom();
    room = getCurrentRoom() || (Array.isArray(chatRooms) && chatRooms[0]);
    if (room) {
      currentRoomId = room.id;
    } else {
      if (typeof hideInitialSkeletons === 'function') hideInitialSkeletons();
      container.innerHTML = `
        <div class="empty-state">
          <div class="empty-logo">${ICONS.spark}</div>
          <h2>새 대화</h2>
          <p>옵시디언 볼트의 노트·일정·할 일을 읽고 답변합니다</p>
        </div>
      `;
      return;
    }
  }

  const msgs = room.messages || [];
  const liveState = ensureRoomLiveState(room.id);
  const isHistoryPending = !room.historyLoaded && !room.userCreatedEmpty && (
    (typeof room.messageCount === 'number' && room.messageCount > 0) ||
    (typeof isInitialRoomsLoading !== 'undefined' && isInitialRoomsLoading)
  );
  const hasLazyContainers = Array.isArray(room.lazyContainers) && room.lazyContainers.length > 0;
  if (isHistoryPending && msgs.length === 0 && !hasLazyContainers && !liveState.isRunning) {
    if (typeof isInitialRoomsLoading !== 'undefined' && !isInitialRoomsLoading && typeof isAppInitialized !== 'undefined' && isAppInitialized) {
      room.historyLoaded = true;
    } else {
      if (!container.querySelector('.chat-skeleton-thread')) container.innerHTML = renderMessagesSkeleton();
      updateScrollBottomButton();
      return;
    }
  }

  if (msgs.length === 0 && !hasLazyContainers && !liveState.isRunning) {
    _renderEmptyRoomView(container, room);
    return;
  }

  const thread = document.createElement('div');
  thread.className = 'thread';
  const { activeEntries, queuedEntries } = _collectActiveAndQueuedEntries(msgs, liveState);

  let lastDateKey = '';
  const appendDateDividerIfNeeded = (ts) => {
    const dk = getMessageDateKey(ts);
    if (dk && dk !== lastDateKey) {
      lastDateKey = dk;
      const label = formatDateDividerLabel(ts);
      if (label) {
        const div = document.createElement('div');
        div.className = 'chat-date-divider';
        div.innerHTML = `<span>${escapeHtml(label)}</span>`;
        thread.appendChild(div);
      }
    }
  };

  const turns = groupEntriesIntoTurns(activeEntries);
  _mergeLazyContainersIntoTurns(turns, room);

  const lastActiveEntry = activeEntries.length > 0 ? activeEntries[activeEntries.length - 1] : null;
  const lastActiveRole = lastActiveEntry && lastActiveEntry.m
    ? (lastActiveEntry.m.sender || lastActiveEntry.m.role || 'assistant')
    : '';
  const isAdvancingToFirstQueued = Boolean(
    liveState &&
    liveState.isRunning &&
    queuedEntries.length > 0 &&
    (liveState.isAdvancingQueue || (!liveState.jobId && lastActiveRole && lastActiveRole !== 'user'))
  );

  if (FLAT_CHAT_TIMELINE_MODE) {
    renderFlatChronologicalThread(
      thread,
      activeEntries,
      queuedEntries,
      room,
      liveState,
      appendDateDividerIfNeeded,
      { deferLiveRowToFirstQueued: isAdvancingToFirstQueued }
    );
  } else {
    if (turns.length >= 2) {
      thread.appendChild(_buildTurnsGlobalBar(turns.length));
    }

    turns.forEach((turn, turnIdx) => {
      appendDateDividerIfNeeded(turn.createdAt);
      thread.appendChild(_buildTurnContainerDom(turn, turnIdx, turns.length, room, liveState, queuedEntries));
    });

    if (turns.length === 0 && liveState.isRunning) {
      appendDateDividerIfNeeded(liveState.startedAt || Date.now());
      thread.appendChild(_buildInitialLiveTurnDom(liveState, room, queuedEntries));
    }
  }

  if (queuedEntries.length > 0) {
    const divider = document.createElement('div');
    divider.className = 'queue-divider';
    thread.appendChild(divider);
    queuedEntries.forEach(({ m, idx }, qIdx) => {
      const row = buildMessageRowDom(m, idx, qIdx + 1);
      if (row) thread.appendChild(row);
      if (qIdx === 0 && FLAT_CHAT_TIMELINE_MODE && isAdvancingToFirstQueued) {
        const handoverLiveRow = buildLiveRowDom(liveState, room, queuedEntries);
        if (handoverLiveRow) thread.appendChild(handoverLiveRow);
      }
    });
  }

  initMessagesScrollListeners();
  const prevScrollHeight = container.scrollHeight;
  const prevScrollTop = container.scrollTop;
  const wasPinned = isAutoScrollPinned;

  container.innerHTML = '';
  container.appendChild(thread);
  _applyPendingContainerMergeAnimation(container, room);

  if (options && options.preserveScrollForPrepend) {
    isProgrammaticScroll = true;
    isAutoScrollPinned = false;
    const heightDiff = container.scrollHeight - prevScrollHeight;
    container.scrollTop = prevScrollTop + Math.max(0, heightDiff);
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => { isProgrammaticScroll = false; });
    } else {
      isProgrammaticScroll = false;
    }
  } else if (forceScroll || wasPinned) {
    scrollToBottomIfNear(forceScroll);
  } else {
    isProgrammaticScroll = true;
    container.scrollTop = prevScrollTop;
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
  }

  if (typeof updateAllInlineChatChips === 'function') {
    updateAllInlineChatChips();
  }
  if (typeof refreshUserNavRail === 'function') {
    refreshUserNavRail();
  }
  if (typeof updateTimePromptChipsVisibility === 'function') {
    updateTimePromptChipsVisibility();
  }
}


function _renderEmptyRoomView(container, room) {
  const isCore = room.id === CORE_ROOM_ID;
  const isVault = room.id === EXPERT_VAULT_ROOM_ID;
  const isCoding = room.id === EXPERT_CODING_ROOM_ID;
  const timeSuggestions = (!isCore && typeof getTimePromptSuggestions === 'function')
    ? getTimePromptSuggestions()
    : null;
  const slotLabel = (!isCore && typeof getTimePromptSlotLabel === 'function')
    ? getTimePromptSlotLabel()
    : '';
  const items = isCore
    ? CORE_ORCHESTRATOR_SUGGESTIONS
    : (timeSuggestions || DEFAULT_SUGGESTIONS.slice(0, 4));
  const cards = items.map((it, idx) => `
    <button class="suggestion" onclick="onSuggestionClick(${idx})">
      <div class="s-tag">${escapeHtml(it.tag || (slotLabel ? `${slotLabel} 추천` : '추천'))}</div>
      <div class="s-title">${escapeHtml(it.title)}</div>
    </button>
  `).join('');
  let emptyTitle = '무엇을 도와드릴까요?';
  let emptyDesc = '옵시디언 볼트의 노트·일정·할 일을 읽고 답변합니다';
  const roomAgentCfg = getAgentConfigById(room.id);
  if (isCore) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '마스터 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || '모든 채팅방(AGY 세션)의 대화를 열람·요약하고 특정 세션에 작업을 지시하거나 새 세션을 생성합니다';
  } else if (isVault) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '세컨브레인 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || 'Obsidian 볼트 지식·5대 도메인(건강, 할일, 식재료, 금융, 차량) 동기화를 전담합니다';
  } else if (isCoding) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '봇개발 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || 'oshyun-bot 소스코드 개발·단위 테스트·토큰버닝·리팩토링을 전담합니다';
  } else if (roomAgentCfg) {
    emptyTitle = roomAgentCfg.name || room.id;
    emptyDesc = roomAgentCfg.roleDescription || '사용자 정의 전문 에이전트입니다';
  }
  container.innerHTML = `
    <div class="empty-state ${isCore ? 'is-master-empty' : ''}">
      <div class="empty-logo">${ICONS.spark}</div>
      ${isCore ? '<div class="empty-master-pill">통합 오케스트레이터 허브</div>' : ''}
      <h2>${escapeHtml(emptyTitle)}</h2>
      <p>${escapeHtml(emptyDesc)}</p>
      <div class="suggestions">${cards}</div>
    </div>
  `;
  updateScrollBottomButton();
  if (typeof refreshUserNavRail === 'function') {
    refreshUserNavRail();
  }
  if (typeof updateTimePromptChipsVisibility === 'function') {
    updateTimePromptChipsVisibility();
  }
}

function _collectActiveAndQueuedEntries(msgs, liveState) {
  const activeEntries = [];
  const queuedEntries = [];
  msgs.forEach((m, idx) => {
    if (!m) return;
    const sender = m.sender || m.role || 'assistant';
    if ((sender === 'user' || isSubAgentReportMessage(m)) && m.queued) {
      queuedEntries.push({ m, idx });
    } else {
      activeEntries.push({ m, idx });
    }
  });

  // 실행 중일 때 중복 빈 플레이스홀더만 제거 (이미 답변 본문이 커밋된 어시스턴트 메시지 및 사전 예약 하위 슬롯은 절대 제거하지 않음)
  if (liveState.isRunning && activeEntries.length > 0) {
    const liveAsstIdx = liveState.asstMsgId
      ? activeEntries.findIndex(({ m }) => m && (m.sender === 'assistant' || m.role === 'assistant') && m.id === liveState.asstMsgId)
      : -1;
    if (liveAsstIdx !== -1) {
      const candidateM = activeEntries[liveAsstIdx].m;
      if (!String(candidateM.text || '').trim() && !isSubAgentSlotMessage(candidateM)) {
        activeEntries.splice(liveAsstIdx, 1);
      }
    } else {
      const lastEntry = activeEntries[activeEntries.length - 1];
      const lastM = lastEntry.m;
      const lastSender = lastM.sender || lastM.role || '';
      if (lastSender === 'assistant' && !String(lastM.text || '').trim() && !isSubAgentSlotMessage(lastM)) {
        activeEntries.pop();
      }
    }
  }

  let currentTurnSlotSeq = 0;
  activeEntries.forEach(({ m }) => {
    if (!m || typeof m !== 'object') return;
    const role = m.sender || m.role || 'assistant';
    if (role === 'user') {
      currentTurnSlotSeq = 0;
      return;
    }
    if (isSubAgentSlotMessage(m)) {
      currentTurnSlotSeq += 1;
      m._slotOrder = currentTurnSlotSeq;
    }
  });
  return { activeEntries, queuedEntries };
}

function _mergeLazyContainersIntoTurns(turns, room) {
  if (!Array.isArray(room.lazyContainers) || room.lazyContainers.length === 0) return;
  const presentCids = new Set();
  turns.forEach(t => {
    if (t.containerId) presentCids.add(t.containerId);
    if (t.groupId) presentCids.add(t.groupId);
  });
  const loadedSet = room.loadedContainerIds instanceof Set ? room.loadedContainerIds : null;
  const fetchingMap = (typeof window !== 'undefined' && window._lazyContainerFetchingMap) ? window._lazyContainerFetchingMap : {};
  room.lazyContainers.forEach(lc => {
    if (!lc || !lc.containerId) return;
    if (presentCids.has(lc.containerId)) return;
    if (loadedSet && loadedSet.has(lc.containerId)) return;
    turns.push({
      turnId: `turn_g_${lc.containerId}`,
      groupId: lc.containerId,
      containerId: lc.containerId,
      isPendingContainer: false,
      isLazyUnloaded: true,
      isLazyLoading: Boolean(fetchingMap[`${room.id}__${lc.containerId}`]),
      turnTitle: lc.turnTitle || lc.containerTitle || null,
      containerTitle: lc.containerTitle || lc.turnTitle || null,
      isAiReanchored: Boolean(lc.isAiReanchored),
      sessionId: null,
      userEntry: null,
      userEntries: [],
      userCount: Number(lc.userCount) || 0,
      entries: [],
      subAgentSlots: [],
      subAgentCount: Number(lc.subAgentCount) || 0,
      previewText: lc.previewText || '',
      responseSummary: lc.responseSummary || '',
      hasError: false,
      createdAt: lc.createdAt || Date.now(),
      lastCreatedAt: lc.lastCreatedAt || lc.lastActivityAt || lc.createdAt || Date.now(),
      lastActivityAt: lc.lastActivityAt || lc.lastCreatedAt || lc.createdAt || Date.now()
    });
  });
  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  turns.sort((a, b) => toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt));
}

function _buildTurnsGlobalBar(turnsCount) {
  const globalBar = document.createElement('div');
  globalBar.className = 'turns-global-bar';
  globalBar.innerHTML = `
    <div class="turns-global-meta">
      <span class="turns-global-dot"></span>
      <span class="turns-global-count">대화 세트 ${turnsCount}개</span>
    </div>
    <div class="turns-global-actions">
      <button type="button" class="btn sm ghost btn-turns-ctrl" onclick="toggleAllTurnsInCurrentRoom(true)" title="모든 대화 세트 접기">
        ${ICONS.chevDown || '▼'}<span>모두 접기</span>
      </button>
      <button type="button" class="btn sm ghost btn-turns-ctrl" onclick="toggleAllTurnsInCurrentRoom(false)" title="모든 대화 세트 펼치기">
        ${ICONS.chevUp || '▲'}<span>모두 펼치기</span>
      </button>
    </div>
  `;
  return globalBar;
}

function _buildTurnContainerDom(turn, turnIdx, totalTurns, room, liveState, queuedEntries) {
  const isLastTurn = (turnIdx === totalTurns - 1);
  const turnId = turn.turnId;
  let isCollapsed = isTurnCollapsed(room.id, turnId, turn.lastCreatedAt);
  const replyTargetGid = liveState && liveState.replyGroupId ? liveState.replyGroupId : null;
  const isTargetReplyNow = Boolean(replyTargetGid && (turn.groupId === replyTargetGid || turn.turnId === replyTargetGid));
  if (isLastTurn || isTargetReplyNow) {
    isCollapsed = false;
    setTurnCollapsed(room.id, turnId, false);
  }

  const turnContainer = document.createElement('div');
  turnContainer.className = 'chat-turn-container'
    + (isCollapsed ? ' is-collapsed' : '')
    + (turn.isPendingContainer ? ' is-pending-container' : '');
  turnContainer.id = `turn-${turnId}`;
  turnContainer.setAttribute('data-turn-id', turnId);
  const lastActivityTs = turn.lastActivityAt || turn.lastCreatedAt || turn.createdAt;
  if (lastActivityTs) {
    turnContainer.setAttribute('data-last-created-at', String(lastActivityTs));
    turnContainer.setAttribute('data-last-activity-at', String(lastActivityTs));
  }
  const resolvedCidAttr = turn.containerId || turn.groupId || turnId;
  turnContainer.setAttribute('data-group-id', resolvedCidAttr);
  turnContainer.setAttribute('data-container-id', resolvedCidAttr);
  if (turn.isLazyUnloaded) {
    turnContainer.setAttribute('data-lazy-unloaded', '1');
  }

  const userMsgText = turn.userEntry && turn.userEntry.m ? String(turn.userEntry.m.text || '').trim() : '';
  let primaryUserText = userMsgText;
  if (turn.userEntries && turn.userEntries.length > 1) {
    const latestUserEntry = turn.userEntries[turn.userEntries.length - 1];
    const latestUserText = latestUserEntry && latestUserEntry.m ? String(latestUserEntry.m.text || '').trim() : '';
    if (latestUserText && (primaryUserText.startsWith('[정기 스케줄 실행 요청]') || primaryUserText.startsWith('[System Event]'))) {
      primaryUserText = latestUserText;
    }
  }
  const fallbackPreview = primaryUserText
    ? (primaryUserText.length > 45 ? primaryUserText.slice(0, 45) + '…' : primaryUserText)
    : (turn.previewText || (turnIdx === 0 ? '시작 대화' : `대화 #${turnIdx + 1}`));
  const savedTitle = turn.turnTitle || (room.turnTitles && turn.groupId ? room.turnTitles[turn.groupId] : null);
  const userPreview = savedTitle || fallbackPreview;
  turnContainer.setAttribute('data-turn-preview', userPreview);

  const queryCount = turn.isLazyUnloaded
    ? (turn.userCount || 0)
    : (turn.userEntries ? turn.userEntries.length : (turn.userEntry ? 1 : 0));
  const queryCountBadgeHtml = queryCount > 1
    ? `<span class="turn-query-count-badge" title="이 대화 세트의 연속 질문 ${queryCount}건">대화 ${queryCount}건</span>`
    : '';
  const aiReanchoredBadgeHtml = turn.isAiReanchored
    ? `<span class="turn-ai-badge" title="AI가 대화 주제를 판별해 동일 컨테이너로 연결했습니다">주제연결</span>`
    : '';
  const pendingBadgeHtml = turn.isPendingContainer
    ? `<span class="turn-pending-badge" title="백그라운드에서 대화 주제를 분류 중입니다">분류 중…</span>`
    : '';

  const subAgentCount = turn.isLazyUnloaded ? (turn.subAgentCount || 0) : turn.subAgentSlots.length;
  const turnStatusBadgeHtml = (isLastTurn && liveState.isRunning)
    ? `<span class="turn-live-badge"><span class="slot-spin-dot"></span><span>답변 생성 중</span></span>`
    : '';

  let responseSummary = turn.isLazyUnloaded ? (turn.responseSummary || '') : '';
  if (!responseSummary) {
    for (let i = turn.entries.length - 1; i >= 0; i--) {
      const em = turn.entries[i].m;
      if (em && (em.sender === 'assistant' || em.role === 'assistant') && em.text) {
        const clean = String(em.text).replace(/^[#\s\-*`>]+/gm, '').trim();
        if (clean && !clean.startsWith('(')) {
          responseSummary = clean.length > 70 ? clean.slice(0, 70) + '…' : clean;
          break;
        }
      }
    }
  }
  if (!responseSummary && subAgentCount > 0) {
    responseSummary = `${subAgentCount}건의 하위 작업 보고 완료`;
  } else if (!responseSummary) {
    responseSummary = '응답 완료';
  }

  const headerBar = document.createElement('div');
  headerBar.className = 'turn-header-bar';
  headerBar.setAttribute('onclick', `toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')`);
  headerBar.setAttribute('title', '클릭하여 질문-응답-하위 보고 세트 접기/펼치기');
  const chevIcon = isCollapsed ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
  const lastActivityTimeHtml = (typeof buildTurnActivityTimeHtml === 'function' && lastActivityTs)
    ? buildTurnActivityTimeHtml(lastActivityTs)
    : '';
  const canDeleteTurn = !(isLastTurn && liveState.isRunning);
  const turnDeleteBtnHtml = canDeleteTurn
    ? `<button type="button" class="icon-btn btn-turn-delete" aria-label="대화 세트 삭제" title="이 대화 세트 삭제" onclick="event.stopPropagation(); deleteTurnContainer('${escapeHtml(room.id)}', '${escapeHtml(turnId)}', '${escapeHtml(turn.groupId || '')}')">${ICONS.trash}</button>`
    : '';
  headerBar.innerHTML = `
    <div class="turn-header-left">
      <span class="turn-query-preview">${escapeHtml(userPreview)}</span>
      ${queryCountBadgeHtml}
      ${aiReanchoredBadgeHtml}
      ${pendingBadgeHtml}
    </div>
    <div class="turn-header-right">
      ${turnStatusBadgeHtml}
      ${lastActivityTimeHtml}
      ${turnDeleteBtnHtml}
      <button type="button" class="btn sm ghost btn-turn-accordion-toggle" aria-expanded="${!isCollapsed}" aria-label="${isCollapsed ? '대화 펼치기' : '대화 접기'}" onclick="event.stopPropagation(); toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')">
        ${chevIcon}
      </button>
    </div>
  `;

  const collapsedSummary = document.createElement('div');
  collapsedSummary.className = 'turn-collapsed-summary';
  collapsedSummary.style.display = isCollapsed ? 'flex' : 'none';
  collapsedSummary.setAttribute('onclick', `toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')`);
  collapsedSummary.innerHTML = `
    <div class="turn-summary-content">
      <span class="turn-summary-pill">${queryCount > 1 ? `최종 응답 (대화 ${queryCount}건)` : '답변 요약'}</span>
      <span class="turn-summary-text">${escapeHtml(responseSummary)}</span>
    </div>
  `;

  const turnBody = document.createElement('div');
  turnBody.className = 'turn-body';

  const shouldMountLiveHere = liveState.isRunning && (isTargetReplyNow || (!replyTargetGid && isLastTurn));
  const liveAsstId = (liveState && liveState.asstMsgId !== undefined && liveState.asstMsgId !== null && liveState.asstMsgId !== '')
    ? Number(liveState.asstMsgId)
    : null;
  let liveInsertBeforeNode = null;
  let hasRunningChat = false;
  let lastParentAssistantRow = null;
  const liveNestedSlots = [];

  if (turn.isLazyUnloaded) {
    const cid = turn.containerId || turn.groupId;
    const fetchKey = (cid && room && room.id) ? `${room.id}__${cid}` : '';
    const failedMap = (typeof window !== 'undefined' && window._lazyContainerFailedMap) ? window._lazyContainerFailedMap : {};
    if (turn.isLazyLoading) {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
    } else if (fetchKey && failedMap[fetchKey]) {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오지 못했습니다. 접었다가 다시 펼쳐 주세요.</div>';
    } else if (!isCollapsed && cid && typeof loadContainerMessagesFromServer === 'function') {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
      setTimeout(() => {
        loadContainerMessagesFromServer(room.id, cid);
      }, 0);
    }
  } else {
    let lastUserEntryIdx = -1;
    for (let i = turn.entries.length - 1; i >= 0; i--) {
      const em = turn.entries[i] && turn.entries[i].m;
      const eRole = em ? (em.sender || em.role || 'assistant') : 'assistant';
      if (eRole === 'user') {
        lastUserEntryIdx = i;
        break;
      }
    }
    turn.entries.forEach(({ m, idx }, entryIdx) => {
      if (isSubAgentSlotMessage(m)) {
        const entryId = (m && m.id !== undefined && m.id !== null && m.id !== '') ? Number(m.id) : null;
        const isAfterLastUser = (lastUserEntryIdx === -1) || (entryIdx > lastUserEntryIdx);
        let attachToLive = false;
        if (shouldMountLiveHere && isAfterLastUser) {
          if (Number.isFinite(liveAsstId) && liveAsstId > 0 && Number.isFinite(entryId) && entryId > 0) {
            attachToLive = entryId > liveAsstId;
          } else {
            attachToLive = !lastParentAssistantRow;
          }
        }
        if (attachToLive) {
          liveNestedSlots.push({ m, idx });
          return;
        }
        if (lastParentAssistantRow) {
          const nestedCard = buildNestedSubAgentSlotDom(m, idx);
          if (nestedCard.classList.contains('is-running-chat')) hasRunningChat = true;
          attachNestedSlotToRow(lastParentAssistantRow, nestedCard);
          return;
        }
      }

      const row = buildMessageRowDom(m, idx, 0);
      if (!row) return;
      if (row.classList.contains('is-running-chat')) hasRunningChat = true;
      const senderRole = m ? (m.sender || m.role || 'assistant') : 'assistant';
      if (senderRole === 'assistant' && !isSubAgentReportMessage(m) && !isSubAgentSlotMessage(m)) {
        lastParentAssistantRow = row;
      } else if (senderRole === 'user') {
        lastParentAssistantRow = null;
      }
      if (
        shouldMountLiveHere &&
        !liveInsertBeforeNode &&
        Number.isFinite(liveAsstId) &&
        liveAsstId > 0 &&
        m && m.id !== undefined && m.id !== null && m.id !== ''
      ) {
        const entryId = Number(m.id);
        if (Number.isFinite(entryId) && entryId > liveAsstId) {
          liveInsertBeforeNode = row;
        }
      }
      turnBody.appendChild(row);
    });
  }

  if (shouldMountLiveHere) {
    const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
    if (liveRow) {
      hasRunningChat = true;
      liveNestedSlots.forEach(({ m, idx }) => {
        const nestedCard = buildNestedSubAgentSlotDom(m, idx);
        if (nestedCard.classList.contains('is-running-chat')) hasRunningChat = true;
        attachNestedSlotToRow(liveRow, nestedCard);
      });
      if (liveInsertBeforeNode && liveInsertBeforeNode.parentNode === turnBody) {
        turnBody.insertBefore(liveRow, liveInsertBeforeNode);
      } else {
        turnBody.appendChild(liveRow);
      }
    }
  }

  if (hasRunningChat) {
    turnContainer.classList.add('has-running-chat');
    const headerRight = headerBar.querySelector('.turn-header-right');
    if (headerRight && !headerRight.querySelector('.turn-live-badge')) {
      headerRight.insertAdjacentHTML(
        'afterbegin',
        '<span class="turn-live-badge"><span class="slot-spin-dot"></span><span>실행 중</span></span>'
      );
    }
  }

  const footerBar = document.createElement('div');
  footerBar.className = 'turn-footer-bar';
  footerBar.innerHTML = `
    <button type="button" class="btn-turn-collapse-bottom" aria-label="대화 접기" onclick="event.stopPropagation(); toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}', { scrollToHeader: true })">
      <span>대화 접기</span>
      <span class="turn-footer-chev" aria-hidden="true">▴</span>
    </button>
  `;

  turnContainer.appendChild(headerBar);
  turnContainer.appendChild(collapsedSummary);
  turnContainer.appendChild(turnBody);
  turnContainer.appendChild(footerBar);
  return turnContainer;
}

function _buildInitialLiveTurnDom(liveState, room, queuedEntries) {
  const liveTurnContainer = document.createElement('div');
  liveTurnContainer.className = 'chat-turn-container';
  liveTurnContainer.id = 'turn-live-initial';
  const headerBar = document.createElement('div');
  headerBar.className = 'turn-header-bar';
  const liveActivityTimeHtml = (typeof buildTurnActivityTimeHtml === 'function')
    ? buildTurnActivityTimeHtml(liveState.startedAt || Date.now())
    : '';
  headerBar.innerHTML = `
    <div class="turn-header-left">
      <span class="turn-seq-badge">#1</span>
      <span class="turn-query-preview">질문 처리 중…</span>
    </div>
    <div class="turn-header-right">
      <span class="turn-live-badge"><span class="slot-spin-dot"></span><span>답변 생성 중</span></span>
      ${liveActivityTimeHtml}
    </div>
  `;
  const turnBody = document.createElement('div');
  turnBody.className = 'turn-body';
  const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
  if (liveRow) turnBody.appendChild(liveRow);
  liveTurnContainer.appendChild(headerBar);
  liveTurnContainer.appendChild(turnBody);
  return liveTurnContainer;
}

function _applyPendingContainerMergeAnimation(container, room) {
  if (typeof window === 'undefined' || !window._pendingContainerMergeAnim) return;
  const anim = window._pendingContainerMergeAnim;
  window._pendingContainerMergeAnim = null;
  if (!anim || anim.roomId !== room.id || !anim.containerId) return;
  const targetEl = container.querySelector(`.chat-turn-container[data-container-id="${anim.containerId}"]`);
  if (!targetEl) return;

  if (!anim.isMerge) {
    targetEl.classList.add('is-container-settled');
    setTimeout(() => targetEl.classList.remove('is-container-settled'), 850);
    return;
  }

  targetEl.classList.add('is-merging-container');
  setTimeout(() => targetEl.classList.remove('is-merging-container'), 1100);
  const msgIds = Array.isArray(anim.msgIds) ? anim.msgIds : [];
  let targetRows = msgIds.length > 0
    ? msgIds.map(mid => targetEl.querySelector(`.msg[data-msg-id="${mid}"]`)).filter(Boolean)
    : [];
  if (targetRows.length === 0) {
    const allRows = targetEl.querySelectorAll('.turn-body > .msg');
    if (allRows.length > 0) targetRows = [allRows[allRows.length - 1]];
  }
  targetRows.forEach(rowEl => {
    rowEl.classList.add('is-merging-msg');
    if (typeof anim.firstTop === 'number' && !isNaN(anim.firstTop)) {
      const newTop = rowEl.getBoundingClientRect().top;
      const deltaY = Math.max(-360, Math.min(360, anim.firstTop - newTop));
      if (Math.abs(deltaY) > 4) {
        rowEl.style.transform = `translateY(${deltaY}px)`;
        rowEl.style.opacity = '0.72';
        void rowEl.offsetHeight;
        requestAnimationFrame(() => {
          rowEl.style.transition = 'transform 0.42s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.32s ease';
          rowEl.style.transform = '';
          rowEl.style.opacity = '';
        });
      }
    }
    setTimeout(() => {
      rowEl.style.transition = '';
      rowEl.style.transform = '';
      rowEl.style.opacity = '';
      rowEl.classList.remove('is-merging-msg');
    }, 950);
  });
}
