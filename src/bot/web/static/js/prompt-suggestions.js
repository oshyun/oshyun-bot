// ─── 시간대(KST)별 예상 프롬프트 칩 컨트롤러 ───
let _timePromptCache = null; // { slot, slotLabel, hour, suggestions }
let _timePromptFetchInFlight = null;
let _timePromptFetchedAt = 0;
const TIME_PROMPT_REFRESH_MS = 15 * 60 * 1000;

function getTimePromptSuggestions() {
  if (!_timePromptCache || !Array.isArray(_timePromptCache.suggestions) || !_timePromptCache.suggestions.length) {
    return null;
  }
  return _timePromptCache.suggestions;
}

function getTimePromptSlotLabel() {
  return (_timePromptCache && _timePromptCache.slotLabel) ? String(_timePromptCache.slotLabel) : '';
}

function _isCurrentRoomEmptyForPrompts() {
  if (typeof chatRooms === 'undefined' || !Array.isArray(chatRooms) || !currentRoomId) return true;
  const room = chatRooms.find(r => r && r.id === currentRoomId);
  if (!room) return true;
  const msgs = Array.isArray(room.messages) ? room.messages : [];
  const hasLazy = Array.isArray(room.lazyContainers) && room.lazyContainers.length > 0;
  const isRunning = (typeof ensureRoomLiveState === 'function')
    ? Boolean(ensureRoomLiveState(room.id).isRunning)
    : false;
  return msgs.length === 0 && !hasLazy && !isRunning;
}

function _shouldShowTimePromptChips() {
  const items = getTimePromptSuggestions();
  if (!items || !items.length) return false;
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
  const items = getTimePromptSuggestions();
  if (!items || !items.length) {
    wrap.innerHTML = '';
    wrap.hidden = true;
    return;
  }
  const slotLabel = getTimePromptSlotLabel();
  const badgeHtml = slotLabel
    ? `<span class="time-prompt-badge" aria-hidden="true">${escapeHtml(slotLabel)}</span>`
    : '';
  const chipsHtml = items.map((it, idx) => `
    <button
      type="button"
      class="time-prompt-chip"
      onpointerdown="event.preventDefault()"
      onclick="onTimePromptChipClick(${idx})"
      title="${escapeHtml(it.prompt || it.title || '')}"
    >${escapeHtml(it.title || it.tag || '추천')}</button>
  `).join('');
  wrap.innerHTML = `${badgeHtml}<div class="time-prompt-scroll" role="list">${chipsHtml}</div>`;
  updateTimePromptChipsVisibility();
}

function updateTimePromptChipsVisibility() {
  const wrap = document.getElementById('time-prompt-chips');
  if (!wrap) return;
  const shouldShow = _shouldShowTimePromptChips();
  wrap.hidden = !shouldShow;
}

function onTimePromptChipClick(idx) {
  const items = getTimePromptSuggestions();
  if (!items || !items[idx] || !items[idx].prompt) return;
  const prompt = String(items[idx].prompt);
  // 모바일 키보드 자동 노출 방지를 위해 입력창 focus 없이 즉시 전송
  if (typeof sendUserMessage === 'function') {
    sendUserMessage(prompt, false);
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
