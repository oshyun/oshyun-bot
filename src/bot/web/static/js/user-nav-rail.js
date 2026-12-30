// ─── 모바일 우측 내 질문(사용자 말풍선) 이동 네비게이션 바 ───
const USER_NAV_MIN_ITEMS = 2;
const USER_NAV_MAX_PREVIEW_LEN = 26;
const USER_NAV_TOOLTIP_HIDE_MS = 900;
const USER_NAV_IDLE_HIDE_MS = 1800;
const USER_NAV_DENSE_THRESHOLD = 12;
const USER_NAV_PRECISION_OFFSET_PX = 36;
const USER_NAV_PRECISION_EXIT_PX = 24;
const USER_NAV_PRECISION_FACTOR = 0.25;

const _userNavState = {
  items: [],
  activeIdx: -1,
  isDragging: false,
  isPrecision: false,
  precisionAnchorY: 0,
  precisionAnchorIdx: 0,
  pointerId: null,
  startX: 0,
  startY: 0,
  moved: false,
  rafId: null,
  tooltipTimer: null,
  idleTimer: null,
  initialized: false,
};

function _extractUserNavPreview(el, fallbackIdx) {
  if (!el) return `질문 ${fallbackIdx + 1}`;
  const bubble = el.querySelector('.bubble-text-body') || el.querySelector('.bubble');
  const raw = bubble?.textContent || (el.querySelector('.msg-attachment-item') ? '첨부파일' : '');
  const cleaned = String(raw).replace(/\s+/g, ' ').trim();
  if (!cleaned) return `질문 ${fallbackIdx + 1}`;
  return cleaned.length > USER_NAV_MAX_PREVIEW_LEN
    ? cleaned.slice(0, USER_NAV_MAX_PREVIEW_LEN) + '…'
    : cleaned;
}

function collectUserNavItems(container) {
  const host = container || document.getElementById('messages-container');
  if (!host || !host.querySelectorAll) return [];
  const nodes = Array.from(host.querySelectorAll('.msg.user'));
  const items = [];
  nodes.forEach((el) => {
    if (!el || (el.classList && el.classList.contains('skeleton-msg'))) return;
    const idx = items.length;
    items.push({
      el,
      index: idx,
      preview: _extractUserNavPreview(el, idx),
    });
  });
  return items;
}

function _isComposerInputElement(target) {
  if (!target) return false;
  if (target.id === 'chat-input') return true;
  if (target.closest && target.closest('.composer')) {
    const tag = String(target.tagName || '').toUpperCase();
    return tag === 'TEXTAREA' || tag === 'INPUT' || Boolean(target.isContentEditable);
  }
  return false;
}

function _syncUserNavInputFocusState(focused) {
  const rail = document.getElementById('user-nav-rail');
  if (!rail) return;
  rail.classList.toggle('is-input-focused', Boolean(focused));
  if (focused) {
    _hideUserNavTooltip(true);
    _sleepUserNavRail(true);
  }
}

function _sleepUserNavRail(immediate = false) {
  const rail = document.getElementById('user-nav-rail');
  if (_userNavState.idleTimer) {
    clearTimeout(_userNavState.idleTimer);
    _userNavState.idleTimer = null;
  }
  if (!rail) return;
  if (immediate) {
    rail.classList.remove('is-awake');
    return;
  }
  _userNavState.idleTimer = setTimeout(() => {
    _userNavState.idleTimer = null;
    if (!_userNavState.isDragging) {
      rail.classList.remove('is-awake');
    }
  }, USER_NAV_IDLE_HIDE_MS);
}

function wakeUserNavRail() {
  const rail = document.getElementById('user-nav-rail');
  if (!rail || rail.hidden || _userNavState.items.length < USER_NAV_MIN_ITEMS) return;
  if (_isComposerInputElement(document.activeElement)) return;
  rail.classList.add('is-awake');
  _sleepUserNavRail(false);
}

function _applyUserNavTickDistances(activeIdx) {
  const track = document.getElementById('user-nav-track');
  if (!track) return;
  const ticks = track.querySelectorAll('.user-nav-tick');
  ticks.forEach((tick, i) => {
    const dist = Math.min(Math.abs(i - activeIdx), 3);
    tick.setAttribute('data-dist', String(dist));
  });
}

