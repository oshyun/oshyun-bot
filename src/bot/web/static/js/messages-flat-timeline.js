// ─── 플랫 카톡방 타임라인 모드 (컨테이너 분배 없이 도착 순서대로 표시 + 원본 질문 인용바) ───
const FLAT_CHAT_TIMELINE_MODE = true;
const FLAT_TIMELINE_PAGE_SIZE = 80;
window._roomFlatVisibleCountMap = window._roomFlatVisibleCountMap || {};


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

window._flatResponseBucketMap = window._flatResponseBucketMap || {};

const _INTERIM_PREAMBLE_PATTERNS = [
  /(완료되는 대로|끝나는 대로|확인되는 대로|결과가 나오는 대로)[^\n]{0,28}(답변|보고|안내|알려|전달|회신)(드리겠습니다|하겠습니다|드립니다)\.?$/,
  /^[^\n]{0,130}(결과를 기다리고 있습니다|실행을 기다리고 있습니다|처리를 기다리고 있습니다|잠시만 기다려\s?주세요|에이전트에서[^\n]{0,90}(진행|처리|확인|작성|추천|분석|검증|조회|정리|실행)\s*중입니다)\.?$/,
];

function stripLeadingInterimPreamble(rawText) {
  const full = String(rawText || '');
  if (!full.trim()) return { cleanedText: full, strippedLines: [] };
  const lines = full.split(/\r?\n/);
  const nonEmptyCount = lines.filter(l => l.trim().length > 0).length;
  if (nonEmptyCount < 2) {
    return { cleanedText: full, strippedLines: [] };
  }

  const strippedLines = [];
  let idx = 0;
  let checkedNonEmpty = 0;
  while (idx < lines.length && checkedNonEmpty < 2) {
    const trimmed = lines[idx].trim();
    if (!trimmed) {
      idx += 1;
      continue;
    }
    const isPreamble = _INTERIM_PREAMBLE_PATTERNS.some(re => re.test(trimmed));
    if (!isPreamble) break;
    strippedLines.push(trimmed);
    checkedNonEmpty += 1;
    idx += 1;
  }

  if (strippedLines.length === 0) {
    return { cleanedText: full, strippedLines: [] };
  }

  let remStart = idx;
  while (remStart < lines.length && !lines[remStart].trim()) {
    remStart += 1;
  }
  const remaining = lines.slice(remStart).join('\n').trim();
  if (remaining.length < 15) {
    return { cleanedText: full, strippedLines: [] };
  }
  return { cleanedText: remaining, strippedLines };
}

function cloneMessageWithCleanText(m, cleanedText) {
  if (!m || typeof m !== 'object') return m;
  const cloned = Object.assign({}, m, { text: cleanedText });
  if (typeof m.summaryText === 'string' && m.summaryText.trim()) {
    cloned.summaryText = stripLeadingInterimPreamble(m.summaryText).cleanedText;
  }
  if (Array.isArray(m.steps)) {
    let stepsChanged = false;
    const nextSteps = m.steps.map(s => {
      if (s && typeof s === 'object' && (s.kind === 'subagent_bypass' || s.tool === 'bypass') && typeof s.summaryText === 'string' && s.summaryText.trim()) {
        const cleanedSummary = stripLeadingInterimPreamble(s.summaryText).cleanedText;
        if (cleanedSummary !== s.summaryText) {
          stepsChanged = true;
          return Object.assign({}, s, { summaryText: cleanedSummary });
        }
      }
      return s;
    });
    if (stepsChanged) {
      cloned.steps = nextSteps;
    }
  }
  return cloned;
}

function _getEntryGroupId(obj) {
  return String((obj && (obj.groupId || obj.containerId || obj.group_id)) || '').trim();
}

