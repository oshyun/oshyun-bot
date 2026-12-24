// ─── 플랫 카톡방 타임라인 모드 (컨테이너 분배 없이 도착 순서대로 표시 + 원본 질문 인용바) ───
const FLAT_CHAT_TIMELINE_MODE = true;
const FLAT_TIMELINE_PAGE_SIZE = 80;
window._roomFlatVisibleCountMap = window._roomFlatVisibleCountMap || {};

// ─── 턴 아코디언 컨테이너 상태 관리 (레거시 호환 유지) ───
window._roomTurnCollapsedMap = window._roomTurnCollapsedMap || {};
window._roomTurnLastSeenAtMap = window._roomTurnLastSeenAtMap || {};

const TURN_AUTO_COLLAPSE_MS = 60 * 60 * 1000;

function isTurnCollapsed(roomId, turnId, lastCreatedAt = null) {
  if (!roomId || !turnId) return false;
  const key = `${roomId}__${turnId}`;
  const lastMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(lastCreatedAt)
    : Number(lastCreatedAt);
  const isRecent = (lastMs > 0 && (Date.now() - lastMs) < TURN_AUTO_COLLAPSE_MS);
  const prevSeenMs = window._roomTurnLastSeenAtMap[key] || 0;

  if (lastMs > 0 && lastMs > prevSeenMs) {
    window._roomTurnLastSeenAtMap[key] = lastMs;
    // 최근(30분 이내) 새 메시지가 인입/병합되어 lastCreatedAt이 갱신된 경우에만 과거 접힘 캐시를 펼침으로 리셋
    if (prevSeenMs > 0 && isRecent && window._roomTurnCollapsedMap[key] === true) {
      window._roomTurnCollapsedMap[key] = false;
      return false;
    }
  }

  if (Object.prototype.hasOwnProperty.call(window._roomTurnCollapsedMap, key)) {
    return Boolean(window._roomTurnCollapsedMap[key]);
  }
  if (lastMs > 0 && (Date.now() - lastMs) >= TURN_AUTO_COLLAPSE_MS) {
    return true;
  }
  return false;
}

function setTurnCollapsed(roomId, turnId, collapsed) {
  if (!roomId || !turnId) return;
  const key = `${roomId}__${turnId}`;
  window._roomTurnCollapsedMap[key] = Boolean(collapsed);
}

function toggleTurnAccordion(roomId, turnId, options = {}) {
  if (!roomId || !turnId) return;
  const turnEl = document.getElementById(`turn-${turnId}`);
  const lastTs = turnEl ? turnEl.getAttribute('data-last-created-at') : null;
  const next = !isTurnCollapsed(roomId, turnId, lastTs);
  setTurnCollapsed(roomId, turnId, next);
  if (turnEl) {
    turnEl.classList.toggle('is-collapsed', next);
    const summary = turnEl.querySelector('.turn-collapsed-summary');
    if (summary) {
      summary.style.display = next ? 'flex' : 'none';
    }
    const btn = turnEl.querySelector('.btn-turn-accordion-toggle');
    if (btn) {
      btn.setAttribute('aria-expanded', String(!next));
      btn.setAttribute('aria-label', next ? '대화 펼치기' : '대화 접기');
      const chevIcon = next ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
      btn.innerHTML = chevIcon;
      if (document.activeElement === btn && !btn.matches(':focus-visible')) {
        btn.blur();
      }
    }
    if (next && options && options.scrollToHeader) {
      const container = document.getElementById('messages-container');
      const containerTop = container ? container.getBoundingClientRect().top : 0;
      if (turnEl.getBoundingClientRect().top < containerTop) {
        turnEl.scrollIntoView({ block: 'start', behavior: 'auto' });
      }
    }
    if (!next && turnEl.getAttribute('data-lazy-unloaded') === '1') {
      const containerId = turnEl.getAttribute('data-container-id') || turnEl.getAttribute('data-group-id');
      if (containerId && typeof loadContainerMessagesFromServer === 'function') {
        const body = turnEl.querySelector('.turn-body');
        if (body && !body.querySelector('.turn-lazy-loading')) {
          body.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
        }
        if (window._lazyContainerFailedMap) {
          delete window._lazyContainerFailedMap[`${roomId}__${containerId}`];
        }
        loadContainerMessagesFromServer(roomId, containerId);
      }
    }
  }
}

