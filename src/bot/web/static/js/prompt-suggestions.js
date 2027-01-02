// ─── 시간대(KST)별 + 직전 대화 기반 후속 프롬프트 칩 컨트롤러 ───
let _timePromptCache = null; // { slot, slotLabel, hour, suggestions }
let _timePromptFetchInFlight = null;
let _timePromptFetchedAt = 0;
const TIME_PROMPT_REFRESH_MS = 15 * 60 * 1000;

const _followupPromptCache = new Map(); // key -> { label, suggestions }
const _followupFetchInFlight = new Map(); // key -> Promise
const FOLLOWUP_CACHE_MAX = 30;
const FOLLOWUP_MAX_TEXT_LEN = 2000;
const PINNED_ERROR_AUDIT_CHIP = {
  id: 'pinned-error-audit',
  title: '오류·누락 조사',
  prompt: '방금 응답이나 직전 작업에서 오류·누락이 있었어. 실제 원인(근본 원인)을 조사해서 설명하고, 재발 방지 대책(지침·코드·검증 보완)까지 반영해줘.',
  tooltip: '직전 오류·누락의 원인 조사 및 재발 방지 반영 요청',
};
let _renderedPromptChipSig = '';

function getTimePromptSuggestions() {
  if (!_timePromptCache || !Array.isArray(_timePromptCache.suggestions) || !_timePromptCache.suggestions.length) {
    return null;
  }
  return _timePromptCache.suggestions;
}

function getTimePromptSlotLabel() {
  return (_timePromptCache && _timePromptCache.slotLabel) ? String(_timePromptCache.slotLabel) : '';
}

function _getCurrentRoomForPrompts() {
  if (typeof chatRooms === 'undefined' || !Array.isArray(chatRooms) || !currentRoomId) return null;
  return chatRooms.find(r => r && r.id === currentRoomId) || null;
}

function _isCurrentRoomEmptyForPrompts() {
  const room = _getCurrentRoomForPrompts();
  if (!room) return true;
  const msgs = Array.isArray(room.messages) ? room.messages : [];
  const hasLazy = Array.isArray(room.lazyContainers) && room.lazyContainers.length > 0;
  const isRunning = (typeof ensureRoomLiveState === 'function')
    ? Boolean(ensureRoomLiveState(room.id).isRunning)
    : false;
  return msgs.length === 0 && !hasLazy && !isRunning;
}

function _extractRecentTurnsForFollowup(room) {
  if (!room || !Array.isArray(room.messages) || !room.messages.length) {
    return { key: '', turns: [] };
  }
  const collected = [];
  for (let i = room.messages.length - 1; i >= 0 && collected.length < 4; i--) {
    const m = room.messages[i];
    if (!m) continue;
    const rawRole = String(m.role || m.sender || '').toLowerCase();
    const role = rawRole === 'user'
      ? 'user'
      : (rawRole === 'assistant' || rawRole === 'bot' ? 'assistant' : '');
    if (!role) continue;
    const rawText = typeof m.text === 'string' ? m.text.trim() : '';
    if (!rawText) continue;
    collected.push({
      role,
      text: rawText.slice(0, FOLLOWUP_MAX_TEXT_LEN),
      sig: `${m.id || ''}:${rawText.length}:${rawText.slice(0, 24)}:${rawText.slice(-16)}`,
    });
  }
  if (!collected.length) return { key: '', turns: [] };
  collected.reverse();
  const key = `${room.id}|${collected.map(t => `${t.role}:${t.sig}`).join('|')}`;
  return {
    key,
    turns: collected.map(t => ({ role: t.role, text: t.text })),
  };
}

function _setFollowupCacheEntry(key, value) {
  if (_followupPromptCache.has(key)) {
    _followupPromptCache.delete(key);
  }
  _followupPromptCache.set(key, value);
  while (_followupPromptCache.size > FOLLOWUP_CACHE_MAX) {
    const oldestKey = _followupPromptCache.keys().next().value;
    if (oldestKey === undefined) break;
    _followupPromptCache.delete(oldestKey);
  }
}