function resolveFlatQuestionBucket(m, entryPos, activeEntries, resolvedBucketsByPos, userEpoch, roomId = '') {
  const keyPrefix = roomId ? `${roomId}:` : '';
  const makeKey = (raw) => `${keyPrefix}${raw}`;
  if (!m || typeof m !== 'object') return { bucketKey: makeKey(`solo:${entryPos}`), userPos: -1 };
  const isUserEntry = (e) => e && e.m && (e.m.sender || e.m.role || 'assistant') === 'user';

  // (1) 명시적 replyToMsgId / userMsgId 매칭
  const targetMsgId = m.replyToMsgId || m.userMsgId || null;
  if (targetMsgId !== null && targetMsgId !== undefined && targetMsgId !== '') {
    for (let i = entryPos - 1; i >= 0; i--) {
      if (isUserEntry(activeEntries[i]) && String(activeEntries[i].m.id) === String(targetMsgId)) {
        return { bucketKey: makeKey(`u:${i}`), userPos: i };
      }
    }
  }

  // (2) groupId / replyToGroupId / containerId 일치하는 가장 가까운 이전 사용자 질문
  const targetGid = String(m.replyToGroupId || m.groupId || m.containerId || m.group_id || '').trim();
  if (targetGid) {
    for (let i = entryPos - 1; i >= 0; i--) {
      if (!isUserEntry(activeEntries[i])) continue;
      if (_getEntryGroupId(activeEntries[i].m) === targetGid) {
        return { bucketKey: makeKey(`u:${i}`), userPos: i };
      }
    }
  }

  // (3) 하위 에이전트 보고(childRoomId / taskId) -> delegatedRooms 보유 이전 어시스턴트의 버킷 상속
  const childRoomId = String(m.bypassedFromRoomId || m.childRoomId || '').trim();
  const taskId = String(m.slotTaskId || m.taskId || '').trim();
  if (childRoomId || taskId) {
    for (let i = entryPos - 1; i >= 0; i--) {
      const am = activeEntries[i].m;
      if (!am || (am.sender || am.role) === 'user') continue;
      const delegated = _getDelegatedRoomsList(am);
      const matched = delegated.some(d =>
        d && (
          (childRoomId && (String(d.roomId || '') === childRoomId || String(d.childRoomId || '') === childRoomId)) ||
          (taskId && String(d.taskId || '') === taskId)
        )
      );
      if (matched && resolvedBucketsByPos && resolvedBucketsByPos.has(i)) {
        return resolvedBucketsByPos.get(i);
      }
    }
  }

  // (4) groupId가 없으면 직전의 가장 가까운 사용자 질문
  if (!targetGid) {
    for (let i = entryPos - 1; i >= 0; i--) {
      if (isUserEntry(activeEntries[i])) {
        return { bucketKey: makeKey(`u:${i}`), userPos: i };
      }
    }
  }

  // (5) groupId가 있지만 일치하는 이전 사용자 질문이 없음 (독립 정기 스케줄/드리밍 보고)
  if (targetGid) {
    return { bucketKey: makeKey(`g:${targetGid}:${userEpoch}`), userPos: -1 };
  }

  // (6) 폴백
  return { bucketKey: makeKey(`solo:${entryPos}`), userPos: -1 };
}

function _compareFlatBucketItems(a, b) {
  const aM = a && a.entry ? a.entry.m : null;
  const bM = b && b.entry ? b.entry.m : null;
  const aId = (aM && aM.id !== undefined && aM.id !== null && aM.id !== '') ? Number(aM.id) : NaN;
  const bId = (bM && bM.id !== undefined && bM.id !== null && bM.id !== '') ? Number(bM.id) : NaN;
  const aValid = Number.isFinite(aId) && aId > 0;
  const bValid = Number.isFinite(bId) && bId > 0;
  if (aValid && bValid && aId !== bId) return aId - bId;
  return (Number(a && a.pos) || 0) - (Number(b && b.pos) || 0);
}

