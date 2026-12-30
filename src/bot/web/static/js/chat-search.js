// ─── 대화방 내 메시지 내용 검색 및 말풍선 바로 이동(스크롤·강조) ───
const _chatSearchState = {
  isOpen: false,
  roomId: null,
  query: '',
  matches: [],
  activeIdx: -1,
  debounceTimer: null,
  resultsVisible: true,
  isLoadingFullHistory: false,
};

function _getChatSearchMessageText(m) {
  if (!m || typeof m !== 'object') return '';
  if (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m) && typeof parseSubAgentReport === 'function') {
    const parsed = parseSubAgentReport(m);
    const titlePart = parsed && parsed.roomTitle ? `${parsed.roomTitle} ` : '';
    const bodyPart = (parsed && parsed.bodyMarkdown) || m.text || '';
    return String(titlePart + bodyPart);
  }
  return String(m.text || m.rawText || '');
}

function _getChatSearchSenderLabel(m, room) {
  if (!m || typeof m !== 'object') return { label: '에이전트', isUser: false };
  const role = m.sender || m.role || 'assistant';
  if (role === 'user') return { label: '나', isUser: true };
  if (typeof isSubAgentReportMessage === 'function' && isSubAgentReportMessage(m) && typeof parseSubAgentReport === 'function') {
    const parsed = parseSubAgentReport(m);
    if (parsed && parsed.roomTitle) return { label: parsed.roomTitle, isUser: false };
  }
  if (typeof getAssistantDisplayInfo === 'function') {
    const info = getAssistantDisplayInfo(room, m);
    if (info && info.name) return { label: info.name, isUser: false };
  }
  return { label: '에이전트', isUser: false };
}

function _buildChatSearchSnippet(rawText, query) {
  const flat = String(rawText || '').replace(/\s+/g, ' ').trim();
  if (!flat) return '';
  const lower = flat.toLowerCase();
  const qLower = query.toLowerCase();
  const pos = lower.indexOf(qLower);
  if (pos === -1) {
    return flat.length > 76 ? flat.slice(0, 76) + '…' : flat;
  }
  const start = Math.max(0, pos - 28);
  const end = Math.min(flat.length, pos + query.length + 48);
  return (start > 0 ? '…' : '') + flat.slice(start, end) + (end < flat.length ? '…' : '');
}

function _highlightQueryHtml(text, query) {
  const safeQuery = String(query || '');
  if (!safeQuery) return escapeHtml(text);
  const src = String(text || '');
  const srcLower = src.toLowerCase();
  const qLower = safeQuery.toLowerCase();
  let out = '';
  let cursor = 0;
  while (cursor < src.length) {
    const idx = srcLower.indexOf(qLower, cursor);
    if (idx === -1) {
      out += escapeHtml(src.slice(cursor));
      break;
    }
    if (idx > cursor) out += escapeHtml(src.slice(cursor, idx));
    out += `<mark class="chat-search-mark">${escapeHtml(src.slice(idx, idx + safeQuery.length))}</mark>`;
    cursor = idx + safeQuery.length;
  }
  return out;
}