function toggleAllTurnsInCurrentRoom(collapseAll) {
  const room = getCurrentRoom();
  if (!room) return;
  if (!collapseAll && Array.isArray(room.lazyContainers)) {
    const hasUnloaded = room.lazyContainers.some(
      c => c && c.containerId && !(room.loadedContainerIds && room.loadedContainerIds.has(c.containerId))
    );
    if (hasUnloaded && typeof loadChatHistoryFromServer === 'function') {
      loadChatHistoryFromServer(room.id, room.sessionId, { forceFull: true }).then(() => {
        const cur = getCurrentRoom();
        if (cur && cur.id === room.id) {
          const el = document.getElementById('messages-container');
          if (el) {
            el.querySelectorAll('.chat-turn-container').forEach(turnEl => {
              const tid = turnEl.getAttribute('data-turn-id');
              if (tid) setTurnCollapsed(cur.id, tid, false);
            });
            renderMessagesForCurrentRoom(false);
          }
        }
      });
      return;
    }
  }
  const container = document.getElementById('messages-container');
  if (!container) return;
  const turnEls = container.querySelectorAll('.chat-turn-container');
  turnEls.forEach(turnEl => {
    const turnId = turnEl.getAttribute('data-turn-id');
    if (!turnId) return;
    setTurnCollapsed(room.id, turnId, collapseAll);
    turnEl.classList.toggle('is-collapsed', collapseAll);
    const summary = turnEl.querySelector('.turn-collapsed-summary');
    if (summary) {
      summary.style.display = collapseAll ? 'flex' : 'none';
    }
    const btn = turnEl.querySelector('.btn-turn-accordion-toggle');
    if (btn) {
      btn.setAttribute('aria-expanded', String(!collapseAll));
      btn.setAttribute('aria-label', collapseAll ? '대화 펼치기' : '대화 접기');
      const chevIcon = collapseAll ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
      btn.innerHTML = chevIcon;
    }
  });
}

function shouldStartNewTurnGroup(prevTurn, currentEntry, entryIdx) {
  if (!prevTurn) return true;
  const currM = currentEntry && currentEntry.m;
  if (!currM) return false;

  const role = currM.sender || currM.role || 'assistant';
  const isUser = (role === 'user');
  const currGroupId = currM.containerId || currM.groupId || currM.group_id || null;
  const prevGroupId = prevTurn.containerId || prevTurn.groupId || null;

  // Assistant / Sub-agent 메시지도 명시적 containerId/groupId 가 다르면 반드시 새 턴으로 분리한다.
  if (!isUser) {
    if (currGroupId && prevGroupId && currGroupId !== prevGroupId) {
      return true;
    }
    if (currGroupId && !prevGroupId) {
      const prevHasAssistant = Array.isArray(prevTurn.entries) && prevTurn.entries.some(e => {
        const r = e && e.m ? (e.m.sender || e.m.role || '') : '';
        return Boolean(r && r !== 'user');
      });
      const prevIsPersisted = Array.isArray(prevTurn.entries) && prevTurn.entries.some(e => e && e.m && typeof e.m.id === 'number');
      if (prevHasAssistant || prevIsPersisted) {
        return true;
      }
    }
    return false;
  }

  // 1. 통합 containerId / groupId 비교 (지연 병합: null 인 유저 발화는 독립 대기 컨테이너로 분리)
  if (!currGroupId && !prevGroupId) {
    return true;
  }
  if (Boolean(currGroupId) !== Boolean(prevGroupId)) {
    return true;
  }
  if (currGroupId && prevGroupId) {
    return currGroupId !== prevGroupId;
  }

  // 2. 명시적 신규 세션 플래그
  if (currM.newSession || currM.isNewSession) {
    return true;
  }

  // 3. 정기 스케줄 실행 요청이나 시스템 이벤트는 별도 독립 턴 카드로 분리
  const text = String(currM.text || '').trim();
  if (text.startsWith('[정기 스케줄 실행 요청]') || text.startsWith('[System Event]')) {
    return true;
  }

  // 4. 이전 턴의 첫 질문이 정기 스케줄 요청이었던 경우, 이후 사용자 질문은 새 카드로 시작
  const prevFirstUserText = prevTurn.userEntry && prevTurn.userEntry.m ? String(prevTurn.userEntry.m.text || '').trim() : '';
  if (prevFirstUserText.startsWith('[정기 스케줄 실행 요청]')) {
    return true;
  }

  // 5. 세션 ID 불일치 검증
  const prevSessionId = prevTurn.sessionId;
  const currSessionId = currM.sessionId || currM.session_id;
  if (prevSessionId && currSessionId && prevSessionId !== currSessionId) {
    return true;
  }

  // 6. 유휴 시간(Inactivity Window) 검증
  // 직전 턴의 마지막 메시지 생성 시각과 현재 유저 메시지 시각 사이의 간격이 20분(1200초)을 초과하면 새 주제로 분리
  const prevTimeMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(prevTurn.lastCreatedAt || prevTurn.createdAt)
    : (prevTurn.lastCreatedAt || prevTurn.createdAt);
  const currTimeMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(currM.createdAt)
    : (currM.createdAt || Date.now());
  const INACTIVITY_WINDOW_MS = 20 * 60 * 1000;
  if (prevTimeMs && currTimeMs && (currTimeMs - prevTimeMs) > INACTIVITY_WINDOW_MS) {
    return true;
  }

  // 위 분리 조건에 해당하지 않는 동일 세션 내 연속 발화는 동일 턴 컨테이너에 누적 병합
  return false;
}

