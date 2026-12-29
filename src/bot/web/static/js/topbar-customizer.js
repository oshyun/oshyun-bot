// ─── 상단바 버튼 표시 커스텀 & 가로 스크롤/스와이프 ───
const TOPBAR_STORAGE_KEY = 'oshyun_topbar_visible_items_v1';
const TOPBAR_ACTION_ITEMS = [
  { id: 'title', label: '대화방 제목', icon: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>' },
  { id: 'usage', label: 'AI 사용량 배지', icon: '<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><polyline points="12 6 12 12 16 14"/></svg>' },
  { id: 'workdir', label: '작업 폴더', icon: '<svg class="i" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>' },
  { id: 'model', label: '모델·추론강도', icon: '<svg class="i" viewBox="0 0 24 24"><path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83"/></svg>' },
  { id: 'agent-config', label: '에이전트 지침 (MD)', icon: '<svg class="i" viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2.5"/><path d="M6 15V9l2.5 3L11 9v6"/><path d="M16.5 9v6"/><polyline points="14 12.5 16.5 15 19 12.5"/></svg>' },
  { id: 'shortcut', label: '바로가기 (PWA)', icon: '<svg class="i" viewBox="0 0 24 24"><rect x="5" y="2" width="14" height="20" rx="3" ry="3"/><line x1="12" y1="18" x2="12.01" y2="18"/><polyline points="9 8 12 5 15 8"/><line x1="12" y1="5" x2="12" y2="13"/></svg>' },
  { id: 'cli', label: 'CLI 명령어 복사', icon: '<svg class="i" viewBox="0 0 24 24"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>' },
  { id: 'memory', label: '마스터 메모리', icon: '<svg class="i" viewBox="0 0 24 24"><polygon points="12 2 2 6 12 10 22 6 12 2"/><polyline points="2 10 12 14 22 10"/><polyline points="2 14 12 18 22 14"/><polyline points="2 18 12 22 22 18"/></svg>' }
];

function getTopbarConfigList() {
  const defaultItems = TOPBAR_ACTION_ITEMS.map(item => ({ id: item.id, visible: true }));
  try {
    const raw = localStorage.getItem(TOPBAR_STORAGE_KEY);
    if (!raw) return defaultItems;
    const parsed = JSON.parse(raw);

    // 1) 배열 형태 (신규 구조: 순서 + 표시여부)
    if (Array.isArray(parsed) && parsed.length > 0) {
      const knownIds = new Set(TOPBAR_ACTION_ITEMS.map(i => i.id));
      const seen = new Set();
      const result = [];
      for (const entry of parsed) {
        if (entry && entry.id && knownIds.has(entry.id) && !seen.has(entry.id)) {
          seen.add(entry.id);
          result.push({ id: entry.id, visible: entry.visible !== false });
        }
      }
      for (const def of defaultItems) {
        if (!seen.has(def.id)) {
          result.push({ id: def.id, visible: true });
        }
      }
      return result;
    }

    // 2) 객체 맵 형태 (레거시 하위호환: { usage: true, ... })
    if (parsed && typeof parsed === 'object') {
      return defaultItems.map(item => ({
        id: item.id,
        visible: parsed[item.id] !== false
      }));
    }
  } catch (_) {}
  return defaultItems;
}

function getTopbarVisibilityPreferences() {
  const list = getTopbarConfigList();
  const map = {};
  list.forEach(item => {
    map[item.id] = item.visible;
  });
  return map;
}

function saveTopbarVisibilityPreferences(prefs) {
  // prefs가 배열 형태이면 그대로 저장, 객체 형태이면 기존 순서 유지하며 visible 갱신
  if (Array.isArray(prefs)) {
    try {
      localStorage.setItem(TOPBAR_STORAGE_KEY, JSON.stringify(prefs));
    } catch (_) {}
  } else if (prefs && typeof prefs === 'object') {
    const current = getTopbarConfigList();
    const updated = current.map(item => ({
      id: item.id,
      visible: prefs[item.id] !== undefined ? !!prefs[item.id] : item.visible
    }));
    try {
      localStorage.setItem(TOPBAR_STORAGE_KEY, JSON.stringify(updated));
    } catch (_) {}
  }
}

function applyTopbarVisibility() {
  const config = getTopbarConfigList();

  config.forEach((item, index) => {
    const el = document.querySelector(`[data-action-id="${item.id}"]`);
    if (el) {
      if (item.visible) {
        el.removeAttribute('data-topbar-hidden');
        if (item.id === 'usage' && lastAgyUsageData) {
          el.style.display = 'inline-flex';
        }
      } else {
        el.setAttribute('data-topbar-hidden', 'true');
        if (item.id === 'usage') {
          el.style.display = 'none';
        }
      }
      el.style.order = String(index);
    }
  });

  updateTopbarScrollIndicators();
}

function moveTopbarItem(index, direction) {
  const config = getTopbarConfigList();
  const targetIndex = index + direction;
  if (targetIndex < 0 || targetIndex >= config.length) return;
  const item = config.splice(index, 1)[0];
  config.splice(targetIndex, 0, item);
  saveTopbarVisibilityPreferences(config);
  applyTopbarVisibility();
  renderTopbarCustomizerList();
  if (typeof renderTopbarSettingsManager === 'function') {
    renderTopbarSettingsManager();
  }
}

function reorderTopbarItems(fromIndex, toIndex) {
  const config = getTopbarConfigList();
  if (fromIndex < 0 || fromIndex >= config.length || toIndex < 0 || toIndex >= config.length) return;
  const item = config.splice(fromIndex, 1)[0];
  config.splice(toIndex, 0, item);
  saveTopbarVisibilityPreferences(config);
  applyTopbarVisibility();
  renderTopbarCustomizerList();
  if (typeof renderTopbarSettingsManager === 'function') {
    renderTopbarSettingsManager();
  }
  showToast('상단바 항목 순서가 변경되었습니다.');
}

function renderTopbarCustomizerList() {
  const container = document.getElementById('topbar-customizer-list');
  if (!container) return;
  const config = getTopbarConfigList();
  container.innerHTML = '';

  config.forEach((item, index) => {
    const def = TOPBAR_ACTION_ITEMS.find(i => i.id === item.id) || { label: item.id, icon: '' };
    const row = document.createElement('div');
    row.className = 'customizer-item-row';
    row.dataset.index = String(index);
    row.dataset.id = item.id;

    const label = document.createElement('label');
    label.className = 'customizer-item';
    label.htmlFor = `topbar-popover-check-${item.id}`;

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.id = `topbar-popover-check-${item.id}`;
    checkbox.checked = item.visible;
    checkbox.dataset.itemId = item.id;
    checkbox.addEventListener('change', (e) => {
      e.stopPropagation();
      const current = getTopbarConfigList();
      const target = current.find(c => c.id === item.id);
      if (target) {
        target.visible = e.target.checked;
        saveTopbarVisibilityPreferences(current);
        applyTopbarVisibility();
        if (typeof renderTopbarSettingsManager === 'function') {
          renderTopbarSettingsManager();
        }
      }
    });

    const iconSpan = document.createElement('span');
    iconSpan.innerHTML = def.icon;

    const textSpan = document.createElement('span');
    textSpan.className = 'customizer-item-label';
    textSpan.textContent = def.label;

    label.appendChild(checkbox);
    label.appendChild(iconSpan.firstElementChild || iconSpan);
    label.appendChild(textSpan);

    const actions = document.createElement('div');
    actions.className = 'customizer-item-actions';

    const btnUp = document.createElement('button');
    btnUp.type = 'button';
    btnUp.className = 'customizer-order-btn';
    btnUp.title = '위로 이동';
    btnUp.disabled = (index === 0);
    btnUp.innerHTML = '<svg class="i" viewBox="0 0 24 24"><polyline points="18 15 12 9 6 15"/></svg>';
    btnUp.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      moveTopbarItem(index, -1);
    });

    const btnDown = document.createElement('button');
    btnDown.type = 'button';
    btnDown.className = 'customizer-order-btn';
    btnDown.title = '아래로 이동';
    btnDown.disabled = (index === config.length - 1);
    btnDown.innerHTML = '<svg class="i" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>';
    btnDown.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      moveTopbarItem(index, 1);
    });

    actions.appendChild(btnUp);
    actions.appendChild(btnDown);

    row.appendChild(label);
    row.appendChild(actions);
    container.appendChild(row);
  });
}

