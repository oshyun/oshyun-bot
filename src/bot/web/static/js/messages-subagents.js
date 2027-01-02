// ─── 하위 에이전트 슬롯 상태·실시간 프리뷰·DOM 카드 빌더 (파싱은 messages-subagent-parse.js) ───
function renderSubAgentChipBadgeHtml(status, reasonText = '') {
  if (status === 'running') {
    return `<span class="chip-badge status-running" title="${escapeHtml(reasonText || '백그라운드 실행 중...')}"><span class="chip-dot"></span>실행 중</span>`;
  } else if (status === 'error' || status === 'cancelled') {
    const defaultReason = status === 'cancelled' ? '취소됨' : '오류';
    const reason = reasonText || defaultReason;
    const shortReason = reason.length > 18 ? reason.slice(0, 18) + '…' : reason;
    const reasonSuffix = reason && reason !== '오류' && reason !== '오류 발생'
      ? ` · <span class="chip-badge-reason">${escapeHtml(shortReason)}</span>`
      : '';
    return `<span class="chip-badge status-error" title="오류 사유: ${escapeHtml(reason)}">${status === 'cancelled' ? '취소됨' : '오류'}${reasonSuffix}</span>`;
  } else {
    return `<span class="chip-badge status-done" title="${escapeHtml(reasonText || '정상 완료')}">완료</span>`;
  }
}

function isLiveStateOwnedBySlot(childLive, slotTaskId = '', bypassStepObj = null) {
  if (!childLive || !childLive.isRunning) return false;
  const sTid = String(slotTaskId || (bypassStepObj && bypassStepObj.taskId) || '').trim();
  const lTid = String(childLive.taskId || '').trim();
  if (sTid && lTid && sTid !== lTid) return false;
  if (bypassStepObj && bypassStepObj.status === 'queued') {
    return Boolean(sTid && lTid && sTid === lTid);
  }
  return true;
}

const _subagentSlotLiveRafPending = new Map();

function _isSlotInteractiveClickTarget(target) {
  if (!target || typeof target.closest !== 'function') return false;
  try {
    if (typeof window !== 'undefined' && typeof window.getSelection === 'function') {
      const sel = window.getSelection();
      if (sel && String(sel.toString() || '').trim().length > 0) return true;
    }
  } catch (_) {}
  return Boolean(target.closest('button, a, summary, details, input, textarea, select, .a2ui-card, .a2ui-step-item, .a2ui-action-btn, .slot-live-stream-rendered'));
}

function _slotMatchesTaskAttr(el, cleanTaskId = '') {
  if (!el || typeof el.getAttribute !== 'function') return true;
  const elTask = String(el.getAttribute('data-task-id') || '').trim();
  const elSlotStatus = String(el.getAttribute('data-slot-status') || '').trim();
  if (cleanTaskId && elTask && elTask !== cleanTaskId) return false;
  // 대기열(queued) 상태 슬롯은 자기 자신의 taskId가 명시적으로 일치할 때만 실시간 갱신한다.
  if (elSlotStatus === 'queued') {
    return Boolean(cleanTaskId && elTask && elTask === cleanTaskId);
  }
  return true;
}

function _applySubAgentSlotLivePreviewDom(roomId, taskId = '') {
  if (!roomId || typeof document === 'undefined') return;
  const cleanTaskId = String(taskId || '').trim();
  const childLive = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
  const hasStream = Boolean(childLive && typeof childLive.streamText === 'string' && childLive.streamText.trim());
  const previewHtml = typeof _buildSlotLivePreviewHtml === 'function' ? _buildSlotLivePreviewHtml(roomId, cleanTaskId) : '';
  let updatedAny = false;

  document.querySelectorAll(`.slot-live-preview-body[data-child-room-id="${roomId}"]`).forEach(previewEl => {
    const slotCard = typeof previewEl.closest === 'function' ? previewEl.closest('.msg-slot-placeholder') : null;
    if (slotCard && slotCard.classList && slotCard.classList.contains('is-completed')) return;
    if (slotCard && !_slotMatchesTaskAttr(slotCard, cleanTaskId)) return;
    if (slotCard) {
      if (slotCard.getAttribute('data-slot-status') === 'queued') slotCard.setAttribute('data-slot-status', 'running');
      if (slotCard.classList) slotCard.classList.toggle('is-streaming-live', hasStream);
      const skel = slotCard.querySelector('.slot-skeleton-bars');
      if (skel && skel.style && (previewHtml || hasStream)) skel.style.display = 'none';
      const feedEl = slotCard.querySelector('.slot-live-feed-text');
      if (hasStream && feedEl && feedEl.textContent !== '실시간 응답 수신 중…') {
        feedEl.textContent = '실시간 응답 수신 중…';
      }
    }
    if (previewHtml && previewEl.innerHTML !== previewHtml) {
      previewEl.innerHTML = previewHtml;
      updatedAny = true;
    }
  });

  if (hasStream) {
    document.querySelectorAll(`.consolidated-section.is-pending-section[data-child-room-id="${roomId}"]`).forEach(sec => {
      const slotCard = sec.querySelector('.msg-slot-placeholder');
      if (!_slotMatchesTaskAttr(slotCard || sec, cleanTaskId)) return;
      const lblEl = sec.querySelector('.consolidated-pending-label');
      if (lblEl) {
        const baseName = lblEl.textContent.split(' · ')[0] || '하위 작업';
        const nextLabel = `${baseName} · 실시간 응답 중`;
        if (lblEl.textContent !== nextLabel) lblEl.textContent = nextLabel;
      }
    });
  }

  if (updatedAny && typeof scrollToBottomIfNear === 'function') {
    scrollToBottomIfNear();
  }
}