function isAiReanchoredMessage(m) {
  return Boolean(
    m &&
    m.classificationMeta &&
    m.classificationMeta.source === 'ai' &&
    m.classificationMeta.optimisticGroupId &&
    m.classificationMeta.finalGroupId !== m.classificationMeta.optimisticGroupId
  );
}

function groupEntriesIntoTurns(activeEntries) {
  const turns = [];
  const turnByKey = new Map();
  let currentTurn = null;

  activeEntries.forEach((entry, idx) => {
    const { m } = entry;
    if (!m) return;
    const role = m.sender || m.role || 'assistant';
    const isUser = (role === 'user');
    const gid = m.containerId || m.groupId || m.group_id || null;
    const existingByGid = (gid && turnByKey.has(gid)) ? turnByKey.get(gid) : null;

    if (existingByGid) {
      currentTurn = existingByGid;
      currentTurn.entries.push(entry);
      if (isUser) {
        currentTurn.userEntries.push(entry);
        if (!currentTurn.userEntry) currentTurn.userEntry = entry;
      }
      if (isSubAgentSlotMessage(m)) currentTurn.subAgentSlots.push(entry);
      if (m.isError) currentTurn.hasError = true;
      if (m.containerTitle || m.turnTitle) {
        currentTurn.turnTitle = m.containerTitle || m.turnTitle;
        currentTurn.containerTitle = currentTurn.turnTitle;
      }
      if (isAiReanchoredMessage(m)) {
        currentTurn.isAiReanchored = true;
      }
      if (m.sessionId || m.session_id) currentTurn.sessionId = m.sessionId || m.session_id;
      if (!currentTurn.groupId && gid) {
        currentTurn.groupId = gid;
        currentTurn.containerId = gid;
        currentTurn.isPendingContainer = false;
        turnByKey.set(gid, currentTurn);
      }
      const prevMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(currentTurn.lastCreatedAt || currentTurn.createdAt)
        : (Number(currentTurn.lastCreatedAt || currentTurn.createdAt) || 0);
      const entryMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(m.createdAt)
        : (Number(m.createdAt) || Date.now());
      currentTurn.lastCreatedAt = Math.max(prevMs, entryMs);
      currentTurn.lastActivityAt = currentTurn.lastCreatedAt;
      return;
    }

    const shouldStartNew = shouldStartNewTurnGroup(currentTurn, entry, idx);

    if (shouldStartNew || !currentTurn) {
      const turnId = gid
        ? `turn_g_${gid}`
        : (isUser
          ? (m.id ? `turn_u_${m.id}` : `turn_u_${idx}`)
          : (m.id ? `turn_a_${m.id}` : `turn_init_${idx}`));

      currentTurn = {
        turnId,
        groupId: gid || null,
        containerId: gid || null,
        isPendingContainer: !gid,
        turnTitle: m.containerTitle || m.turnTitle || null,
        containerTitle: m.containerTitle || m.turnTitle || null,
        isAiReanchored: isAiReanchoredMessage(m),
        sessionId: m.sessionId || m.session_id || null,
        userEntry: isUser ? entry : null,
        userEntries: isUser ? [entry] : [],
        entries: [entry],
        subAgentSlots: isSubAgentSlotMessage(m) ? [entry] : [],
        hasError: Boolean(m.isError),
        createdAt: m.createdAt || Date.now(),
        lastCreatedAt: m.createdAt || Date.now(),
        lastActivityAt: m.createdAt || Date.now()
      };
      turns.push(currentTurn);
      turnByKey.set(turnId, currentTurn);
      if (gid) turnByKey.set(gid, currentTurn);
    } else {
      currentTurn.entries.push(entry);
      if (isUser) {
        currentTurn.userEntries.push(entry);
        if (!currentTurn.userEntry) {
          currentTurn.userEntry = entry;
        }
      }
      if (isSubAgentSlotMessage(m)) {
        currentTurn.subAgentSlots.push(entry);
      }
      if (m.isError) {
        currentTurn.hasError = true;
      }
      if (!currentTurn.turnTitle && (m.containerTitle || m.turnTitle)) {
        currentTurn.turnTitle = m.containerTitle || m.turnTitle;
        currentTurn.containerTitle = currentTurn.turnTitle;
      }
      if (isAiReanchoredMessage(m)) {
        currentTurn.isAiReanchored = true;
      }
      if (m.sessionId || m.session_id) {
        currentTurn.sessionId = m.sessionId || m.session_id;
      }
      if (gid && !currentTurn.groupId && !currentTurn.containerId) {
        currentTurn.groupId = gid;
        currentTurn.containerId = gid;
        currentTurn.isPendingContainer = false;
        turnByKey.set(gid, currentTurn);
      }
      const prevMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(currentTurn.lastCreatedAt || currentTurn.createdAt)
        : (Number(currentTurn.lastCreatedAt || currentTurn.createdAt) || 0);
      const entryMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(m.createdAt)
        : (Number(m.createdAt) || Date.now());
      currentTurn.lastCreatedAt = Math.max(prevMs, entryMs);
      currentTurn.lastActivityAt = currentTurn.lastCreatedAt;
    }
  });

  const mergedTurns = mergeTurnsByChildRoom(turns);
  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  mergedTurns.sort((a, b) => toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt));
  return mergedTurns;
}