function _updateUserNavTooltip(idx, showNow = false) {
  const rail = document.getElementById('user-nav-rail');
  const tooltip = document.getElementById('user-nav-tooltip');
  const track = document.getElementById('user-nav-track');
  const item = _userNavState.items[idx];
  if (!rail || !tooltip || !item) return;

  const total = _userNavState.items.length;
  const modeHtml = _userNavState.isPrecision
    ? '<span class="user-nav-tooltip-mode">정밀</span>'
    : '';
  tooltip.innerHTML =
    modeHtml +
    `<span class="user-nav-tooltip-idx">${idx + 1}/${total}</span>` +
    `<span class="user-nav-tooltip-text">${escapeHtml(item.preview)}</span>`;

  if (track && rail.getBoundingClientRect) {
    const tick = track.children[idx];
    if (tick && tick.getBoundingClientRect) {
      const railRect = rail.getBoundingClientRect();
      const tickRect = tick.getBoundingClientRect();
      if (railRect.height > 0 && tickRect.height > 0) {
        const centerY = tickRect.top - railRect.top + tickRect.height / 2;
        tooltip.style.top = `${Math.round(centerY)}px`;
      }
    }
  }

  if (showNow) {
    if (_userNavState.tooltipTimer) {
      clearTimeout(_userNavState.tooltipTimer);
      _userNavState.tooltipTimer = null;
    }
    tooltip.classList.add('show');
  }
}

function _hideUserNavTooltip(immediate = false) {
  const tooltip = document.getElementById('user-nav-tooltip');
  if (!tooltip) return;
  if (_userNavState.tooltipTimer) {
    clearTimeout(_userNavState.tooltipTimer);
    _userNavState.tooltipTimer = null;
  }
  if (immediate) {
    tooltip.classList.remove('show');
    return;
  }
  _userNavState.tooltipTimer = setTimeout(() => {
    _userNavState.tooltipTimer = null;
    tooltip.classList.remove('show');
  }, USER_NAV_TOOLTIP_HIDE_MS);
}