function scheduleSubAgentSlotLiveUpdate(roomId, taskId = '') {
  if (!roomId) return;
  const cleanTaskId = String(taskId || '').trim();
  if (typeof requestAnimationFrame !== 'function') {
    _applySubAgentSlotLivePreviewDom(roomId, cleanTaskId);
    return;
  }
  const existing = _subagentSlotLiveRafPending.get(roomId);
  if (existing) {
    existing.taskId = cleanTaskId || existing.taskId;
    return;
  }
  const state = { taskId: cleanTaskId };
  _subagentSlotLiveRafPending.set(roomId, state);
  requestAnimationFrame(() => {
    _subagentSlotLiveRafPending.delete(roomId);
    _applySubAgentSlotLivePreviewDom(roomId, state.taskId);
  });
}

function updateSubAgentChipsStatus(roomId, newStatus, reasonText = '', roomTitle = '', taskId = '') {
  if (!roomId && !roomTitle && !taskId) return;
  const normStatus = (newStatus === 'running' || newStatus === 'error' || newStatus === 'cancelled')
    ? (newStatus === 'cancelled' ? 'error' : newStatus)
    : 'done';
  const statusLabel = normStatus === 'running' ? '실행 중' : (normStatus === 'error' ? '오류' : '완료');
  const finalReason = reasonText || (normStatus === 'running' ? '백그라운드 실행 중...' : (normStatus === 'error' ? '오류 발생' : '정상 완료'));

  // 1. DOM Fast-Path: 화면에 마운트되어 있는 모든 매칭 서브에이전트 칩 실시간 업데이트
  const matchedChips = new Set();
  if (roomId) {
    document.querySelectorAll(`.sub-agent-chip[data-room-id="${roomId}"]`).forEach(c => matchedChips.add(c));
  }
  if (taskId) {
    document.querySelectorAll(`.sub-agent-chip[data-task-id="${taskId}"]`).forEach(c => matchedChips.add(c));
  }
  if (roomTitle) {
    document.querySelectorAll(`.sub-agent-chip[data-title="${roomTitle}"]`).forEach(c => matchedChips.add(c));
  }

  matchedChips.forEach(chipBtn => {
    chipBtn.classList.remove('is-running', 'is-done', 'is-error');
    chipBtn.classList.add(`is-${normStatus}`);
    chipBtn.setAttribute('data-status', normStatus);
    if (roomId && !chipBtn.getAttribute('data-room-id')) {
      chipBtn.setAttribute('data-room-id', roomId);
    }
    if (taskId && !chipBtn.getAttribute('data-task-id')) {
      chipBtn.setAttribute('data-task-id', taskId);
    }

    const displayTitle = chipBtn.getAttribute('data-title') || roomTitle || roomId || '하위 에이전트';
    chipBtn.title = `[${displayTitle}] · 상태: ${statusLabel} (${finalReason})\n클릭 시 해당 채팅방으로 이동`;

    const badgeEl = chipBtn.querySelector('.chip-badge');
    const newBadgeHtml = renderSubAgentChipBadgeHtml(normStatus, finalReason);
    if (badgeEl) {
      badgeEl.outerHTML = newBadgeHtml;
    } else {
      const arrowEl = chipBtn.querySelector('.chip-arrow');
      if (arrowEl) {
        arrowEl.insertAdjacentHTML('beforebegin', newBadgeHtml);
      } else {
        chipBtn.insertAdjacentHTML('beforeend', newBadgeHtml);
      }
    }
  });

  // 1-B. DOM Fast-Path: 패턴 E 사전 예약 슬롯 카드(.msg-slot-placeholder)의 실시간 피드 및 상태 태그 갱신
  if (roomId) {
    const cleanTaskId = String(taskId || '').trim();
    const matchesTaskAttr = (el) => _slotMatchesTaskAttr(el, cleanTaskId);
    const childLiveForSlot = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
    const hasLiveStream = Boolean(childLiveForSlot && typeof childLiveForSlot.streamText === 'string' && childLiveForSlot.streamText.trim());
    const previewHtml = typeof _buildSlotLivePreviewHtml === 'function' ? _buildSlotLivePreviewHtml(roomId, cleanTaskId) : '';
    document.querySelectorAll(`.slot-live-preview-body[data-child-room-id="${roomId}"]`).forEach(previewEl => {
      const slotCard = typeof previewEl.closest === 'function' ? previewEl.closest('.msg-slot-placeholder') : null;
      if (slotCard && slotCard.classList && slotCard.classList.contains('is-completed')) return;
      if (slotCard && !matchesTaskAttr(slotCard)) return;
      if (slotCard && slotCard.classList) {
        slotCard.classList.toggle('is-streaming-live', hasLiveStream);
      }
      if (previewHtml) {
        if (previewEl.innerHTML !== previewHtml) {
          previewEl.innerHTML = previewHtml;
        }
        if (slotCard) {
          const skel = slotCard.querySelector('.slot-skeleton-bars');
          if (skel && skel.style) skel.style.display = 'none';
        }
      }
    });
    document.querySelectorAll(`.consolidated-section.is-pending-section[data-child-room-id="${roomId}"]`).forEach(sec => {
      const slotCard = sec.querySelector('.msg-slot-placeholder');
      if (!matchesTaskAttr(slotCard || sec)) return;
      const dotEl = sec.querySelector('.consolidated-agent-pill .flat-delegation-dot');
      if (dotEl) {
        dotEl.classList.remove('is-running', 'is-done', 'is-error');
        dotEl.classList.add(`is-${normStatus}`);
      }
      const lblEl = sec.querySelector('.consolidated-pending-label');
      if (lblEl) {
        const baseName = lblEl.textContent.split(' · ')[0] || '하위 작업';
        const nextLabel = normStatus === 'running'
          ? `${baseName} · ${hasLiveStream ? '실시간 응답 중' : '작업 중'}`
          : `${baseName} · ${statusLabel}`;
        if (lblEl.textContent !== nextLabel) lblEl.textContent = nextLabel;
      }
    });
    document.querySelectorAll(`.msg-slot-placeholder[data-child-room-id="${roomId}"]`).forEach(slotCard => {
      if (slotCard.classList && slotCard.classList.contains('is-completed')) return;
      if (!matchesTaskAttr(slotCard)) return;
      if (normStatus === 'running' && slotCard.getAttribute('data-slot-status') === 'queued') {
        slotCard.setAttribute('data-slot-status', 'running');
      }
      const feedEl = slotCard.querySelector('.slot-live-feed-text');
      if (feedEl && finalReason && feedEl.textContent !== finalReason) {
        feedEl.textContent = finalReason;
      }
      const spinner = slotCard.querySelector('.spinner');
      if (spinner && spinner.style) {
        spinner.style.display = normStatus === 'running' ? '' : 'none';
      }
      const parentCard = typeof slotCard.closest === 'function'
        ? slotCard.closest('.nested-sub-agent-card, .sub-agent-slot-row')
        : null;
      if (parentCard) {
        parentCard.classList.toggle('is-running-chat', normStatus === 'running');
        const turnContainerEl = parentCard.closest('.chat-turn-container');
        if (turnContainerEl) {
          const stillRunning = Boolean(turnContainerEl.querySelector('.is-running-chat'));
          turnContainerEl.classList.toggle('has-running-chat', stillRunning);
        }
      }
      const badgeEl = slotCard.querySelector('.slot-status-pill') || (parentCard ? parentCard.querySelector('.slot-status-pill') : null);
      if (badgeEl) {
        badgeEl.classList.remove('is-running', 'is-queued', 'is-done', 'is-error');
        badgeEl.classList.add(`is-${normStatus}`);
        const labelEl = badgeEl.querySelector('.slot-status-label');
        if (labelEl && labelEl.textContent !== statusLabel) labelEl.textContent = statusLabel;
      }
    });
  }

  // 2. State SSOT: 현재 열려 있는 방 및 chatRooms 내 메시지들의 delegated_rooms / delegatedRooms 상태 동기화
  let stateUpdated = false;
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (curRoom && Array.isArray(curRoom.messages)) {
    curRoom.messages.forEach(m => {
      if (!m || typeof m !== 'object') return;
      const dRooms = m.delegatedRooms || m.delegated_rooms;
      if (Array.isArray(dRooms)) {
        dRooms.forEach(item => {
          if (!item) return;
          const match = (roomId && item.roomId === roomId) ||
                        (taskId && item.taskId === taskId) ||
                        (roomTitle && item.title === roomTitle);
          if (match) {
            item.status = normStatus;
            item.reason = finalReason;
            if (roomId && !item.roomId) item.roomId = roomId;
            if (taskId && !item.taskId) item.taskId = taskId;
            stateUpdated = true;
          }
        });
      }
    });
  }

  if (stateUpdated && typeof saveChatRoomsToStorage === 'function') {
    saveChatRoomsToStorage();
  }
  if (typeof syncRunningTasksUi === 'function') {
    syncRunningTasksUi();
  }
}

