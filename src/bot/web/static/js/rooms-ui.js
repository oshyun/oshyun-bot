// ─── 대화방 & 세션 ───
function getCurrentRoom() {
  const orchIds = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && Array.isArray(ORCHESTRATOR_ROOM_IDS))
    ? ORCHESTRATOR_ROOM_IDS
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__'];
  if (orchIds.includes(currentRoomId)) {
    ensureCoreRoom();
    return chatRooms.find(r => r && r.id === currentRoomId) || null;
  }
  return chatRooms.find(r => r && r.id === currentRoomId) || ensureCoreRoom() || chatRooms[0];
}

function getWorkdirForRoom(room) {
  if (room && room.workdir) return String(room.workdir).trim();
  if (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) return String(serverStatus.vaultDir || serverStatus.workdir).trim();
  return '';
}

function getWorkdirBasename(path) {
  if (!path) return '';
  const clean = String(path).replace(/[/\\]+$/, '');
  const parts = clean.split(/[/\\]/);
  return parts[parts.length - 1] || clean;
}

function getCliCommandForRoom(room) {
  const workdir = getWorkdirForRoom(room);
  const sid = room ? room.sessionId : null;
  return sid ? `agy --conversation ${sid} --add-dir ${workdir}` : `agy -i --add-dir ${workdir}`;
}

function copyCurrentRoomCliCommand() {
  copyToClipboard(getCliCommandForRoom(getCurrentRoom()), 'CLI 명령어가');
}

function copyCurrentRoomWorkdir() {
  const room = getCurrentRoom();
  const workdir = getWorkdirForRoom(room);
  copyToClipboard(workdir, '작업 디렉토리 경로가');
}

function updateRoomWorkdirUI() {
  const room = getCurrentRoom();
  const workdir = getWorkdirForRoom(room);
  const basename = getWorkdirBasename(workdir);

  const pillBtn = document.getElementById('btn-topbar-workdir');
  const pillName = document.getElementById('topbar-pill-workdir');
  const popoverBox = document.getElementById('popover-room-workdir');

  if (pillName) pillName.textContent = basename || 'workdir';
  if (pillBtn) {
    pillBtn.title = `작업 디렉토리(Workdir): ${workdir}\n(클릭하여 경로 복사)`;
  }
  if (popoverBox) {
    popoverBox.textContent = workdir;
    popoverBox.title = workdir;
  }
}

function focusChatInput(options = {}) {
  // isInitialLoad: 앱 첫 실행 시 모바일/터치 기기에서 키보드가 화면 절반을 가리지 않도록 건너뜀
  const isInitial = typeof options === 'boolean' ? options : !!(options && options.isInitialLoad);
  if (isInitial && isTouchOrMobileDevice()) {
    return;
  }

  const isForce = !!(options && options.force);
  // 모바일/터치 기기에서 사용자가 자동 키보드 표시 설정을 끈 경우(기본값) 포커스 건너뜀
  if (isTouchOrMobileDevice() && !isForce && !getMobileAutofocus()) {
    return;
  }

  const input = document.getElementById('chat-input');
  if (input && document.activeElement !== input) {
    try {
      input.focus({ preventScroll: true });
    } catch (_) {
      input.focus();
    }
  }
}

function syncMasterModeUi(options = {}) {
  const isMaster = applyMasterModeElements();

  if (!isMaster || options.closeSidebar) {
    toggleMasterSidebar(false);
  }
  if (isMaster && (options.loadData || !latestMasterGraph)) {
    loadMasterGraphFromServer();
    loadMasterTasksFromServer();
  }
}

function updateSessionBar(options = {}) {
  const room = getCurrentRoom();
  const btnEl = document.getElementById('btn-copy-cli-cmd');
  if (room && btnEl) {
    btnEl.title = `터미널(CLI)에서 이어하기 명령어 복사: ${getCliCommandForRoom(room)}`;
  }
  const agentCfgBtn = document.getElementById('btn-topbar-agent-config');
  if (agentCfgBtn) {
    const isOrch = Boolean(currentRoomId && isOrchestratorAgentRoomId(currentRoomId));
    const hasParentOrch = Boolean(room && room.parentAgentId && isOrchestratorAgentRoomId(room.parentAgentId));
    if (isOrch || hasParentOrch) {
      agentCfgBtn.style.display = 'inline-flex';
      const targetId = isOrch ? currentRoomId : room.parentAgentId;
      const cfg = getAgentConfigById(targetId);
      const label = (cfg && cfg.name) || targetId;
      agentCfgBtn.title = `${label} 지침 및 하위 채팅 전달 프롬프트 설정 열기`;
    } else {
      agentCfgBtn.style.display = 'none';
    }
  }
  updateTopbarTitle();
  updateRoomConfigBar();
  if (typeof setChatInputPlaceholder === 'function') {
    setChatInputPlaceholder('무엇이든 물어보세요');
  }
  if (typeof updateMasterRouteBanner === 'function') {
    updateMasterRouteBanner(currentRoomId);
  }
  if (!options.skipMasterUi) {
    syncMasterModeUi(options.masterUiOptions);
  }
}

function positionRoomConfigPopover() {
  const popover = document.getElementById('room-config-popover');
  const btn = document.getElementById('btn-topbar-model-config');
  if (!popover || !btn) return;
  const rect = btn.getBoundingClientRect();
  const popoverWidth = Math.min(295, window.innerWidth - 16);
  popover.style.position = 'fixed';
  popover.style.top = `${rect.bottom + 8}px`;
  popover.style.width = `${popoverWidth}px`;

  let left = rect.right - popoverWidth;
  if (left + popoverWidth > window.innerWidth - 8) {
    left = window.innerWidth - popoverWidth - 8;
  }
  if (left < 8) left = 8;
  popover.style.left = `${left}px`;
  popover.style.right = 'auto';
}

function toggleRoomConfigPopover(e) {
  if (e) {
    e.preventDefault();
    e.stopPropagation();
  }
  const popover = document.getElementById('room-config-popover');
  if (!popover) return;
  if (popover.classList.contains('open')) {
    closeRoomConfigPopover();
  } else {
    openRoomConfigPopover();
  }
}

function closeFloatingPopoversAndMenus(options = {}) {
  if (typeof closeRoomConfigPopover === 'function') closeRoomConfigPopover(options);
  if (typeof closeTopbarOverflowMenu === 'function') closeTopbarOverflowMenu(options);
  if (typeof closeTopbarCustomizer === 'function') closeTopbarCustomizer(options);
  if (typeof hideSlashCommandMenu === 'function') hideSlashCommandMenu();
}

function openRoomConfigPopover() {
  const popover = document.getElementById('room-config-popover');
  const btn = document.getElementById('btn-topbar-model-config');
  if (typeof closeTopbarOverflowMenu === 'function') closeTopbarOverflowMenu({ skipHistoryBack: true });
  if (typeof closeTopbarCustomizer === 'function') closeTopbarCustomizer({ skipHistoryBack: true });
  if (popover && btn) {
    positionRoomConfigPopover();
    popover.classList.add('open');
  }
  if (btn) {
    btn.classList.add('menu-open');
    btn.setAttribute('aria-expanded', 'true');
  }
  updateRoomConfigBar();
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('popover-room-config', {
      close: (opts) => closeRoomConfigPopover({ ...(opts || {}), fromManager: true }),
    });
  }
}