function getActiveUserNavIndex(container, items) {
  const list = items || _userNavState.items;
  if (!container || !Array.isArray(list) || list.length === 0) return -1;
  const maxScroll = Math.max(0, container.scrollHeight - container.clientHeight);
  if (maxScroll > 0 && container.scrollTop >= maxScroll - 24) {
    return list.length - 1;
  }
  const cRect = container.getBoundingClientRect ? container.getBoundingClientRect() : null;
  const anchorY = cRect ? cRect.top + container.clientHeight * 0.35 : 0;

  let bestIdx = 0;
  let bestDist = Infinity;
  for (let i = 0; i < list.length; i++) {
    const el = list[i].el;
    if (!el || !el.getBoundingClientRect) continue;
    const rect = el.getBoundingClientRect();
    if (rect.height === 0 && rect.width === 0) continue;
    const dist = Math.abs(rect.top - anchorY);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function calcUserNavIndexFromY(clientY, trackRect, count) {
  if (!trackRect || count <= 0) return 0;
  if (count === 1 || trackRect.height <= 0) return 0;
  const rel = (clientY - trackRect.top) / trackRect.height;
  const clamped = Math.max(0, Math.min(1, rel));
  return Math.round(clamped * (count - 1));
}

function calcUserNavPrecisionIndex(anchorIdx, deltaY, trackHeight, count, factor = USER_NAV_PRECISION_FACTOR) {
  if (count <= 1 || trackHeight <= 0 || factor <= 0) return Math.max(0, Math.min(count - 1, anchorIdx));
  const stepPx = (trackHeight / (count - 1)) / factor;
  const deltaSteps = Math.round(deltaY / stepPx);
  return Math.max(0, Math.min(count - 1, anchorIdx + deltaSteps));
}

function scrollToUserNavIndex(idx, options = {}) {
  const container = document.getElementById('messages-container');
  const item = _userNavState.items[idx];
  if (!container || !item || !item.el) return false;

  // 접혀 있는 턴 컨테이너 안의 질문이라면 자동 펼침
  const collapsedTurn = item.el.closest ? item.el.closest('.chat-turn-container.is-collapsed') : null;
  if (collapsedTurn) {
    const tid = collapsedTurn.getAttribute('data-turn-id');
    const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
    if (tid && curRoom && typeof setTurnCollapsed === 'function') {
      setTurnCollapsed(curRoom.id, tid, false);
    }
    collapsedTurn.classList.remove('is-collapsed');
    const summary = collapsedTurn.querySelector('.turn-collapsed-summary');
    if (summary) summary.style.display = 'none';
    const btn = collapsedTurn.querySelector('.btn-turn-accordion-toggle');
    if (btn) btn.setAttribute('aria-expanded', 'true');
  }

  _userNavState.activeIdx = idx;
  _applyUserNavTickDistances(idx);
  _updateUserNavTooltip(idx, true);

  const smooth = Boolean(options.smooth);
  if (typeof scrollContainerToElement === 'function') {
    scrollContainerToElement(container, item.el, { smooth, block: 'start', topOffset: 18 });
  } else {
    if (typeof beginProgrammaticScrollJump === 'function') {
      beginProgrammaticScrollJump(smooth ? 1800 : 180);
    } else {
      if (typeof isAutoScrollPinned !== 'undefined') isAutoScrollPinned = false;
      if (typeof isProgrammaticScroll !== 'undefined') isProgrammaticScroll = true;
    }

    const cRect = container.getBoundingClientRect ? container.getBoundingClientRect() : null;
    const eRect = item.el.getBoundingClientRect ? item.el.getBoundingClientRect() : null;
    if (cRect && eRect && typeof container.scrollTo === 'function') {
      const targetTop = Math.max(0, container.scrollTop + (eRect.top - cRect.top) - 18);
      container.scrollTo({ top: targetTop, behavior: smooth ? 'smooth' : 'auto' });
    } else if (typeof item.el.scrollIntoView === 'function') {
      item.el.scrollIntoView({ block: 'start', behavior: smooth ? 'smooth' : 'auto' });
    }

    if (typeof updateScrollBottomButton === 'function') {
      updateScrollBottomButton();
    }
  }
  return true;
}

// 이동 막대와 같은 질문 순서를 사용하고, 전체 대화 검색은 기존 검색창에 맡긴다.
function renderDrawerQuestions(activeIdx) {
  const list = document.getElementById('drawer-questions');
  const items = _userNavState.items;
  const messages = getCurrentRoom()?.messages;
  const fragment = document.createDocumentFragment();
  for (let i = items.length - 1; i >= 0; i--) {
    const { el, preview } = items[i];
    const target = el.id.match(/^msg-row-(\d+)$/);
    const messageIndex = target ? Number(target[1]) : null;
    const message = target && messages?.[messageIndex];
    const row = document.createElement('button');
    row.type = 'button';
    if (i === activeIdx) row.setAttribute('aria-current', 'location');
    const label = document.createElement('span');
    label.textContent = message?.text?.trim().slice(0, 100) || preview;
    const time = document.createElement('small');
    time.textContent = formatTurnActivityTime(message?.createdAt) || el.querySelector('.msg-time')?.textContent || '';
    row.append(label, time);
    row.onclick = () => {
      if (typeof beginProgrammaticScrollJump === 'function') {
        beginProgrammaticScrollJump(400);
      } else if (typeof isAutoScrollPinned !== 'undefined') {
        isAutoScrollPinned = false;
      }
      toggleMasterSidebar(false);
      if (messageIndex !== null && el.closest('.is-flat-timeline')) {
        jumpToMessageByIndex(messageIndex, { smooth: false, block: 'start' });
      } else {
        scrollToUserNavIndex(i, { smooth: false });
      }
    };
    fragment.appendChild(row);
  }
  document.getElementById('drawer-count').textContent = items.length;
  if (!items.length) {
    const empty = document.createElement('p');
    empty.textContent = '대화를 시작하면 여기에 질문이 표시됩니다.';
    fragment.appendChild(empty);
  }
  list.replaceChildren(fragment);
}

function refreshUserNavRail() {
  initUserNavRailListeners();
  const rail = document.getElementById('user-nav-rail');
  const track = document.getElementById('user-nav-track');
  const container = document.getElementById('messages-container');
  if (!rail || !track || !container) return;

  const items = collectUserNavItems(container);
  _userNavState.items = items;
  const activeIdx = getActiveUserNavIndex(container, items);
  if (document.getElementById('master-sidebar')?.classList.contains('open')
      && document.getElementById('msb-panel-chat')?.classList.contains('active')) {
    renderDrawerQuestions(activeIdx);
  }

  if (items.length < USER_NAV_MIN_ITEMS) {
    rail.hidden = true;
    rail.classList.remove('is-visible', 'is-awake', 'is-scrubbing', 'is-precision', 'is-dense');
    track.innerHTML = '';
    _userNavState.activeIdx = -1;
    _hideUserNavTooltip(true);
    _sleepUserNavRail(true);
    return;
  }

  rail.hidden = false;
  rail.classList.add('is-visible');
  rail.classList.toggle('is-dense', items.length >= USER_NAV_DENSE_THRESHOLD);

  const frag = document.createDocumentFragment();
  items.forEach((item, i) => {
    const tick = document.createElement('span');
    tick.className = 'user-nav-tick';
    tick.setAttribute('data-user-nav-idx', String(i));
    tick.setAttribute('title', item.preview);
    frag.appendChild(tick);
  });
  track.innerHTML = '';
  track.appendChild(frag);

  _userNavState.activeIdx = activeIdx >= 0 ? activeIdx : items.length - 1;
  _applyUserNavTickDistances(_userNavState.activeIdx);
  _syncUserNavInputFocusState(_isComposerInputElement(document.activeElement));
}

function syncUserNavActiveFromScroll() {
  if (_userNavState.isDragging) return;
  wakeUserNavRail();
  if (_userNavState.rafId !== null) return;
  const run = () => {
    _userNavState.rafId = null;
    const rail = document.getElementById('user-nav-rail');
    const container = document.getElementById('messages-container');
    if (!rail || rail.hidden || !container || _userNavState.items.length < USER_NAV_MIN_ITEMS) return;
    const nextIdx = getActiveUserNavIndex(container, _userNavState.items);
    if (nextIdx >= 0 && nextIdx !== _userNavState.activeIdx) {
      _userNavState.activeIdx = nextIdx;
      _applyUserNavTickDistances(nextIdx);
    }
  };
  if (typeof requestAnimationFrame === 'function') {
    _userNavState.rafId = requestAnimationFrame(run);
  } else {
    run();
  }
}

function _setPrecisionMode(rail, active, anchorY, anchorIdx) {
  if (_userNavState.isPrecision === active) return;
  _userNavState.isPrecision = active;
  if (active) {
    _userNavState.precisionAnchorY = anchorY;
    _userNavState.precisionAnchorIdx = anchorIdx;
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      try { navigator.vibrate(10); } catch (_) {}
    }
  }
  if (rail) rail.classList.toggle('is-precision', active);
}

function _onUserNavPointerDown(ev) {
  const rail = document.getElementById('user-nav-rail');
  const track = document.getElementById('user-nav-track');
  if (!rail || !track || _userNavState.items.length < USER_NAV_MIN_ITEMS) return;
  if (ev.button !== undefined && ev.button !== 0) return;

  ev.preventDefault();
  ev.stopPropagation();

  if (_userNavState.idleTimer) {
    clearTimeout(_userNavState.idleTimer);
    _userNavState.idleTimer = null;
  }

  _userNavState.isDragging = true;
  _userNavState.pointerId = ev.pointerId;
  _userNavState.startX = ev.clientX;
  _userNavState.startY = ev.clientY;
  _userNavState.moved = false;
  _setPrecisionMode(rail, false, ev.clientY, _userNavState.activeIdx);
  rail.classList.add('is-awake', 'is-scrubbing');
  if (rail.setPointerCapture && ev.pointerId !== undefined) {
    try { rail.setPointerCapture(ev.pointerId); } catch (_) {}
  }

  const idx = calcUserNavIndexFromY(ev.clientY, track.getBoundingClientRect(), _userNavState.items.length);
  _userNavState.activeIdx = idx;
  _applyUserNavTickDistances(idx);
  _updateUserNavTooltip(idx, true);
}

function _onUserNavPointerMove(ev) {
  if (!_userNavState.isDragging) return;
  if (_userNavState.pointerId !== null && ev.pointerId !== _userNavState.pointerId) return;
  const rail = document.getElementById('user-nav-rail');
  const track = document.getElementById('user-nav-track');
  if (!track || _userNavState.items.length < USER_NAV_MIN_ITEMS) return;

  ev.preventDefault();
  if (Math.abs(ev.clientY - _userNavState.startY) > 4 || Math.abs(ev.clientX - _userNavState.startX) > 4) {
    _userNavState.moved = true;
  }

  const pullLeftPx = _userNavState.startX - ev.clientX;
  if (!_userNavState.isPrecision && pullLeftPx >= USER_NAV_PRECISION_OFFSET_PX) {
    _setPrecisionMode(rail, true, ev.clientY, _userNavState.activeIdx);
  } else if (_userNavState.isPrecision && pullLeftPx < USER_NAV_PRECISION_EXIT_PX) {
    _setPrecisionMode(rail, false, ev.clientY, _userNavState.activeIdx);
  }

  const trackRect = track.getBoundingClientRect();
  const idx = _userNavState.isPrecision
    ? calcUserNavPrecisionIndex(
        _userNavState.precisionAnchorIdx,
        ev.clientY - _userNavState.precisionAnchorY,
        trackRect.height,
        _userNavState.items.length,
        USER_NAV_PRECISION_FACTOR
      )
    : calcUserNavIndexFromY(ev.clientY, trackRect, _userNavState.items.length);

  if (idx !== _userNavState.activeIdx) {
    scrollToUserNavIndex(idx, { smooth: false });
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      try { navigator.vibrate(6); } catch (_) {}
    }
  } else {
    _updateUserNavTooltip(idx, true);
  }
}