function openSubSessionChip(targetIdOrTitle, displayTitle = '') {
  if (typeof openThreadPanel === 'function') {
    openThreadPanel(null, targetIdOrTitle, displayTitle);
    return;
  }
  if (typeof navigateToChatRoom === 'function') {
    navigateToChatRoom(targetIdOrTitle);
  }
}


function isSubAgentSlotMessage(m) {
  if (!m || typeof m !== 'object') return false;
  return Boolean(
    m.channel === 'thread_bypass' ||
    m.isSlotPlaceholder ||
    m.bypassedFromRoomId ||
    (Array.isArray(m.steps) && m.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
  );
}

function getSubAgentBypassSummaryText(m) {
  if (!m || typeof m !== 'object') return '';
  if (typeof m.summaryText === 'string' && m.summaryText.trim()) {
    return m.summaryText.trim();
  }
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bStep && typeof bStep.summaryText === 'string' && bStep.summaryText.trim()) {
      return bStep.summaryText.trim();
    }
  }
  return '';
}

const _STEER_NOTICE_RE = /^(?:🔄\s*)?(?:\*\*\[[^\]]+\]\*\*\s*)?(후속\s*지시\(steer\)로\s*방향(?:이)?\s*전환되었습니다\.?)$/;

function tryBuildSteerNoticeHtml(rawMarkdown, m = null) {
  const text = String(rawMarkdown || '').trim();
  if (!text) return '';
  const match = text.match(_STEER_NOTICE_RE);
  if (!match) return '';
  const iconSvg = (typeof ICONS !== 'undefined' && ICONS && ICONS.steer)
    ? ICONS.steer
    : '<svg class="i" viewBox="0 0 24 24"><polyline points="15 10 20 15 15 20"/><path d="M4 4v7a4 4 0 0 0 4 4h12"/></svg>';
  const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
  return `<div class="steer-notice-row"><span class="steer-notice-icon" aria-hidden="true">${iconSvg}</span><span class="steer-notice-text">${esc(match[1])}</span></div>`;
}

function populateCollapsibleSubAgentMarkdownDom(mdEl, m, rawMarkdown) {
  const text = String(rawMarkdown || '').trim();
  const summaryText = getSubAgentBypassSummaryText(m);
  mdEl.innerHTML = '';
  mdEl.classList.remove('is-expanded');

  const steerHtml = tryBuildSteerNoticeHtml(text, m);
  if (steerHtml) {
    const noticeDiv = document.createElement('div');
    noticeDiv.className = 'sub-agent-original';
    noticeDiv.innerHTML = steerHtml;
    mdEl.appendChild(noticeDiv);
    return;
  }

  // 원문 무손실 기본 렌더링 우선: A2UI 카드·마크다운 표·코드블록 등 원문 서식을
  // 재요약이나 4줄 자르기로 훼손하지 않고 그대로 표출한다.
  if (text) {
    const origDiv = document.createElement('div');
    origDiv.className = 'sub-agent-original';
    origDiv.innerHTML = formatMarkdown(text.replace(/^(🔄\s*)(?=후속\s*지시\(steer\)로)/gm, ''));
    mdEl.appendChild(origDiv);

    if (summaryText && summaryText !== text) {
      const summaryDetails = document.createElement('details');
      summaryDetails.className = 'sub-agent-details sub-agent-summary-details';
      const summaryLabel = document.createElement('summary');
      summaryLabel.textContent = '핵심 요약 보기 ▾';
      const summaryBody = document.createElement('div');
      summaryBody.className = 'sub-agent-summary';
      summaryBody.innerHTML = formatMarkdown(summaryText);
      summaryDetails.addEventListener('toggle', () => {
        summaryLabel.textContent = summaryDetails.open ? '핵심 요약 접기 ▴' : '핵심 요약 보기 ▾';
      });
      summaryDetails.appendChild(summaryLabel);
      summaryDetails.appendChild(summaryBody);
      mdEl.appendChild(summaryDetails);
    }
    return;
  }

  if (summaryText) {
    const summaryDiv = document.createElement('div');
    summaryDiv.className = 'sub-agent-summary';
    summaryDiv.innerHTML = formatMarkdown(summaryText);
    mdEl.appendChild(summaryDiv);
  }
}