// 동일 하위 방(child room)에 대한 연속 지시/보고는 신규 컨테이너를 만들지 않고
// 해당 방을 처음 다룬 기존 턴 컨테이너의 타임라인으로 병합한다.
function getTurnChildRoomIds(turn) {
  const ids = new Set();
  turn.subAgentSlots.forEach(({ m }) => {
    const rid = getChildAgentRoomId(m);
    if (rid) ids.add(rid);
  });
  return ids;
}

function mergeTurnsByChildRoom(turns) {
  const merged = [];
  const roomOwner = new Map(); // childRoomId -> 병합 대상 턴
  turns.forEach(turn => {
    const ids = getTurnChildRoomIds(turn);
    const turnCid = turn.containerId || turn.groupId || null;
    let target = null;
    if (ids.size > 0 && turn.userEntry) {
      for (const rid of ids) {
        if (!roomOwner.has(rid)) { target = null; break; }
        const owner = roomOwner.get(rid);
        const ownerCid = owner ? (owner.containerId || owner.groupId || null) : null;
        if (turnCid && ownerCid && turnCid !== ownerCid) { target = null; break; }
        if (target && target !== owner) { target = null; break; }
        target = owner;
      }
    }
    if (target) {
      target.entries.push(...turn.entries);
      if (turn.userEntries) {
        target.userEntries = target.userEntries || [];
        target.userEntries.push(...turn.userEntries);
      }
      target.subAgentSlots.push(...turn.subAgentSlots);
      target.hasError = target.hasError || turn.hasError;
      target.mergedCount = (target.mergedCount || 1) + 1;
      const targetLastMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(target.lastCreatedAt || target.createdAt)
        : (Number(target.lastCreatedAt || target.createdAt) || 0);
      const turnLastMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(turn.lastCreatedAt || turn.createdAt)
        : (Number(turn.lastCreatedAt || turn.createdAt) || 0);
      target.lastCreatedAt = Math.max(targetLastMs, turnLastMs);
      target.lastActivityAt = target.lastCreatedAt;
      return;
    }
    merged.push(turn);
    ids.forEach(rid => { if (!roomOwner.has(rid)) roomOwner.set(rid, turn); });
  });
  return merged;
}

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