function buildFlatTimelineRenderItems(activeEntries, room) {
  const userItems = [];
  const bucketMap = new Map();
  const resolvedBucketsByPos = new Map();
  const isUserEntry = (e) => e && e.m && (e.m.sender || e.m.role || 'assistant') === 'user';
  let userEpoch = 0;

  for (let pos = 0; pos < activeEntries.length; pos++) {
    const entry = activeEntries[pos];
    const m = entry && entry.m;
    if (!m) continue;
    if (isUserEntry(entry)) {
      userEpoch += 1;
      userItems.push({ kind: 'user', orderPos: pos, entry });
      continue;
    }
    const resolved = resolveFlatQuestionBucket(m, pos, activeEntries, resolvedBucketsByPos, userEpoch, room && room.id ? String(room.id) : '');
    resolvedBucketsByPos.set(pos, resolved);
    let bucket = bucketMap.get(resolved.bucketKey);
    if (!bucket) {
      bucket = {
        bucketKey: resolved.bucketKey,
        userPos: resolved.userPos,
        userEntry: resolved.userPos >= 0 ? activeEntries[resolved.userPos] : null,
        rawEntries: [],
        pendingSlots: [],
        delegationAcks: [],
        substantiveEntries: [],
        orderedEntries: [],
        anchorPos: pos,
        hasHiddenDetails: false,
        lastCreatedAt: m.createdAt || 0,
      };
      bucketMap.set(resolved.bucketKey, bucket);
    }
    bucket.rawEntries.push({ entry, pos });
  }

  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  const bucketItems = [];
  bucketMap.forEach(bucket => {
    const bucketHasSubAgent = bucket.rawEntries.some(({ entry }) => {
      const em = entry && entry.m;
      return em && (
        (typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(em)) ||
        (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(em))
      );
    });

    bucket.rawEntries.forEach(({ entry, pos }) => {
      const m = entry.m;
      const meta = typeof extractSlotMetadata === 'function' ? extractSlotMetadata(m) : null;
      const isSlot = typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(m);
      const isReport = typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m);
      const isErr = Boolean((meta && meta.isErrorMsg) || m.isError || (typeof m.text === 'string' && m.text.startsWith('⚠️')));
      const rawText = String(m.text || '');

      const isPendingSlot = Boolean(
        isSlot && (
          m.isSlotPlaceholder === true ||
          (meta && meta.isSlotPending === true) ||
          !rawText.trim()
        )
      );
      if (isPendingSlot) {
        const pendingItem = { entry, pos, meta, kind: 'running', isPending: true };
        bucket.pendingSlots.push(pendingItem);
        bucket.orderedEntries.push(pendingItem);
        return;
      }

      const isAckCandidate = Boolean(
        !isSlot && !isReport && !isErr && meta &&
        typeof isDelegationAckCandidate === 'function' &&
        isDelegationAckCandidate(m, meta)
      );
      const isDelegationAck = Boolean(
        isAckCandidate && (
          (bucket.rawEntries.length > 1 && bucketHasSubAgent) ||
          (typeof isMasterDelegationAckMessage === 'function' && isMasterDelegationAckMessage(m, meta, false))
        )
      );
      if (isDelegationAck) {
        bucket.delegationAcks.push({ entry, pos, meta, kind: 'ack' });
        return;
      }

      const cleaned = isErr
        ? { cleanedText: rawText, strippedLines: [] }
        : stripLeadingInterimPreamble(rawText);
      const subItem = {
        entry,
        pos,
        meta,
        rawText,
        cleanedText: cleaned.cleanedText,
        strippedLines: cleaned.strippedLines,
        kind: (isSlot || isReport || m.channel === 'thread_bypass') ? 'sub' : 'master',
        isPending: false,
      };
      bucket.substantiveEntries.push(subItem);
      bucket.orderedEntries.push(subItem);
    });

    // 발주/DB ID(오름차순) 기준으로 고정 정렬해 병렬 실행·비순차 완료 시 순서 반전을 원천 차단한다.
    bucket.pendingSlots.sort(_compareFlatBucketItems);
    bucket.substantiveEntries.sort(_compareFlatBucketItems);
    bucket.orderedEntries.sort(_compareFlatBucketItems);

    // 단일 고정 앵커 규칙: 버킷의 타임라인 위치(anchorPos)는 최초 가시 항목(또는 슬롯)의 생성 위치로 영구 고정한다.
    // 후속 질문이 들어온 뒤 이전 질문 버킷에 추가 보고/슬롯이 합류해도 버킷이 후속 질문 아래로 순간이동하지 않는다.
    const anchorSource = bucket.orderedEntries.length > 0 ? bucket.orderedEntries : bucket.rawEntries;
    let firstAnchorPos = (anchorSource[0] && typeof anchorSource[0].pos === 'number')
      ? anchorSource[0].pos
      : bucket.anchorPos;
    let maxCreatedRaw = bucket.lastCreatedAt;
    let maxCreatedMs = toMs(maxCreatedRaw);
    anchorSource.forEach(item => {
      if (typeof item.pos === 'number' && item.pos < firstAnchorPos) {
        firstAnchorPos = item.pos;
      }
      const ts = item && item.entry && item.entry.m ? item.entry.m.createdAt : 0;
      const ms = toMs(ts);
      if (ms >= maxCreatedMs && ts) {
        maxCreatedMs = ms;
        maxCreatedRaw = ts;
      }
    });
    bucket.anchorPos = firstAnchorPos;
    bucket.lastCreatedAt = maxCreatedRaw;

    bucket.hasHiddenDetails = Boolean(
      bucket.rawEntries.length > 1 ||
      bucket.substantiveEntries.some(s => s.strippedLines.length > 0)
    );

    bucketItems.push({ kind: 'bucket', orderPos: bucket.anchorPos, bucket });
  });

  const renderItems = [...userItems, ...bucketItems];
  renderItems.sort((a, b) => a.orderPos - b.orderPos);
  return renderItems;
}

function _buildReplyTargetFromBucket(bucket, activeEntries) {
  if (!bucket || bucket.userPos < 0 || !bucket.userEntry || !bucket.userEntry.m) return null;
  const um = bucket.userEntry.m;
  const rawTxt = um.text || (Array.isArray(um.attachments) && um.attachments.length > 0 ? '[첨부 이미지/파일]' : '');
  const summary = summarizeReplyTargetText(rawTxt);
  if (!summary) return null;
  return {
    targetPos: bucket.userPos,
    targetIdx: bucket.userEntry.idx,
    summary,
    isStatic: false,
  };
}

function _hasInterveningUserMessage(startPos, endPos, activeEntries) {
  if (startPos < 0 || endPos <= startPos + 1) return false;
  for (let i = startPos + 1; i < endPos; i++) {
    const em = activeEntries[i] && activeEntries[i].m;
    if (em && (em.sender || em.role || 'assistant') === 'user') return true;
  }
  return false;
}

function _insertQuoteBarIntoRow(row, quoteBar) {
  if (!row || !quoteBar) return;
  const head = row.querySelector('.assistant-head');
  if (head && head.nextSibling) {
    row.insertBefore(quoteBar, head.nextSibling);
  } else if (head) {
    row.appendChild(quoteBar);
  } else {
    row.insertBefore(quoteBar, row.firstChild);
  }
}

function _attachBucketQuoteBarIfNeeded(row, m, entryPos, bucket, activeEntries, room) {
  const replyTarget = _buildReplyTargetFromBucket(bucket, activeEntries);
  if (!replyTarget) return;
  if (
    _hasInterveningUserMessage(bucket.userPos, bucket.anchorPos, activeEntries) ||
    shouldShowReplyQuote(m, entryPos, activeEntries, room, replyTarget)
  ) {
    _insertQuoteBarIntoRow(row, buildReplyQuoteBarDom(replyTarget));
  }
}