// ─── 주입된 전체 프롬프트 (Raw Prompt) 아코디언 빌더 ───
function buildRawPromptDetailsDom(rawPromptText, msgIdx) {
  const details = document.createElement('details');
  details.className = 'raw-prompt-details';
  const charCount = typeof rawPromptText === 'string' ? rawPromptText.length : 0;
  const lineCount = typeof rawPromptText === 'string' ? rawPromptText.split('\n').length : 0;
  details.innerHTML = `
    <summary class="raw-prompt-summary">
      <span class="raw-prompt-icon">${ICONS.spark || '✨'}</span>
      <span class="raw-prompt-label">주입된 전체 프롬프트 (Raw Prompt)</span>
      <span class="raw-prompt-count">${charCount.toLocaleString()}자 · ${lineCount.toLocaleString()}줄</span>
      <button type="button" class="btn xs ghost raw-prompt-copy-btn" onclick="copyRawPromptByIndex(${msgIdx}, event)" title="전체 프롬프트 복사">복사</button>
    </summary>
    <div class="raw-prompt-content">
      <pre class="raw-prompt-pre"><code>${escapeHtml(rawPromptText || '')}</code></pre>
    </div>
  `;
  return details;
}

function copyRawPromptByIndex(idx, ev) {
  if (ev) {
    ev.preventDefault();
    ev.stopPropagation();
  }
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  const textToCopy = (m && m.rawPrompt) || '';
  if (!textToCopy) {
    if (typeof showToast === 'function') showToast('복사할 프롬프트 원문이 없습니다.', 'warn');
    return;
  }
  navigator.clipboard.writeText(textToCopy).then(() => {
    if (typeof showToast === 'function') showToast('주입된 전체 프롬프트(Raw Prompt)가 복사되었습니다.', 'success');
  }).catch(() => {
    const ta = document.createElement('textarea');
    ta.value = textToCopy;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    if (typeof showToast === 'function') showToast('주입된 전체 프롬프트(Raw Prompt)가 복사되었습니다.', 'success');
  });
}