function closeRoomConfigPopover(options = {}) {
  const popover = document.getElementById('room-config-popover');
  const btn = document.getElementById('btn-topbar-model-config');
  if (popover) popover.classList.remove('open');
  if (btn) {
    btn.classList.remove('menu-open');
    btn.setAttribute('aria-expanded', 'false');
  }
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('popover-room-config', options);
  }
}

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

const _LEGACY_MODEL_ALIASES_UI = {
  'claude-sonnet-4-6': 'claude-sonnet-5-5',
  'claude-opus-4-6-thinking': 'claude-opus-5-5',
  'gemini-3.8-flash': 'gemini-helium',
  'gemini-3.7-flash': 'gemini-helium',
  'gemini-3.6-flash': 'gemini-helium',
  'gemini-4-argon': 'gemini-helium',
  'gemini-4-hydrogen': 'gemini-helium',
  'gemini-pro-orchestrator-g1-pro': 'gemini-pro-orchestrator-argon',
  'gpt-oss-120b': 'gemini-4-carbon',
};

const _FALLBACK_MODEL_LABELS_UI = {
  'gemini-4-carbon': 'Gemini Carbon',
  'gemini-4-neon': 'Gemini Neon',
  'gemini-helium': 'Gemini Helium',
  'gemini-pro-orchestrator-neon': 'Orchestrator (Neon)',
  'gemini-pro-orchestrator': 'Orchestrator (Carbon)',
  'gemini-pro-orchestrator-argon': 'Orchestrator (Argon)',
  'claude-sonnet-5-5': 'Claude Sonnet 5.5',
  'claude-opus-5-5': 'Claude Opus 5.5',
};

function isDeprecatedHydrogenModel(modelOrId) {
  if (!modelOrId) return false;
  if (typeof modelOrId === 'object') {
    const id = String(modelOrId.id || '').toLowerCase();
    const label = String(modelOrId.label || '').toLowerCase();
    return id.includes('hydrogen') || label.includes('hydrogen');
  }
  return String(modelOrId).toLowerCase().includes('hydrogen');
}

function normalizeModelId(modelId) {
  if (!modelId) return '';
  let id = String(modelId).trim();
  const lower = id.toLowerCase();
  if (_LEGACY_MODEL_ALIASES_UI[id]) {
    id = _LEGACY_MODEL_ALIASES_UI[id];
  } else if (_LEGACY_MODEL_ALIASES_UI[lower]) {
    id = _LEGACY_MODEL_ALIASES_UI[lower];
  }
  const stripped = id.replace(/-(xhigh|high|medium|low)$/i, '');
  if (stripped !== id) {
    id = _LEGACY_MODEL_ALIASES_UI[stripped] || _LEGACY_MODEL_ALIASES_UI[stripped.toLowerCase()] || stripped;
  }
  if (String(id).toLowerCase().includes('hydrogen')) {
    return 'gemini-helium';
  }
  return id;
}

function resolveModelDisplayLabel(modelId, modelsList) {
  if (!modelId) return '';
  const normId = normalizeModelId(modelId);
  const list = Array.isArray(modelsList) && modelsList.length > 0
    ? modelsList
    : (typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.availableModels) ? serverStatus.availableModels : []);
  const found = list.find(m => m && (m.id === modelId || m.id === normId));
  if (found && found.label) return found.label;
  if (_FALLBACK_MODEL_LABELS_UI[normId]) return _FALLBACK_MODEL_LABELS_UI[normId];
  return formatShortModelName(normId) || normId;
}

function formatShortModelName(modelId) {
  if (!modelId) return '';
  const normId = normalizeModelId(modelId);
  const m = String(normId).toLowerCase();
  if (m.includes('flash')) return 'Flash';
  if (m.includes('hydrogen')) return 'Hydrogen 4';
  if (m.includes('helium')) return 'Helium';
  if (m.includes('orchestrator')) return 'Orchestrator';
  if (m.includes('neon')) return 'Neon 4';
  if (m.includes('carbon')) return 'Carbon 4';
  if (m.includes('argon')) return 'Argon 4';
  if (m.includes('sonnet')) return 'Sonnet';
  if (m.includes('opus')) return 'Opus';
  if (m.includes('gpt-oss')) return 'GPT-OSS';
  if (m.includes('haiku')) return 'Haiku';
  return normId.length > 10 ? normId.slice(0, 8) + '..' : normId;
}

function formatShortEffort(effort) {
  const eff = String(effort || '').trim().toLowerCase();
  if (!eff) return '';
  const shortMap = { low: 'low', medium: 'med', high: 'high', xhigh: 'xhigh', max: 'max' };
  return shortMap[eff] || eff;
}

function getSupportedEffortsForModel(modelId) {
  const targetId = modelId || (serverStatus && serverStatus.model) || '';
  if (serverStatus && Array.isArray(serverStatus.availableModels)) {
    const found = serverStatus.availableModels.find(m => m.id === targetId);
    if (found && Array.isArray(found.supportedEfforts)) {
      return found.supportedEfforts;
    }
  }
  const m = targetId.toLowerCase();
  if (m.includes('helium') || m.includes('hydrogen') || m.includes('neon')) return ['low', 'medium', 'high', 'xhigh'];
  if (m.includes('orchestrator')) return [];
  if (m.includes('gemini') || m.includes('claude')) return ['low', 'medium', 'high'];
  return (serverStatus && Array.isArray(serverStatus.supportedEfforts)) ? serverStatus.supportedEfforts : ['low', 'medium', 'high'];
}

function getRoomEffectiveDefaultConfig(room) {
  const serverModel = (serverStatus && serverStatus.model) || 'gemini-helium';
  const serverEffort = (serverStatus && serverStatus.effort) || 'medium';

  if (!room) {
    return { model: serverModel, effort: serverEffort };
  }

  // 1. 방 객체에 백엔드가 계산해 주입한 defaultModel/defaultEffort가 있는 경우 우선 적용
  if (room.defaultModel) {
    return {
      model: room.defaultModel,
      effort: room.defaultEffort || serverEffort,
    };
  }

  const roomId = String(room.id || '').trim();
  const parentId = String(room.parentAgentId || room.parent_agent_id || '').trim();

  // 2. 오케스트레이터/에이전트 본체 대화방인 경우 에이전트 설정(model/effort) 따름
  if (typeof getAgentConfigById === 'function') {
    const directCfg = getAgentConfigById(roomId);
    if (directCfg) {
      return {
        model: directCfg.model || serverModel,
        effort: directCfg.effort || serverEffort,
      };
    }

    // 3. 하위 세션(자식 방)인 경우 부모 에이전트의 childModel/childEffort 우선 적용
    if (parentId) {
      const parentCfg = getAgentConfigById(parentId);
      if (parentCfg) {
        return {
          model: parentCfg.childModel || parentCfg.model || serverModel,
          effort: parentCfg.childEffort || parentCfg.effort || serverEffort,
        };
      }
    }
  }

  // 4. 전역 기본값 폴백
  return { model: serverModel, effort: serverEffort };
}

