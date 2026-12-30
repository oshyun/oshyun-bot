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

function jumpToMessageByIndex(targetIdx, options = {}) {
  const beginJump = () => {
    if (typeof beginProgrammaticScrollJump === 'function') {
      beginProgrammaticScrollJump(options.smooth === false ? 180 : 1800);
    } else {
      isAutoScrollPinned = false;
      if (typeof isProgrammaticScroll !== 'undefined') isProgrammaticScroll = true;
    }
  };
  const performScroll = () => {
    const container = document.getElementById('messages-container');
    const targetEl = document.getElementById(`msg-row-${targetIdx}`)
      || document.querySelector(`#messages-container [data-msg-idx="${targetIdx}"]`);
    if (!targetEl) return false;
    const block = options.block || 'center';
    const smooth = options.smooth !== undefined ? Boolean(options.smooth) : false;
    if (typeof scrollContainerToElement === 'function' && container) {
      scrollContainerToElement(container, targetEl, { smooth, block, topOffset: 18 });
    } else {
      beginJump();
      targetEl.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block });
    }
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
  beginJump();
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