function extractSlotMetadata(m) {
  const childRoomId = getChildAgentRoomId(m);
  const headEffort = m.effort || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.effort ? serverStatus.effort : '');
  const agentInfo = getAssistantDisplayInfo(getCurrentRoom(), m);

  let targetThreadRoomId = m.bypassedFromRoomId || '';
  let targetThreadTaskId = m.slotTaskId || null;
  let targetThreadTitle = m.subagentTitle || '';
  let bypassStepObj = null;
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bStep) {
      bypassStepObj = bStep;
      if (!targetThreadRoomId) targetThreadRoomId = bStep.roomId || bStep.bypassedFromRoomId || '';
      if (!targetThreadTaskId) targetThreadTaskId = bStep.taskId || null;
      if (!targetThreadTitle) targetThreadTitle = bStep.title || '';
    }
  }
  const isBypassOrSlot = Boolean(
    m.channel === 'thread_bypass' ||
    m.isSlotPlaceholder ||
    bypassStepObj ||
    m.bypassedFromRoomId
  );
  const slotOrderNum = (typeof m._slotOrder === 'number' && m._slotOrder > 0) ? m._slotOrder : 0;
  const subRoom = childRoomId ? getRoomById(childRoomId) : null;
  const subRoomTitle = (subRoom && subRoom.title) || (targetThreadTitle || childRoomId || '');
  const effectiveThreadRoomId = targetThreadRoomId || childRoomId || '';
  const effectiveThreadTitle = targetThreadTitle || subRoomTitle || agentInfo.name;

  const showHeaderThreadBtn = Boolean(effectiveThreadRoomId && (isBypassOrSlot || agentInfo.role !== 'master'));
  const hasDistinctSubTitle = Boolean(
    effectiveThreadTitle &&
    effectiveThreadTitle !== agentInfo.name &&
    effectiveThreadTitle !== effectiveThreadRoomId
  );
  const sourceChipLabel = hasDistinctSubTitle ? effectiveThreadTitle : '스레드';
  const threadBtnHtml = showHeaderThreadBtn
    ? `<button type="button" class="subagent-source-pill" data-task-id="${escapeHtml(targetThreadTaskId || '')}" data-room-id="${escapeHtml(effectiveThreadRoomId)}" data-title="${escapeHtml(effectiveThreadTitle)}" onclick="event.stopPropagation();openThreadPanel(this.dataset.taskId, this.dataset.roomId, this.dataset.title)" title="클릭하여 하위 스레드 상세·로그 보기"><span class="subagent-source-title">${escapeHtml(sourceChipLabel)}</span><span class="subagent-source-arrow" aria-hidden="true">↗</span></button>`
    : '';

  let slotStatusPillHtml = '';
  let slotStatusText = '';
  let isSlotPending = false;
  let isErr = false;
  if (isBypassOrSlot) {
    let childLive = childRoomId && typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
    const hasServerActive = Boolean(typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns));
    const isChildServerRunning = hasServerActive && Boolean(childRoomId) && serverStatus.activeRuns.some(r => {
      if (!r || (r.roomId !== childRoomId && r.id !== childRoomId)) return false;
      if (targetThreadTaskId && r.taskId && String(r.taskId) !== String(targetThreadTaskId)) return false;
      return true;
    });
    let matchedTask = null;
    if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
      if (targetThreadTaskId) {
        matchedTask = latestMasterTasks.find(t => t && t.id === targetThreadTaskId) || null;
      }
      if (!matchedTask && childRoomId) {
        for (let ti = latestMasterTasks.length - 1; ti >= 0; ti--) {
          const t = latestMasterTasks[ti];
          if (t && t.roomId === childRoomId) {
            matchedTask = t;
            break;
          }
        }
      }
    }
    const taskSt = matchedTask ? String(matchedTask.status || '').toLowerCase() : '';
    const stepSt = bypassStepObj ? String(bypassStepObj.status || '').toLowerCase() : '';
    const slotSt = String(m.slotStatus || '').toLowerCase();
    const subRoomSt = subRoom ? String(subRoom.status || '').toLowerCase() : '';
    const isTaskTerminal = ['done', 'completed', 'failed', 'error', 'cancelled', 'stalled', 'superseded'].includes(taskSt)
      || ['done', 'completed', 'failed', 'error', 'cancelled', 'superseded', 'lost'].includes(stepSt)
      || ['done', 'completed', 'failed', 'error', 'cancelled', 'superseded', 'lost'].includes(slotSt);
    const isRoomTerminal = ['completed', 'failed', 'error', 'cancelled'].includes(subRoomSt);
    const createdMs = typeof parseTimestampMs === 'function'
      ? parseTimestampMs(m.createdAt)
      : (() => {
        const rawCreated = Number(m.createdAt || 0);
        if (Number.isFinite(rawCreated) && rawCreated > 0) return rawCreated < 1e12 ? rawCreated * 1000 : rawCreated;
        const parsed = m.createdAt ? Date.parse(String(m.createdAt)) : NaN;
        return Number.isFinite(parsed) ? parsed : 0;
      })();
    const isExplicitlyActiveSlot = Boolean(
      m.isSlotPlaceholder === true && (
        stepSt === 'running' || stepSt === 'queued' ||
        slotSt === 'running' || slotSt === 'queued' ||
        (!stepSt && !slotSt)
      )
    );
    const isChildOptPending = Boolean(childLive && typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(childLive));
    const hasExplicitActiveTask = Boolean(
      matchedTask && ['running', 'queued', 'in_progress', 'processing'].includes(taskSt)
    );
    const hasMatchingActiveTaskId = Boolean(
      targetThreadTaskId && childLive && childLive.isRunning && childLive.taskId && String(childLive.taskId) === String(targetThreadTaskId)
    );
    const isChildLiveRunning = Boolean(
      isLiveStateOwnedBySlot(childLive, targetThreadTaskId, bypassStepObj) &&
      (isChildServerRunning || !hasServerActive || isChildOptPending || hasExplicitActiveTask || !isRoomTerminal)
    );
    const localMountedMs = Number(m._localMountedAt || 0);
    const isFreshLocalSlot = Boolean(
      localMountedMs > 0 && (Date.now() - localMountedMs) >= 0 && (Date.now() - localMountedMs) < 15000
    );
    const isRoomTerminalStale = Boolean(
      isRoomTerminal && isExplicitlyActiveSlot && !isTaskTerminal &&
      (isChildOptPending || hasExplicitActiveTask || hasMatchingActiveTaskId || isFreshLocalSlot)
    );
    const isAuthoritativelyFinished = isTaskTerminal || (
      !isChildLiveRunning && !isChildServerRunning && !hasExplicitActiveTask && isRoomTerminal && !isRoomTerminalStale
    );

    isSlotPending = !String(m.text || '').trim() && !isAuthoritativelyFinished && (
      Boolean(m.isSlotPlaceholder) ||
      (bypassStepObj && (bypassStepObj.isSlotPlaceholder || bypassStepObj.status === 'running' || bypassStepObj.status === 'queued')) ||
      isChildLiveRunning
    );
    isErr = Boolean(
      m.isError ||
      (bypassStepObj && (bypassStepObj.status === 'error' || bypassStepObj.status === 'failed' || bypassStepObj.status === 'cancelled' || bypassStepObj.status === 'lost')) ||
      ['failed', 'error', 'cancelled', 'stalled'].includes(taskSt) ||
      (!isChildLiveRunning && !isChildServerRunning && ['failed', 'error', 'cancelled'].includes(subRoomSt)) ||
      (typeof m.text === 'string' && (m.text.startsWith('⚠️') || m.text.startsWith('🛑')))
    );
    if (isSlotPending) {
      const isQ = Boolean(bypassStepObj && bypassStepObj.status === 'queued' && !isChildLiveRunning);
      slotStatusText = isQ ? '대기 중' : '실행 중';
      if (isQ) {
        slotStatusPillHtml = `<span class="model-tag slot-status-pill is-queued"><span class="slot-spin-dot"></span><span class="slot-status-label">${slotStatusText}</span></span>`;
      }
    } else if (isErr) {
      slotStatusText = '중단/오류';
      slotStatusPillHtml = `<span class="model-tag slot-status-pill is-error"><span class="slot-status-label">중단/오류</span></span>`;
    } else {
      slotStatusText = '완료';
    }
  }

  const toolSteps = filterToolSteps(m.steps);
  let displayBody = (m.text || '').trim();
  if (displayBody === '(도구 실행 완료)' || displayBody === '(도구 실행이 완료되었습니다)') {
    displayBody = '';
  }
  const isErrorMsg = Boolean(m.isError || (typeof m.text === 'string' && (m.text.startsWith('⚠️') || m.text.startsWith('🛑'))));

  return {
    childRoomId,
    headEffort,
    agentInfo,
    targetThreadRoomId,
    targetThreadTaskId,
    targetThreadTitle,
    bypassStepObj,
    isBypassOrSlot,
    slotOrderNum,
    effectiveThreadRoomId,
    effectiveThreadTitle,
    threadBtnHtml,
    slotStatusPillHtml,
    slotStatusText,
    isSlotPending,
    isErr,
    toolSteps,
    displayBody,
    isErrorMsg
  };
}