function _formatSearchTime(createdAt) {
  if (!createdAt) return '';
  if (typeof formatMsgTimeLabel === 'function') {
    return formatMsgTimeLabel(createdAt) || '';
  }
  const d = new Date(typeof createdAt === 'number' && createdAt < 1e12 ? createdAt * 1000 : createdAt);
  if (Number.isNaN(d.getTime())) return '';
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${mm}/${dd} ${hh}:${mi}`;
}

function _clearChatSearchDomHighlights() {
  const container = document.getElementById('messages-container');
  if (!container) return;
  container.querySelectorAll('.is-search-focus, .is-search-jump-highlight').forEach(el => {
    el.classList.remove('is-search-focus', 'is-search-jump-highlight');
  });
  const marks = container.querySelectorAll('mark.chat-search-hit');
  marks.forEach(mark => {
    const parent = mark.parentNode;
    if (!parent) return;
    parent.replaceChild(document.createTextNode(mark.textContent || ''), mark);
    parent.normalize();
  });
}

function _highlightTextInElement(rootEl, query, isCurrentTarget) {
  if (!rootEl || !query) return;
  const qLower = query.toLowerCase();
  const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!node || !node.nodeValue || !node.nodeValue.toLowerCase().includes(qLower)) {
        return NodeFilter.FILTER_REJECT;
      }
      const p = node.parentElement;
      if (!p) return NodeFilter.FILTER_REJECT;
      const tag = p.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'MARK' || tag === 'TEXTAREA' || tag === 'INPUT') {
        return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  const targets = [];
  let n;
  while ((n = walker.nextNode())) {
    targets.push(n);
  }
  targets.forEach(textNode => {
    const text = textNode.nodeValue;
    const lower = text.toLowerCase();
    const frag = document.createDocumentFragment();
    let cursor = 0;
    while (cursor < text.length) {
      const idx = lower.indexOf(qLower, cursor);
      if (idx === -1) {
        frag.appendChild(document.createTextNode(text.slice(cursor)));
        break;
      }
      if (idx > cursor) frag.appendChild(document.createTextNode(text.slice(cursor, idx)));
      const mark = document.createElement('mark');
      mark.className = 'chat-search-hit' + (isCurrentTarget ? ' is-current' : '');
      mark.textContent = text.slice(idx, idx + query.length);
      frag.appendChild(mark);
      cursor = idx + query.length;
    }
    if (textNode.parentNode) {
      textNode.parentNode.replaceChild(frag, textNode);
    }
  });
}

function _findChatMessageElement(msgIdx) {
  const byId = document.getElementById(`msg-row-${msgIdx}`);
  if (byId) return byId;
  const container = document.getElementById('messages-container');
  if (!container) return null;
  return container.querySelector(`.consolidated-section[data-msg-idx="${msgIdx}"], [data-msg-idx="${msgIdx}"]`);
}

function _updateChatSearchNavUi() {
  const countEl = document.getElementById('chat-search-count');
  const prevBtn = document.getElementById('btn-chat-search-prev');
  const nextBtn = document.getElementById('btn-chat-search-next');
  const clearBtn = document.getElementById('btn-chat-search-clear');
  const total = _chatSearchState.matches.length;
  const hasQuery = Boolean(_chatSearchState.query.trim());

  if (clearBtn) clearBtn.classList.toggle('show', hasQuery);
  if (countEl) {
    if (!hasQuery) {
      countEl.textContent = '';
      countEl.classList.add('is-empty');
    } else if (total === 0) {
      countEl.textContent = '0/0';
      countEl.classList.add('is-empty');
    } else {
      const displayPos = _chatSearchState.activeIdx >= 0 ? _chatSearchState.activeIdx + 1 : 0;
      countEl.textContent = `${displayPos}/${total}`;
      countEl.classList.remove('is-empty');
    }
  }
  if (prevBtn) prevBtn.disabled = total <= 1;
  if (nextBtn) nextBtn.disabled = total <= 1;
}

function _renderChatSearchResults() {
  const panel = document.getElementById('chat-search-results');
  const inner = document.getElementById('chat-search-results-inner');
  if (!panel || !inner) return;
  const query = _chatSearchState.query.trim();
  if (!query || !_chatSearchState.resultsVisible) {
    panel.classList.remove('show');
    inner.innerHTML = '';
    return;
  }

  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const matches = _chatSearchState.matches;
  const parts = [];

  if (matches.length === 0) {
    parts.push('<div class="chat-search-empty">일치하는 대화 내용이 없습니다.</div>');
  } else {
    matches.forEach((item, pos) => {
      const isActive = pos === _chatSearchState.activeIdx;
      const senderCls = item.isUser ? ' is-user' : '';
      const timeHtml = item.timeLabel ? `<span>${escapeHtml(item.timeLabel)}</span>` : '';
      const snippetHtml = _highlightQueryHtml(item.snippet, query);
      parts.push(
        `<button type="button" class="chat-search-result-item${isActive ? ' active' : ''}" data-search-pos="${pos}" onclick="selectChatSearchResult(${pos})">` +
          `<div class="chat-search-result-meta">` +
            `<span class="chat-search-result-sender${senderCls}">${escapeHtml(item.senderLabel)}</span>` +
            timeHtml +
          `</div>` +
          `<div class="chat-search-result-snippet">${snippetHtml}</div>` +
        `</button>`
      );
    });
  }

  if (room && room.hasMoreHistory) {
    const disabledAttr = _chatSearchState.isLoadingFullHistory ? ' disabled' : '';
    const btnText = _chatSearchState.isLoadingFullHistory
      ? '이전 대화 불러오는 중…'
      : '이전 대화 전체 포함해 검색';
    parts.push(
      `<button type="button" class="chat-search-load-more"${disabledAttr} onclick="loadFullHistoryForChatSearch()">${btnText}</button>`
    );
  }

  inner.innerHTML = parts.join('');
  panel.classList.add('show');

  const activeItemEl = inner.querySelector('.chat-search-result-item.active');
  if (activeItemEl && typeof activeItemEl.scrollIntoView === 'function') {
    activeItemEl.scrollIntoView({ block: 'nearest' });
  }
}

function runChatSearch(options = {}) {
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const query = _chatSearchState.query.trim();
  const prevActiveMsgIdx = (
    _chatSearchState.activeIdx >= 0 && _chatSearchState.matches[_chatSearchState.activeIdx]
  ) ? _chatSearchState.matches[_chatSearchState.activeIdx].msgIdx : -1;

  _chatSearchState.roomId = room ? room.id : null;
  _chatSearchState.matches = [];
  _chatSearchState.activeIdx = -1;

  if (!query || !room || !Array.isArray(room.messages)) {
    _clearChatSearchDomHighlights();
    _updateChatSearchNavUi();
    _renderChatSearchResults();
    return;
  }

  const qLower = query.toLowerCase();
  const found = [];
  for (let i = 0; i < room.messages.length; i++) {
    const m = room.messages[i];
    if (!m || typeof m !== 'object') continue;
    if (m.isHtml && typeof m.text === 'string' && m.text.includes('welcome-box')) continue;
    const text = _getChatSearchMessageText(m);
    if (!text || !text.toLowerCase().includes(qLower)) continue;
    const senderInfo = _getChatSearchSenderLabel(m, room);
    found.push({
      msgIdx: i,
      senderLabel: senderInfo.label,
      isUser: senderInfo.isUser,
      timeLabel: _formatSearchTime(m.createdAt),
      snippet: _buildChatSearchSnippet(text, query),
    });
  }

  // 화면 DOM 수직 순서(위: 오래된 1/N → 아래: 최신 N/N)로 정렬해 스크롤 방향·화살표·번호를 100% 일치시킴
  found.sort((a, b) => {
    const elA = _findChatMessageElement(a.msgIdx);
    const elB = _findChatMessageElement(b.msgIdx);
    if (elA && elB && elA !== elB && typeof elA.compareDocumentPosition === 'function') {
      const pos = elA.compareDocumentPosition(elB);
      if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return -1;
      if (pos & Node.DOCUMENT_POSITION_PRECEDING) return 1;
    } else if (elA && !elB) {
      return 1; // 렌더링된 최신 메시지가 미렌더링 과거 메시지보다 아래(뒤)
    } else if (!elA && elB) {
      return -1;
    }
    return a.msgIdx - b.msgIdx;
  });
  _chatSearchState.matches = found;
  if (found.length > 0) {
    const keepPos = prevActiveMsgIdx >= 0 ? found.findIndex(x => x.msgIdx === prevActiveMsgIdx) : -1;
    // 최초 검색 시 가장 최근(하단 N/N) 결과에 포커스하여 ▲로 과거 대화 탐색
    _chatSearchState.activeIdx = keepPos >= 0 ? keepPos : found.length - 1;
  }

  _updateChatSearchNavUi();
  _renderChatSearchResults();

  if (options && options.jump && _chatSearchState.activeIdx >= 0) {
    selectChatSearchResult(_chatSearchState.activeIdx, { keepResultsOpen: true });
  }
}

function selectChatSearchResult(pos, options = {}) {
  const match = _chatSearchState.matches[pos];
  if (!match) return;
  _chatSearchState.activeIdx = pos;
  if (options && options.keepResultsOpen === false) {
    _chatSearchState.resultsVisible = false;
  }
  _updateChatSearchNavUi();
  _renderChatSearchResults();

  const query = _chatSearchState.query.trim();
  const applyHighlightAndScroll = () => {
    const targetEl = _findChatMessageElement(match.msgIdx);
    if (!targetEl) return false;

    // 접혀 있는 하위 에이전트 보고서 내부면 펼쳐서 바로 보이게 처리
    const collapsedMd = targetEl.querySelector('.sub-agent-md.is-collapsed');
    if (collapsedMd) {
      collapsedMd.classList.remove('is-collapsed');
      const toggleBtn = targetEl.querySelector('.sub-agent-expand-btn');
      if (toggleBtn) toggleBtn.remove();
    }

    _clearChatSearchDomHighlights();
    const contentEl = targetEl.querySelector('.bubble, .md, .consolidated-section-body') || targetEl;
    _highlightTextInElement(contentEl, query, true);

    const container = document.getElementById('messages-container');
    if (container && typeof scrollContainerToElement === 'function') {
      scrollContainerToElement(container, targetEl, { smooth: true, block: 'center' });
    } else {
      if (typeof beginProgrammaticScrollJump === 'function') {
        beginProgrammaticScrollJump(1800);
      } else if (typeof isAutoScrollPinned !== 'undefined') {
        isAutoScrollPinned = false;
      }
      targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    targetEl.classList.add('is-search-focus');
    targetEl.classList.remove('is-search-jump-highlight');
    void targetEl.offsetWidth;
    targetEl.classList.add('is-search-jump-highlight');
    setTimeout(() => {
      if (targetEl) targetEl.classList.remove('is-search-jump-highlight');
    }, 1450);
    return true;
  };

  if (applyHighlightAndScroll()) return;

  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (!room) return;
  const total = Array.isArray(room.messages) ? room.messages.length : 0;
  if (typeof window._roomFlatVisibleCountMap === 'object' && window._roomFlatVisibleCountMap) {
    window._roomFlatVisibleCountMap[room.id] = Math.max(total, typeof FLAT_TIMELINE_PAGE_SIZE !== 'undefined' ? FLAT_TIMELINE_PAGE_SIZE : 50);
  }
  if (typeof renderMessagesForCurrentRoom === 'function') {
    renderMessagesForCurrentRoom(false);
  }
  setTimeout(applyHighlightAndScroll, 80);
}

function navigateChatSearchResult(delta) {
  const total = _chatSearchState.matches.length;
  if (total <= 1) return;
  const current = _chatSearchState.activeIdx >= 0 ? _chatSearchState.activeIdx : (delta < 0 ? 0 : total - 1);
  // 처음(1/N)↔끝(N/N) 순환(wrap-around) 이동
  const nextIdx = (current + delta + total) % total;
  selectChatSearchResult(nextIdx, { keepResultsOpen: true });
}

function onChatSearchInput(value) {
  _chatSearchState.query = typeof value === 'string' ? value : '';
  _chatSearchState.resultsVisible = true;
  if (_chatSearchState.debounceTimer) {
    clearTimeout(_chatSearchState.debounceTimer);
  }
  _chatSearchState.debounceTimer = setTimeout(() => {
    _chatSearchState.debounceTimer = null;
    runChatSearch();
  }, 120);
}

function onChatSearchKeyDown(e) {
  if (!e || e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    e.stopPropagation();
    closeChatSearch();
    return;
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault();
    if (_chatSearchState.matches.length > 1) navigateChatSearchResult(-1);
    return;
  }
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    if (_chatSearchState.matches.length > 1) navigateChatSearchResult(1);
    return;
  }
  if (e.key === 'Enter') {
    e.preventDefault();
    if (_chatSearchState.debounceTimer) {
      clearTimeout(_chatSearchState.debounceTimer);
      _chatSearchState.debounceTimer = null;
      runChatSearch();
    }
    if (_chatSearchState.matches.length > 0) {
      if (_chatSearchState.activeIdx < 0) {
        selectChatSearchResult(_chatSearchState.matches.length - 1, { keepResultsOpen: true });
      } else {
        // 채팅 위쪽(이전 대화)으로 탐색: Enter = ▲(-1), Shift+Enter = ▼(+1)
        navigateChatSearchResult(e.shiftKey ? 1 : -1);
      }
    }
  }
}

function clearChatSearch() {
  const input = document.getElementById('chat-search-input');
  if (input) {
    input.value = '';
    input.focus();
  }
  _chatSearchState.query = '';
  _chatSearchState.matches = [];
  _chatSearchState.activeIdx = -1;
  _chatSearchState.resultsVisible = true;
  if (_chatSearchState.debounceTimer) {
    clearTimeout(_chatSearchState.debounceTimer);
    _chatSearchState.debounceTimer = null;
  }
  _clearChatSearchDomHighlights();
  _updateChatSearchNavUi();
  _renderChatSearchResults();
}

async function loadFullHistoryForChatSearch() {
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (!room || _chatSearchState.isLoadingFullHistory) return;
  if (typeof loadChatHistoryFromServer !== 'function') return;
  _chatSearchState.isLoadingFullHistory = true;
  _renderChatSearchResults();
  try {
    await loadChatHistoryFromServer(room.id, room.sessionId, { forceFull: true });
  } finally {
    _chatSearchState.isLoadingFullHistory = false;
    runChatSearch();
  }
}

function isChatSearchOpen() {
  return Boolean(_chatSearchState.isOpen);
}

function openChatSearch() {
  const bar = document.getElementById('chat-search-bar');
  const input = document.getElementById('chat-search-input');
  if (!bar) return;
  if (typeof closeTopbarOverflowMenu === 'function') closeTopbarOverflowMenu();
  if (typeof currentView !== 'undefined' && currentView !== 'chat' && typeof switchView === 'function') {
    switchView('chat', { skipHistoryBack: true });
  }
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (room && _chatSearchState.roomId && _chatSearchState.roomId !== room.id) {
    _chatSearchState.query = '';
    _chatSearchState.matches = [];
    _chatSearchState.activeIdx = -1;
    if (input) input.value = '';
  }
  _chatSearchState.roomId = room ? room.id : null;
  _chatSearchState.isOpen = true;
  _chatSearchState.resultsVisible = true;
  bar.classList.add('open');
  bar.setAttribute('aria-hidden', 'false');
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('chat-search-bar', {
      close: (opts) => closeChatSearch(opts),
    });
  }
  _updateChatSearchNavUi();
  if (input) {
    setTimeout(() => {
      input.focus();
      input.select();
    }, 30);
  }
  if (_chatSearchState.query.trim()) {
    runChatSearch();
  }
}

function closeChatSearch(options = {}) {
  const bar = document.getElementById('chat-search-bar');
  if (!bar || !_chatSearchState.isOpen) return;
  _chatSearchState.isOpen = false;
  if (_chatSearchState.debounceTimer) {
    clearTimeout(_chatSearchState.debounceTimer);
    _chatSearchState.debounceTimer = null;
  }
  bar.classList.remove('open');
  bar.setAttribute('aria-hidden', 'true');
  _clearChatSearchDomHighlights();
  const panel = document.getElementById('chat-search-results');
  if (panel) panel.classList.remove('show');
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('chat-search-bar', options);
  }
}