function appendViewAllResponsesButton(row, bucket) {
  if (!row || !bucket || !bucket.hasHiddenDetails) return;
  const label = bucket.rawEntries.length > 1
    ? `모든 응답 보기 (${bucket.rawEntries.length})`
    : '원문·과정 보기';
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn-view-all-responses';
  btn.setAttribute('data-bucket-key', bucket.bucketKey);
  btn.textContent = label;
  btn.onclick = (ev) => {
    ev.stopPropagation();
    openAllResponsesModal(bucket.bucketKey);
  };

  const actions = row.querySelector('.msg-actions');
  if (actions) {
    const metaEl = actions.querySelector('.msg-meta');
    if (metaEl) {
      actions.insertBefore(btn, metaEl);
    } else {
      actions.appendChild(btn);
    }
    return;
  }
  const footer = document.createElement('div');
  footer.className = 'flat-bucket-footer';
  footer.appendChild(btn);
  row.appendChild(footer);
}

function _resolveAgentDisplayLabel(m, room) {
  if (!m) return '어시스턴트';
  if (typeof getAssistantDisplayInfo === 'function') {
    const info = getAssistantDisplayInfo(room, m);
    if (info && info.name) return info.name;
  }
  return m.agentName || m.subagentTitle || '어시스턴트';
}

function _buildThreadAndOpenRoomActionsHtml(childRoomId, label, closeAllResponses = false) {
  if (!childRoomId) return '';
  const safeId = escapeHtml(childRoomId);
  const safeLabel = escapeHtml(label || '하위 작업');
  const closePrefix = closeAllResponses ? "closeModal('modal-all-responses'); " : '';
  const openRoomBtn = closeAllResponses
    ? `<button type="button" class="consolidated-open-room-link" onclick="event.stopPropagation(); if (typeof openOriginalSubRoom === 'function') openOriginalSubRoom('${safeId}');" title="심화 작업 전용: 원본 하위 대화방으로 직접 진입">원본 방 열기</button>`
    : '';
  return `<span class="consolidated-section-actions"><button type="button" class="consolidated-thread-link" onclick="event.stopPropagation(); ${closePrefix}if (typeof openSubSessionChip === 'function') openSubSessionChip('${safeId}', '${safeLabel}');">스레드 ↗</button>${openRoomBtn}</span>`;
}

function _buildSlotLivePreviewHtml(childRoomId, slotTaskId = '', bypassStepObj = null) {
  if (!childRoomId) return '';
  const childLive = typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
  const ownsLive = typeof isLiveStateOwnedBySlot === 'function'
    ? isLiveStateOwnedBySlot(childLive, slotTaskId, bypassStepObj)
    : Boolean(childLive && childLive.isRunning);
  if (!ownsLive) return '';
  const subRoom = typeof getRoomById === 'function' ? getRoomById(childRoomId) : null;
  const parts = [];

  const steps = childLive && Array.isArray(childLive.steps) ? childLive.steps : [];
  let streamPreview = childLive && typeof childLive.streamText === 'string' ? childLive.streamText.trim() : '';
  if (!streamPreview && subRoom && Array.isArray(subRoom.messages) && subRoom.messages.length > 0) {
    for (let i = subRoom.messages.length - 1; i >= 0; i--) {
      const sm = subRoom.messages[i];
      if (sm && (sm.sender || sm.role) !== 'user' && typeof sm.text === 'string' && sm.text.trim()) {
        streamPreview = sm.text.trim();
        break;
      }
    }
  }

  if (steps.length > 0) {
    const stepLimit = streamPreview ? 2 : 3;
    const recentSteps = steps.slice(-stepLimit).map(st => {
      const title = String((st && (st.title || st.tool)) || '작업 진행 중…').trim();
      const status = st && st.status ? String(st.status) : 'running';
      const isDone = status === 'done' || status === 'completed';
      const isErr = status === 'error' || status === 'failed';
      const iconCls = isErr ? 'is-error' : (isDone ? 'is-done' : 'is-running');
      return `<div class="slot-live-step-item"><span class="flat-delegation-dot ${iconCls}" aria-hidden="true"></span><span class="slot-live-step-text">${escapeHtml(title)}</span></div>`;
    }).join('');
    parts.push(`<div class="slot-live-steps-list">${recentSteps}</div>`);
  }

  if (streamPreview) {
    const renderedHtml = typeof formatMarkdown === 'function'
      ? formatMarkdown(streamPreview)
      : escapeHtml(streamPreview);
    parts.push(`<div class="slot-live-stream-rendered is-streaming">${renderedHtml}</div>`);
  }
  return parts.join('');
}

function _resolveSubagentSectionTitle(m, meta, label, childRoomId) {
  const bypassStep = meta && meta.bypassStepObj;
  const subRoom = childRoomId && typeof getRoomById === 'function' ? getRoomById(childRoomId) : null;
  const rawTitle = String(
    (m && m.subagentTitle) ||
    (bypassStep && bypassStep.title) ||
    (subRoom && subRoom.title) ||
    ''
  ).trim();
  if (!rawTitle || rawTitle === label || rawTitle === childRoomId || /^room-[a-zA-Z0-9_\-]+$/.test(rawTitle)) {
    return '';
  }
  return rawTitle;
}