function buildSlotStepsDetailsDom(toolSteps, targetRoomOrId = null) {
  if (!Array.isArray(toolSteps) || toolSteps.length === 0) return null;
  const devTarget = targetRoomOrId || (typeof getCurrentRoom === 'function' ? getCurrentRoom() : null);
  if (typeof isDevTaskRoom === 'function' && !isDevTaskRoom(devTarget)) return null;
  const thinkingCount = toolSteps.filter(s => s && s.kind === 'thinking').length;
  const toolCount = toolSteps.length - thinkingCount;
  let labelText = `${toolSteps.length} tools`;
  if (thinkingCount > 0 && toolCount === 0) {
    labelText = 'thinking';
  } else if (thinkingCount > 0 && toolCount > 0) {
    labelText = `thinking + ${toolCount} tools`;
  }
  const stepsIconSvg = (thinkingCount > 0 && toolCount === 0) ? (ICONS.brain || ICONS.spark) : ICONS.tool;
  const stepsDetails = document.createElement('details');
  stepsDetails.className = 'steps';
  stepsDetails.innerHTML = `
    <summary><span class="steps-icon">${stepsIconSvg}</span>${ICONS.chevRight}<span>${labelText}</span></summary>
    <div class="steps-list">${toolSteps.map(s => `<details class="step">${buildStepItemHtml(s, true)}</details>`).join('')}</div>
  `;
  return stepsDetails;
}