function toggleTopbarOverflowMenu(e) {
  if (e) {
    e.preventDefault();
    e.stopPropagation();
  }
  const popover = document.getElementById('topbar-overflow-popover');
  if (!popover) return;
  if (popover.classList.contains('open')) {
    closeTopbarOverflowMenu();
  } else {
    openTopbarOverflowMenu();
  }
}

function openTopbarOverflowMenu() {
  const popover = document.getElementById('topbar-overflow-popover');
  const btn = document.getElementById('btn-topbar-overflow');
  if (typeof closeRoomConfigPopover === 'function') closeRoomConfigPopover({ skipHistoryBack: true });
  if (typeof closeTopbarCustomizer === 'function') closeTopbarCustomizer({ skipHistoryBack: true });
  if (popover) popover.classList.add('open');
  if (btn) {
    btn.classList.add('menu-open', 'active');
    btn.setAttribute('aria-expanded', 'true');
  }
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('popover-topbar-overflow', {
      close: (opts) => closeTopbarOverflowMenu({ ...(opts || {}), fromManager: true }),
    });
  }
}

function closeTopbarOverflowMenu(options = {}) {
  const popover = document.getElementById('topbar-overflow-popover');
  const btn = document.getElementById('btn-topbar-overflow');
  if (popover) popover.classList.remove('open');
  if (btn) {
    btn.classList.remove('menu-open', 'active');
    btn.setAttribute('aria-expanded', 'false');
  }
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('popover-topbar-overflow', options);
  }
}