function updateRoomConfigBar() {
  const room = getCurrentRoom();
  const modelSel = document.getElementById('chat-room-model');
  const pillBtn = document.getElementById('btn-topbar-model-config');
  const pillModel = document.getElementById('topbar-pill-model');
  const pillEffort = document.getElementById('topbar-pill-effort');
  const effortDesc = document.getElementById('popover-effort-desc');
  const resetBtnWrap = document.getElementById('popover-footer-actions');
  const segBar = document.getElementById('effort-segmented-bar');
  const unsupportedNote = document.getElementById('effort-unsupported-note');

  const defCfg = getRoomEffectiveDefaultConfig(room);
  const roomDefaultModel = defCfg.model;
  const roomDefaultEffort = defCfg.effort || 'medium';

  const curModelVal = (room && room.model) ? room.model : '';
  let curEffortVal = (room && room.effort) ? room.effort : '';
  const isCustomized = Boolean(curModelVal || curEffortVal);

  const displayModel = curModelVal || roomDefaultModel;
  const supportedEfforts = getSupportedEffortsForModel(displayModel);

  // 모델 변경 등으로 현재 effort가 지원되지 않는 경우 자동 기본값 보정
  if (curEffortVal && Array.isArray(supportedEfforts) && supportedEfforts.length > 0 && !supportedEfforts.includes(curEffortVal)) {
    curEffortVal = '';
    if (room) {
      room.effort = null;
      saveChatRoomsToStorage();
      fetch('/api/chat/room/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ roomId: room.id, effort: '' })
      }).catch(() => {});
    }
  }

  // 1. 상단바 뱃지(Pill) 텍스트 및 스타일 갱신
  const displayEffort = (curEffortVal || roomDefaultEffort || 'med').toLowerCase();

  if (pillModel) pillModel.textContent = formatShortModelName(displayModel);
  if (pillEffort) pillEffort.textContent = formatShortEffort(displayEffort);
  if (pillBtn) {
    pillBtn.classList.toggle('customized', isCustomized);
    const effortFull = curEffortVal ? `${curEffortVal.toUpperCase()} (방 전용)` : `${roomDefaultEffort.toUpperCase()} (기본)`;
    pillBtn.title = `대화방 AI 설정: ${resolveModelDisplayLabel(displayModel)} [${effortFull}] — 클릭하여 변경`;
  }

  // 2. 모델 드롭다운 옵션 갱신
  if (modelSel) {
    let modelsList = [];
    if (serverStatus && Array.isArray(serverStatus.availableModels) && serverStatus.availableModels.length > 0) {
      modelsList = serverStatus.availableModels.filter(m => !isDeprecatedHydrogenModel(m));
    } else {
      const globalModelSel = document.getElementById('select-model');
      if (globalModelSel && globalModelSel.options.length > 0) {
        modelsList = Array.from(globalModelSel.options)
          .map(o => ({ id: o.value, label: o.text }))
          .filter(m => !isDeprecatedHydrogenModel(m));
      }
    }

    const defaultModelLabel = roomDefaultModel ? `기본값 (${resolveModelDisplayLabel(roomDefaultModel, modelsList)})` : '기본값: 서버 설정 따름';
    let modelOptionsHtml = `<option value="">${escapeHtml(defaultModelLabel)}</option>`;
    let hasSelectedModel = !curModelVal;
    for (const m of modelsList) {
      const isSel = (m.id === curModelVal);
      if (isSel) hasSelectedModel = true;
      modelOptionsHtml += `<option value="${escapeHtml(m.id)}" ${isSel ? 'selected' : ''}>${escapeHtml(m.label || m.id)}</option>`;
    }
    if (curModelVal && !hasSelectedModel) {
      modelOptionsHtml += `<option value="${escapeHtml(curModelVal)}" selected>${escapeHtml(curModelVal)}</option>`;
    }
    modelSel.innerHTML = modelOptionsHtml;
    modelSel.value = curModelVal;
  }

  // 3. Segmented 추론 강도 버튼 동적 렌더링 및 설명 갱신
  const effortDescMap = {
    '': `기본값 (${roomDefaultEffort.toUpperCase()})`,
    low: '빠른 응답 · 일상 대화',
    medium: '균형 잡힌 사고 · 일반 리서치',
    high: '심층 추론 · 정밀 설계 & 디버깅',
    xhigh: '고강도 추론 · 심화 논리 분석',
    max: '최대 추론 · 복잡한 난제 해결'
  };

  if (!supportedEfforts || supportedEfforts.length === 0) {
    if (segBar) segBar.style.display = 'none';
    if (unsupportedNote) unsupportedNote.style.display = 'block';
    if (effortDesc) effortDesc.textContent = '조절 미지원';
  } else {
    if (unsupportedNote) unsupportedNote.style.display = 'none';
    if (segBar) {
      segBar.style.display = 'flex';
      const effortMeta = {
        low: { label: 'Low', title: 'Low · 빠른 응답' },
        medium: { label: 'Med', title: 'Medium · 균형 잡힌 사고' },
        high: { label: 'High', title: 'High · 심층 추론' },
        xhigh: { label: 'X-High', title: 'X-High · 고강도 추론' },
        max: { label: 'Max', title: 'Max · 최대 추론' }
      };

      let btnsHtml = `<button type="button" class="effort-seg-btn ${!curEffortVal ? 'active' : ''}" data-effort="" onclick="onSegmentedEffortClick('')" title="기본값 (${roomDefaultEffort.toUpperCase()}) 사용">기본</button>`;
      for (const eff of supportedEfforts) {
        const meta = effortMeta[eff] || { label: eff.toUpperCase(), title: eff };
        const isActive = (curEffortVal === eff);
        btnsHtml += `<button type="button" class="effort-seg-btn ${isActive ? 'active' : ''}" data-effort="${escapeHtml(eff)}" onclick="onSegmentedEffortClick('${escapeHtml(eff)}')" title="${escapeHtml(meta.title)}">${escapeHtml(meta.label)}</button>`;
      }
      segBar.innerHTML = btnsHtml;
    }
    if (effortDesc) {
      effortDesc.textContent = effortDescMap[curEffortVal] || curEffortVal.toUpperCase();
    }
  }

  // 4. 기본값 복원 버튼 노출 여부
  if (resetBtnWrap) {
    resetBtnWrap.style.display = isCustomized ? 'flex' : 'none';
  }

  // 5. 작업 디렉토리(Workdir) 배지 및 팝오버 갱신
  updateRoomWorkdirUI();
}

async function onSegmentedEffortClick(eff) {
  await onRoomEffortChange(eff);
}

async function resetRoomConfigToDefault() {
  const room = getCurrentRoom();
  if (!room) return;
  room.model = null;
  room.effort = null;
  saveChatRoomsToStorage();
  updateRoomConfigBar();
  const defCfg = getRoomEffectiveDefaultConfig(room);
  const defModelLabel = resolveModelDisplayLabel(defCfg.model) || defCfg.model;
  try {
    await fetch('/api/chat/room/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roomId: room.id, model: '', effort: '' })
    });
    showToast(`대화방 설정을 기본값(${defModelLabel})으로 복원했습니다.`);
  } catch (err) {
    console.error('설정 복원 실패:', err);
  }
}