function buildSlotBodyDom(m, meta, isNested = false) {
  const { childRoomId, targetThreadTitle, bypassStepObj, isBypassOrSlot, isSlotPending, toolSteps, displayBody, isErrorMsg } = meta;

  if (displayBody && !isErrorMsg) {
    const md = document.createElement('div');
    md.className = 'md' + (isBypassOrSlot ? ' sub-agent-md' : '') + (childRoomId ? ' is-child-clickable' : '');
    if (childRoomId) {
      const subRoom = getRoomById(childRoomId);
      const subRoomTitle = (subRoom && subRoom.title) || (targetThreadTitle || childRoomId);
      md.setAttribute('title', `클릭 시 [${subRoomTitle}] 스레드 상세 보기`);
      if (isNested) {
        md.addEventListener('click', (ev) => handleSafeChildRoomNavigation(ev, childRoomId));
      }
    }
    if (isBypassOrSlot && !m.isHtml) {
      populateCollapsibleSubAgentMarkdownDom(md, m, displayBody);
    } else {
      md.innerHTML = m.isHtml ? displayBody : formatMarkdown(displayBody);
    }
    return md;
  }

  if (isErrorMsg) {
    const errCard = document.createElement('div');
    errCard.className = 'msg-error-card is-compact';
    let errCategory = '실행 오류';
    if (displayBody.includes('서버 재시작')) errCategory = '서버 재시작';
    else if (displayBody.includes('중단')) errCategory = '작업 중단';
    else if (displayBody.includes('기동 실패')) errCategory = '에이전트 기동 실패';
    else if (displayBody.includes('세션')) errCategory = '세션 만료/오류';
    else if (displayBody.includes('취소')) errCategory = '사용자 취소';

    const lastStep = toolSteps && toolSteps.length > 0 ? toolSteps[toolSteps.length - 1] : null;
    let stepDiag = '';
    if (lastStep) {
      stepDiag = `마지막 도구 단계: [${lastStep.tool || lastStep.kind || 'tool'}] ${lastStep.title || ''}\n상태: ${lastStep.status || 'unknown'}`;
      if (lastStep.detail) stepDiag += `\n상세: ${String(lastStep.detail).slice(0, 300)}`;
    }

    const catSubHtml = (errCategory && errCategory !== '작업 중단')
      ? `<span class="msg-error-cat">${escapeHtml(errCategory)}</span>`
      : '';
    errCard.innerHTML = `
      <details class="msg-error-details">
        <summary class="msg-error-summary">
          <span class="msg-error-dot"></span>
          <span class="msg-error-label">작업 중단</span>
          ${catSubHtml}
          <span class="msg-error-chev">${ICONS.chevDown || '▾'}</span>
        </summary>
        <div class="msg-error-body">
          <div class="msg-card-desc">${displayBody ? formatMarkdown(displayBody) : '작업 실행 중 예외가 발생하거나 비정상적으로 중단되었습니다.'}</div>
          <pre class="msg-error-diag">${escapeHtml([
            `• 원인 분류: ${errCategory}`,
            m.session_id || m.sessionId ? `• 세션 ID: ${m.session_id || m.sessionId}` : '',
            m.model ? `• 사용 모델: ${m.model}` : '',
            stepDiag ? `• ${stepDiag}` : '',
            `• 조치 안내: 네트워크/로그 확인 후 '다시 질문하기' 버튼을 누르거나 ➕ 새 대화로 시작해 보세요.`
          ].filter(Boolean).join('\n'))}</pre>
        </div>
      </details>
    `;
    return errCard;
  }

  if (!displayBody && isBypassOrSlot) {
    const childLive = childRoomId && typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
    if (!isSlotPending) {
      const doneCard = document.createElement('div');
      doneCard.className = 'msg-slot-placeholder is-completed' + (childRoomId ? ' is-child-clickable' : '');
      if (childRoomId) {
        doneCard.setAttribute('data-child-room-id', childRoomId);
        doneCard.addEventListener('click', (ev) => {
          ev.stopPropagation();
          handleSafeChildRoomNavigation(ev, childRoomId);
        });
      }
      doneCard.innerHTML = `
        <div class="slot-placeholder-top">
          <span class="slot-live-feed-text">하위 작업이 완료되었습니다. 스레드에서 결과를 확인하세요.</span>
        </div>
      `;
      return doneCard;
    }
    const slotTaskId = (meta && meta.targetThreadTaskId) || m.slotTaskId || '';
    const isLiveOwned = isLiveStateOwnedBySlot(childLive, slotTaskId, bypassStepObj);
    const isQueuedSlot = Boolean(bypassStepObj && bypassStepObj.status === 'queued' && !isLiveOwned);
    const liveFeed = (isLiveOwned && childLive && childLive.feed)
      ? childLive.feed
      : ((bypassStepObj && bypassStepObj.reason) || (isQueuedSlot ? '대기열 대기 중…' : '하위 에이전트가 작업을 실행하고 있습니다…'));
    const isReusedSlot = Boolean(bypassStepObj && bypassStepObj.reused);
    const hasLiveStream = Boolean(isLiveOwned && childLive && typeof childLive.streamText === 'string' && childLive.streamText.trim());
    const slotCard = document.createElement('div');
    slotCard.className = 'msg-slot-placeholder'
      + (childRoomId ? ' is-child-clickable' : '')
      + (hasLiveStream ? ' is-streaming-live' : '');
    slotCard.setAttribute('data-slot-status', isQueuedSlot ? 'queued' : 'running');
    if (childRoomId) {
      slotCard.setAttribute('data-child-room-id', childRoomId);
      if (slotTaskId) {
        slotCard.setAttribute('data-task-id', String(slotTaskId));
      }
      slotCard.addEventListener('click', (ev) => {
        if (_isSlotInteractiveClickTarget(ev.target)) return;
        ev.stopPropagation();
        handleSafeChildRoomNavigation(ev, childRoomId);
      });
    }
    const livePreviewHtml = (childRoomId && isLiveOwned && typeof _buildSlotLivePreviewHtml === 'function')
      ? _buildSlotLivePreviewHtml(childRoomId, slotTaskId, bypassStepObj)
      : '';
    const subRoomForTitle = childRoomId && typeof getRoomById === 'function' ? getRoomById(childRoomId) : null;
    const inlineTitle = (meta && meta.effectiveThreadTitle) || (subRoomForTitle && subRoomForTitle.title) || (meta && meta.agentInfo && meta.agentInfo.name) || '하위 작업';
    const inlineAgentName = (meta && meta.agentInfo && meta.agentInfo.name) || '';
    const inlineStartMs = typeof getTaskStartMs === 'function'
      ? getTaskStartMs(childRoomId, m && m.createdAt)
      : ((isLiveOwned && childLive && childLive.startedAt) || 0);
    if (typeof buildRunningTaskInlineCardHtml === 'function') {
      slotCard.innerHTML = buildRunningTaskInlineCardHtml({
        title: inlineTitle,
        agentName: inlineAgentName,
        feed: liveFeed,
        roomId: childRoomId,
        isQueued: isQueuedSlot,
        startedAt: inlineStartMs,
        createdAt: m && m.createdAt,
        livePreviewHtml,
        showHint: !hasLiveStream,
      });
    } else {
      slotCard.innerHTML = `
        <div class="slot-placeholder-top">
          <span class="spinner sm"></span>
          <span class="slot-live-feed-text shimmer">${escapeHtml(liveFeed)}</span>
          ${isReusedSlot ? `<span class="slot-reused-tag" title="기존 하위 대화방 맥락을 이어받아 실행 중">기존 방 이어받음</span>` : ''}
        </div>
        <div class="slot-live-preview-body"${childRoomId ? ` data-child-room-id="${escapeHtml(childRoomId)}"` : ''}>${livePreviewHtml}</div>
      `;
    }
    return slotCard;
  }

  const emptyCard = document.createElement('div');
  emptyCard.className = 'msg-empty-card';
  const hasTools = toolSteps && toolSteps.length > 0;
  emptyCard.innerHTML = `
    <div class="msg-card-head">
      <span class="card-icon">⚠️</span>
      <span>${hasTools ? '답변 텍스트 미작성' : '응답 없음 (빈 응답)'}</span>
      <span class="card-badge">${hasTools ? '도구 실행만 완료됨' : '출력 누락'}</span>
    </div>
    <div class="msg-card-desc">
      ${hasTools
        ? '도구 실행은 모두 완료되었으나 모델이 최종 응답 텍스트를 작성하지 않고 종료했습니다. 위 도구 단계 카드를 펼쳐 실행 결과를 확인하실 수 있습니다.'
        : '모델 프로세스는 정상 종료되었으나 반환된 텍스트 응답이 비어 있습니다.'}
    </div>
    <details class="msg-card-details">
      <summary>🔍 원인 분석 및 재시도 안내</summary>
      <pre>${escapeHtml([
        `• 사유: ${hasTools ? '모델이 도구 호출 후 최종 응답을 출력하지 않고 종료됨' : '세션 응답 누락 또는 프로세스 조기 종료'}`,
        m.session_id || m.sessionId ? `• 세션 ID: ${m.session_id || m.sessionId}` : '',
        m.model ? `• 사용 모델: ${m.model}` : '',
        `• 해결 방법: 하단 '다시 질문하기'를 클릭해 재전송하거나, ➕ 새 대화를 생성하여 질문해 보세요.`
      ].filter(Boolean).join('\n'))}</pre>
    </details>
  `;
  return emptyCard;
}