function _onUserNavPointerUp(ev) {
  if (!_userNavState.isDragging) return;
  if (_userNavState.pointerId !== null && ev.pointerId !== _userNavState.pointerId) return;
  const rail = document.getElementById('user-nav-rail');
  const track = document.getElementById('user-nav-track');

  if (rail && rail.releasePointerCapture && ev.pointerId !== undefined) {
    try { rail.releasePointerCapture(ev.pointerId); } catch (_) {}
  }
  _setPrecisionMode(rail, false, ev.clientY, _userNavState.activeIdx);
  if (rail) rail.classList.remove('is-scrubbing');

  const wasMoved = _userNavState.moved;
  _userNavState.isDragging = false;
  _userNavState.pointerId = null;

  if (!wasMoved && track && _userNavState.items.length >= USER_NAV_MIN_ITEMS) {
    const idx = calcUserNavIndexFromY(ev.clientY, track.getBoundingClientRect(), _userNavState.items.length);
    scrollToUserNavIndex(idx, { smooth: true });
  }
  _hideUserNavTooltip(false);
  _sleepUserNavRail(false);
}

function initUserNavRailListeners() {
  if (_userNavState.initialized) return;
  const rail = document.getElementById('user-nav-rail');
  if (!rail || !rail.addEventListener) return;
  _userNavState.initialized = true;

  rail.addEventListener('pointerdown', _onUserNavPointerDown);
  rail.addEventListener('pointermove', _onUserNavPointerMove);
  rail.addEventListener('pointerup', _onUserNavPointerUp);
  rail.addEventListener('pointercancel', _onUserNavPointerUp);

  document.addEventListener('focusin', (ev) => {
    if (_isComposerInputElement(ev.target)) {
      _syncUserNavInputFocusState(true);
    }
  });
  document.addEventListener('focusout', () => {
    setTimeout(() => {
      _syncUserNavInputFocusState(_isComposerInputElement(document.activeElement));
    }, 60);
  });
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initUserNavRailListeners);
  } else {
    initUserNavRailListeners();
  }
}