async function onRoomModelChange(newModel) {
  const room = getCurrentRoom();
  if (!room) return;
  const cleanVal = (newModel && String(newModel).trim()) ? String(newModel).trim() : null;
  room.model = cleanVal;

  // 새 모델이 지원하지 않는 effort인 경우 effort도 자동 초기화
  const supported = getSupportedEffortsForModel(cleanVal);
  if (room.effort && Array.isArray(supported) && !supported.includes(room.effort)) {
    room.effort = null;
  }

  saveChatRoomsToStorage();
  updateRoomConfigBar();
  try {
    const res = await fetch('/api/chat/room/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roomId: room.id, model: cleanVal || '', effort: room.effort || '' })
    });
    const data = await res.json();
    if (data.ok) {
      showToast(cleanVal ? `대화방 모델: ${resolveModelDisplayLabel(cleanVal)}` : '대화방 모델: 기본값으로 복원');
    }
  } catch (err) {
    console.error('방 모델 설정 저장 실패:', err);
  }
}

async function onRoomEffortChange(newEffort) {
  const room = getCurrentRoom();
  if (!room) return;
  const cleanVal = (newEffort && String(newEffort).trim()) ? String(newEffort).trim() : null;
  room.effort = cleanVal;
  saveChatRoomsToStorage();
  updateRoomConfigBar();
  try {
    const res = await fetch('/api/chat/room/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roomId: room.id, effort: cleanVal || '' })
    });
    const data = await res.json();
    if (data.ok) {
      showToast(cleanVal ? `대화방 추론 강도: ${cleanVal.toUpperCase()}` : '대화방 추론 강도: 기본값으로 복원');
    }
  } catch (err) {
    console.error('방 추론 강도 설정 저장 실패:', err);
  }
}

function createNewChat(force = false, options = {}) {
  if (currentView !== 'chat') switchView('chat', { skipHistoryBack: true });
  const cur = getCurrentRoom();
  if (!force && cur && (!cur.messages || cur.messages.length === 0) && !cur.sessionId) {
    focusChatInput();
    selectRoom(cur.id, options);
    return;
  }
  // 새 대화를 생성하기 전 남아있는 다른 미사용 빈 방 정리
  cleanUnusedEmptyRooms();
  const now = Date.now();
  const newId = 'room-' + now;

  // 현재 머물고 있는 에이전트가 있으면 그 에이전트 하위로, 없으면 기본 마스터(__core__) 하위로 생성
  let targetParent = CORE_ROOM_ID;
  if (cur && cur.id && isOrchestratorAgentRoomId(cur.id) && cur.id !== CORE_ROOM_ID) {
    targetParent = cur.id;
  } else if (cur && cur.parentAgentId && cur.parentAgentId !== CORE_ROOM_ID) {
    targetParent = cur.parentAgentId;
  }

  chatRooms.unshift({
    id: newId,
    title: '새 대화',
    messages: [],
    isNewSession: true,
    userCreatedEmpty: true,
    parentAgentId: targetParent,
    sessionId: null,
    updatedAt: now,
    createdAt: now
  });
  sortChatRooms();
  saveChatRoomsToStorage();
  focusChatInput();
  selectRoom(newId, options);
}

async function selectRoom(roomId, options = {}) {
  const { keepDrawerOpen = false, historyMode = 'push' } = (options || {});
  const prevRoomId = currentRoomId;
  closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  if (typeof closeSwipedRoom === 'function') closeSwipedRoom();
  const closedLightboxDuringNav = (typeof dismissImageLightboxForNavigation === 'function')
    ? dismissImageLightboxForNavigation()
    : false;
  if (typeof window !== 'undefined' && window._replyContext && window._replyContext.roomId && window._replyContext.roomId !== roomId) {
    if (typeof clearReplyContext === 'function') clearReplyContext();
  }
  if (currentView !== 'chat') switchView('chat', { skipHistoryBack: true });
  const dismissedOverlayCount = (typeof OverlayHistoryManager !== 'undefined')
    ? OverlayHistoryManager.dismissAllForNavigation()
    : 0;
  // 방금 띄운 빈 새 대화방에서 아무런 말도 하지 않고 다른 대화방으로 이동할 때 목록에서 제거
  cleanUnusedEmptyRooms(roomId);
  if (typeof resetLiveStreamBuffer === 'function') {
    resetLiveStreamBuffer();
  }
  currentRoomId = roomId;

  // [낙관적 UI] 열람한 대화방의 읽음(unread) 및 연결된 태스크 검토(reviewed) 즉시 해제
  if (typeof markRoomAndTasksReadOptimistic === 'function') {
    markRoomAndTasksReadOptimistic(roomId);
  } else {
    const targetRoom = getRoomById(roomId);
    if (targetRoom) targetRoom.unread = false;
  }
  if (typeof syncRoomHistory === 'function') {
    const hasStaleOverlayHistory = Boolean(closedLightboxDuringNav) || dismissedOverlayCount > 0 || Boolean(window.history && window.history.state && (window.history.state.imageLightbox || window.history.state.overlayId));
    const effectiveMode = (historyMode === 'push' && (prevRoomId === roomId || hasStaleOverlayHistory)) ? 'replace' : historyMode;
    syncRoomHistory(roomId, effectiveMode);
  }
  if (typeof updatePwaManifestForRoom === 'function') {
    updatePwaManifestForRoom(roomId);
  }
  if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp()) {
    try {
      if (typeof window.OshyunAndroid.setActiveRoom === 'function') {
        window.OshyunAndroid.setActiveRoom(roomId || '');
      }
    } catch (_) {}
  }
  saveChatRoomsToStorage();
  renderRoomList();
  updateSessionBar({ skipMasterUi: true });
  focusChatInput();

  syncMasterModeUi({ closeSidebar: true, loadData: true });

  // 이전 방의 메시지가 잔상으로 남지 않도록 현재 방 상태(빈 대화창 또는 기존 메시지)로 즉시 렌더링
  renderMessagesForCurrentRoom(true);
  updateSendButtonState();

  const room = getRoomById(roomId);
  if (!room || !room.userCreatedEmpty) {
    await loadChatHistoryFromServer(roomId, room ? room.sessionId : null);
  }
  if (currentRoomId !== roomId) return;

  const liveState = ensureRoomLiveState(roomId);
  if (liveState.isRunning) {
    setOrbState('thinking', liveState.feed || '생각하는 중…');
  } else if (!isVoiceRecording) {
    setOrbState('idle', '준비 완료');
  }
  if (!keepDrawerOpen) {
    closeRoomDrawer();
  }
  focusChatInput();
}

let openSwipedRoomItem = null;

function closeSwipedRoom() {
  if (openSwipedRoomItem) {
    openSwipedRoomItem.classList.remove('swiped-open');
    openSwipedRoomItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
    openSwipedRoomItem.style.transform = '';
    openSwipedRoomItem = null;
    return true;
  }
  return false;
}