function renderMessagesForCurrentRoom(forceScroll = false) {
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

  if (FLAT_CHAT_TIMELINE_MODE) {
    renderFlatChronologicalThread(thread, activeEntries, queuedEntries, room, liveState, appendDateDividerIfNeeded);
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
    });
  }

  initMessagesScrollListeners();
  const prevScrollTop = container.scrollTop;
  const wasPinned = isAutoScrollPinned;

  container.innerHTML = '';
  container.appendChild(thread);
  _applyPendingContainerMergeAnimation(container, room);

  if (forceScroll || wasPinned) {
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
}


function _renderEmptyRoomView(container, room) {
  const isCore = room.id === CORE_ROOM_ID;
  const isVault = room.id === EXPERT_VAULT_ROOM_ID;
  const isCoding = room.id === EXPERT_CODING_ROOM_ID;
  const items = isCore ? CORE_ORCHESTRATOR_SUGGESTIONS : DEFAULT_SUGGESTIONS.slice(0, 4);
  const cards = items.map((it, idx) => `
    <button class="suggestion" onclick="onSuggestionClick(${idx})">
      <div class="s-tag">${escapeHtml(it.tag || '추천')}</div>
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
}

function summarizeReplyTargetText(rawText, maxLen = 46) {
  let text = String(rawText || '');
  text = text.replace(/```[\s\S]*?```/g, ' [코드] ');
  text = text.replace(/`([^`]+)`/g, '$1');
  text = text.replace(/\[\[(?:[^|\]]*\|)?([^\]]+)\]\]/g, '$1');
  text = text.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
  text = text.replace(/^[#>\-*+]\s+/gm, '');
  text = text.replace(/[*_~]{1,3}([^*_~]+)[*_~]{1,3}/g, '$1');
  text = text.replace(/\s+/g, ' ').trim();
  if (!text) return '';
  return text.length > maxLen ? text.slice(0, maxLen - 1) + '…' : text;
}

function resolveReplyTargetForFlatEntry(m, entryPos, activeEntries, room) {
  if (!m || typeof m !== 'object') return null;
  const sender = m.sender || m.role || 'assistant';
  if (sender === 'user') return null;

  const isUserEntry = (e) => e && e.m && (e.m.sender || e.m.role || 'assistant') === 'user';
  const makeTarget = (targetPos, fallbackLabel = '') => {
    if (targetPos >= 0 && targetPos < activeEntries.length) {
      const targetEntry = activeEntries[targetPos];
      const rawTxt = targetEntry.m.text || (Array.isArray(targetEntry.m.attachments) && targetEntry.m.attachments.length > 0 ? '[첨부 이미지/파일]' : '');
      const summary = summarizeReplyTargetText(rawTxt) || fallbackLabel;
      if (!summary) return null;
      return {
        targetPos,
        targetIdx: targetEntry.idx,
        summary,
        isStatic: false,
      };
    }
    const cleanFallback = summarizeReplyTargetText(fallbackLabel);
    return cleanFallback ? { targetPos: -1, targetIdx: null, summary: cleanFallback, isStatic: true } : null;
  };

  // 1. 명시적 메시지 ID 매칭 (replyToMsgId / userMsgId)
  const targetMsgId = m.replyToMsgId || m.userMsgId || null;
  if (targetMsgId !== null && targetMsgId !== undefined && targetMsgId !== '') {
    for (let i = entryPos - 1; i >= 0; i--) {
      if (isUserEntry(activeEntries[i]) && String(activeEntries[i].m.id) === String(targetMsgId)) {
        return makeTarget(i);
      }
    }
  }

  // 2. groupId / containerId / replyToGroupId 일치하는 가장 가까운 이전 사용자 질문
  const targetGid = String(m.replyToGroupId || m.groupId || m.containerId || m.group_id || '').trim();
  if (targetGid) {
    for (let i = entryPos - 1; i >= 0; i--) {
      if (!isUserEntry(activeEntries[i])) continue;
      const uGid = String(activeEntries[i].m.groupId || activeEntries[i].m.containerId || activeEntries[i].m.group_id || '').trim();
      if (uGid && uGid === targetGid) {
        return makeTarget(i);
      }
    }
  }

  // 3. 하위 에이전트 보고(bypassedFromRoomId / childRoomId / taskId) -> delegatedRooms 보유 assistant의 groupId 추적
  const childRoomId = String(m.bypassedFromRoomId || m.childRoomId || '').trim();
  const taskId = String(m.taskId || '').trim();
  if (childRoomId || taskId) {
    for (let i = entryPos - 1; i >= 0; i--) {
      const am = activeEntries[i].m;
      if (!am || (am.sender || am.role) === 'user') continue;
      const delegated = Array.isArray(am.delegatedRooms) ? am.delegatedRooms : [];
      const matched = delegated.some(d =>
        d && (
          (childRoomId && (String(d.roomId || '') === childRoomId || String(d.childRoomId || '') === childRoomId)) ||
          (taskId && String(d.taskId || '') === taskId)
        )
      );
      if (matched) {
        const aGid = String(am.groupId || am.containerId || am.group_id || '').trim();
        if (aGid) {
          for (let j = i - 1; j >= 0; j--) {
            if (!isUserEntry(activeEntries[j])) continue;
            const uGid = String(activeEntries[j].m.groupId || activeEntries[j].m.containerId || activeEntries[j].m.group_id || '').trim();
            if (uGid && uGid === aGid) return makeTarget(j);
          }
        }
        for (let j = i - 1; j >= 0; j--) {
          if (isUserEntry(activeEntries[j])) return makeTarget(j);
        }
      }
    }
    const hint = m.taskTitle || m.instruction || m.agentName || '';
    if (hint) return makeTarget(-1, hint);
  }

  // 4. 폴백: 직전의 가장 가까운 사용자 질문
  for (let i = entryPos - 1; i >= 0; i--) {
    if (isUserEntry(activeEntries[i])) {
      return makeTarget(i);
    }
  }
  return null;
}

function shouldShowReplyQuote(m, entryPos, activeEntries, room, replyTarget) {
  if (!replyTarget || !replyTarget.summary) return false;
  if (replyTarget.targetPos >= 0 && replyTarget.targetPos < entryPos - 1) return true;
  if (
    m.turnType === 'delegation_result' ||
    Boolean(m.bypassedFromRoomId) ||
    Boolean(m.replyToGroupId) ||
    (typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(m)) ||
    (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m))
  ) {
    return true;
  }
  // 마스터 방에서 최근 15분 내 사용자 질문이 2건 이상이면 동시 주제 구분을 위해 인용바 표시
  const isCore = room && typeof CORE_ROOM_ID !== 'undefined' && room.id === CORE_ROOM_ID;
  if (isCore) {
    const refMs = (typeof parseTimestampMs === 'function' ? parseTimestampMs(m.createdAt) : Number(m.createdAt)) || 0;
    const windowMs = 15 * 60 * 1000;
    let recentUsers = 0;
    for (let i = entryPos - 1; i >= 0; i--) {
      const em = activeEntries[i].m;
      if (!em || (em.sender || em.role) !== 'user') continue;
      const uMs = (typeof parseTimestampMs === 'function' ? parseTimestampMs(em.createdAt) : Number(em.createdAt)) || 0;
      if (refMs > 0 && uMs > 0 && (refMs - uMs) > windowMs) break;
      recentUsers += 1;
      if (recentUsers >= 2) return true;
    }
  }
  return false;
}

function buildReplyQuoteBarDom(replyTarget) {
  const isStatic = replyTarget.isStatic || replyTarget.targetIdx === null || replyTarget.targetIdx === undefined;
  const el = document.createElement(isStatic ? 'div' : 'button');
  el.className = 'msg-reply-quote' + (isStatic ? ' is-static' : '');
  if (!isStatic) {
    el.type = 'button';
    el.title = '원본 질문으로 이동';
    el.onclick = (ev) => {
      ev.stopPropagation();
      jumpToMessageByIndex(replyTarget.targetIdx);
    };
  }
  el.innerHTML = `<span class="reply-quote-icon">↩</span><span class="reply-quote-text">"${escapeHtml(replyTarget.summary)}" 에 대한 응답</span>`;
  return el;
}

function jumpToMessageByIndex(targetIdx) {
  const performScroll = () => {
    const targetEl = document.getElementById(`msg-row-${targetIdx}`);
    if (!targetEl) return false;
    isAutoScrollPinned = false;
    targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    targetEl.classList.remove('is-jump-highlight');
    // 강제 리플로우로 연속 탭 시에도 애니메이션 재실행
    void targetEl.offsetWidth;
    targetEl.classList.add('is-jump-highlight');
    setTimeout(() => targetEl.classList.remove('is-jump-highlight'), 1400);
    return true;
  };
  if (performScroll()) return;
  const room = getCurrentRoom();
  if (!room) return;
  const total = Array.isArray(room.messages) ? room.messages.length : 0;
  window._roomFlatVisibleCountMap[room.id] = Math.max(total, FLAT_TIMELINE_PAGE_SIZE);
  renderMessagesForCurrentRoom(false);
  setTimeout(performScroll, 60);
}

function loadMoreFlatMessages(roomId) {
  if (!roomId) return;
  const curr = Number(window._roomFlatVisibleCountMap[roomId]) || FLAT_TIMELINE_PAGE_SIZE;
  window._roomFlatVisibleCountMap[roomId] = curr + FLAT_TIMELINE_PAGE_SIZE;
  const container = document.getElementById('messages-container');
  const prevHeight = container ? container.scrollHeight : 0;
  const prevTop = container ? container.scrollTop : 0;
  isAutoScrollPinned = false;
  renderMessagesForCurrentRoom(false);
  if (container) {
    const nextHeight = container.scrollHeight;
    isProgrammaticScroll = true;
    container.scrollTop = prevTop + Math.max(0, nextHeight - prevHeight);
    _lastScrollTop = container.scrollTop;
  }
}

function _getDelegatedRoomsList(m) {
  if (!m || typeof m !== 'object') return [];
  if (Array.isArray(m.delegatedRooms)) return m.delegatedRooms;
  if (Array.isArray(m.delegated_rooms)) return m.delegated_rooms;
  return [];
}

function hasLinkedSubAgentInFlatEntries(m, entryPos, activeEntries) {
  if (!m || !Array.isArray(activeEntries)) return false;
  const isUserEntry = (e) => e && e.m && (e.m.sender || e.m.role || 'assistant') === 'user';
  const isSubAgentEntry = (e) => e && e.m && (
    (typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(e.m)) ||
    (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(e.m))
  );

  // (a) delegatedRooms / delegated_rooms 명시적 매칭
  const delList = _getDelegatedRoomsList(m);
  if (delList.length > 0) {
    const targetRoomIds = new Set();
    const targetTaskIds = new Set();
    delList.forEach(d => {
      if (!d || typeof d !== 'object') return;
      const rid = String(d.roomId || d.childRoomId || '').trim();
      const tid = String(d.taskId || '').trim();
      if (rid) targetRoomIds.add(rid);
      if (tid) targetTaskIds.add(tid);
    });
    if (targetRoomIds.size > 0 || targetTaskIds.size > 0) {
      for (let j = 0; j < activeEntries.length; j++) {
        if (j === entryPos || !isSubAgentEntry(activeEntries[j])) continue;
        const other = activeEntries[j].m;
        const oRid = String(
          other.bypassedFromRoomId ||
          other.childRoomId ||
          (typeof getChildAgentRoomId === 'function' ? getChildAgentRoomId(other) : '') ||
          ''
        ).trim();
        if (oRid && targetRoomIds.has(oRid)) return true;
        const oTid = String(other.slotTaskId || other.taskId || '').trim();
        if (oTid && targetTaskIds.has(oTid)) return true;
        if (Array.isArray(other.steps) && other.steps.some(s => s && targetTaskIds.has(String(s.taskId || '').trim()))) {
          return true;
        }
      }
    }
  }

  // (b) 동일 턴 내 양방향 탐색 (사용자 메시지 경계에서 중단)
  const getGid = (obj) => String((obj && (obj.groupId || obj.containerId || obj.group_id)) || '').trim();
  const mGid = getGid(m);
  const isCompatibleGid = (other) => {
    const otherGid = getGid(other);
    return !mGid || !otherGid || mGid === otherGid;
  };

  for (let i = entryPos + 1; i < activeEntries.length; i++) {
    if (isUserEntry(activeEntries[i])) break;
    if (isSubAgentEntry(activeEntries[i]) && isCompatibleGid(activeEntries[i].m)) {
      return true;
    }
  }
  for (let i = entryPos - 1; i >= 0; i--) {
    if (isUserEntry(activeEntries[i])) break;
    if (isSubAgentEntry(activeEntries[i]) && isCompatibleGid(activeEntries[i].m)) {
      return true;
    }
  }
  return false;
}

function getFlatDelegationAckDisposition(m, entryPos, activeEntries) {
  if (!m || typeof m !== 'object') return 'normal';
  const sender = m.sender || m.role || 'assistant';
  if (sender === 'user') return 'normal';
  if (typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(m)) return 'normal';
  if (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m)) return 'normal';

  const meta = typeof extractSlotMetadata === 'function' ? extractSlotMetadata(m) : null;
  if (!meta || typeof isDelegationAckCandidate !== 'function' || !isDelegationAckCandidate(m, meta)) {
    return 'normal';
  }
  if (hasLinkedSubAgentInFlatEntries(m, entryPos, activeEntries)) {
    return 'hide';
  }
  if (typeof isMasterDelegationAckMessage === 'function' && isMasterDelegationAckMessage(m, meta, false)) {
    return 'compact_status';
  }
  return 'normal';
}