function toggleTopbarCustomizer(e) {
  if (e) {
    e.preventDefault();
    e.stopPropagation();
  }
  const popover = document.getElementById('topbar-customizer-popover');
  if (!popover) return;
  if (popover.classList.contains('open')) {
    closeTopbarCustomizer();
  } else {
    openTopbarCustomizer();
  }
}

function openTopbarCustomizer() {
  const popover = document.getElementById('topbar-customizer-popover');
  const btn = document.getElementById('btn-topbar-customizer');
  if (typeof closeRoomConfigPopover === 'function') closeRoomConfigPopover({ skipHistoryBack: true });
  if (popover) {
    renderTopbarCustomizerList();
    popover.classList.add('open');
  }
  if (btn) {
    btn.classList.add('menu-open', 'active');
    btn.setAttribute('aria-expanded', 'true');
  }
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('popover-topbar-customizer', {
      close: (opts) => closeTopbarCustomizer({ ...(opts || {}), fromManager: true }),
    });
  }
}

function closeTopbarCustomizer(options = {}) {
  const popover = document.getElementById('topbar-customizer-popover');
  const btn = document.getElementById('btn-topbar-customizer');
  if (popover) popover.classList.remove('open');
  if (btn) {
    btn.classList.remove('menu-open', 'active');
    btn.setAttribute('aria-expanded', 'false');
  }
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('popover-topbar-customizer', options);
  }
}

function resetTopbarPreferences() {
  const defaultItems = TOPBAR_ACTION_ITEMS.map(item => ({ id: item.id, visible: true }));
  saveTopbarVisibilityPreferences(defaultItems);
  applyTopbarVisibility();
  renderTopbarCustomizerList();
  if (typeof renderTopbarSettingsManager === 'function') {
    renderTopbarSettingsManager();
  }
  showToast('상단바 항목 표시 및 순서가 기본값으로 복원되었습니다.');
}

function openTopbarSettingsSection() {
  if (typeof switchView === 'function') {
    switchView('settings');
    switchSettingsTab('general');
  }
  setTimeout(() => {
    const el = document.getElementById('setting-row-topbar-items');
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.style.outline = '2px solid var(--accent)';
      el.style.borderRadius = '8px';
      setTimeout(() => { el.style.outline = 'none'; }, 2000);
    }
  }, 100);
}

function updateTopbarScrollIndicators() {
  const scrollEl = document.getElementById('topbar-actions-scroll');
  if (!scrollEl) return;
  const maxScroll = scrollEl.scrollWidth - scrollEl.clientWidth;
  if (maxScroll <= 1) {
    scrollEl.classList.remove('can-scroll-left', 'can-scroll-right');
    return;
  }
  const cur = scrollEl.scrollLeft;
  scrollEl.classList.toggle('can-scroll-left', cur > 4);
  scrollEl.classList.toggle('can-scroll-right', cur < maxScroll - 4);
}

function initTopbarSwipeAndScroll() {
  const scrollEl = document.getElementById('topbar-actions-scroll');
  if (!scrollEl || scrollEl.dataset.initialized) return;
  scrollEl.dataset.initialized = 'true';

  // 스크롤 시 인디케이터 갱신 및 모델 팝오버 닫기
  scrollEl.addEventListener('scroll', () => {
    updateTopbarScrollIndicators();
    if (typeof closeRoomConfigPopover === 'function') {
      const popover = document.getElementById('room-config-popover');
      if (popover && popover.classList.contains('open')) {
        closeRoomConfigPopover();
      }
    }
  }, { passive: true });

  // 휠 스크롤을 가로 스크롤로 변환 (데스크톱 마우스 휠 지원)
  scrollEl.addEventListener('wheel', (e) => {
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
      scrollEl.scrollLeft += e.deltaY;
      e.preventDefault();
    }
  }, { passive: false });

  // 데스크톱 마우스 드래그 스크롤
  let isDown = false;
  let startX = 0;
  let scrollLeftStart = 0;

  scrollEl.addEventListener('mousedown', (e) => {
    if (e.target.closest('button, select, input, a')) return;
    isDown = true;
    startX = e.pageX - scrollEl.offsetLeft;
    scrollLeftStart = scrollEl.scrollLeft;
  });

  window.addEventListener('mousemove', (e) => {
    if (!isDown) return;
    const x = e.pageX - scrollEl.offsetLeft;
    const walk = (x - startX) * 1.2;
    scrollEl.scrollLeft = scrollLeftStart - walk;
  });

  window.addEventListener('mouseup', () => {
    isDown = false;
  });

  window.addEventListener('resize', () => {
    updateTopbarScrollIndicators();
    const popover = document.getElementById('room-config-popover');
    if (popover && popover.classList.contains('open') && typeof positionRoomConfigPopover === 'function') {
      positionRoomConfigPopover();
    }
  });

  setTimeout(updateTopbarScrollIndicators, 100);
}