function _resolveConsolidatedSectionMeta(item, room) {
  const m = item && item.entry ? item.entry.m : null;
  if (!m) return null;
  const meta = item.meta || (typeof extractSlotMetadata === 'function' ? extractSlotMetadata(m) : null);
  const label = _resolveAgentDisplayLabel(m, room);
  const childRoomId = (meta && (meta.effectiveThreadRoomId || meta.childRoomId))
    || (typeof getChildAgentRoomId === 'function' ? getChildAgentRoomId(m) : '')
    || m.bypassedFromRoomId || m.childRoomId || '';
  const taskId = (meta && meta.targetThreadTaskId) || m.slotTaskId || '';
  const subTitle = _resolveSubagentSectionTitle(m, meta, label, childRoomId);
  const subTitleHtml = subTitle
    ? `<span class="consolidated-section-title" title="${escapeHtml(subTitle)}">${escapeHtml(subTitle)}</span>`
    : '';
  const threadLinkHtml = _buildThreadAndOpenRoomActionsHtml(childRoomId, subTitle || label, false);
  return { m, meta, label, childRoomId, taskId, subTitle, subTitleHtml, threadLinkHtml };
}

function _createConsolidatedSectionEl(info, extraClass = '') {
  const section = document.createElement('div');
  section.className = extraClass ? `consolidated-section ${extraClass}` : 'consolidated-section';
  if (info.m.id !== undefined && info.m.id !== null && info.m.id !== '') {
    section.setAttribute('data-msg-id', String(info.m.id));
  }
  if (info.childRoomId) section.setAttribute('data-child-room-id', info.childRoomId);
  if (info.taskId) section.setAttribute('data-task-id', info.taskId);
  return section;
}

function _buildPendingSlotSectionDom(pendingItem, room) {
  const info = _resolveConsolidatedSectionMeta(pendingItem, room);
  if (!info) return null;
  const { meta, label, childRoomId, taskId, subTitle, subTitleHtml, threadLinkHtml } = info;
  const bypassStepObj = meta && meta.bypassStepObj;

  const childLive = childRoomId && typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
  const isLiveOwned = typeof isLiveStateOwnedBySlot === 'function'
    ? isLiveStateOwnedBySlot(childLive, taskId, bypassStepObj)
    : Boolean(childLive && childLive.isRunning);
  const isQueuedSlot = Boolean(bypassStepObj && bypassStepObj.status === 'queued' && !isLiveOwned);
  const liveFeed = (isLiveOwned && childLive && childLive.feed)
    ? childLive.feed
    : ((bypassStepObj && bypassStepObj.reason) || (isQueuedSlot ? '대기열 대기 중…' : '하위 에이전트가 작업을 실행하고 있습니다…'));
  const hasLiveStream = Boolean(isLiveOwned && childLive && typeof childLive.streamText === 'string' && childLive.streamText.trim());
  const livePreviewHtml = isLiveOwned ? _buildSlotLivePreviewHtml(childRoomId, taskId, bypassStepObj) : '';

  const section = _createConsolidatedSectionEl(info, 'is-pending-section');
  const headEl = document.createElement('div');
  headEl.className = 'consolidated-section-head';
  const stateLabelText = isQueuedSlot ? '대기 중' : (hasLiveStream ? '실시간 응답 중' : '작업 중');
  headEl.innerHTML = `<span class="consolidated-section-identity"><span class="consolidated-agent-pill is-pending"><span class="flat-delegation-dot is-running" aria-hidden="true"></span><span class="consolidated-pending-label">${escapeHtml(label)} · ${stateLabelText}</span></span>${subTitleHtml}</span>${threadLinkHtml}`;
  section.appendChild(headEl);

  const slotCard = document.createElement('div');
  slotCard.className = 'msg-slot-placeholder is-consolidated-slot'
    + (childRoomId ? ' is-child-clickable' : '')
    + (hasLiveStream ? ' is-streaming-live' : '');
  slotCard.setAttribute('data-slot-status', isQueuedSlot ? 'queued' : 'running');
  if (childRoomId) {
    slotCard.setAttribute('data-child-room-id', childRoomId);
    if (taskId) slotCard.setAttribute('data-task-id', taskId);
    slotCard.title = '클릭 시 하위 스레드 패널 열기';
    slotCard.addEventListener('click', (ev) => {
      if (typeof _isSlotInteractiveClickTarget === 'function' && _isSlotInteractiveClickTarget(ev.target)) {
        return;
      }
      ev.stopPropagation();
      if (typeof handleSafeChildRoomNavigation === 'function') {
        handleSafeChildRoomNavigation(ev, childRoomId);
      } else if (typeof openSubSessionChip === 'function') {
        openSubSessionChip(childRoomId, subTitle || label);
      }
    });
  }
  slotCard.innerHTML = `
    <div class="slot-placeholder-top">
      <span class="spinner sm"></span>
      <span class="slot-live-feed-text shimmer">${escapeHtml(liveFeed)}</span>
    </div>
    <div class="slot-live-preview-body"${childRoomId ? ` data-child-room-id="${escapeHtml(childRoomId)}"` : ''}>${livePreviewHtml}</div>
  `;
  section.appendChild(slotCard);
  return section;
}