function buildNestedSubAgentSlotDom(m, idx) {
  const meta = extractSlotMetadata(m);
  const {
    childRoomId, agentInfo, targetThreadTaskId, slotOrderNum,
    threadBtnHtml, slotStatusPillHtml, isSlotPending, isErr, toolSteps
  } = meta;

  const card = document.createElement('div');
  const statusCls = isSlotPending ? 'is-pending' : (isErr ? 'is-error' : 'is-done');
  card.className = `nested-sub-agent-card ${statusCls}`;
  if (isSlotPending) {
    card.classList.add('is-running-chat');
  }
  card.setAttribute('data-msg-idx', String(idx));
  if (childRoomId) {
    card.setAttribute('data-child-room-id', childRoomId);
  }
  if (slotOrderNum > 0) {
    card.setAttribute('data-slot-order', String(slotOrderNum));
  }
  if (targetThreadTaskId) {
    card.setAttribute('data-task-id', String(targetThreadTaskId));
  }

  const head = document.createElement('div');
  head.className = 'nested-sub-agent-head';
  head.innerHTML = `<span class="assistant-avatar ${agentInfo.avatarCls || ''}">${safeAvatarIcon(agentInfo.avatarIcon)}</span><span class="assistant-name" title="${escapeHtml(agentInfo.fullName)}">${escapeHtml(agentInfo.name)}</span>${slotStatusPillHtml}${buildMsgTimeHtml(m.createdAt)}${threadBtnHtml}`;
  card.appendChild(head);

  const curRoomForSteps = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const stepsDetails = buildSlotStepsDetailsDom(toolSteps, childRoomId || curRoomForSteps);
  if (stepsDetails) {
    card.appendChild(stepsDetails);
  }

  const bodyEl = buildSlotBodyDom(m, meta, true);
  if (bodyEl) {
    card.appendChild(bodyEl);
  }
  return card;
}

function isShortDelegationNoticeText(text) {
  const rawText = String(text || '').trim();
  if (!rawText) return false;
  const nonEmptyLines = rawText.split(/\r?\n/).filter(line => line.trim().length > 0).length;
  return rawText.length <= 160 && nonEmptyLines <= 2;
}

function isDelegationAckCandidate(m, meta) {
  if (!m || typeof m !== 'object' || !meta) return false;
  if (meta.isBypassOrSlot || isSubAgentReportMessage(m) || meta.isErrorMsg) return false;
  const role = meta.agentInfo && meta.agentInfo.role;
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const isOrchSender = role === 'master' || Boolean(curRoom && typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(curRoom.id));
  if (!isOrchSender) return false;
  return isShortDelegationNoticeText(meta.displayBody || m.text || '');
}

function isMasterDelegationAckMessage(m, meta, hasLinkedSlot = false) {
  if (!isDelegationAckCandidate(m, meta)) return false;
  if (hasLinkedSlot) return true;
  if (m.turnType === 'delegation_ack') return true;
  if (Array.isArray(m.delegatedRooms) && m.delegatedRooms.length > 0) return true;
  if (Array.isArray(m.delegated_rooms) && m.delegated_rooms.length > 0) return true;
  if (typeof extractDelegatedRoomsFromSteps === 'function' && extractDelegatedRoomsFromSteps(m.steps).length > 0) return true;
  return false;
}

function attachNestedSlotToRow(targetRow, slotCardEl) {
  if (!targetRow || !slotCardEl) return;
  if (typeof targetRow.getAttribute === 'function' && targetRow.getAttribute('data-can-delegation-ack') === '1') {
    targetRow.classList.add('is-delegation-ack');
  }
  let dock = targetRow.querySelector('#live-sub-agent-dock');
  if (!dock) {
    let bubbleEl = targetRow.querySelector(':scope > .md');
    if (!bubbleEl) {
      bubbleEl = document.createElement('div');
      bubbleEl.className = 'md is-slot-host';
      const actionsEl = targetRow.querySelector(':scope > .msg-actions');
      if (actionsEl) {
        targetRow.insertBefore(bubbleEl, actionsEl);
      } else {
        targetRow.appendChild(bubbleEl);
      }
    }
    dock = bubbleEl.querySelector(':scope > .sub-agent-dock');
    if (!dock) {
      dock = document.createElement('div');
      dock.className = 'sub-agent-dock';
      bubbleEl.appendChild(dock);
    }
  }
  dock.appendChild(slotCardEl);
}

function buildThreadCardActionBarDom({
  childRoomId = '',
  taskId = '',
  title = '',
  groupId = '',
  msgIdx = null,
  previewText = '',
  showThreadBtn = true,
} = {}) {
  const bar = document.createElement('div');
  bar.className = 'thread-card-action-bar';
  const safeRoom = escapeHtml(childRoomId || '');
  const safeTask = escapeHtml(taskId || '');
  const safeTitle = escapeHtml(title || '하위 작업');

  const followupBtn = document.createElement('button');
  followupBtn.type = 'button';
  followupBtn.className = 'thread-card-btn is-followup';
  followupBtn.title = '마스터 입력창에서 이 스레드에 후속 지시하기';
  followupBtn.textContent = '↩ 후속 지시';
  followupBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    if (typeof startMasterThreadFollowup === 'function') {
      startMasterThreadFollowup({ groupId, childRoomId, title, taskId, msgIdx, previewText });
    }
  });
  bar.appendChild(followupBtn);

  if (showThreadBtn && childRoomId) {
    const threadBtn = document.createElement('button');
    threadBtn.type = 'button';
    threadBtn.className = 'thread-card-btn is-thread';
    threadBtn.title = '우측 스레드 패널에서 상세 내용 보기';
    threadBtn.textContent = '스레드 상세';
    threadBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (typeof openThreadPanel === 'function') {
        openThreadPanel(taskId || null, childRoomId, title || '하위 작업');
      }
    });
    bar.appendChild(threadBtn);
  }

  if (childRoomId) {
    const openRoomBtn = document.createElement('button');
    openRoomBtn.type = 'button';
    openRoomBtn.className = 'thread-card-btn is-open-room';
    openRoomBtn.title = '심화 작업 전용: 원본 하위 대화방으로 직접 진입';
    openRoomBtn.setAttribute('data-open-room-id', safeRoom);
    if (safeTask) openRoomBtn.setAttribute('data-task-id', safeTask);
    openRoomBtn.setAttribute('aria-label', `${safeTitle} 원본 방 열기`);
    openRoomBtn.textContent = '원본 방 열기 ↗';
    openRoomBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (typeof openOriginalSubRoom === 'function') {
        openOriginalSubRoom(childRoomId);
      } else if (typeof selectRoom === 'function') {
        selectRoom(childRoomId);
      }
    });
    bar.appendChild(openRoomBtn);
  }

  return bar;
}