function buildCompactDelegationStatusDom(m, idx) {
  const el = document.createElement('div');
  el.className = 'msg assistant flat-delegation-status';
  el.id = `msg-row-${idx}`;
  el.setAttribute('data-msg-idx', String(idx));
  if (m && m.id !== undefined && m.id !== null && m.id !== '') {
    el.setAttribute('data-msg-id', String(m.id));
  }
  const isRunning = _getDelegatedRoomsList(m).some(d => d && (d.status === 'running' || d.status === 'queued'));
  const text = String((m && m.text) || '').trim();
  el.innerHTML = `<span class="flat-delegation-dot${isRunning ? ' is-running' : ''}" aria-hidden="true"></span><span class="flat-delegation-text">${escapeHtml(text)}</span>`;
  return el;
}

function renderFlatChronologicalThread(thread, activeEntries, queuedEntries, room, liveState, appendDateDividerIfNeeded) {
  thread.classList.add('is-flat-timeline');
  const visibleLimit = Number(window._roomFlatVisibleCountMap[room.id]) || FLAT_TIMELINE_PAGE_SIZE;
  const startPos = Math.max(0, activeEntries.length - visibleLimit);

  if (startPos > 0) {
    const moreWrap = document.createElement('div');
    moreWrap.className = 'flat-load-more-wrap';
    moreWrap.innerHTML = `<button type="button" class="flat-load-more-btn" onclick="loadMoreFlatMessages('${escapeHtml(room.id)}')">이전 대화 ${startPos}개 더 보기</button>`;
    thread.appendChild(moreWrap);
  }

  for (let pos = startPos; pos < activeEntries.length; pos++) {
    const entry = activeEntries[pos];
    const m = entry.m;
    const idx = entry.idx;
    if (!m) continue;

    const ackDisposition = getFlatDelegationAckDisposition(m, pos, activeEntries);
    if (ackDisposition === 'hide') continue;

    appendDateDividerIfNeeded(m.createdAt);

    if (ackDisposition === 'compact_status') {
      thread.appendChild(buildCompactDelegationStatusDom(m, idx));
      continue;
    }

    const row = buildMessageRowDom(m, idx, 0);
    if (!row) continue;
    row.id = `msg-row-${idx}`;
    row.setAttribute('data-msg-idx', String(idx));

    const sender = m.sender || m.role || 'assistant';
    if (sender !== 'user') {
      const replyTarget = resolveReplyTargetForFlatEntry(m, pos, activeEntries, room);
      if (shouldShowReplyQuote(m, pos, activeEntries, room, replyTarget)) {
        const quoteBar = buildReplyQuoteBarDom(replyTarget);
        const head = row.querySelector('.assistant-head');
        if (head && head.nextSibling) {
          row.insertBefore(quoteBar, head.nextSibling);
        } else if (head) {
          row.appendChild(quoteBar);
        } else {
          row.insertBefore(quoteBar, row.firstChild);
        }
      }
    }
    thread.appendChild(row);
  }

  if (liveState && liveState.isRunning) {
    appendDateDividerIfNeeded(liveState.startedAt || Date.now());
    const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
    if (liveRow) {
      thread.appendChild(liveRow);
    }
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