function onRoomItemClick(event, roomId) {
  if (awaitingRoomLongPressRelease || Date.now() < suppressRoomClickUntil || suppressNextRoomClick) {
    suppressNextRoomClick = false;
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    return;
  }
  if (closeSwipedRoom()) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    return;
  }
  if (isRoomSelectionMode || (event && (event.metaKey || event.ctrlKey || event.shiftKey))) {
    toggleRoomSelection(roomId, event);
    return;
  }

  // 마스터 단일 창구 원칙:
  // - __core__ 만 직접 진입
  // - 전문가 에이전트 방은 프로필 설정 모달로 연결
  // - 하위 작업/채팅방 클릭 시 우측 스레드 패널로 열어 현재 맥락 유지 (직접 진입은 '원본 방 열기' 전용)
  const clickedRoom = getRoomById(roomId);
  if (roomId === CORE_ROOM_ID) {
    selectRoom(CORE_ROOM_ID);
    return;
  }
  const isExpertAgent = typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(roomId);
  if (isExpertAgent && typeof openExpertProfileModal === 'function') {
    openExpertProfileModal(event, roomId);
    return;
  }
  if (typeof openThreadPanel === 'function') {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    if (typeof closeRoomDrawer === 'function') closeRoomDrawer();
    openThreadPanel(null, roomId, (clickedRoom && clickedRoom.title) || '하위 작업');
    return;
  }

  selectRoom(roomId);
}

function openOriginalSubRoom(roomId) {
  if (!roomId) return;
  if (typeof closeThreadPanel === 'function') closeThreadPanel({ skipHistoryBack: true });
  if (typeof closeAgentConfigModal === 'function') closeAgentConfigModal({ skipHistoryBack: true });
  if (typeof closeModal === 'function') closeModal('modal-all-responses', { skipHistoryBack: true });
  if (typeof selectRoom === 'function') {
    selectRoom(roomId);
  }
}

function isMasterSubtaskRoom(r) {
  if (!r || !r.id || ORCHESTRATOR_ROOM_IDS.includes(r.id)) return false;
  return true; // 모든 대화방이 에이전트 계층 트리(일반대화/세컨브레인/봇개발/마스터/커스텀)에 일원화 렌더링됨
}

const TOPIC_COLLAPSE_STORAGE_KEY = 'oshyun_sidebar_collapsed_topics';