function _getActivePromptChipData() {
  const room = _getCurrentRoomForPrompts();
  if (room && !_isCurrentRoomEmptyForPrompts()) {
    const { key } = _extractRecentTurnsForFollowup(room);
    if (key && _followupPromptCache.has(key)) {
      const cached = _followupPromptCache.get(key);
      if (cached && Array.isArray(cached.suggestions) && cached.suggestions.length) {
        return {
          mode: 'followup',
          label: '',
          items: cached.suggestions,
        };
      }
    }
  }
  const timeItems = getTimePromptSuggestions();
  if (timeItems && timeItems.length) {
    return {
      mode: 'time',
      label: getTimePromptSlotLabel(),
      items: timeItems,
    };
  }
  return null;
}

function _shouldShowTimePromptChips() {
  if (_isCurrentRoomEmptyForPrompts()) return false;
  if (typeof isVoiceRecording !== 'undefined' && isVoiceRecording) return false;
  if (typeof getChatInputText === 'function' && getChatInputText().trim().length > 0) return false;
  if (typeof pendingAttachments !== 'undefined' && pendingAttachments.length > 0) return false;
  if (typeof pendingLongPastes !== 'undefined' && pendingLongPastes.length > 0) return false;
  const slashMenu = document.getElementById('slash-command-menu');
  if (slashMenu && slashMenu.style.display !== 'none' && slashMenu.style.display !== '') return false;
  return true;
}

function renderTimePromptChips() {
  const wrap = document.getElementById('time-prompt-chips');
  if (!wrap) return;
  const active = _getActivePromptChipData();
  const isFollowup = Boolean(active && active.mode === 'followup');
  const label = active ? active.label : '';
  const items = active && Array.isArray(active.items) ? active.items : [];
  const renderSig = `${active ? active.mode : 'pinned'}:${label}:${items.map(it => `${it.id || it.title || ''}:${it.source || ''}`).join('|')}`;
  if (renderSig === _renderedPromptChipSig) {
    wrap.hidden = !_shouldShowTimePromptChips();
    return;
  }
  _renderedPromptChipSig = renderSig;
  const badgeHtml = (!isFollowup && label)
    ? `<span class="time-prompt-badge" aria-hidden="true">${escapeHtml(label)}</span>`
    : '';
  const chipsHtml = items.map((it, idx) => {
    const isAction = isFollowup && (it.source === 'a2ui' || it.source === 'context');
    const chipClass = isFollowup
      ? (isAction ? 'time-prompt-chip time-prompt-chip--followup time-prompt-chip--action' : 'time-prompt-chip time-prompt-chip--followup')
      : 'time-prompt-chip';
    return `
    <button
      type="button"
      class="${chipClass}"
      onpointerdown="event.preventDefault()"
      onclick="onTimePromptChipClick(${idx})"
      title="${escapeHtml(it.prompt || it.title || '')}"
    >${escapeHtml(it.title || it.tag || '추천')}</button>
  `;
  }).join('');
  const auditBtnHtml = `
    <button
      type="button"
      class="time-prompt-chip time-prompt-chip--audit"
      onpointerdown="event.preventDefault()"
      onclick="onPinnedErrorAuditClick()"
      title="${escapeHtml(PINNED_ERROR_AUDIT_CHIP.tooltip)}"
      aria-label="${escapeHtml(PINNED_ERROR_AUDIT_CHIP.tooltip)}"
    ><svg class="i" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg><span>${escapeHtml(PINNED_ERROR_AUDIT_CHIP.title)}</span></button>
  `;
  const scrollHtml = chipsHtml ? `<div class="time-prompt-scroll" role="list">${chipsHtml}</div>` : '';
  wrap.innerHTML = `${badgeHtml}${scrollHtml}${auditBtnHtml}`;
  wrap.setAttribute('aria-label', isFollowup ? '직전 대화 기반 추천 액션 및 오류 조사' : '시간대별 추천 프롬프트 및 오류 조사');
  wrap.hidden = !_shouldShowTimePromptChips();
}