function _buildSubstantiveSectionDom(item, room) {
  const info = _resolveConsolidatedSectionMeta(item, room);
  if (!info) return null;
  const section = _createConsolidatedSectionEl(info);
  const bodyHtml = typeof formatMarkdown === 'function' ? formatMarkdown(item.cleanedText) : escapeHtml(item.cleanedText);
  section.innerHTML = `<div class="consolidated-section-head"><span class="consolidated-section-identity"><span class="consolidated-agent-pill">${escapeHtml(info.label)}</span>${info.subTitleHtml}</span>${info.threadLinkHtml}</div><div class="consolidated-section-body">${bodyHtml}</div>`;
  return section;
}

function buildConsolidatedFlatBubbleDom(bucket, activeEntries, room) {
  const ordered = Array.isArray(bucket.orderedEntries) && bucket.orderedEntries.length > 0
    ? bucket.orderedEntries
    : [...bucket.substantiveEntries, ...bucket.pendingSlots];
  const latestSub = bucket.substantiveEntries.length > 0
    ? bucket.substantiveEntries[bucket.substantiveEntries.length - 1]
    : null;
  const primaryRefItem = latestSub || ordered[0] || bucket.rawEntries[bucket.rawEntries.length - 1];
  const primaryEntry = primaryRefItem.entry;

  const row = document.createElement('div');
  row.className = 'msg assistant is-consolidated-bubble'
    + (bucket.pendingSlots.length > 0 ? ' is-running-chat' : '')
    + (bucket.substantiveEntries.length === 0 ? ' is-all-pending-bubble' : '');
  row.id = `msg-row-${primaryEntry.idx}`;
  row.setAttribute('data-msg-idx', String(primaryEntry.idx));
  if (primaryEntry.m && primaryEntry.m.id !== undefined && primaryEntry.m.id !== null) {
    row.setAttribute('data-msg-id', String(primaryEntry.m.id));
  }
  row.setAttribute('data-bucket-key', bucket.bucketKey);

  // 중복 제거한 참여 에이전트 라벨 목록 (완료 + 진행 중 모두 포함)
  const agentNames = [];
  ordered.forEach(item => {
    const name = _resolveAgentDisplayLabel(item.entry.m, room);
    if (name && !agentNames.includes(name)) agentNames.push(name);
  });
  const headAgentLabel = agentNames.join(' · ') || '마스터';
  const primaryInfo = typeof getAssistantDisplayInfo === 'function'
    ? getAssistantDisplayInfo(room, primaryEntry.m)
    : { avatarCls: '', avatarIcon: (typeof ICONS !== 'undefined' && ICONS.spark) || '', roleBadgeHtml: '' };

  const head = document.createElement('div');
  head.className = 'assistant-head';
  head.innerHTML = `<span class="assistant-avatar ${primaryInfo.avatarCls || ''}">${safeAvatarIcon(primaryInfo.avatarIcon)}</span><span class="assistant-name" title="${escapeHtml(headAgentLabel)}">${escapeHtml(headAgentLabel)}</span>${buildMsgTimeHtml(bucket.lastCreatedAt)}`;
  row.appendChild(head);

  const md = document.createElement('div');
  md.className = 'md consolidated-md';
  ordered.forEach(item => {
    const section = item.isPending
      ? _buildPendingSlotSectionDom(item, room)
      : _buildSubstantiveSectionDom(item, room);
    if (section) md.appendChild(section);
  });
  row.appendChild(md);

  if (bucket.substantiveEntries.length > 0) {
    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    actions.innerHTML = `
      <button class="icon-btn" onclick="copyFlatBucketText('${escapeHtml(bucket.bucketKey)}')" title="통합 답변 복사">${ICONS.copy}</button>
      <button class="icon-btn" onclick="speakMessageByIndex(${primaryEntry.idx})" title="음성으로 듣기">${ICONS.volume}</button>
      <button type="button" class="thread-card-btn is-followup" onclick="event.stopPropagation(); if (typeof startMasterThreadFollowupFromBucket === 'function') startMasterThreadFollowupFromBucket('${escapeHtml(bucket.bucketKey)}');" title="마스터 입력창에서 이 스레드에 후속 지시하기">↩ 후속 지시</button>
    `;
    row.appendChild(actions);
  }

  _attachBucketQuoteBarIfNeeded(row, primaryEntry.m, latestSub ? latestSub.pos : bucket.anchorPos, bucket, activeEntries, room);

  appendViewAllResponsesButton(row, bucket);
  return row;
}

function copyFlatBucketText(bucketKey) {
  const bucket = window._flatResponseBucketMap && window._flatResponseBucketMap[bucketKey];
  if (!bucket || !Array.isArray(bucket.substantiveEntries)) return;
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const parts = bucket.substantiveEntries.map(item => {
    const label = _resolveAgentDisplayLabel(item.entry.m, room);
    return bucket.substantiveEntries.length > 1 ? `[${label}]\n${item.cleanedText}` : item.cleanedText;
  });
  const combined = parts.join('\n\n').trim();
  if (!combined) return;
  if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(combined).then(() => {
      if (typeof showToast === 'function') showToast('답변을 복사했습니다.', 'success');
    }).catch(() => {});
  }
}

