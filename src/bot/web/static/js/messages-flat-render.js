// ─── 플랫 타임라인 통합 말풍선·모달·스레드 렌더링 (messages-flat-timeline.js 에서 분리) ───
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
  // 새 턴이 실행 중일 때 이전 턴의 완료/방향전환(steer) 메시지가 실시간 미리보기로 중복 노출되지 않도록
  // 반드시 현재 턴의 asstMsgId 와 일치하는 경우에만 DB 메시지에서 보완 조회한다.
  if (!streamPreview && childLive && childLive.asstMsgId && subRoom && Array.isArray(subRoom.messages)) {
    const activeMsg = subRoom.messages.find(sm => sm && sm.id === childLive.asstMsgId && (sm.sender || sm.role) !== 'user');
    if (activeMsg && typeof activeMsg.text === 'string' && activeMsg.text.trim()) {
      streamPreview = activeMsg.text.trim();
    }
  }

  const activeFeed = String((childLive && childLive.feed) || '').trim();
  if (steps.length > 0) {
    const stepLimit = streamPreview ? 2 : 3;
    const seenTitles = new Set();
    if (activeFeed) seenTitles.add(activeFeed);
    const dedupedSteps = [];
    for (let i = steps.length - 1; i >= 0 && dedupedSteps.length < stepLimit; i -= 1) {
      const st = steps[i];
      const title = String((st && (st.title || st.tool)) || '작업 진행 중…').trim();
      if (!title || seenTitles.has(title)) continue;
      seenTitles.add(title);
      dedupedSteps.unshift(st);
    }
    if (dedupedSteps.length > 0) {
      const recentSteps = dedupedSteps.map(st => {
        const title = String((st && (st.title || st.tool)) || '작업 진행 중…').trim();
        const status = st && st.status ? String(st.status) : 'running';
        const isDone = status === 'done' || status === 'completed';
        const isErr = status === 'error' || status === 'failed';
        const iconCls = isErr ? 'is-error' : (isDone ? 'is-done' : 'is-running');
        return `<div class="slot-live-step-item"><span class="flat-delegation-dot ${iconCls}" aria-hidden="true"></span><span class="slot-live-step-text">${escapeHtml(title)}</span></div>`;
      }).join('');
      parts.push(`<div class="slot-live-steps-list">${recentSteps}</div>`);
    }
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
  const steerHtml = typeof tryBuildSteerNoticeHtml === 'function'
    ? tryBuildSteerNoticeHtml(item.cleanedText, item.entry && item.entry.m)
    : '';
  const bodyHtml = steerHtml || (typeof formatMarkdown === 'function' ? formatMarkdown(item.cleanedText) : escapeHtml(item.cleanedText));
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

