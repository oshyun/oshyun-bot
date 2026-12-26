// ─── 턴 아코디언 컨테이너 상태 관리 (레거시 호환 유지) ───
window._roomTurnCollapsedMap = window._roomTurnCollapsedMap || {};
window._roomTurnLastSeenAtMap = window._roomTurnLastSeenAtMap || {};

const TURN_AUTO_COLLAPSE_MS = 60 * 60 * 1000;

function isTurnCollapsed(roomId, turnId, lastCreatedAt = null) {
  if (!roomId || !turnId) return false;
  const key = `${roomId}__${turnId}`;
  const lastMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(lastCreatedAt)
    : (() => {
      if (lastCreatedAt == null || lastCreatedAt === '') return 0;
      const n = Number(lastCreatedAt);
      if (Number.isFinite(n) && n > 0) return n < 1e12 ? n * 1000 : n;
      const parsed = Date.parse(String(lastCreatedAt));
      return Number.isFinite(parsed) ? parsed : 0;
    })();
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
  const _appendEntryToTurn = (turn, entry, { isUser, gid, overwriteTitle }) => {
    const { m } = entry;
    turn.entries.push(entry);
    if (isUser) {
      turn.userEntries.push(entry);
      if (!turn.userEntry) turn.userEntry = entry;
    }
    if (isSubAgentSlotMessage(m)) turn.subAgentSlots.push(entry);
    if (m.isError) turn.hasError = true;
    if ((overwriteTitle || !turn.turnTitle) && (m.containerTitle || m.turnTitle)) {
      turn.turnTitle = m.containerTitle || m.turnTitle;
      turn.containerTitle = turn.turnTitle;
    }
    if (isAiReanchoredMessage(m)) turn.isAiReanchored = true;
    if (m.sessionId || m.session_id) turn.sessionId = m.sessionId || m.session_id;
    if (gid && !turn.groupId && (overwriteTitle || !turn.containerId)) {
      turn.groupId = gid;
      turn.containerId = gid;
      turn.isPendingContainer = false;
      turnByKey.set(gid, turn);
    }
    const prevMs = typeof parseTimestampMs === 'function'
      ? parseTimestampMs(turn.lastCreatedAt || turn.createdAt)
      : (Number(turn.lastCreatedAt || turn.createdAt) || 0);
    const entryMs = typeof parseTimestampMs === 'function'
      ? parseTimestampMs(m.createdAt)
      : (Number(m.createdAt) || Date.now());
    turn.lastCreatedAt = Math.max(prevMs, entryMs);
    turn.lastActivityAt = turn.lastCreatedAt;
  };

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
      _appendEntryToTurn(currentTurn, entry, { isUser, gid, overwriteTitle: true });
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
      _appendEntryToTurn(currentTurn, entry, { isUser, gid, overwriteTitle: false });
    }
  });

  const mergedTurns = mergeTurnsByChildRoom(turns);
  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  const turnOrderMap = new Map(mergedTurns.map((t, idx) => [t, idx]));
  const getFirstMsgId = (t) => {
    const candidates = [];
    if (t && t.userEntry && t.userEntry.m && t.userEntry.m.id != null) candidates.push(Number(t.userEntry.m.id));
    if (t && Array.isArray(t.responses)) {
      t.responses.forEach(r => { if (r && r.m && r.m.id != null) candidates.push(Number(r.m.id)); });
    }
    if (t && Array.isArray(t.subAgentSlots)) {
      t.subAgentSlots.forEach(s => { if (s && s.m && s.m.id != null) candidates.push(Number(s.m.id)); });
    }
    const valid = candidates.filter(n => Number.isFinite(n));
    return valid.length > 0 ? Math.min(...valid) : Number.MAX_SAFE_INTEGER;
  };
  mergedTurns.sort((a, b) => {
    const diff = toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt);
    if (diff !== 0) return diff;
    const idDiff = getFirstMsgId(a) - getFirstMsgId(b);
    if (idDiff !== 0) return idDiff;
    return (turnOrderMap.get(a) || 0) - (turnOrderMap.get(b) || 0);
  });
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