function openAllResponsesModal(bucketKey) {
  const bucket = window._flatResponseBucketMap && window._flatResponseBucketMap[bucketKey];
  if (!bucket) return;
  const titleEl = document.getElementById('modal-all-responses-title');
  const bodyEl = document.getElementById('modal-all-responses-body');
  if (!bodyEl) return;

  if (titleEl) {
    titleEl.textContent = `모든 응답 보기 (${bucket.rawEntries.length}건)`;
  }

  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const chunks = [];
  if (bucket.userEntry && bucket.userEntry.m) {
    const qText = String(bucket.userEntry.m.text || '[첨부 이미지/파일]').trim();
    chunks.push(`<div class="all-resp-question"><div class="all-resp-q-label">원본 질문</div><div class="all-resp-q-text">${escapeHtml(qText)}</div></div>`);
  }

  chunks.push('<div class="all-resp-list">');
  bucket.rawEntries.forEach(({ entry }) => {
    const m = entry.m;
    if (!m) return;
    const isSlot = typeof isSubAgentSlotMessage === 'function' && isSubAgentSlotMessage(m);
    const isReport = typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m);
    const meta = typeof extractSlotMetadata === 'function' ? extractSlotMetadata(m) : null;
    const isPending = Boolean(isSlot && (m.isSlotPlaceholder === true || (meta && meta.isSlotPending === true) || !String(m.text || '').trim()));
    const isAck = Boolean(bucket.delegationAcks.some(a => a.entry.idx === entry.idx));

    let badgeText = '마스터 응답';
    let badgeCls = 'is-master';
    if (isPending) {
      badgeText = '실행 중';
      badgeCls = 'is-running';
    } else if (isAck) {
      badgeText = '위임 안내';
      badgeCls = 'is-ack';
    } else if (isSlot || isReport || m.channel === 'thread_bypass') {
      badgeText = '하위 응답';
      badgeCls = 'is-sub';
    }

    const label = _resolveAgentDisplayLabel(m, room);
    const effortVal = m.effort || '';
    const modelLabel = m.model ? `${m.model}${effortVal ? ` (${effortVal})` : ''}` : '';
    const childRoomId = (typeof getChildAgentRoomId === 'function' ? getChildAgentRoomId(m) : '') || m.bypassedFromRoomId || m.childRoomId || '';
    const threadBtnHtml = _buildThreadAndOpenRoomActionsHtml(childRoomId, label, true);
    const rawText = String(m.text || '').trim();
    const slotReason = (Array.isArray(m.steps) && m.steps[0] && m.steps[0].reason) || '하위 에이전트에서 작업을 실행 중입니다…';
    const bodyHtml = rawText
      ? (typeof formatMarkdown === 'function' ? formatMarkdown(rawText) : escapeHtml(rawText))
      : `<div class="all-resp-empty">${escapeHtml(slotReason)}</div>`;

    chunks.push(`
      <div class="all-resp-item">
        <div class="all-resp-item-head">
          <span class="all-resp-agent">${escapeHtml(label)}</span>
          <span class="all-resp-badge ${badgeCls}">${escapeHtml(badgeText)}</span>
          ${modelLabel ? `<span class="all-resp-model">${escapeHtml(modelLabel)}</span>` : ''}
          ${buildMsgTimeHtml(m.createdAt)}
          ${threadBtnHtml}
        </div>
        <div class="all-resp-item-body md">${bodyHtml}</div>
      </div>
    `);
  });
  chunks.push('</div>');

  bodyEl.innerHTML = chunks.join('');
  if (typeof openModal === 'function') {
    openModal('modal-all-responses');
  }
}