function _loadTopicContainerCollapsedMap() {
  try {
    const raw = localStorage.getItem(TOPIC_COLLAPSE_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
  } catch {
    return {};
  }
}

function _saveTopicContainerCollapsedMap() {
  try {
    localStorage.setItem(TOPIC_COLLAPSE_STORAGE_KEY, JSON.stringify(window._topicContainerCollapsedMap || {}));
  } catch {
    // ignore storage errors
  }
}

window._topicContainerCollapsedMap = window._topicContainerCollapsedMap || _loadTopicContainerCollapsedMap();
window._isSidebarTreeHovered = false;
window._deferredSidebarRenderTimer = null;

function scheduleSidebarRenderForContainer() {
  if (window._isSidebarTreeHovered) {
    if (window._deferredSidebarRenderTimer) clearTimeout(window._deferredSidebarRenderTimer);
    window._deferredSidebarRenderTimer = setTimeout(() => {
      window._deferredSidebarRenderTimer = null;
      if (typeof renderRoomList === 'function') renderRoomList();
    }, 1200);
    return;
  }
  if (typeof renderRoomList === 'function') renderRoomList();
}

if (typeof document !== 'undefined') {
  document.addEventListener('DOMContentLoaded', () => {
    const sb = document.querySelector('.sidebar-rooms, #room-list, .sb-scroll-area');
    if (sb) {
      sb.addEventListener('mouseenter', () => { window._isSidebarTreeHovered = true; });
      sb.addEventListener('mouseleave', () => {
        window._isSidebarTreeHovered = false;
        if (window._deferredSidebarRenderTimer) {
          clearTimeout(window._deferredSidebarRenderTimer);
          window._deferredSidebarRenderTimer = null;
          if (typeof renderRoomList === 'function') renderRoomList();
        }
      });
    }
  });
}

function toggleTopicContainerCollapsed(containerKey, defaultCollapsed = true) {
  if (!containerKey) return;
  const hasExplicit = Object.prototype.hasOwnProperty.call(window._topicContainerCollapsedMap, containerKey);
  const currentlyCollapsed = hasExplicit ? Boolean(window._topicContainerCollapsedMap[containerKey]) : Boolean(defaultCollapsed);
  window._topicContainerCollapsedMap[containerKey] = !currentlyCollapsed;
  _saveTopicContainerCollapsedMap();
  renderRoomList();
}

function renderMasterSubtaskTree(masterChildRooms) {
  const listEl = document.getElementById('sb-flat-room-list');
  if (!listEl) return;

  const agents = typeof getAllSidebarAgents === 'function' ? getAllSidebarAgents() : [];
  const agentMap = new Map(agents.map(a => [a.id, a]));
  const activeFilter = typeof getSidebarAgentFilter === 'function' ? getSidebarAgentFilter() : '__all__';

  const resolveOwnerId = (r) => (
    typeof resolveRoomOwnerAgentId === 'function'
      ? resolveRoomOwnerAgentId(r, agentMap)
      : CORE_ROOM_ID
  );

  const filteredRooms = (activeFilter === '__all__')
    ? masterChildRooms
    : masterChildRooms.filter(r => resolveOwnerId(r) === activeFilter);

  if (!filteredRooms || filteredRooms.length === 0) {
    listEl.innerHTML = `<div class="sb-empty">대화가 없습니다.</div>`;
    return;
  }

  const isRoomRunning = (r) => Boolean(r && roomLiveStates[r.id] && roomLiveStates[r.id].isRunning);
  const isRoomUnread = (r) => {
    if (!r || r.id === currentRoomId) return false;
    const hasPendingTask = Array.isArray(latestMasterTasks) && latestMasterTasks.some(t => t && t.roomId === r.id && isPendingMasterTask(t));
    return Boolean(r.unread || hasPendingTask);
  };

  const justMerged = (typeof window !== 'undefined' && window._justMergedSidebarRoom && (Date.now() - window._justMergedSidebarRoom.at) < 1500)
    ? window._justMergedSidebarRoom
    : null;

  const renderRoomItemHtml = (r, inlineTopicTitle = '') => {
    const safeId = escapeHtml(r.id);
    const isRunning = isRoomRunning(r);
    const isUnread = isRoomUnread(r);
    const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
    const cls = [
      'sb-tree-item',
      r.id === currentRoomId ? 'active' : '',
      isRunning ? 'running' : '',
      isUnread ? 'unread' : '',
    ].filter(Boolean).join(' ');
    const isMergingRoom = Boolean(justMerged && justMerged.roomId === r.id);
    const wrapCls = ['room-item-wrap', 'sb-tree-item-wrap', isMergingRoom ? 'is-merging-room' : ''].filter(Boolean).join(' ');
    const owner = agentMap.get(resolveOwnerId(r));
    const showOwnerTag = activeFilter === '__all__' && owner && owner.id !== CORE_ROOM_ID;
    const ownerLabel = showOwnerTag ? (owner.shortName || owner.name || '') : '';
    const topicBadge = inlineTopicTitle
      ? `<span class="sb-inline-topic-tag" title="${escapeHtml(inlineTopicTitle)}">${escapeHtml(inlineTopicTitle)}</span>`
      : '';
    const agentBadge = ownerLabel
      ? `<span class="sb-inline-agent-tag" style="color:${escapeHtml(owner.color || '#64748b')};">${escapeHtml(ownerLabel)}</span>`
      : '';

    return `
      <div class="${wrapCls}" data-room-id="${safeId}">
        <div class="room-swipe-actions">
          <button type="button" class="room-swipe-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="대화 삭제" aria-label="대화 삭제">
            ${ICONS.trash}
          </button>
        </div>
        <div class="${cls}" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')" title="${escapeHtml(r.title || '대화')}">
          <span class="sb-tree-title">${escapeHtml(r.title || '대화')}</span>
          ${topicBadge}
          ${agentBadge}
          ${relTime ? `<span class="sb-tree-time">${escapeHtml(relTime)}</span>` : ''}
          ${isRunning ? '<span class="run-spinner" role="status" aria-label="실행 중"></span>' : (isUnread ? '<span class="sb-tree-dot"></span>' : '')}
          <button type="button" class="sb-tree-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="삭제">✕</button>
        </div>
      </div>
    `;
  };

  // 미분류/단일건은 플랫 우선, 2건 이상 AI 주제 컨테이너는 최신 활동순 아코디언 카드로 그룹핑
  const visibleRooms = filteredRooms.slice(0, 80);
  const containerBlocks = new Map();
  const rawBlocks = [];

  for (const r of visibleRooms) {
    const cid = r && r.containerId ? String(r.containerId).trim() : '';
    const ctitle = r && r.containerTitle ? String(r.containerTitle).trim() : '';
    const ts = typeof getRoomTimestamp === 'function'
      ? getRoomTimestamp(r)
      : (typeof parseTimestampMs === 'function' ? parseTimestampMs(r.updatedAt || r.createdAt) : Number(r.updatedAt || r.createdAt || 0));
    if (cid && ctitle) {
      if (!containerBlocks.has(cid)) {
        const blk = { type: 'container', containerId: cid, containerTitle: ctitle, rooms: [], latestTs: ts };
        containerBlocks.set(cid, blk);
        rawBlocks.push(blk);
      }
      const blk = containerBlocks.get(cid);
      blk.rooms.push(r);
      if (ts > blk.latestTs) blk.latestTs = ts;
    } else {
      rawBlocks.push({ type: 'room', room: r, latestTs: ts });
    }
  }

  const multiContainers = [];
  const flatItems = [];
  for (const blk of rawBlocks) {
    if (blk.type === 'room') {
      flatItems.push({ room: blk.room, inlineTopicTitle: '' });
    } else if (blk.rooms.length === 1) {
      flatItems.push({ room: blk.rooms[0], inlineTopicTitle: blk.containerTitle });
    } else {
      multiContainers.push(blk);
    }
  }

  // 최신 활동 컨테이너가 위로 오도록 정렬
  multiContainers.sort((a, b) => b.latestTs - a.latestTs);

  const flatHtml = flatItems.map(item => renderRoomItemHtml(item.room, item.inlineTopicTitle)).join('');

  const containersHtml = multiContainers.map((blk, idx) => {
    const cKey = `flat__${activeFilter}__${blk.containerId}`;
    const legacyKeyMatch = Object.keys(window._topicContainerCollapsedMap).find(k => k.endsWith(`__${blk.containerId}`));
    const defaultCollapsed = idx >= 3; // 최신 3개 컨테이너 기본 펼침, 나머지는 기본 접힘
    let isCollapsed = defaultCollapsed;
    if (Object.prototype.hasOwnProperty.call(window._topicContainerCollapsedMap, cKey)) {
      isCollapsed = Boolean(window._topicContainerCollapsedMap[cKey]);
    } else if (legacyKeyMatch) {
      isCollapsed = Boolean(window._topicContainerCollapsedMap[legacyKeyMatch]);
    }

    const safeKey = escapeHtml(cKey);
    const safeCid = escapeHtml(blk.containerId);
    const hasRunning = blk.rooms.some(isRoomRunning);
    const unreadCount = blk.rooms.filter(isRoomUnread).length;
    const latestRelTime = formatRelativeTime(blk.latestTs);
    const isMergingCtr = Boolean(justMerged && justMerged.containerId === blk.containerId);

    return `
      <div class="sb-topic-container ${isCollapsed ? 'is-collapsed' : ''} ${hasRunning ? 'has-running' : ''} ${isMergingCtr ? 'is-merging-container' : ''}" data-container-id="${safeCid}">
        <div class="sb-topic-header" onclick="toggleTopicContainerCollapsed('${safeKey}', ${defaultCollapsed})" title="${escapeHtml(blk.containerTitle)} (${blk.rooms.length}건)" role="button" aria-expanded="${!isCollapsed}">
          <span class="sb-topic-chev">${isCollapsed ? '▸' : '▾'}</span>
          <span class="sb-topic-title">${escapeHtml(blk.containerTitle)}</span>
          ${hasRunning ? '<span class="sb-topic-running-dot" title="실행 중"></span>' : ''}
          ${unreadCount > 0 ? `<span class="sb-topic-unread-badge">${unreadCount}</span>` : ''}
          ${latestRelTime ? `<span class="sb-topic-time">${escapeHtml(latestRelTime)}</span>` : ''}
          <span class="sb-topic-count">${blk.rooms.length}</span>
        </div>
        <div class="sb-topic-items" style="${isCollapsed ? 'display:none;' : ''}">
          ${blk.rooms.map(r => renderRoomItemHtml(r, '')).join('')}
        </div>
      </div>
    `;
  }).join('');

  listEl.innerHTML = flatHtml + containersHtml;

  const runningRooms = Array.isArray(masterChildRooms) ? masterChildRooms.filter(isRoomRunning) : [];
  const totalCount = Array.isArray(masterChildRooms) ? masterChildRooms.length : 0;
  if (typeof applySidebarAuxHistoryUi === 'function') {
    applySidebarAuxHistoryUi(runningRooms.length, totalCount);
  }
  const peekEl = document.getElementById('sb-running-peek-list');
  if (peekEl) {
    const auxOpen = typeof isSidebarAuxHistoryOpen === 'function' ? isSidebarAuxHistoryOpen() : false;
    if (!auxOpen && runningRooms.length > 0) {
      peekEl.innerHTML = runningRooms.slice(0, 5).map(r => renderRoomItemHtml(r, '')).join('');
      peekEl.style.display = 'flex';
    } else {
      peekEl.innerHTML = '';
      peekEl.style.display = 'none';
    }
  }
}

function renderRoomList() {
  updateCoreAgentSlotUi();
  const uniqueRooms = getFilteredUniqueRooms();
  const activeRooms = uniqueRooms.filter(r => !r.isArchived);
  const archivedRooms = uniqueRooms.filter(r => Boolean(r.isArchived));

  const masterChildRooms = activeRooms.filter(isMasterSubtaskRoom);
  renderMasterSubtaskTree(masterChildRooms);

  const isSearching = Boolean(roomSearchQuery.trim());
  const pinnedWrapEl = document.getElementById('sb-pinned-agent-wrap');
  const profileHubEl = document.getElementById('btn-sidebar-expert-profiles');
  const auxToggleEl = document.getElementById('sb-aux-history-toggle');
  const auxBodyEl = document.getElementById('sb-aux-history-body');
  const peekEl = document.getElementById('sb-running-peek-list');
  if (pinnedWrapEl) pinnedWrapEl.style.display = isSearching ? 'none' : 'flex';
  if (profileHubEl) profileHubEl.style.display = isSearching ? 'none' : 'flex';
  if (auxToggleEl) auxToggleEl.style.display = isSearching ? 'none' : 'flex';
  if (auxBodyEl) auxBodyEl.style.display = isSearching ? 'none' : '';
  if (peekEl && isSearching) peekEl.style.display = 'none';

  const listPc = document.getElementById('room-list-pc');
  if (listPc) {
    // 검색어가 있을 때만 통합 검색 결과 리스트로 보여주고, 평소에는 세그먼트 플랫 리스트로 일원화
    if (isSearching) {
      if (activeRooms.length === 0) {
        listPc.innerHTML = `<div class="sb-empty">검색 결과가 없습니다.</div>`;
      } else {
        const html = [
          '<div class="sb-general-header">' +
            '<div class="sb-general-header-left"><span>검색 결과</span></div>' +
          '</div>'
        ];
        for (const r of activeRooms) {
          const safeId = escapeHtml(r.id);
          const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
          html.push(`
            <div class="room-item-wrap" data-room-id="${safeId}">
              <div class="room-item ${r.id === currentRoomId ? 'active' : ''}" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')">
                <div class="room-body">
                  <div class="room-row-top">
                    <span class="room-title">${escapeHtml(r.title || '대화')}</span>
                    ${relTime ? `<span class="room-time">${escapeHtml(relTime)}</span>` : ''}
                  </div>
                  ${r._searchSnippet ? `<div class="room-search-snippet">${escapeHtml(r._searchSnippet)}</div>` : ''}
                </div>
              </div>
            </div>
          `);
        }
        listPc.innerHTML = html.join('');
      }
      listPc.style.display = 'block';
    } else {
      listPc.innerHTML = '';
      listPc.style.display = 'none';
    }
  }

  // 보관된 대화 아코디언 렌더링
  const secArchived = document.getElementById('sb-archived-section');
  const listArchived = document.getElementById('sb-archived-list');
  const countArchived = document.getElementById('sb-archived-count');
  if (secArchived && listArchived && countArchived) {
    if (archivedRooms.length === 0) {
      secArchived.style.display = 'none';
    } else {
      secArchived.style.display = 'block';
      countArchived.innerText = String(archivedRooms.length);
      listArchived.innerHTML = archivedRooms.map(r => {
        const safeId = escapeHtml(r.id);
        const relTime = formatRelativeTime(r.updatedAt || r.createdAt);
        return `
          <div class="room-item-wrap" data-room-id="${safeId}">
            <div class="room-swipe-actions">
              <button type="button" class="room-swipe-del-btn" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="대화 삭제" aria-label="대화 삭제">
                ${ICONS.trash}
              </button>
            </div>
            <div class="room-item ${r.id === currentRoomId ? 'active' : ''}" style="padding:6px 10px;min-height:38px;" data-room-id="${safeId}" onclick="onRoomItemClick(event, '${safeId}')">
              <div class="room-body">
                <div class="room-row-top">
                  <span class="room-title" style="font-size:12.5px;color:var(--text);font-weight:500;">${escapeHtml(r.title || '보관된 대화')}</span>
                  ${relTime ? `<span class="room-time" style="font-size:10.5px;">${escapeHtml(relTime)}</span>` : ''}
                </div>
              </div>
              <div class="room-actions-inline" style="display:inline-flex;gap:4px;">
                <button type="button" class="room-del" onclick="event.stopPropagation();toggleArchiveRoom('${safeId}', false)" title="보관 해제" aria-label="보관 해제">
                  <svg class="i" viewBox="0 0 24 24" style="width:13px;height:13px;"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>
                </button>
                <button type="button" class="room-del" onclick="event.stopPropagation();deleteRoom(event, '${safeId}')" title="삭제" aria-label="삭제">
                  ${ICONS.trash}
                </button>
              </div>
            </div>
          </div>
        `;
      }).join('');
      if (typeof updateArchivedSectionDom === 'function') {
        updateArchivedSectionDom();
      }
    }
  }

  if (isRoomSelectionMode) updateRoomSelectionUi();
  updateTopbarTitle();
}

function bindRoomLongPressEvents() {
  const sidebarEl = document.getElementById('room-sidebar') || document.getElementById('room-list-pc');
  if (!sidebarEl || sidebarEl._gesturesBound) return;
  const lpApi = window.OshyunLongPress;
  if (!lpApi) return;
  sidebarEl._gesturesBound = true;
  let startX = 0;
  let startY = 0;
  let targetItem = null;
  let isSwiping = false;
  let swipeDirectionDecided = false;
  let isDraggingMouse = false;

  const resetSwipeState = () => {
    if (targetItem) {
      targetItem.classList.remove('pressing', 'swiping');
      if (!targetItem.classList.contains('swiped-open')) {
        targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
      }
      targetItem.style.transform = '';
    }
    targetItem = null;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = false;
  };

  const ABORT_CANCEL_REASONS = new Set(['scroll', 'multitouch', 'blur', 'visibility', 'pagehide', 'pointercancel', 'touchcancel']);
  const pressCtrl = lpApi.createController({
    holdMs: lpApi.DEFAULTS.LONG_PRESS_MS,
    visualDelayMs: lpApi.DEFAULTS.VISUAL_DELAY_MS,
    moveTolerance: lpApi.DEFAULTS.MOVE_TOLERANCE_PX,
    haptic: true,
    hapticMs: 12,
    clearSelection: true,
    onVisualStart: (ctx) => {
      if (ctx && ctx.target && !isSwiping) ctx.target.classList.add('pressing');
    },
    onVisualEnd: (ctx) => {
      if (ctx && ctx.target && !isSwiping) ctx.target.classList.remove('pressing');
    },
    onLongPress: (ctx) => {
      const roomId = ctx && ctx.data && ctx.data.roomId;
      if (!roomId || isSwiping) return;
      awaitingRoomLongPressRelease = true;
      lastRoomLongPressTime = Date.now();
      suppressRoomClickUntil = Date.now() + 2000;
      suppressNextRoomClick = true;
      enterRoomSelectionMode(roomId);
      targetItem = null;
    },
    onCancel: (_ctx, reason) => {
      if (ABORT_CANCEL_REASONS.has(reason) && !isSwiping) resetSwipeState();
    },
  });

  const clearTimers = () => {
    pressCtrl.cancel('manual');
    if (targetItem && !isSwiping) {
      targetItem.classList.remove('pressing');
    }
  };

  const resetClickSuppression = () => {
    awaitingRoomLongPressRelease = false;
    suppressRoomClickUntil = 0;
    suppressNextRoomClick = false;
    pressCtrl.resetSuppression();
  };

  const finishLongPressRelease = () => {
    pressCtrl.finish();
    if (awaitingRoomLongPressRelease) {
      awaitingRoomLongPressRelease = false;
      suppressRoomClickUntil = Date.now() + 600;
    }
  };

  const isIgnoredRoomTarget = (target) => (
    !target || !target.closest ||
    Boolean(target.closest('.room-actions-inline, .room-check, .room-swipe-del-btn, .sb-tree-del-btn'))
  );

  const startGesture = (itemEl, clientX, clientY, isMouse = false) => {
    clearTimers();
    const roomId = itemEl.getAttribute('data-room-id');
    if (!roomId) return;

    // 다른 아이템이 열려있다면 닫기
    if (openSwipedRoomItem && openSwipedRoomItem !== itemEl) {
      closeSwipedRoom();
      suppressNextRoomClick = true;
      setTimeout(() => { suppressNextRoomClick = false; }, 250);
    }

    targetItem = itemEl;
    startX = clientX;
    startY = clientY;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = isMouse;

    if (!isRoomSelectionMode) {
      pressCtrl.start({
        clientX,
        clientY,
        fromMouse: isMouse,
        target: itemEl,
        data: { roomId },
      });
    }
  };

  const moveGesture = (clientX, clientY) => {
    if (!targetItem) return;
    const dx = clientX - startX;
    const dy = clientY - startY;

    if (isRoomSelectionMode) {
      pressCtrl.move(clientX, clientY);
      return;
    }

    const tol = lpApi.DEFAULTS.MOVE_TOLERANCE_PX;
    if (!swipeDirectionDecided) {
      if (Math.abs(dy) >= tol && Math.abs(dy) >= Math.abs(dx)) {
        swipeDirectionDecided = true;
        clearTimers();
        resetSwipeState();
        return;
      }
      if (Math.abs(dx) >= tol && Math.abs(dx) > Math.abs(dy)) {
        swipeDirectionDecided = true;
        isSwiping = true;
        clearTimers();
        targetItem.classList.remove('pressing');
        targetItem.classList.add('swiping');
        targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
      } else {
        pressCtrl.move(clientX, clientY);
      }
    }

    if (isSwiping && targetItem) {
      const isAlreadyOpen = targetItem.classList.contains('swiped-open');
      let currentOffset = isAlreadyOpen ? -72 + dx : dx;
      if (currentOffset > 0) currentOffset = Math.min(10, currentOffset * 0.2);
      if (currentOffset < -72) currentOffset = -72 + (currentOffset + 72) * 0.25;
      targetItem.style.transform = `translateX(${currentOffset}px)`;
    }
  };

  const endGesture = (clientX) => {
    pressCtrl.cancel('end');
    if (targetItem) {
      targetItem.classList.remove('pressing');
      if (isSwiping) {
        targetItem.classList.remove('swiping');
        const dx = clientX - startX;
        const isAlreadyOpen = targetItem.classList.contains('swiped-open');

        if (isAlreadyOpen) {
          if (dx > 20) {
            targetItem.classList.remove('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
            targetItem.style.transform = '';
            if (openSwipedRoomItem === targetItem) openSwipedRoomItem = null;
          } else {
            targetItem.classList.add('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
            targetItem.style.transform = '';
            openSwipedRoomItem = targetItem;
          }
        } else {
          if (dx < -32) {
            targetItem.classList.add('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.add('swipe-active');
            targetItem.style.transform = '';
            openSwipedRoomItem = targetItem;
          } else {
            targetItem.classList.remove('swiped-open');
            targetItem.closest('.room-item-wrap')?.classList.remove('swipe-active');
            targetItem.style.transform = '';
          }
        }
        suppressNextRoomClick = true;
        suppressRoomClickUntil = Date.now() + 350;
        setTimeout(() => { suppressNextRoomClick = false; }, 350);
      }
    }
    finishLongPressRelease();
    targetItem = null;
    isSwiping = false;
    swipeDirectionDecided = false;
    isDraggingMouse = false;
  };

  const abortGesture = () => {
    clearTimers();
    resetSwipeState();
    finishLongPressRelease();
  };

  sidebarEl.addEventListener('touchstart', (e) => {
    pressCtrl.markTouch();
    if (!e.touches || e.touches.length !== 1) {
      abortGesture();
      return;
    }
    resetClickSuppression();
    if (isIgnoredRoomTarget(e.target)) return;
    const item = e.target.closest('.room-item, .sb-tree-item');
    if (!item) return;

    if (isEditableElement(document.activeElement)) {
      try { document.activeElement.blur(); } catch (_) {}
    }
    startGesture(item, e.touches[0].clientX, e.touches[0].clientY, false);
  }, { passive: true });

  sidebarEl.addEventListener('touchmove', (e) => {
    if (!e.touches || e.touches.length !== 1) {
      abortGesture();
      return;
    }
    moveGesture(e.touches[0].clientX, e.touches[0].clientY);
  }, { passive: true });

  sidebarEl.addEventListener('touchend', (e) => {
    pressCtrl.markTouch();
    const clientX = (e.changedTouches && e.changedTouches[0]) ? e.changedTouches[0].clientX : startX;
    endGesture(clientX);
  }, { passive: true });

  sidebarEl.addEventListener('touchcancel', () => {
    pressCtrl.markTouch();
    abortGesture();
  }, { passive: true });

  sidebarEl.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || pressCtrl.isRecentTouch()) return;
    resetClickSuppression();
    if (isIgnoredRoomTarget(e.target)) return;
    const item = e.target.closest('.room-item, .sb-tree-item');
    if (!item) return;
    startGesture(item, e.clientX, e.clientY, true);
  });

  window.addEventListener('mousemove', (e) => {
    if (!isDraggingMouse) return;
    moveGesture(e.clientX, e.clientY);
  });

  window.addEventListener('mouseup', (e) => {
    if (!isDraggingMouse) return;
    endGesture(e.clientX);
  });

  sidebarEl.addEventListener('scroll', () => {
    if (pressCtrl.isPending() || (targetItem && !isSwiping)) {
      abortGesture();
    }
  }, { passive: true, capture: true });

  sidebarEl.addEventListener('contextmenu', (e) => {
    const item = e.target.closest('.room-item, .sb-tree-item');
    if (!item) return;
    e.preventDefault();
    clearTimers();
    if (
      awaitingRoomLongPressRelease ||
      Date.now() < suppressRoomClickUntil ||
      pressCtrl.shouldSuppressContextMenu() ||
      (Date.now() - lastRoomLongPressTime < 1200) ||
      pressCtrl.isRecentTouch(1000)
    ) {
      return;
    }
    const roomId = item.getAttribute('data-room-id');
    if (!roomId) return;
    if (!isRoomSelectionMode) enterRoomSelectionMode(roomId);
    else toggleRoomSelection(roomId);
  });

  if (!window._roomSwipeDocListenerBound) {
    window._roomSwipeDocListenerBound = true;
    document.addEventListener('click', (e) => {
      if (openSwipedRoomItem && !e.target.closest('.room-item-wrap')) {
        closeSwipedRoom();
      }
    }, true);
  }
}