function loadFollowupPromptSuggestions(room = null) {
  const targetRoom = room || _getCurrentRoomForPrompts();
  if (!targetRoom || _isCurrentRoomEmptyForPrompts()) return null;
  const isRunning = (typeof ensureRoomLiveState === 'function')
    ? Boolean(ensureRoomLiveState(targetRoom.id).isRunning)
    : false;
  if (isRunning) return null;

  const { key, turns } = _extractRecentTurnsForFollowup(targetRoom);
  if (!key || !turns.length) return null;
  if (_followupPromptCache.has(key)) return _followupPromptCache.get(key);
  if (_followupFetchInFlight.has(key)) return _followupFetchInFlight.get(key);

  const req = fetch('/api/prompts/followups', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ roomId: targetRoom.id, limit: 4, turns }),
  })
    .then(res => (res.ok ? res.json() : null))
    .then(data => {
      if (data && data.ok && Array.isArray(data.suggestions)) {
        _setFollowupCacheEntry(key, {
          label: '',
          suggestions: data.suggestions,
        });
        const curRoom = _getCurrentRoomForPrompts();
        if (curRoom && _extractRecentTurnsForFollowup(curRoom).key === key) {
          renderTimePromptChips();
        }
        return _followupPromptCache.get(key);
      }
      return null;
    })
    .catch(() => null)
    .finally(() => {
      _followupFetchInFlight.delete(key);
    });

  _followupFetchInFlight.set(key, req);
  return req;
}

function updateTimePromptChipsVisibility() {
  const wrap = document.getElementById('time-prompt-chips');
  if (!wrap) return;
  renderTimePromptChips();
  const room = _getCurrentRoomForPrompts();
  if (room && !_isCurrentRoomEmptyForPrompts()) {
    loadFollowupPromptSuggestions(room);
  }
}

function onTimePromptChipClick(idx) {
  const active = _getActivePromptChipData();
  if (!active || !active.items[idx] || !active.items[idx].prompt) return;
  const prompt = String(active.items[idx].prompt);
  // 모바일 키보드 자동 노출 방지를 위해 입력창 focus 없이 즉시 전송
  if (typeof sendUserMessage === 'function') {
    sendUserMessage(prompt, false);
  }
  updateTimePromptChipsVisibility();
}

function onPinnedErrorAuditClick() {
  if (typeof sendUserMessage === 'function') {
    sendUserMessage(PINNED_ERROR_AUDIT_CHIP.prompt, false);
  }
  updateTimePromptChipsVisibility();
}

async function loadTimePromptSuggestions(force = false) {
  const now = Date.now();
  if (!force && _timePromptCache && (now - _timePromptFetchedAt) < TIME_PROMPT_REFRESH_MS) {
    renderTimePromptChips();
    return _timePromptCache;
  }
  if (_timePromptFetchInFlight) return _timePromptFetchInFlight;

  _timePromptFetchInFlight = fetch('/api/prompts/suggestions?limit=4')
    .then(res => (res.ok ? res.json() : null))
    .then(data => {
      if (data && data.ok && Array.isArray(data.suggestions) && data.suggestions.length) {
        _timePromptCache = {
          slot: data.slot || '',
          slotLabel: data.slotLabel || '',
          hour: typeof data.hour === 'number' ? data.hour : null,
          suggestions: data.suggestions,
        };
        _timePromptFetchedAt = Date.now();
        renderTimePromptChips();
        if (typeof _isCurrentRoomEmptyForPrompts === 'function' && _isCurrentRoomEmptyForPrompts()) {
          const msgWrap = document.getElementById('messages-container');
          if (msgWrap && msgWrap.querySelector('.empty-state') && typeof renderMessagesForCurrentRoom === 'function') {
            renderMessagesForCurrentRoom();
          }
        }
      }
      return _timePromptCache;
    })
    .catch(() => null)
    .finally(() => {
      _timePromptFetchInFlight = null;
    });

  return _timePromptFetchInFlight;
}