function renderFlatChronologicalThread(thread, activeEntries, queuedEntries, room, liveState, appendDateDividerIfNeeded, options = {}) {
  thread.classList.add('is-flat-timeline');
  window._flatResponseBucketMap = window._flatResponseBucketMap || {};
  if (room && room.id) {
    const roomPrefix = `${room.id}:`;
    Object.keys(window._flatResponseBucketMap).forEach(k => {
      if (k.startsWith(roomPrefix)) delete window._flatResponseBucketMap[k];
    });
  }

  const renderItems = buildFlatTimelineRenderItems(activeEntries, room);
  const isServerPaged = typeof room.hasMoreHistory === 'boolean';
  const visibleLimit = Number(window._roomFlatVisibleCountMap[room.id]) || FLAT_TIMELINE_PAGE_SIZE;
  const startItemIdx = isServerPaged ? 0 : Math.max(0, renderItems.length - visibleLimit);

  if (isServerPaged && room.hasMoreHistory) {
    const moreWrap = document.createElement('div');
    moreWrap.className = 'flat-load-more-wrap';
    if (room.isLoadingOlderHistory) {
      moreWrap.innerHTML = '<button type="button" class="flat-load-more-btn" disabled>이전 대화 불러오는 중…</button>';
    } else {
      const remainingCount = (typeof room.totalMessageCount === 'number' && Array.isArray(room.messages) && room.totalMessageCount > room.messages.length)
        ? ` (${room.totalMessageCount - room.messages.length}개 남음)`
        : '';
      moreWrap.innerHTML = `<button type="button" class="flat-load-more-btn" onclick="loadOlderFlatMessagesFromServer('${escapeHtml(room.id)}')">이전 대화 더 보기${escapeHtml(remainingCount)}</button>`;
    }
    thread.appendChild(moreWrap);
  } else if (startItemIdx > 0) {
    const moreWrap = document.createElement('div');
    moreWrap.className = 'flat-load-more-wrap';
    moreWrap.innerHTML = `<button type="button" class="flat-load-more-btn" onclick="loadMoreFlatMessages('${escapeHtml(room.id)}')">이전 대화 ${startItemIdx}개 더 보기</button>`;
    thread.appendChild(moreWrap);
  }

  let lastUserPos = -1;
  for (let i = activeEntries.length - 1; i >= 0; i--) {
    const em = activeEntries[i] && activeEntries[i].m;
    if (em && (em.sender || em.role || 'assistant') === 'user') {
      lastUserPos = i;
      break;
    }
  }
  let latestUserHasPendingSlot = false;

  for (let i = startItemIdx; i < renderItems.length; i++) {
    const item = renderItems[i];
    if (item.kind === 'user') {
      const { m, idx } = item.entry;
      if (!m) continue;
      appendDateDividerIfNeeded(m.createdAt);
      const row = buildMessageRowDom(m, idx, 0);
      if (!row) continue;
      row.id = `msg-row-${idx}`;
      row.setAttribute('data-msg-idx', String(idx));
      thread.appendChild(row);
      continue;
    }

    const bucket = item.bucket;
    window._flatResponseBucketMap[bucket.bucketKey] = bucket;
    if (bucket.userPos === lastUserPos && bucket.pendingSlots.length > 0) {
      latestUserHasPendingSlot = true;
    }

    appendDateDividerIfNeeded(bucket.lastCreatedAt);

    // Case 2: 실질 응답·진행 중 슬롯 합산 2건 이상 -> 단일 통합 말풍선 (동일 UI + 발주 순서 고정)
    const totalUnifiedCards = Array.isArray(bucket.orderedEntries)
      ? bucket.orderedEntries.length
      : (bucket.substantiveEntries.length + bucket.pendingSlots.length);
    if (totalUnifiedCards >= 2) {
      thread.appendChild(buildConsolidatedFlatBubbleDom(bucket, activeEntries, room));
      continue;
    }

    // Case 1: 실질 응답 1건 (대기 슬롯 없음)
    if (bucket.substantiveEntries.length === 1) {
      const primary = bucket.substantiveEntries[0];
      const displayMsg = primary.strippedLines.length > 0
        ? cloneMessageWithCleanText(primary.entry.m, primary.cleanedText)
        : primary.entry.m;
      const row = buildMessageRowDom(displayMsg, primary.entry.idx, 0);
      if (!row) continue;
      row.id = `msg-row-${primary.entry.idx}`;
      row.setAttribute('data-msg-idx', String(primary.entry.idx));
      row.setAttribute('data-bucket-key', bucket.bucketKey);

      _attachBucketQuoteBarIfNeeded(row, primary.entry.m, primary.pos, bucket, activeEntries, room);
      appendViewAllResponsesButton(row, bucket);
      thread.appendChild(row);
      continue;
    }

    // Case 3: 단일 대기 슬롯 1건
    if (bucket.pendingSlots.length === 1) {
      const onlySlot = bucket.pendingSlots[0];
      const row = buildMessageRowDom(onlySlot.entry.m, onlySlot.entry.idx, 0);
      if (!row) continue;
      row.id = `msg-row-${onlySlot.entry.idx}`;
      row.setAttribute('data-msg-idx', String(onlySlot.entry.idx));
      row.setAttribute('data-bucket-key', bucket.bucketKey);

      _attachBucketQuoteBarIfNeeded(row, onlySlot.entry.m, onlySlot.pos, bucket, activeEntries, room);
      appendViewAllResponsesButton(row, bucket);
      thread.appendChild(row);
      continue;
    }

    // Case 4: 위임 안내만 존재
    if (bucket.delegationAcks.length >= 1) {
      const latestAck = bucket.delegationAcks[bucket.delegationAcks.length - 1];
      const statusRow = buildCompactDelegationStatusDom(latestAck.entry.m, latestAck.entry.idx);
      statusRow.setAttribute('data-bucket-key', bucket.bucketKey);
      if (bucket.hasHiddenDetails) {
        appendViewAllResponsesButton(statusRow, bucket);
      }
      thread.appendChild(statusRow);
    }
  }

  const deferLiveRowToFirstQueued = Boolean(options && options.deferLiveRowToFirstQueued);
  if (liveState && liveState.isRunning && !latestUserHasPendingSlot && !deferLiveRowToFirstQueued) {
    appendDateDividerIfNeeded(liveState.startedAt || Date.now());
    const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
    if (liveRow) {
      thread.appendChild(liveRow);
    }
  }
}

