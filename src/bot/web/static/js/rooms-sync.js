// ─── 대화방 스토리지 & 서버 동기화 (SQLite chat.db 단일 SSOT) ───
let isInitialRoomsLoading = true;

function getRoomTimestamp(r) {
  if (!r) return 0;
  const ts = r.updatedAt || r.createdAt || 0;
  if (typeof ts === 'number') return ts < 1e11 ? ts * 1000 : ts;
  const parsed = parseFloat(ts);
  if (!isNaN(parsed)) return parsed < 1e11 ? parsed * 1000 : parsed;
  const dt = Date.parse(ts);
  return isNaN(dt) ? 0 : dt;
}

function ensureCoreRoom() {
  const ensureAgent = (id, title, desc, workdir, extra = {}) => {
    let room = chatRooms.find(r => r && r.id === id);
    if (!room) {
      room = {
        id,
        title,
        preview: desc,
        messageCount: 0,
        messages: [],
        isNewSession: true,
        sessionId: null,
        workdir: workdir || (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) || '',
        model: extra.model || null,
        effort: extra.effort || null,
        parentAgentId: extra.parentAgentId || null,
        updatedAt: 0,
        lastMessageAt: null
      };
      chatRooms.push(room);
    } else {
      room.title = title;
      if (desc) room.preview = room.preview || desc;
      if (workdir) {
        room.workdir = workdir;
      } else if (!room.workdir && serverStatus) {
        room.workdir = serverStatus.vaultDir || serverStatus.workdir || '';
      }
      if (extra.model && !room.model) room.model = extra.model;
      if (extra.effort && !room.effort) room.effort = extra.effort;
    }
    return room;
  };

  const defaultVaultDir = (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) || '';
  const defaultCodeDir = (serverStatus && (serverStatus.codeDir || serverStatus.codedir || serverStatus.vaultDir)) || '';

  const coreCfg = getAgentConfigById(CORE_ROOM_ID);
  const generalCfg = getAgentConfigById(EXPERT_GENERAL_ROOM_ID);
  const vaultCfg = getAgentConfigById(EXPERT_VAULT_ROOM_ID);
  const codingCfg = getAgentConfigById(EXPERT_CODING_ROOM_ID);

  const coreRoom = ensureAgent(
    CORE_ROOM_ID,
    (coreCfg && coreCfg.name) || CORE_ROOM_TITLE,
    (coreCfg && coreCfg.roleDescription) || '전체 AGY 세션 열람 · 지시 · 스폰',
    (coreCfg && coreCfg.workdir) || defaultVaultDir,
    coreCfg || {}
  );
  ensureAgent(
    EXPERT_GENERAL_ROOM_ID,
    (generalCfg && generalCfg.name) || EXPERT_GENERAL_TITLE,
    (generalCfg && generalCfg.roleDescription) || '사전 제약 없이 자유롭게 대화하는 순수 범용 비서',
    (generalCfg && generalCfg.workdir) || defaultVaultDir,
    generalCfg || {}
  );
  ensureAgent(
    EXPERT_VAULT_ROOM_ID,
    (vaultCfg && vaultCfg.name) || EXPERT_VAULT_TITLE,
    (vaultCfg && vaultCfg.roleDescription) || '옵시디언 볼트 지식 · 개인 기록 전담',
    (vaultCfg && vaultCfg.workdir) || defaultVaultDir,
    vaultCfg || {}
  );
  ensureAgent(
    EXPERT_CODING_ROOM_ID,
    (codingCfg && codingCfg.name) || EXPERT_CODING_TITLE,
    (codingCfg && codingCfg.roleDescription) || 'oshyun-bot 개발 · 테스트 전담',
    (codingCfg && codingCfg.workdir) || defaultCodeDir,
    codingCfg || {}
  );

  if (Array.isArray(agentConfigs)) {
    for (const cfg of agentConfigs) {
      if (!cfg || !cfg.id) continue;
      if (!ORCHESTRATOR_ROOM_IDS.includes(cfg.id)) {
        ORCHESTRATOR_ROOM_IDS.push(cfg.id);
      }
      if ([CORE_ROOM_ID, EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID, EXPERT_CODING_ROOM_ID].includes(cfg.id)) continue;
      ensureAgent(
        cfg.id,
        cfg.name || cfg.id,
        cfg.roleDescription || '사용자 정의 전문 에이전트',
        cfg.workdir || defaultVaultDir,
        cfg
      );
    }
  }
  return coreRoom;
}

function _resolveAgentSlotLastMessageTs(roomId) {
  const room = chatRooms.find(r => r && r.id === roomId);
  if (!room) return null;
  if (room.lastMessageAt) return room.lastMessageAt;
  if (Array.isArray(room.messages) && room.messages.length > 0) {
    const lastMsg = room.messages[room.messages.length - 1];
    if (lastMsg && lastMsg.createdAt) return lastMsg.createdAt;
  }
  if (room.messageCount > 0 && room.updatedAt) return room.updatedAt;
  return null;
}

function _formatAgentSlotSubMeta(roomId, isRunning) {
  const ts = _resolveAgentSlotLastMessageTs(roomId);
  const relTime = ts ? formatRelativeTime(ts) : '';
  const fullTime = (ts && typeof formatMessageFullDateTime === 'function') ? formatMessageFullDateTime(ts) : '';
  const title = fullTime ? `마지막 메시지: ${fullTime}` : '';
  if (isRunning) {
    return { text: '작업 중', title };
  }
  return { text: relTime || '대기', title };
}

const AGENT_NODE_COLLAPSE_STORAGE_KEY = 'oshyun_sidebar_collapsed_agents';

const SIDEBAR_AGENT_FILTER_STORAGE_KEY = 'oshyun_sidebar_agent_filter';

function getSidebarAgentFilter() {
  if (window._sidebarAgentFilter) return window._sidebarAgentFilter;
  try {
    const saved = localStorage.getItem(SIDEBAR_AGENT_FILTER_STORAGE_KEY);
    window._sidebarAgentFilter = saved || '__all__';
  } catch {
    window._sidebarAgentFilter = '__all__';
  }
  return window._sidebarAgentFilter;
}

const SIDEBAR_AUX_HISTORY_OPEN_KEY = 'oshyun_sidebar_aux_history_open';

function isSidebarAuxHistoryOpen() {
  try {
    return localStorage.getItem(SIDEBAR_AUX_HISTORY_OPEN_KEY) === 'true';
  } catch {
    return false;
  }
}

function applySidebarAuxHistoryUi(runningCount = 0, totalCount = 0) {
  const isOpen = isSidebarAuxHistoryOpen();
  const bodyEl = document.getElementById('sb-aux-history-body');
  const toggleEl = document.getElementById('sb-aux-history-toggle');
  const chevEl = document.getElementById('sb-aux-history-chev');
  const countEl = document.getElementById('sb-aux-history-count');
  if (bodyEl) bodyEl.classList.toggle('is-collapsed', !isOpen);
  if (toggleEl) {
    toggleEl.classList.toggle('is-collapsed', !isOpen);
    toggleEl.setAttribute('aria-expanded', String(isOpen));
  }
  if (chevEl) chevEl.textContent = isOpen ? '▾' : '▸';
  if (countEl) {
    if (runningCount > 0) {
      countEl.textContent = `${runningCount} 실행 중`;
      countEl.classList.add('has-running');
    } else {
      countEl.textContent = `${totalCount}건`;
      countEl.classList.remove('has-running');
    }
  }
}

function toggleSidebarAuxHistory(event, forceState = null) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const next = (forceState !== null) ? Boolean(forceState) : !isSidebarAuxHistoryOpen();
  try {
    localStorage.setItem(SIDEBAR_AUX_HISTORY_OPEN_KEY, String(next));
  } catch {
    // ignore storage errors
  }
  applySidebarAuxHistoryUi();
  if (typeof renderRoomList === 'function') {
    renderRoomList();
  }
}

function openExpertProfileModal(event, agentId) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  if (event && typeof event.preventDefault === 'function') event.preventDefault();
  if (typeof closeRoomDrawer === 'function') closeRoomDrawer({ skipHistoryBack: true });
  if (typeof openAgentConfigModal === 'function') {
    openAgentConfigModal(agentId);
  }
}

function openExpertProfilesHub() {
  if (typeof closeRoomDrawer === 'function') closeRoomDrawer({ skipHistoryBack: true });
  if (typeof switchView === 'function') switchView('settings');
  if (typeof switchSettingsTab === 'function') switchSettingsTab('agent');
  if (typeof renderExpertProfilesInSettings === 'function') renderExpertProfilesInSettings();
  setTimeout(() => {
    const el = document.getElementById('settings-group-expert-profiles');
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, 60);
}

function setSidebarAgentFilter(agentId) {
  const next = agentId || '__all__';
  window._sidebarAgentFilter = next;
  try {
    localStorage.setItem(SIDEBAR_AGENT_FILTER_STORAGE_KEY, next);
  } catch {
    // ignore storage errors
  }
  if (typeof renderRoomList === 'function') {
    renderRoomList();
  } else {
    updateCoreAgentSlotUi();
  }
}

function getAllSidebarAgents() {
  const defaults = [
    { id: CORE_ROOM_ID, name: '마스터 오케스트레이터', shortName: '마스터', roleDescription: '모든 하위 에이전트 및 채팅방을 총괄 조율하는 마스터 에이전트', color: '#10b981', builtin: true },
    { id: EXPERT_GENERAL_ROOM_ID, name: '일반 대화', shortName: '일반 대화', roleDescription: '사전 제약 없이 자유롭게 대화하는 순수 범용 비서', color: '#64748b', parentAgentId: CORE_ROOM_ID, builtin: true },
    { id: EXPERT_VAULT_ROOM_ID, name: '세컨브레인', shortName: '세컨브레인', roleDescription: 'Obsidian 볼트 지식·5대 도메인 동기화 전문 에이전트', color: '#d97706', parentAgentId: CORE_ROOM_ID, builtin: true },
    { id: EXPERT_CODING_ROOM_ID, name: '봇개발', shortName: '봇개발', roleDescription: 'oshyun-bot 소스코드 개발·테스트·토큰버닝 전문 에이전트', color: '#3b82f6', parentAgentId: CORE_ROOM_ID, builtin: true },
  ];
  const configured = Array.isArray(agentConfigs) ? agentConfigs.filter(a => a && a.id) : [];
  const byId = new Map();
  for (const d of defaults) byId.set(d.id, d);
  for (const c of configured) {
    const prev = byId.get(c.id) || {};
    byId.set(c.id, { ...prev, ...c, shortName: c.name || prev.shortName || c.id });
  }
  return Array.from(byId.values());
}

function resolveRoomOwnerAgentId(r, agentIdSet) {
  if (!r) return EXPERT_GENERAL_ROOM_ID;
  const p = String(r.parentAgentId || '').trim();
  if (p && agentIdSet && agentIdSet.has(p)) return p;
  if (r.isOrchestratorChild) return CORE_ROOM_ID;
  return EXPERT_GENERAL_ROOM_ID;
}

function getAgentSlotIconHtml(agentId) {
  if (agentId === CORE_ROOM_ID) {
    return `<svg class="i" viewBox="0 0 16 16" stroke-width="1.5"><circle cx="8" cy="2" r="0.8"/><line x1="8" y1="2.9" x2="8" y2="5"/><rect x="2.5" y="5" width="11" height="8.5" rx="1.5"/><circle cx="6" cy="9" r="0.8"/><circle cx="10" cy="9" r="0.8"/><line x1="5.5" y1="13.5" x2="5.5" y2="15"/><line x1="10.5" y1="13.5" x2="10.5" y2="15"/></svg>`;
  }
  if (agentId === EXPERT_GENERAL_ROOM_ID) {
    return `<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>`;
  }
  if (agentId === EXPERT_VAULT_ROOM_ID) {
    return `<svg class="i" viewBox="0 0 24 24"><path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 4.44-2.04"/><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-4.44-2.04"/></svg>`;
  }
  if (agentId === EXPERT_CODING_ROOM_ID) {
    return `<svg class="i" viewBox="0 0 24 24"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`;
  }
  return typeof getAgentMonolineIconSvg === 'function'
    ? getAgentMonolineIconSvg(agentId)
    : `<svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/></svg>`;
}

function updateCoreAgentSlotUi() {
  ensureCoreRoom();
  const agents = getAllSidebarAgents();
  let activeFilter = getSidebarAgentFilter();
  if (activeFilter !== '__all__' && !agents.some(a => a.id === activeFilter)) {
    activeFilter = '__all__';
    window._sidebarAgentFilter = '__all__';
  }
  const pinnedAgentId = activeFilter === '__all__' ? CORE_ROOM_ID : activeFilter;
  const pinnedAgent = agents.find(a => a.id === pinnedAgentId) || agents[0];

  const pinnedWrap = document.getElementById('sb-pinned-agent-wrap');
  if (pinnedWrap && pinnedAgent) {
    const safeId = escapeHtml(pinnedAgent.id);
    const live = roomLiveStates[pinnedAgent.id];
    const isRunning = Boolean(live && live.isRunning);
    const isCore = pinnedAgent.id === CORE_ROOM_ID;
    const isActive = (currentRoomId === pinnedAgent.id && currentView === 'chat');
    if (isCore) {
      const meta = _formatAgentSlotSubMeta(pinnedAgent.id, isRunning);
      pinnedWrap.innerHTML = `
        <div class="core-agent-slot master-root-slot ${isActive ? 'active' : ''} ${isRunning ? 'running' : ''}" id="core-agent-slot" onclick="selectRoom('${safeId}')" title="${escapeHtml(pinnedAgent.roleDescription || pinnedAgent.name)}">
          <div class="core-agent-icon" id="core-agent-icon">
            ${getAgentSlotIconHtml(pinnedAgent.id)}
          </div>
          <div class="core-agent-body">
            <div class="core-agent-top">
              <span class="core-agent-title" id="core-agent-title">${escapeHtml(pinnedAgent.name || pinnedAgent.id)}</span>
            </div>
            <div class="core-agent-sub" id="core-agent-sub"${meta.title ? ` title="${escapeHtml(meta.title)}"` : ''}>${escapeHtml(meta.text)}</div>
          </div>
        </div>
        <button type="button" class="core-agent-reset-btn" id="btn-core-agent-reset" onclick="resetCoreOrchestratorRoom(event, '${safeId}')" title="${escapeHtml(pinnedAgent.name || pinnedAgent.id)} 대화 및 세션 초기화">
          <svg class="i" viewBox="0 0 24 24"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
        </button>
      `;
    } else {
      const subText = isRunning ? '작업 중' : '전문가 프로필 · 지침/메모리/정기작업';
      const colorStyle = `background:${escapeHtml(pinnedAgent.color || '#10b981')}26;color:${escapeHtml(pinnedAgent.color || '#10b981')};border-color:transparent;`;
      pinnedWrap.innerHTML = `
        <div class="core-agent-slot master-root-slot expert-profile-slot ${isActive ? 'active' : ''} ${isRunning ? 'running' : ''}" id="core-agent-slot" onclick="openExpertProfileModal(event, '${safeId}')" title="${escapeHtml(pinnedAgent.name || pinnedAgent.id)} 전문가 설정 프로필 열기">
          <div class="core-agent-icon" id="core-agent-icon" style="${colorStyle}">
            ${getAgentSlotIconHtml(pinnedAgent.id)}
          </div>
          <div class="core-agent-body">
            <div class="core-agent-top">
              <span class="core-agent-title" id="core-agent-title">${escapeHtml(pinnedAgent.name || pinnedAgent.id)}</span>
            </div>
            <div class="core-agent-sub" id="core-agent-sub">${escapeHtml(subText)}</div>
          </div>
        </div>
        <div class="expert-profile-quick-actions">
          <button type="button" class="expert-profile-action-btn" onclick="openExpertProfileModal(event, '${safeId}')" title="지침 · 설정">
            <svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.77 1.02 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
          </button>
          <button type="button" class="expert-profile-action-btn" onclick="openExpertMemoryFromProfile(event, '${safeId}')" title="메모리">
            <svg class="i" viewBox="0 0 24 24"><polygon points="12 2 2 6 12 10 22 6 12 2"/><polyline points="2 10 12 14 22 10"/><polyline points="2 14 12 18 22 14"/></svg>
          </button>
          <button type="button" class="expert-profile-action-btn" onclick="openAutomationForAgent('${safeId}', event)" title="정기작업">
            <svg class="i" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 15"/></svg>
          </button>
        </div>
      `;
    }
  }

  const chipBar = document.getElementById('sb-agent-chip-bar');
  if (chipBar) {
    const allRooms = Array.isArray(chatRooms) ? chatRooms.filter(r => r && !r.isArchived) : [];
    const agentIdSet = new Set(agents.map(a => a.id));

    const statsByAgent = new Map();
    for (const a of agents) {
      statsByAgent.set(a.id, { running: Boolean(roomLiveStates[a.id] && roomLiveStates[a.id].isRunning), unread: 0 });
    }
    let totalRunning = 0;
    let totalUnread = 0;
    for (const a of agents) {
      if (roomLiveStates[a.id] && roomLiveStates[a.id].isRunning) totalRunning += 1;
    }
    for (const r of allRooms) {
      if (!r || agentIdSet.has(r.id)) continue;
      const owner = resolveRoomOwnerAgentId(r, agentIdSet);
      const st = statsByAgent.get(owner);
      const rRunning = Boolean(roomLiveStates[r.id] && roomLiveStates[r.id].isRunning);
      const rUnread = (r.id !== currentRoomId) && Boolean(r.unread);
      if (rRunning) {
        totalRunning += 1;
        if (st) st.running = true;
      }
      if (rUnread) {
        totalUnread += 1;
        if (st) st.unread += 1;
      }
    }

    const chipItems = [
      { id: '__all__', label: '전체', running: totalRunning > 0, unread: totalUnread },
      ...agents.map(a => {
        const st = statsByAgent.get(a.id) || { running: false, unread: 0 };
        return { id: a.id, label: a.shortName || a.name || a.id, running: st.running, unread: st.unread };
      }),
    ];

    chipBar.innerHTML = chipItems.map(item => {
      const safeId = escapeHtml(item.id);
      const isSelected = activeFilter === item.id;
      return `
        <button type="button" role="tab" aria-selected="${isSelected}" class="sb-agent-chip ${isSelected ? 'active' : ''} ${item.running ? 'has-running' : ''}" data-agent-filter="${safeId}" onclick="setSidebarAgentFilter('${safeId}')">
          ${item.running ? '<span class="sb-chip-running-dot" aria-label="실행 중"></span>' : ''}
          <span class="sb-chip-label">${escapeHtml(item.label)}</span>
          ${item.unread > 0 ? `<span class="sb-chip-unread">${item.unread > 99 ? '99+' : item.unread}</span>` : ''}
        </button>
      `;
    }).join('');
  }
}

function getOrchestratorRoom(roomId) {
  ensureCoreRoom();
  const rid = roomId || CORE_ROOM_ID;
  return chatRooms.find(r => r && r.id === rid) || ensureCoreRoom();
}

function applyOrchestratorSessionResetLocal(targetRoomId, data = {}) {
  const rid = targetRoomId || CORE_ROOM_ID;
  const room = getOrchestratorRoom(rid);
  const cfg = getAgentConfigById(rid);
  if (room) {
    room.messages = [];
    room.messageCount = 0;
    if (cfg && cfg.roleDescription) {
      room.preview = cfg.roleDescription;
    } else if (rid === EXPERT_GENERAL_ROOM_ID) {
      room.preview = '사전 제약 없이 자유롭게 대화하는 순수 범용 비서';
    } else if (rid === EXPERT_VAULT_ROOM_ID) {
      room.preview = '옵시디언 볼트 지식 · 개인 기록 전담';
    } else if (rid === EXPERT_CODING_ROOM_ID) {
      room.preview = 'oshyun-bot 개발 · 테스트 전담';
    } else {
      room.preview = '전체 AGY 세션 열람 · 지시 · 스폰';
    }
    room.sessionId = null;
    room.isNewSession = true;
    room.lastMessageAt = null;
    room.updatedAt = 0;
  }
  delete roomLiveStates[rid];
  if (rid === CORE_ROOM_ID && data && data.memory) {
    latestMasterMemory = data.memory;
    if (latestMasterGraph) latestMasterGraph.memory = data.memory;
    renderMsbMemory(data.memory);
  }
  saveChatRoomsToStorage();
  renderRoomList();
  if (currentRoomId === rid) {
    if (typeof clearReplyContext === 'function') clearReplyContext();
    renderMessagesForCurrentRoom(true);
    updateSessionBar();
  }
  updateCoreAgentSlotUi();
}

async function resetCoreOrchestratorRoom(event, targetRoomId = CORE_ROOM_ID) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const targetId = targetRoomId || CORE_ROOM_ID;
  const isGeneral = targetId === EXPERT_GENERAL_ROOM_ID;
  const isVault = targetId === EXPERT_VAULT_ROOM_ID;
  const isCoding = targetId === EXPERT_CODING_ROOM_ID;
  const cfg = getAgentConfigById(targetId);
  let agentScope = 'master';
  if (isGeneral) agentScope = 'general';
  else if (isVault) agentScope = 'vault';
  else if (isCoding) agentScope = 'coding';
  else if (targetId !== CORE_ROOM_ID) agentScope = targetId;
  const agentLabel = (cfg && cfg.name) || (isGeneral ? '일반 대화' : (isVault ? '세컨브레인' : (isCoding ? '봇개발' : '마스터')));

  const doReset = async (clearDoneTasks = false) => {
    applyOrchestratorSessionResetLocal(targetId, {});
    try {
      const res = await fetch('/api/orchestrator/reset', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          roomId: targetId,
          agentId: agentScope,
          memoryMode: 'keep',
          clearDoneTasks: Boolean(clearDoneTasks),
        })
      });
      const data = await res.json();
      if (data && data.ok) {
        applyOrchestratorSessionResetLocal(targetId, data);
        if (targetId === CORE_ROOM_ID) {
          await loadMasterGraphFromServer();
          await loadMasterTasksFromServer();
        }
        showToast(`${agentLabel} 에이전트 대화가 초기화되었고 4계층 메모리는 그대로 유지되었습니다.`);
      } else {
        showToast(`${agentLabel} 초기화 실패: ` + ((data && data.error) || '알 수 없는 오류'));
      }
    } catch (err) {
      showToast(`${agentLabel} 초기화 요청 실패: ` + err.message);
    }
  };

  const extraHtml = (targetId === CORE_ROOM_ID) ? `
    <div style="display:flex;flex-direction:column;gap:8px;padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--bg-card);font-size:12.5px;color:var(--text-1);">
      <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
        <input type="checkbox" id="chk-reset-clear-tasks">
        <span>완료/실패/종결된 위임 작업 원장도 함께 정리</span>
      </label>
    </div>
  ` : '';
  openConfirmModal(
    `${agentLabel} 에이전트 초기화`,
    `${agentLabel} 에이전트(${targetId})의 대화 내역과 세션을 초기화하시겠습니까? (4계층 메모리는 유지됩니다)`,
    '초기화',
    () => {
      const clearTasksEl = document.getElementById('chk-reset-clear-tasks');
      doReset(Boolean(clearTasksEl && clearTasksEl.checked));
    },
    extraHtml
  );
}

function sortChatRooms() {
  chatRooms.sort((a, b) => {
    const pinA = a && a.pinned ? 1 : 0;
    const pinB = b && b.pinned ? 1 : 0;
    if (pinA !== pinB) return pinB - pinA;
    return getRoomTimestamp(b) - getRoomTimestamp(a);
  });
}

function deduplicateMessagesList(msgs) {
  if (!Array.isArray(msgs) || msgs.length <= 1) return Array.isArray(msgs) ? msgs : [];
  const out = [];
  const seenIds = new Map();
  const seenClientIds = new Map();
  for (const m of msgs) {
    if (!m || typeof m !== 'object') continue;
    const hasId = (m.id !== undefined && m.id !== null && m.id !== '');
    if (hasId) {
      if (seenIds.has(m.id)) {
        const idx = seenIds.get(m.id);
        if (idx >= 0 && idx < out.length && out[idx]) {
          out[idx] = { ...out[idx], ...m };
        }
        continue;
      }
      seenIds.set(m.id, out.length);
    }
    if (m.clientMsgId) {
      if (seenClientIds.has(m.clientMsgId)) {
        const existingIdx = seenClientIds.get(m.clientMsgId);
        if (existingIdx >= 0 && existingIdx < out.length && out[existingIdx]) {
          const prev = out[existingIdx];
          const preferNewText = String(m.text || '').trim().length >= String(prev.text || '').trim().length;
          out[existingIdx] = {
            ...prev,
            ...m,
            text: preferNewText ? m.text : prev.text,
          };
        }
        continue;
      }
      seenClientIds.set(m.clientMsgId, out.length);
    }
    if (m.queued) {
      out.push(m);
      continue;
    }
    const role = m.sender || m.role || 'assistant';
    const text = String(m.text || '').trim();
    const prev = out[out.length - 1];
    if (prev && !prev.queued) {
      const prevRole = prev.sender || prev.role || 'assistant';
      const prevText = String(prev.text || '').trim();
      const prevHasId = (prev.id !== undefined && prev.id !== null && prev.id !== '');
      if (prevRole === role && prevText === text && (!prevHasId || !hasId || prev.id === m.id)) {
        if (!prevHasId && hasId) {
          out[out.length - 1] = { ...prev, ...m };
          seenIds.set(m.id, out.length - 1);
        }
        continue;
      }
      const isSlotMsg = (msg) => Boolean(
        msg && (
          msg.channel === 'thread_bypass' ||
          msg.isSlotPlaceholder ||
          (Array.isArray(msg.steps) && msg.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
        )
      );
      // 이전 메시지가 빈 텍스트 플레이스홀더 어시스턴트이고 현재 메시지가 내용 있는 어시스턴트이면 대체 (단, 독립된 하위 작업 슬롯은 제외)
      if (!isSlotMsg(prev) && !isSlotMsg(m) && prevRole === 'assistant' && role === 'assistant' && !prevText && text) {
        out[out.length - 1] = m;
        if (hasId) seenIds.set(m.id, out.length - 1);
        continue;
      }
      // 이전 메시지가 내용 있는 어시스턴트인데 현재 메시지가 빈 텍스트 플레이스홀더이면 무시 (단, 독립된 하위 작업 슬롯은 제외)
      if (!isSlotMsg(prev) && !isSlotMsg(m) && prevRole === 'assistant' && role === 'assistant' && prevText && !text) {
        continue;
      }
    }
    out.push(m);
  }
  return out;
}

function saveChatRoomsToStorage(_skipBackup = false) {
  try {
    sortChatRooms();
    localStorage.removeItem(STORAGE_KEY_ROOMS);
    localStorage.removeItem(STORAGE_KEY_DELETED_ROOMS);
    if (currentRoomId) {
      localStorage.setItem(STORAGE_KEY_CURRENT_ROOM, currentRoomId);
    }
  } catch (_) {}
}

function loadChatRoomsFromStorage() {
  try {
    localStorage.removeItem(STORAGE_KEY_ROOMS);
    localStorage.removeItem(STORAGE_KEY_DELETED_ROOMS);
  } catch (_) {}
  currentRoomId = CORE_ROOM_ID;
  chatRooms = [];
  return false;
}

let _roomsFetchSeq = 0;

async function loadChatRoomsFromServer(autoSelectFirst = false, _forceServerSync = false) {
  const reqSeq = ++_roomsFetchSeq;
  const reqStartedAt = Date.now();
  try {
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn('/api/chat/rooms', {}, 2500);
    const data = await res.json();
    if (_roomsFetchSeq !== reqSeq) return;
    if (data.ok && Array.isArray(data.rooms)) {
      // 1. 사용자가 직접 '새 대화' 버튼을 눌러 생성한 임시 빈 방, 현재 활성 미전송 방 및 마스터가 생성한 신규 방 보존
      const freshUnsentRooms = chatRooms.filter(
        r => r && !ORCHESTRATOR_ROOM_IDS.includes(r.id) && (
          ((r.userCreatedEmpty === true || r.id === currentRoomId) && (r.isNewSession === true || !r.sessionId) && (!r.messages || r.messages.length === 0)) ||
          (r.byOrchestrator === true && (!r.messages || r.messages.length === 0))
        )
      );

      // 2. 기존 로컬 방 캐시(메시지 및 상태 메타데이터) 보존 맵
      const localRoomMap = new Map();
      for (const r of chatRooms) {
        if (!r) continue;
        const rid = String(r.id || '').trim();
        const sid = String(r.sessionId || '').trim();
        if (rid) localRoomMap.set(rid, r);
        if (sid) localRoomMap.set(sid, r);
      }

      // 3. 오직 서버 SQLite DB(data.rooms)만을 단일 진실 원천(SSOT)으로 대화방 목록 구성
      const newChatRooms = [];
      const seenCanonicalIds = new Set();
      const persistedPinnedIds = typeof loadPinnedRoomIds === 'function' ? loadPinnedRoomIds() : new Set();

      for (const sRoom of data.rooms) {
        const sId = String(sRoom.id || sRoom.roomId || '').trim();
        const sSessionId = String(sRoom.sessionId || '').trim();
        if (!sId) continue;

        const canonId = ORCHESTRATOR_ROOM_IDS.includes(sId) ? sId : (sId || sSessionId);
        if (seenCanonicalIds.has(canonId)) continue;
        seenCanonicalIds.add(canonId);

        const prevMeta = localRoomMap.get(sId) || (sSessionId ? localRoomMap.get(sSessionId) : null);
        let msgs = Array.isArray(sRoom.messages) && sRoom.messages.length > 0 ? sRoom.messages : [];
        const cachedMsgs = prevMeta && Array.isArray(prevMeta.messages) ? prevMeta.messages : null;
        if (cachedMsgs && cachedMsgs.length > msgs.length) {
          msgs = deduplicateMessagesList(cachedMsgs);
        }
        const serverMsgCount = typeof sRoom.messageCount === 'number' ? sRoom.messageCount : 0;
        const preservedHistoryLoaded = Boolean(
          prevMeta && prevMeta.historyLoaded && (
            msgs.length >= serverMsgCount ||
            prevMeta.hasMoreHistory ||
            (Array.isArray(prevMeta.lazyContainers) && prevMeta.lazyContainers.length > 0)
          )
        );

        let title = sRoom.title || '새 대화';
        if (canonId === CORE_ROOM_ID) title = CORE_ROOM_TITLE;
        else if (canonId === EXPERT_GENERAL_ROOM_ID) title = EXPERT_GENERAL_TITLE;
        else if (canonId === EXPERT_VAULT_ROOM_ID) title = EXPERT_VAULT_TITLE;
        else if (canonId === EXPERT_CODING_ROOM_ID) title = EXPERT_CODING_TITLE;
        let activeGid = (prevMeta && prevMeta.activeGroupId) || null;
        if (!activeGid && msgs.length > 0) {
          for (let i = msgs.length - 1; i >= 0; i--) {
            const mg = msgs[i];
            if (mg && (mg.groupId || mg.group_id)) {
              activeGid = mg.groupId || mg.group_id;
              break;
            }
          }
        }
        newChatRooms.push({
          id: canonId,
          roomId: canonId,
          title: title,
          preview: sRoom.preview || '',
          messageCount: Math.max(msgs.length, serverMsgCount),
          updatedAt: sRoom.updatedAt || 0,
          lastMessageAt: sRoom.lastMessageAt || (msgs.length > 0 ? (msgs[msgs.length - 1].createdAt || null) : null),
          messages: msgs,
          sessionId: sSessionId || null,
          isNewSession: (sSessionId || Math.max(msgs.length, serverMsgCount) > 0) ? false : Boolean(sRoom.isNewSession),
          activeGroupId: activeGid,
          isOrchestratorChild: Boolean(
            sRoom.isOrchestratorChild ||
            sRoom.lastChannel === 'orchestrator' ||
            (prevMeta && (prevMeta.isOrchestratorChild || prevMeta.byOrchestrator))
          ),
          parentAgentId: sRoom.parentAgentId || (prevMeta && prevMeta.parentAgentId) || null,
          containerId: sRoom.containerId || (prevMeta && prevMeta.containerId) || null,
          containerTitle: sRoom.containerTitle || (prevMeta && prevMeta.containerTitle) || null,
          containerMeta: sRoom.containerMeta || (prevMeta && prevMeta.containerMeta) || null,
          historyLoaded: preservedHistoryLoaded,
          hasMoreHistory: Boolean(prevMeta && prevMeta.hasMoreHistory),
          oldestMsgId: (prevMeta && prevMeta.oldestMsgId) || null,
          totalMessageCount: (prevMeta && typeof prevMeta.totalMessageCount === 'number') ? prevMeta.totalMessageCount : null,
          lazyContainers: (prevMeta && prevMeta.lazyContainers) || null,
          loadedContainerIds: (prevMeta && prevMeta.loadedContainerIds) || null,
          unread: Boolean(sRoom.unread !== undefined ? sRoom.unread : (prevMeta && prevMeta.unread)),
          pinned: Boolean(sRoom.pinned !== undefined ? sRoom.pinned : (persistedPinnedIds.has(canonId) || (prevMeta && prevMeta.pinned))),
          isArchived: Boolean(sRoom.isArchived),
          model: sRoom.model || null,
          effort: sRoom.effort || null,
          workdir: sRoom.workdir || null,
          status: sRoom.status || 'idle',
          activeJobId: sRoom.activeJobId || null
        });
      }

      // 4. 사용자가 명시적으로 만든 신규 빈 방(현재 활성화 중이거나 오케스트레이터가 생성한 방) 복원
      const freshToRestore = freshUnsentRooms.filter(
        r => r && (r.id === currentRoomId || r.byOrchestrator) && !newChatRooms.some(nr => nr && nr.id === r.id)
      );
      if (freshToRestore.length > 0) {
        newChatRooms.unshift(...freshToRestore);
      }

      chatRooms = newChatRooms;
      // 마스터 및 전문가 에이전트(ORCHESTRATOR_ROOM_IDS) 방은 항상 chatRooms에 상시 보장
      ensureCoreRoom();
      sortChatRooms();
      saveChatRoomsToStorage(true);

      const isOrchRoom = Boolean(currentRoomId && (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' ? ORCHESTRATOR_ROOM_IDS : [CORE_ROOM_ID]).includes(currentRoomId));
      if (
        !currentRoomId ||
        (currentRoomId !== CORE_ROOM_ID && !isOrchRoom && !chatRooms.some(r => r.id === currentRoomId || (r.sessionId && r.sessionId === currentRoomId))) ||
        autoSelectFirst
      ) {
        if (isOrchRoom && !autoSelectFirst) {
          // 오케스트레이터(마스터/전문가) 룸 컨텍스트는 임의로 폴백되지 않고 보존
        } else {
          currentRoomId = CORE_ROOM_ID;
        }
      } else if (currentRoomId !== CORE_ROOM_ID && !isOrchRoom) {
        const matchedCur = chatRooms.find(r => r.id === currentRoomId || (r.sessionId && r.sessionId === currentRoomId));
        if (matchedCur) currentRoomId = matchedCur.id;
      }

      if (currentRoomId && typeof syncRoomHistory === 'function') {
        syncRoomHistory(currentRoomId, 'replace');
      }

      // 현재 활성화된 방은 동기화 후에도 unread 가 부활하지 않도록 낙관적 상태 유지
      if (currentRoomId) {
        const curRoomObj = getRoomById(currentRoomId);
        if (curRoomObj && curRoomObj.unread) {
          curRoomObj.unread = false;
        }
      }

      if (Array.isArray(data.activeRuns)) {
        applyActiveRunsSnapshot(data.activeRuns, true);
      }

      // DB SSOT 기반 룸 상태 수렴 (Reconciliation):
      // 서버에서 status !== 'running' (completed, failed, idle)로 확정되고 activeRuns에도 없는 방은 클라이언트의 고착된 isRunning을 즉시 해제
      const serverActiveIds = new Set(
        (Array.isArray(data.activeRuns) ? data.activeRuns : [])
          .filter(r => r && !(r.jobId && typeof isJobTerminal === 'function' && isJobTerminal(r.jobId)))
          .flatMap(r => [r.roomId, r.sessionId, r.id])
          .filter(Boolean)
          .map(x => String(x))
      );
      let reconciledAny = false;
      let threadAffected = false;
      if (Array.isArray(data.rooms)) {
        data.rooms.forEach(rm => {
          if (!rm || !rm.id) return;
          const rStatus = String(rm.status || '').toLowerCase();
          const live = roomLiveStates[rm.id];
          if (live && live.isRunning && rStatus && rStatus !== 'running' && !serverActiveIds.has(String(rm.id))) {
            const keepOptimistic = Boolean(
              typeof isOptimisticRunPending === 'function' &&
              isOptimisticRunPending(live) &&
              Number(live.optimisticPendingAt || 0) > reqStartedAt
            );
            if (!keepOptimistic) {
              if (typeof clearRoomLiveState === 'function') clearRoomLiveState(rm.id, { markTerminal: true });
              else Object.assign(live, { isRunning: false, jobId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 });
              reconciledAny = true;
              if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === rm.id) {
                threadAffected = true;
              }
            }
          }
        });
      }
      if (reconciledAny) {
        if (typeof syncLiveElapsedTimer === 'function') syncLiveElapsedTimer();
        const curLiveAfter = currentRoomId ? roomLiveStates[currentRoomId] : null;
        if (!curLiveAfter || !curLiveAfter.isRunning) {
          if (typeof setAgentAvatarStatus === 'function' && !Object.values(roomLiveStates).some(s => s && s.isRunning)) {
            setAgentAvatarStatus('idle', '대기 중');
          }
          if (typeof setOrbState === 'function' && !isVoiceRecording) {
            setOrbState('idle', '준비 완료');
          }
        }
        if (typeof updateComposerStatusBar === 'function') updateComposerStatusBar();
        if (typeof updateSendButtonState === 'function') updateSendButtonState();
        if (threadAffected && typeof renderThreadPanelBody === 'function') {
          renderThreadPanelBody();
        }
      }

      renderRoomList();
      updateSessionBar({ skipMasterUi: true });
      syncMasterModeUi({ loadData: true });

      const alreadyLoaded = typeof isAppInitialized !== 'undefined' && Boolean(isAppInitialized);
      const cur = getCurrentRoom();
      if (!alreadyLoaded || !(cur && cur.historyLoaded)) {
        renderMessagesForCurrentRoom(true);
      }
      if (cur && !cur.userCreatedEmpty) {
        await loadChatHistoryFromServer(cur.id, cur.sessionId);
      }
      if (typeof addBreadcrumb === 'function') addBreadcrumb('rooms_sync', `대화방 ${data.rooms.length}개 로드 성공`);
      if (!alreadyLoaded) focusChatInput();
    } else {
      throw new Error((data && data.error) || '대화방 목록 응답 형식 비정상');
    }
  } catch (err) {
    console.warn('[RoomsSync] 대화방 목록 로드 실패, 안전망 폴백 가동:', err);
    if (typeof addBreadcrumb === 'function') addBreadcrumb('rooms_sync_error', err.message || String(err));
    if (typeof reportClientError === 'function') {
      reportClientError('ROOMS_FETCH_FAILURE', err.message || String(err));
    }
    const alreadyLoaded = typeof isAppInitialized !== 'undefined' && Boolean(isAppInitialized);
    ensureCoreRoom();
    if (!currentRoomId || !chatRooms.some(r => r && (r.id === currentRoomId || r.sessionId === currentRoomId))) {
      currentRoomId = CORE_ROOM_ID;
    }
    renderRoomList();
    updateSessionBar({ skipMasterUi: true });
    syncMasterModeUi({ loadData: false });
    const cur = getCurrentRoom();
    if (cur) cur.historyLoaded = true;
    // 이미 로드된 상태에서 오프라인/일시 실패 시 전체 DOM 재렌더로 화면이 깜박이지 않도록 기존 화면 유지
    if (!alreadyLoaded || !cur) {
      renderMessagesForCurrentRoom(true);
      focusChatInput();
    }
  } finally {
    isInitialRoomsLoading = false;
    if (typeof markAppReady === 'function') {
      markAppReady();
    }
  }
}

async function syncRoomsWithServer() {
  const syncBtn = document.getElementById('btn-sync-rooms');
  if (syncBtn) syncBtn.classList.add('spinning');

  try {
    await loadChatRoomsFromServer(false, true);

    syncLiveElapsedTimer();
    const curRoom = getCurrentRoom();
    if (curRoom && roomLiveStates[curRoom.id] && roomLiveStates[curRoom.id].isRunning) {
      renderMessagesForCurrentRoom(true);
      updateComposerStatusBar();
      updateSendButtonState();
    }
  } catch (_) {
    showToast('동기화 실패');
  } finally {
    if (syncBtn) {
      setTimeout(() => syncBtn.classList.remove('spinning'), 500);
    }
  }
}

function resetLocalChatCacheAndSync() {
  openConfirmModal(
    '로컬 캐시 초기화',
    '브라우저에 저장된 대화방 캐시를 비우고 서버의 최신 상태로 새로고침하시겠습니까?',
    '초기화',
    async () => {
      try {
        localStorage.removeItem(STORAGE_KEY_ROOMS);
        localStorage.removeItem(STORAGE_KEY_CURRENT_ROOM);
        localStorage.removeItem(STORAGE_KEY_DELETED_ROOMS);
      } catch (_) {}
      chatRooms = [];
      currentRoomId = CORE_ROOM_ID;
      await loadChatRoomsFromServer(true, true);
      showToast('로컬 캐시를 초기화하고 서버와 동기화했습니다.');
    }
  );
}

const _historyFetchSeq = {};
const FLAT_HISTORY_PAGE_SIZE = 50;
window._lazyContainerFetchingMap = window._lazyContainerFetchingMap || {};
window._lazyContainerFailedMap = window._lazyContainerFailedMap || {};
window._olderHistoryFetchingMap = window._olderHistoryFetchingMap || {};

function sortMessagesByServerId(messages) {
  if (!Array.isArray(messages)) return [];
  return messages.sort((a, b) => {
    const aHasId = typeof a.id === 'number';
    const bHasId = typeof b.id === 'number';
    if (aHasId && bHasId) return a.id - b.id;
    if (aHasId) return -1;
    if (bHasId) return 1;
    return 0;
  });
}

function markRoomAndTasksReadOptimistic(roomId) {
  if (!roomId) return;
  const room = typeof getRoomById === 'function' ? getRoomById(roomId) : null;
  if (room) room.unread = false;

  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const tasksToReview = latestMasterTasks.filter(t => t && (t.roomId === roomId || t.id === roomId) && !t.reviewed);
    tasksToReview.forEach(t => {
      t.reviewed = true;
      t.reviewedAt = Date.now() / 1000;
      if (t.id) {
        fetch('/api/orchestrator/task/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ taskId: t.id, reviewed: true }),
        }).catch(err => console.warn('태스크 검토 서버 동기화 실패:', err));
      }
    });
    if (tasksToReview.length > 0 && typeof updateMasterTopbarBadge === 'function') {
      updateMasterTopbarBadge();
    }
  }
  fetch('/api/orchestrator/room/mark-read', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ roomId }),
  }).catch(err => console.warn('대화방 읽음 처리 서버 동기화 실패:', err));
}

async function loadChatHistoryFromServer(roomId, sessionId, options = {}) {
  const targetId = roomId || sessionId;
  if (!targetId) return;
  const reqSeq = (_historyFetchSeq[targetId] = (_historyFetchSeq[targetId] || 0) + 1);
  const reqStartedAt = Date.now();
  const useLazyHistory = !(options && options.forceFull);
  const isFlatMode = typeof FLAT_CHAT_TIMELINE_MODE !== 'undefined' && FLAT_CHAT_TIMELINE_MODE;
  const effectiveFlatPaged = useLazyHistory && isFlatMode;
  const effectiveLazy = useLazyHistory && !isFlatMode;
  try {
    const url = '/api/chat/history?roomId=' + encodeURIComponent(roomId || '') +
                '&sessionId=' + encodeURIComponent(sessionId || '') +
                (effectiveLazy ? '&lazy=1' : '') +
                (effectiveFlatPaged ? `&flat=1&limit=${FLAT_HISTORY_PAGE_SIZE}` : '');
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn(url, {}, 5000);
    const data = await res.json();
    if (_historyFetchSeq[targetId] !== reqSeq) return;
    let room = getRoomById(roomId) || getRoomById(sessionId);
    if (data.ok && Array.isArray(data.messages)) {
      if (!room && roomId) {
        room = {
          id: roomId,
          roomId: roomId,
          title: data.title || '하위 세션',
          preview: '',
          messageCount: data.messages.length,
          messages: [],
          updatedAt: Date.now()
        };
        chatRooms.push(room);
      }
      if (room) {
        const serverMsgs = data.messages.filter(m => m && typeof m === 'object');
        if (Array.isArray(room.messages) && room.messages.length > 0) {
          const prevExpandedMap = new Map();
          room.messages.forEach(oldM => {
            if (oldM && oldM._expanded && oldM.id) {
              prevExpandedMap.set(oldM.id, true);
            }
          });
          if (prevExpandedMap.size > 0) {
            serverMsgs.forEach(sm => {
              if (sm && sm.id && prevExpandedMap.has(sm.id)) {
                sm._expanded = true;
              }
            });
          }
        }
        const serverIds = new Set(serverMsgs.map(m => m.id).filter(id => id !== undefined && id !== null && id !== ''));
        let maxServerId = 0;
        for (const sid of serverIds) {
          if (typeof sid === 'number' && sid > maxServerId) maxServerId = sid;
        }
        const serverRecentTail = serverMsgs.slice(-12);
        const liveRunUserId = data.liveRun ? data.liveRun.userMsgId : null;
        const liveRunClientId = data.liveRun ? data.liveRun.clientMsgId : null;
        const liveQueuedClientIds = new Set(
          (data.liveRun && Array.isArray(data.liveRun.queuedMessages) ? data.liveRun.queuedMessages : [])
            .map(qm => qm && qm.clientMsgId)
            .filter(Boolean)
        );
        if (liveRunUserId && liveRunClientId) {
          const matchedServerMsg = serverMsgs.find(sm => sm && sm.id === liveRunUserId);
          if (matchedServerMsg && !matchedServerMsg.clientMsgId) {
            matchedServerMsg.clientMsgId = liveRunClientId;
          }
        }
        const nowMs = Date.now();
        const prevMsgs = Array.isArray(room.messages) ? room.messages : [];
        const localExtra = prevMsgs.filter(m => {
              if (!m || typeof m !== 'object') return false;
              const mHasId = (m.id !== undefined && m.id !== null && m.id !== '');
              if (mHasId) {
                return !serverIds.has(m.id) && typeof m.id === 'number' && m.id > maxServerId;
              }
              if (m.queued) {
                if (liveRunClientId && m.clientMsgId === liveRunClientId) return false;
                if (data.liveRun) {
                  if (m._localPendingAt && (nowMs - m._localPendingAt) < 3000) return true;
                  return Boolean(m.clientMsgId && liveQueuedClientIds.has(m.clientMsgId));
                }
                return Boolean(m._localPendingAt && (nowMs - m._localPendingAt) < 3000);
              }
              if (m.clientMsgId) {
                if (serverMsgs.some(sm => sm && (sm.clientMsgId === m.clientMsgId || (sm.id && sm.id === m.id)))) {
                  return false;
                }
                if (liveRunClientId && m.clientMsgId === liveRunClientId && liveRunUserId && serverIds.has(liveRunUserId)) {
                  return false;
                }
                const mRole = m.sender || m.role || 'user';
                const mText = String(m.text || '').trim();
                const alreadyInServerTail = serverRecentTail.some(sm => {
                  if (!sm || (sm.sender || sm.role || '') !== mRole) return false;
                  if (String(sm.text || '').trim() !== mText) return false;
                  if (sm.clientMsgId && m.clientMsgId && String(sm.clientMsgId) !== String(m.clientMsgId)) return false;
                  if (sm.id && prevMsgs.some(pm => pm && pm !== m && pm.id === sm.id)) return false;
                  return true;
                });
                return !alreadyInServerTail;
              }
              return false;
            });

        // 서버의 liveRun(SSOT)을 기준으로 클라이언트 liveState 를 선제 수렴시킨다.
        let reconciledHistoryLive = false;
        if (data.liveRun && data.liveRun.isRunning && !(data.liveRun.jobId && typeof isJobTerminal === 'function' && isJobTerminal(data.liveRun.jobId))) {
          applyActiveRunsSnapshot([data.liveRun], false);
        } else if ('liveRun' in data && !data.liveRun) {
          const staleLive = roomLiveStates[room.id] || (room.sessionId ? roomLiveStates[room.sessionId] : null);
          if (staleLive && staleLive.isRunning) {
            const asstCompletedInServer = Boolean(
              staleLive.asstMsgId &&
              serverMsgs.some(sm => sm && sm.id === staleLive.asstMsgId && String(sm.text || '').trim().length > 0)
            );
            const keepOptimistic = Boolean(
              !asstCompletedInServer &&
              typeof isOptimisticRunPending === 'function' &&
              isOptimisticRunPending(staleLive) &&
              Number(staleLive.optimisticPendingAt || 0) > reqStartedAt
            );
            if (!keepOptimistic) {
              if (typeof clearRoomLiveState === 'function') {
                clearRoomLiveState(room.id, { markTerminal: true });
                if (room.sessionId && room.sessionId !== room.id) clearRoomLiveState(room.sessionId, { markTerminal: true });
              } else {
                Object.assign(staleLive, { isRunning: false, jobId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 });
              }
              if (room.status === 'running') room.status = 'completed';
              reconciledHistoryLive = true;
            }
          }
        }

        // 현재 대화방이 실제로 실행 중인 경우에만, DB에 미리 생성된 빈(미완료) 어시스턴트 레코드가 liveRow와 중복되지 않도록 제외
        const curLiveState = roomLiveStates[room.id] || (room.sessionId ? roomLiveStates[room.sessionId] : null);
        if (curLiveState && curLiveState.isRunning && serverMsgs.length > 0) {
          const liveAsstIdx = curLiveState.asstMsgId
            ? serverMsgs.findIndex(sm => sm && (sm.sender === 'assistant' || sm.role === 'assistant') && sm.id === curLiveState.asstMsgId)
            : -1;
          if (liveAsstIdx !== -1) {
            const targetSm = serverMsgs[liveAsstIdx];
            const isSlot = Boolean(
              targetSm.channel === 'thread_bypass' ||
              targetSm.isSlotPlaceholder ||
              (Array.isArray(targetSm.steps) && targetSm.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
            );
            if (!String(targetSm.text || '').trim() && !isSlot) {
              serverMsgs.splice(liveAsstIdx, 1);
            }
          } else {
            const lastSm = serverMsgs[serverMsgs.length - 1];
            if (lastSm && (lastSm.sender === 'assistant' || lastSm.role === 'assistant')) {
              const isSlot = Boolean(
                lastSm.channel === 'thread_bypass' ||
                lastSm.isSlotPlaceholder ||
                (Array.isArray(lastSm.steps) && lastSm.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
              );
              const isPlaceholder = !String(lastSm.text || '').trim() && !isSlot;
              if (isPlaceholder) {
                serverMsgs.pop();
              }
            }
          }
        }

        const prevLoadedIds = room.loadedContainerIds instanceof Set ? room.loadedContainerIds : new Set();
        const isLazyResp = Boolean(data.lazy && Array.isArray(data.containers));
        const isFlatPagedResp = Boolean(typeof data.hasMore === 'boolean');
        let preservedLazyMsgs = [];
        let preservedOlderMsgs = [];
        if (isLazyResp) {
          room.lazyContainers = data.containers;
          const nextLoadedSet = new Set();
          data.containers.forEach(c => {
            if (!c || !c.containerId) return;
            if (c.loaded || c.isExpandedDefault || prevLoadedIds.has(c.containerId)) {
              nextLoadedSet.add(c.containerId);
              c.loaded = true;
            }
          });
          room.loadedContainerIds = nextLoadedSet;
          if (Array.isArray(room.messages) && prevLoadedIds.size > 0) {
            preservedLazyMsgs = room.messages.filter(m => {
              if (!m || !m.id) return false;
              const mCid = m.containerId || m.groupId || m.group_id || null;
              return Boolean(mCid && prevLoadedIds.has(mCid) && !serverIds.has(m.id));
            });
          }
        } else {
          room.lazyContainers = null;
          room.loadedContainerIds = null;
        }

        if (isFlatPagedResp) {
          let minServerId = Infinity;
          for (const sid of serverIds) {
            if (typeof sid === 'number' && sid < minServerId) minServerId = sid;
          }
          if (Array.isArray(room.messages) && minServerId < Infinity) {
            preservedOlderMsgs = room.messages.filter(
              m => m && typeof m.id === 'number' && m.id < minServerId && !serverIds.has(m.id)
            );
          }
          if (preservedOlderMsgs.length > 0 && room.oldestMsgId && typeof room.oldestMsgId === 'number' && room.oldestMsgId < minServerId) {
            room.hasMoreHistory = Boolean(room.hasMoreHistory);
          } else {
            room.hasMoreHistory = Boolean(data.hasMore);
            room.oldestMsgId = data.nextBeforeId || (serverMsgs[0] && serverMsgs[0].id) || null;
          }
          room.totalMessageCount = typeof data.totalCount === 'number' ? data.totalCount : null;
        } else if (!isLazyResp) {
          room.hasMoreHistory = false;
          room.oldestMsgId = null;
          room.totalMessageCount = null;
        }

        const mergedMsgs = sortMessagesByServerId(
          deduplicateMessagesList([...preservedOlderMsgs, ...preservedLazyMsgs, ...serverMsgs, ...localExtra])
        );
        room.messages = mergedMsgs;
        if (isLazyResp) {
          room.messageCount = Math.max(room.messages.length, data.containers.reduce((acc, c) => acc + (Number(c.messageCount) || 0), 0));
        } else if (isFlatPagedResp && typeof room.totalMessageCount === 'number') {
          room.messageCount = Math.max(room.messages.length, room.totalMessageCount);
        } else {
          room.messageCount = room.messages.length;
        }
        room.historyLoaded = true;
        if (room.messages.length > 0) {
          const lastM = room.messages[room.messages.length - 1];
          if (lastM && lastM.createdAt) {
            room.lastMessageAt = lastM.createdAt;
          }
        } else {
          room.lastMessageAt = null;
        }
        if (data.messages.length > 0 || (isLazyResp && data.containers.length > 0)) room.isNewSession = false;
        if (sessionId) room.sessionId = sessionId;
        if (data.model !== undefined) room.model = data.model;
        if (data.effort !== undefined) room.effort = data.effort;
        if (data.workdir !== undefined) room.workdir = data.workdir;
        if (reconciledHistoryLive) {
          if (typeof syncLiveElapsedTimer === 'function') syncLiveElapsedTimer();
          if (typeof setAgentAvatarStatus === 'function' && !Object.values(roomLiveStates).some(s => s && s.isRunning)) {
            setAgentAvatarStatus('idle', '대기 중');
          }
          if (typeof updateComposerStatusBar === 'function') updateComposerStatusBar();
          if (typeof updateSendButtonState === 'function') updateSendButtonState();
          if (room.id === currentRoomId && typeof setOrbState === 'function' && !isVoiceRecording) {
            setOrbState('idle', '준비 완료');
          }
        }
        saveChatRoomsToStorage(true);
        if (room.id === currentRoomId) {
          renderMessagesForCurrentRoom(true);
          updateRoomConfigBar();
          focusChatInput();
        }
        if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (room.id === currentThreadRoomId || room.sessionId === currentThreadRoomId)) {
          if (typeof renderThreadPanelBody === 'function') {
            renderThreadPanelBody();
          }
        }
        renderRoomList();
      }
    } else if (room && room.id === currentRoomId) {
      if (data && data.liveRun) {
        applyActiveRunsSnapshot([data.liveRun], false);
      }
      renderMessagesForCurrentRoom(true);
    }
  } catch (err) {
    const room = getRoomById(roomId) || getRoomById(sessionId);
    if (room) {
      room.historyLoaded = true;
    }
    if (room && room.id === currentRoomId) {
      renderMessagesForCurrentRoom(true);
    }
    if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (roomId === currentThreadRoomId || sessionId === currentThreadRoomId)) {
      if (typeof renderThreadPanelBody === 'function') {
        renderThreadPanelBody();
      }
    }
  }
}

async function loadContainerMessagesFromServer(roomId, containerId) {
  if (!roomId || !containerId) return false;
  const fetchKey = `${roomId}__${containerId}`;
  if (window._lazyContainerFetchingMap[fetchKey]) {
    return window._lazyContainerFetchingMap[fetchKey];
  }
  delete window._lazyContainerFailedMap[fetchKey];
  const markFailedAndRender = (targetRoomId) => {
    window._lazyContainerFailedMap[fetchKey] = true;
    delete window._lazyContainerFetchingMap[fetchKey];
    if (targetRoomId === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
      renderMessagesForCurrentRoom(false);
    }
    return false;
  };
  const promise = (async () => {
    try {
      const url = '/api/chat/container-messages?roomId=' + encodeURIComponent(roomId) +
                  '&containerId=' + encodeURIComponent(containerId);
      const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
      const res = await fetchFn(url, {}, 5000);
      if (!res || !res.ok) {
        return markFailedAndRender(roomId);
      }
      const data = await res.json();
      const room = getRoomById(roomId);
      if (!room || !data || !data.ok || !Array.isArray(data.messages)) {
        return markFailedAndRender(room ? room.id : roomId);
      }
      if (!(room.loadedContainerIds instanceof Set)) {
        room.loadedContainerIds = new Set();
      }
      room.loadedContainerIds.add(containerId);
      if (Array.isArray(room.lazyContainers)) {
        const lc = room.lazyContainers.find(c => c && c.containerId === containerId);
        if (lc) lc.loaded = true;
      }
      const existingMsgs = Array.isArray(room.messages) ? room.messages : [];
      const merged = sortMessagesByServerId(deduplicateMessagesList([...existingMsgs, ...data.messages]));
      room.messages = merged;
      saveChatRoomsToStorage(true);
      if (room.id === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
        renderMessagesForCurrentRoom(false);
      }
      return true;
    } catch (err) {
      return markFailedAndRender(roomId);
    } finally {
      delete window._lazyContainerFetchingMap[fetchKey];
    }
  })();
  window._lazyContainerFetchingMap[fetchKey] = promise;
  return promise;
}

async function loadOlderFlatMessagesFromServer(roomId) {
  const room = getRoomById(roomId);
  if (!room || !room.hasMoreHistory || !room.oldestMsgId) return false;
  const fetchKey = String(room.id || roomId);
  if (window._olderHistoryFetchingMap[fetchKey]) {
    return window._olderHistoryFetchingMap[fetchKey];
  }
  const beforeId = room.oldestMsgId;
  room.isLoadingOlderHistory = true;
  if (room.id === currentRoomId) {
    const btn = document.querySelector('#messages-container .flat-load-more-btn');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '이전 대화 불러오는 중…';
    }
  }
  const promise = (async () => {
    try {
      const url = '/api/chat/history?roomId=' + encodeURIComponent(room.id) +
                  '&sessionId=' + encodeURIComponent(room.sessionId || '') +
                  `&flat=1&limit=${FLAT_HISTORY_PAGE_SIZE}&beforeId=${encodeURIComponent(String(beforeId))}`;
      const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
      const res = await fetchFn(url, {}, 5000);
      if (!res || !res.ok) return false;
      const data = await res.json();
      if (!data || !data.ok || !Array.isArray(data.messages)) return false;

      const olderMsgs = data.messages.filter(m => m && typeof m === 'object');
      const existingMsgs = Array.isArray(room.messages) ? room.messages : [];
      const merged = sortMessagesByServerId(deduplicateMessagesList([...olderMsgs, ...existingMsgs]));
      room.messages = merged;
      room.hasMoreHistory = Boolean(data.hasMore);
      room.oldestMsgId = data.nextBeforeId || (merged[0] && merged[0].id) || null;
      if (typeof data.totalCount === 'number') {
        room.totalMessageCount = data.totalCount;
        room.messageCount = Math.max(room.messages.length, data.totalCount);
      } else {
        room.messageCount = Math.max(room.messageCount || 0, room.messages.length);
      }
      room.isLoadingOlderHistory = false;
      saveChatRoomsToStorage(true);
      if (room.id === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
        renderMessagesForCurrentRoom(false, { preserveScrollForPrepend: true });
      }
      return true;
    } catch (_) {
      return false;
    } finally {
      room.isLoadingOlderHistory = false;
      delete window._olderHistoryFetchingMap[fetchKey];
    }
  })();
  window._olderHistoryFetchingMap[fetchKey] = promise;
  return promise;
}

function openConfirmModal(title, desc, okLabel, onConfirm, extraHtml = '') {
  const modal = document.getElementById('modal-confirm');
  const titleEl = document.getElementById('modal-confirm-title');
  const descEl = document.getElementById('modal-confirm-desc');
  const extraEl = document.getElementById('modal-confirm-extra');
  const okBtn = document.getElementById('modal-confirm-ok');
  if (!modal || !okBtn) {
    if (confirm(desc)) onConfirm();
    return;
  }
  if (titleEl) titleEl.innerText = title || '확인';
  if (descEl) descEl.innerText = desc || '';
  if (extraEl) {
    extraEl.innerHTML = extraHtml || '';
    extraEl.style.display = extraHtml ? 'block' : 'none';
  }
  okBtn.innerText = okLabel || '확인';
  confirmModalCallback = onConfirm;
  okBtn.onclick = () => {
    const cb = confirmModalCallback;
    try {
      if (typeof cb === 'function') cb();
    } finally {
      closeConfirmModal();
    }
  };
  modal.style.display = 'flex';
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('modal-confirm', {
      close: (opts) => closeConfirmModal({ ...(opts || {}), fromManager: true }),
    });
  }
  setTimeout(() => {
    if (okBtn) okBtn.focus();
  }, 40);
}

function closeConfirmModal(options = {}) {
  const opts = (options && typeof options === 'object') ? options : {};
  const modal = document.getElementById('modal-confirm');
  const extraEl = document.getElementById('modal-confirm-extra');
  if (extraEl) {
    extraEl.innerHTML = '';
    extraEl.style.display = 'none';
  }
  if (modal) modal.style.display = 'none';
  confirmModalCallback = null;
  if (!opts.fromManager && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('modal-confirm', opts);
  }
}

async function deleteRoom(e, roomId) {
  if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
  if (!roomId || ORCHESTRATOR_ROOM_IDS.includes(roomId)) {
    showToast('전문가/마스터 에이전트 대화방은 삭제할 수 없습니다.');
    return;
  }
  const roomToDelete = chatRooms.find(r => r.id === roomId);
  const title = roomToDelete ? roomToDelete.title : '대화방';
  const isEmpty = !roomToDelete || ((!roomToDelete.messages || roomToDelete.messages.length === 0) && !(roomToDelete.messageCount > 0));
  if (!isEmpty) {
    openConfirmModal(
      '대화 삭제',
      `'${title}' 대화를 삭제하시겠습니까?`,
      '삭제',
      () => executeBatchDeleteRooms([roomId])
    );
    return;
  }
  await executeBatchDeleteRooms([roomId]);
}

async function executeBatchDeleteRooms(targetRoomIds) {
  const idSet = new Set((targetRoomIds || []).map(x => String(x || '').trim()).filter(Boolean));
  for (const orchId of ORCHESTRATOR_ROOM_IDS) {
    idSet.delete(orchId);
  }
  if (idSet.size === 0) return;

  const roomsToDelete = chatRooms.filter(r => r && (idSet.has(String(r.id)) || (r.sessionId && idSet.has(String(r.sessionId)))));
  const allRoomIds = new Set(idSet);
  const allSessionIds = new Set();

  for (const r of roomsToDelete) {
    if (r.id) allRoomIds.add(String(r.id));
    if (r.sessionId) allSessionIds.add(String(r.sessionId));
    else if (r.id) allSessionIds.add(String(r.id));
  }
  for (const rawId of idSet) {
    allSessionIds.add(rawId);
  }

  for (const rid of allRoomIds) {
    const liveState = roomLiveStates[rid];
    if (liveState && liveState.isRunning && socket && socket.readyState === WebSocket.OPEN) {
      try { socket.send(JSON.stringify({ type: 'cancel', roomId: rid })); } catch (_) {}
    }
    delete roomLiveStates[rid];
    selectedRoomIds.delete(rid);
  }

  const roomIdsArr = Array.from(allRoomIds);
  const sessionIdsArr = Array.from(allSessionIds);

  const wasCurrentDeleted = allRoomIds.has(String(currentRoomId)) || allSessionIds.has(String(currentRoomId));
  const sidebarWasOpen = !!document.getElementById('room-sidebar')?.classList.contains('open');
  chatRooms = chatRooms.filter(r => {
    if (!r) return false;
    const rid = String(r.id || '');
    const sid = String(r.sessionId || '');
    return !allRoomIds.has(rid) && !allSessionIds.has(rid) && (!sid || (!allRoomIds.has(sid) && !allSessionIds.has(sid)));
  });
  saveChatRoomsToStorage();

  const deletedCount = Math.max(roomsToDelete.length, idSet.size);
  if (isRoomSelectionMode) {
    exitRoomSelectionMode();
  }

  if (wasCurrentDeleted) {
    ensureCoreRoom();
    selectRoom(CORE_ROOM_ID, { keepDrawerOpen: sidebarWasOpen, historyMode: 'replace' });
  } else {
    renderRoomList();
  }
  if (sidebarWasOpen) {
    openRoomDrawer();
  }
  triggerHaptic(18);
  showToast(deletedCount > 1 ? `${deletedCount}개의 대화가 삭제되었습니다.` : '대화가 삭제되었습니다.');

  try {
    await fetch('/api/session/batch-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        roomId: roomIdsArr[0] || '',
        sessionId: sessionIdsArr[0] || '',
        roomIds: roomIdsArr,
        sessionIds: sessionIdsArr
      })
    });
  } catch (_) {}
}

// ─── 대화방 길게 누르기 다중 선택 & 일괄 관리 ───
function syncRoomSelectionDom() {
  const sidebarEl = document.getElementById('room-sidebar');
  if (!sidebarEl) return false;
  const items = sidebarEl.querySelectorAll('.room-item[data-room-id]');
  if (items.length === 0) return false;
  items.forEach(el => {
    const rid = el.getAttribute('data-room-id');
    el.classList.toggle('selected', Boolean(rid && selectedRoomIds.has(rid)));
  });
  return true;
}

function enterRoomSelectionMode(initialRoomId = null) {
  closeSwipedRoom();
  isRoomSelectionMode = true;
  if (initialRoomId) {
    selectedRoomIds.add(String(initialRoomId));
  }
  triggerHaptic(25);
  document.getElementById('room-sidebar')?.classList.add('select-mode');
  const btn = document.getElementById('btn-room-select-mode');
  if (btn) {
    btn.classList.add('active');
    btn.innerText = '취소';
  }
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function exitRoomSelectionMode() {
  isRoomSelectionMode = false;
  selectedRoomIds.clear();
  document.getElementById('room-sidebar')?.classList.remove('select-mode');
  const btn = document.getElementById('btn-room-select-mode');
  if (btn) {
    btn.classList.remove('active');
    btn.innerText = '선택';
  }
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function toggleRoomSelectionMode() {
  if (isRoomSelectionMode) exitRoomSelectionMode();
  else enterRoomSelectionMode();
}

function toggleRoomSelection(roomId, event) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const id = String(roomId || '').trim();
  if (!id) return;
  if (!isRoomSelectionMode) {
    enterRoomSelectionMode(id);
    return;
  }
  if (selectedRoomIds.has(id)) selectedRoomIds.delete(id);
  else selectedRoomIds.add(id);
  triggerHaptic(12);
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function extractLocalMatchSnippet(text, query, radius = 32) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  const idx = clean.toLowerCase().indexOf(query.toLowerCase());
  if (idx < 0) return clean.slice(0, 80);
  const start = Math.max(0, idx - radius);
  const end = Math.min(clean.length, idx + query.length + radius);
  let snippet = clean.slice(start, end);
  if (start > 0) snippet = '…' + snippet;
  if (end < clean.length) snippet = snippet + '…';
  return snippet;
}

function getFilteredUniqueRooms() {
  sortChatRooms();
  const seenIds = new Set();
  const uniqueRooms = [];
  const q = (roomSearchQuery || '').trim().toLowerCase();
  for (const r of chatRooms) {
    if (!r) continue;
    const rid = String(r.id || '').trim();
    if (rid === CORE_ROOM_ID || ORCHESTRATOR_ROOM_IDS.includes(rid)) continue;
    let sid = String(r.sessionId || '').trim();
    if (sid && ORCHESTRATOR_ROOM_IDS.includes(sid)) continue;
    if (sid === rid) sid = '';

    if ((rid && seenIds.has(rid)) || (sid && seenIds.has(sid))) continue;
    if (rid) seenIds.add(rid);
    if (sid) seenIds.add(sid);

    r._searchSnippet = '';
    if (q) {
      const titleMatch = (r.title || '').toLowerCase().includes(q);
      const previewMatch = (r.preview || '').toLowerCase().includes(q);
      const matchedLocalMsg = Array.isArray(r.messages)
        ? r.messages.find(m => (m.text || '').toLowerCase().includes(q))
        : null;
      const serverMatch = roomServerSearchResults
        ? (roomServerSearchResults.get(rid) || (sid ? roomServerSearchResults.get(sid) : null))
        : null;
      if (!titleMatch && !previewMatch && !matchedLocalMsg && !serverMatch) continue;
      if (serverMatch && serverMatch.matchSnippet) {
        r._searchSnippet = serverMatch.matchSnippet;
      } else if (matchedLocalMsg) {
        r._searchSnippet = extractLocalMatchSnippet(matchedLocalMsg.text, q);
      } else if (previewMatch && !titleMatch) {
        r._searchSnippet = extractLocalMatchSnippet(r.preview, q);
      }
    }
    uniqueRooms.push(r);
  }

  // 초기 목록(최근 50개)에 없던 과거 대화방도 서버 본문 검색 결과에 있으면 포함
  if (q && roomServerSearchResults) {
    for (const sRoom of roomServerSearchResults.values()) {
      if (!sRoom) continue;
      const rid = String(sRoom.id || sRoom.roomId || '').trim();
      if (!rid || rid === CORE_ROOM_ID || ORCHESTRATOR_ROOM_IDS.includes(rid)) continue;
      let sid = String(sRoom.sessionId || '').trim();
      if (sid && ORCHESTRATOR_ROOM_IDS.includes(sid)) continue;
      if (sid === rid) sid = '';
      if (seenIds.has(rid) || (sid && seenIds.has(sid))) continue;
      seenIds.add(rid);
      if (sid) seenIds.add(sid);
      uniqueRooms.push({
        id: rid,
        roomId: rid,
        title: sRoom.title || '새 대화',
        preview: sRoom.preview || '',
        sessionId: sid,
        createdAt: sRoom.createdAt,
        updatedAt: sRoom.updatedAt,
        lastMessageAt: sRoom.lastMessageAt || null,
        lastChannel: sRoom.lastChannel || 'web',
        isArchived: Boolean(sRoom.isArchived),
        isOrchestratorChild: Boolean(sRoom.isOrchestratorChild),
        parentAgentId: sRoom.parentAgentId || null,
        model: sRoom.model || null,
        effort: sRoom.effort || null,
        workdir: sRoom.workdir || null,
        messageCount: sRoom.messageCount || 0,
        messages: [],
        _searchSnippet: sRoom.matchSnippet || '',
      });
    }
  }
  return uniqueRooms;
}

function toggleSelectAllRooms() {
  const visible = getFilteredUniqueRooms();
  if (visible.length === 0) return;
  const allSelected = visible.every(r => selectedRoomIds.has(String(r.id)));
  if (allSelected) {
    visible.forEach(r => selectedRoomIds.delete(String(r.id)));
  } else {
    visible.forEach(r => selectedRoomIds.add(String(r.id)));
  }
  triggerHaptic(15);
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function updateRoomSelectionUi() {
  const count = selectedRoomIds.size;
  const countEl = document.getElementById('room-selected-count');
  if (countEl) countEl.innerText = `${count}개 선택됨`;

  const visible = getFilteredUniqueRooms();
  const selectAllBtn = document.getElementById('btn-select-all-rooms');
  if (selectAllBtn) {
    const allSelected = visible.length > 0 && visible.every(r => selectedRoomIds.has(String(r.id)));
    selectAllBtn.innerText = allSelected ? '선택 해제' : '전체 선택';
  }

  const pinBtn = document.getElementById('btn-bulk-pin');
  const renameBtn = document.getElementById('btn-bulk-rename');
  const deleteBtn = document.getElementById('btn-bulk-delete');
  const deleteLabel = document.getElementById('btn-bulk-delete-label');

  if (pinBtn) pinBtn.disabled = count === 0;
  if (renameBtn) renameBtn.disabled = count !== 1;
  if (deleteBtn) deleteBtn.disabled = count === 0;
  if (deleteLabel) deleteLabel.innerText = count > 0 ? `삭제 (${count})` : '삭제';
}

function deleteSelectedRooms() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length === 0) return;
  const desc = ids.length === 1
    ? '선택한 1개의 대화를 삭제하시겠습니까?'
    : `선택한 ${ids.length}개의 대화를 한 번에 삭제하시겠습니까? 삭제된 대화는 복구할 수 없습니다.`;
  openConfirmModal(
    `${ids.length}개 대화 일괄 삭제`,
    desc,
    `${ids.length}개 삭제`,
    () => executeBatchDeleteRooms(ids)
  );
}

const PINNED_ROOMS_STORAGE_KEY = 'oshyun_pinned_room_ids_v1';

function loadPinnedRoomIds() {
  try {
    const raw = localStorage.getItem(PINNED_ROOMS_STORAGE_KEY);
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? new Set(arr.map(x => String(x))) : new Set();
  } catch (_) {
    return new Set();
  }
}

function savePinnedRoomIds(idSet) {
  try {
    localStorage.setItem(PINNED_ROOMS_STORAGE_KEY, JSON.stringify(Array.from(idSet || [])));
  } catch (_) {}
}

function togglePinSelectedRooms() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length === 0) return;
  const targets = chatRooms.filter(r => r && selectedRoomIds.has(String(r.id)));
  if (targets.length === 0) return;
  const shouldPin = targets.some(r => !r.pinned);
  const pinnedSet = loadPinnedRoomIds();
  targets.forEach(r => {
    r.pinned = shouldPin;
    const rid = String(r.id);
    if (shouldPin) pinnedSet.add(rid);
    else pinnedSet.delete(rid);
  });
  savePinnedRoomIds(pinnedSet);
  saveChatRoomsToStorage();
  exitRoomSelectionMode();
  showToast(shouldPin ? `${targets.length}개 대화를 상단에 고정했습니다.` : '상단 고정을 해제했습니다.');
}

function openRenameSelectedRoomModal() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length !== 1) return;
  openRenameRoomModal(ids[0]);
}

function openRenameRoomModal(roomId) {
  const room = getRoomById(roomId || currentRoomId);
  if (!room) return;
  renamingRoomId = room.id;
  const modal = document.getElementById('modal-rename-room');
  const input = document.getElementById('input-rename-room');
  if (input) input.value = room.title || '';
  if (modal) modal.style.display = 'flex';
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('modal-rename-room', {
      close: (opts) => closeRenameRoomModal({ ...(opts || {}), fromManager: true }),
    });
  }
  setTimeout(() => {
    if (input) {
      try { input.focus({ preventScroll: true }); } catch (_) { input.focus(); }
      input.select();
    }
  }, 40);
}

function closeRenameRoomModal(options = {}) {
  const modal = document.getElementById('modal-rename-room');
  if (modal) modal.style.display = 'none';
  renamingRoomId = null;
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('modal-rename-room', options);
  }
}

async function submitRenameRoom() {
  const input = document.getElementById('input-rename-room');
  const newTitle = (input ? input.value : '').trim();
  if (!newTitle) {
    showToast('대화 제목을 입력해 주세요.');
    return;
  }
  const room = getRoomById(renamingRoomId || currentRoomId);
  if (!room) {
    closeRenameRoomModal();
    return;
  }
  room.title = newTitle;
  room.updatedAt = Date.now();
  saveChatRoomsToStorage();
  closeRenameRoomModal();
  if (isRoomSelectionMode) exitRoomSelectionMode();
  else renderRoomList();
  updateTopbarTitle();
  if (typeof updatePwaManifestForRoom === 'function') {
    updatePwaManifestForRoom(room.id);
  }

  fetch('/api/chat/room/rename', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      roomId: room.id,
      sessionId: room.sessionId || null,
      title: newTitle
    })
  }).catch(() => {});
  showToast('대화 이름이 변경되었습니다.');
}

function onTopbarTitleClick() {
  if (currentView !== 'chat' || currentRoomId === CORE_ROOM_ID) return;
  openRenameRoomModal(currentRoomId);
}

function onRoomSearchInput() {
  const input = document.getElementById('room-search-input');
  roomSearchQuery = input ? input.value : '';
  const trimmed = roomSearchQuery.trim();
  const clearBtn = document.getElementById('btn-clear-room-search');
  if (clearBtn) clearBtn.classList.toggle('show', Boolean(trimmed));

  if (roomSearchDebounceTimer) {
    clearTimeout(roomSearchDebounceTimer);
    roomSearchDebounceTimer = null;
  }
  roomSearchSeq += 1;
  const mySeq = roomSearchSeq;

  if (!trimmed) {
    roomServerSearchResults = null;
    renderRoomList();
    if (isRoomSelectionMode) updateRoomSelectionUi();
    return;
  }

  // 1차: 로컬 캐시 기준 즉시 필터링
  renderRoomList();
  if (isRoomSelectionMode) updateRoomSelectionUi();

  // 2차: 서버 SQLite 전체 메시지 본문 검색 (디바운스)
  roomSearchDebounceTimer = setTimeout(async () => {
    try {
      const res = await fetch('/api/chat/rooms/search?q=' + encodeURIComponent(trimmed));
      const data = await res.json();
      if (mySeq !== roomSearchSeq || roomSearchQuery.trim() !== trimmed) return;
      if (data && data.ok && Array.isArray(data.rooms)) {
        const map = new Map();
        for (const r of data.rooms) {
          if (!r) continue;
          const rid = String(r.id || r.roomId || '').trim();
          const sid = String(r.sessionId || '').trim();
          if (rid) map.set(rid, r);
          if (sid && sid !== rid) map.set(sid, r);
        }
        roomServerSearchResults = map;
        renderRoomList();
        if (isRoomSelectionMode) updateRoomSelectionUi();
      }
    } catch (_) {}
  }, 180);
}

function clearRoomSearch() {
  const input = document.getElementById('room-search-input');
  if (input) input.value = '';
  roomSearchQuery = '';
  roomServerSearchResults = null;
  roomSearchSeq += 1;
  if (roomSearchDebounceTimer) {
    clearTimeout(roomSearchDebounceTimer);
    roomSearchDebounceTimer = null;
  }
  document.getElementById('btn-clear-room-search')?.classList.remove('show');
  renderRoomList();
  if (isRoomSelectionMode) updateRoomSelectionUi();
}

function openModal(modalId) {
  if (!modalId) return;
  if (typeof closeFloatingPopoversAndMenus === 'function') closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  const modal = typeof modalId === 'string' ? document.getElementById(modalId) : modalId;
  const resolvedId = typeof modalId === 'string' ? modalId : (modal && modal.id);
  if (modal) modal.style.display = 'flex';
  if (resolvedId && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open(resolvedId, {
      close: (opts) => closeModal(resolvedId, { ...(opts || {}), fromManager: true }),
    });
  }
}

function closeModal(modalId, options = {}) {
  if (!modalId) return;
  const modal = typeof modalId === 'string' ? document.getElementById(modalId) : modalId;
  const resolvedId = typeof modalId === 'string' ? modalId : (modal && modal.id);
  if (modal) modal.style.display = 'none';
  if (resolvedId && !(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close(resolvedId, options);
  }
}

function onModalBackdropClick(event, modalId) {
  if (event.target && event.target.id === modalId) {
    if (modalId === 'modal-confirm') { closeConfirmModal(); return; }
    if (modalId === 'modal-rename-room') { closeRenameRoomModal(); return; }
    if (modalId === 'modal-room-shortcut' && typeof closeRoomShortcutModal === 'function') { closeRoomShortcutModal(); return; }
    if (modalId === 'modal-agent-config' && typeof closeAgentConfigModal === 'function') { closeAgentConfigModal(); return; }
    if (modalId === 'modal-prompts-center' && typeof closePromptsCenterModal === 'function') { closePromptsCenterModal(); return; }
    closeModal(modalId);
  }
}

function setAgentAvatarStatus(state, snippet) {
  const dot = document.getElementById('avatar-status-dot');
  const snippetEl = document.getElementById('avatar-status-snippet');
  if (state === 'offline') {
    if (dot) dot.className = 'status-dot offline';
    if (snippetEl) snippetEl.innerText = snippet || '재연결 중…';
    return;
  }
  const runningCount = Object.values(roomLiveStates).filter(s => s && s.isRunning).length;
  if (runningCount > 0) {
    if (dot) dot.className = 'status-dot working';
    if (snippetEl) snippetEl.innerText = `${runningCount}개 세션 실행 중`;
  } else {
    if (dot) dot.className = 'status-dot idle';
    if (snippetEl) snippetEl.innerText = '대기 중';
  }
}

function formatAgyResetTooltip(isoStr) {
  if (!isoStr) return '';
  try {
    const d = new Date(isoStr);
    if (isNaN(d.getTime())) return isoStr;
    const now = new Date();
    const diffMs = d.getTime() - now.getTime();
    const diffHours = Math.max(0, diffMs / (1000 * 60 * 60));
    const md = typeof formatMonthDay === 'function'
      ? formatMonthDay(d)
      : `${String(d.getMonth() + 1).padStart(2, '0')}.${String(d.getDate()).padStart(2, '0')}`;
    const hours = String(d.getHours()).padStart(2, '0');
    const mins = String(d.getMinutes()).padStart(2, '0');
    let relStr = '';
    if (diffMs <= 0) {
      relStr = '곧 리셋';
    } else if (diffHours < 24) {
      const diffMins = Math.round(diffMs / 60000);
      relStr = diffHours < 1 ? `약 ${diffMins}분 후` : `약 ${diffHours.toFixed(1)}시간 후`;
    } else {
      const days = Math.floor(diffHours / 24);
      const remH = Math.round(diffHours % 24);
      relStr = `약 ${days}일 ${remH}시간 후`;
    }
    return `${md} ${hours}:${mins} (${relStr})`;
  } catch (_) {
    return isoStr;
  }
}

function formatAgyRelativeTime(ts, cachedAtStr) {
  if (!ts && !cachedAtStr) return '확인 불가';
  let timeMs = 0;
  if (typeof ts === 'number') {
    timeMs = ts > 1e11 ? ts : ts * 1000;
  } else if (cachedAtStr) {
    timeMs = new Date(cachedAtStr).getTime();
  }
  if (!timeMs || isNaN(timeMs)) return cachedAtStr || '확인 불가';

  const now = Date.now();
  const diffSec = Math.max(0, Math.floor((now - timeMs) / 1000));

  let rel = '';
  if (diffSec < 5) {
    rel = '방금 전';
  } else if (diffSec < 60) {
    rel = `${diffSec}초 전`;
  } else if (diffSec < 3600) {
    const m = Math.floor(diffSec / 60);
    const s = diffSec % 60;
    rel = s > 0 ? `${m}분 ${s}초 전` : `${m}분 전`;
  } else {
    const h = Math.floor(diffSec / 3600);
    const m = Math.floor((diffSec % 3600) / 60);
    rel = m > 0 ? `${h}시간 ${m}분 전` : `${h}시간 전`;
  }

  const d = new Date(timeMs);
  const hours = String(d.getHours()).padStart(2, '0');
  const mins = String(d.getMinutes()).padStart(2, '0');
  const secs = String(d.getSeconds()).padStart(2, '0');
  const timeStr = `${hours}:${mins}:${secs}`;

  return `${rel} (${timeStr})`;
}

let lastAgyUsageData = null;

function buildAgyUsageTooltip(usage) {
  if (!usage) return 'AGY 쿼터 잔여량';
  const tooltipLines = ['[AGY 쿼터 잔여량]'];

  if (usage.five_hour && typeof usage.five_hour.pct === 'number') {
    const resetDesc = formatAgyResetTooltip(usage.five_hour.reset_time);
    tooltipLines.push(`• 5시간: ${usage.five_hour.pct}%${resetDesc ? ' (리셋: ' + resetDesc + ')' : ''}`);
  }

  if (usage.weekly && typeof usage.weekly.pct === 'number') {
    const resetDesc = formatAgyResetTooltip(usage.weekly.reset_time);
    tooltipLines.push(`• 주간: ${usage.weekly.pct}%${resetDesc ? ' (리셋: ' + resetDesc + ')' : ''}`);
  }

  const relTime = formatAgyRelativeTime(usage.timestamp, usage.cached_at);
  tooltipLines.push(`• 갱신: ${relTime}`);

  const source = usage.source || 'agy CLI (/usage 캐시)';
  tooltipLines.push(`• 출처: ${source}`);

  return tooltipLines.join('\n');
}

function getQuotaStatusClass(pct) {
  if (pct >= 50) return 'safe';
  if (pct >= 20) return 'warning';
  return 'danger';
}

function getQuotaStatusDot(cls) {
  if (cls === 'safe') return '🟢';
  if (cls === 'warning') return '🟡';
  return '🔴';
}

function getQuotaGroupsFromUsage(usage) {
  if (!usage) return [];
  if (Array.isArray(usage.groups) && usage.groups.length > 0) {
    return usage.groups;
  }
  if (usage.five_hour || usage.weekly) {
    return [{
      name: 'Gemini Models',
      five_hour: usage.five_hour || null,
      weekly: usage.weekly || null,
      buckets: [],
    }];
  }
  return [];
}

function renderQuotaBucketRowHtml(label, bucket) {
  if (!bucket || typeof bucket.pct !== 'number') return '';
  const rawPct = Math.max(0, Math.min(100, bucket.pct));
  const barPct = Math.round(rawPct);
  const pctText = Number.isInteger(rawPct) ? `${rawPct}%` : `${rawPct.toFixed(1)}%`;
  const cls = getQuotaStatusClass(rawPct);
  const dot = getQuotaStatusDot(cls);
  const resetDesc = bucket.reset_time ? formatAgyResetTooltip(bucket.reset_time) : '';
  return (
    `<div class="usage-bucket-row">` +
      `<div class="usage-bucket-top">` +
        `<span class="usage-bucket-label">${escapeHtml(label)}</span>` +
        `<span class="usage-bucket-pct ${cls}">${dot} ${pctText}</span>` +
      `</div>` +
      `<div class="usage-bar-track"><span class="usage-bar-fill ${cls}" style="width:${barPct}%"></span></div>` +
      (resetDesc ? `<div class="usage-bucket-reset">초기화: ${escapeHtml(resetDesc)}</div>` : '') +
    `</div>`
  );
}

function renderAllModelsUsageHtml(usage) {
  const groups = getQuotaGroupsFromUsage(usage);
  if (groups.length === 0) {
    return `<div class="setting-row"><div class="setting-desc">사용량 캐시 데이터가 없습니다. 새로고침을 눌러 조회하세요.</div></div>`;
  }

  const groupBlocks = groups.map(group => {
    const rows = [];
    if (group.weekly) rows.push(renderQuotaBucketRowHtml('주간 한도', group.weekly));
    if (group.five_hour) rows.push(renderQuotaBucketRowHtml('5시간 한도', group.five_hour));
    if (rows.length === 0 && Array.isArray(group.buckets)) {
      group.buckets.forEach(b => {
        rows.push(renderQuotaBucketRowHtml(b.name || b.window || '한도', b));
      });
    }
    if (rows.length === 0) return '';
    return (
      `<div class="usage-group-block">` +
        `<div class="usage-group-header">` +
          `<span class="usage-group-name">${escapeHtml(group.name || '모델 그룹')}</span>` +
        `</div>` +
        `<div class="usage-bucket-list">${rows.join('')}</div>` +
      `</div>`
    );
  }).filter(Boolean);

  if (groupBlocks.length === 0) {
    return `<div class="setting-row"><div class="setting-desc">표시할 모델 사용량 정보가 없습니다.</div></div>`;
  }

  const relTime = formatAgyRelativeTime(usage.timestamp, usage.cached_at);
  const source = usage.source || 'agy CLI (/usage 캐시)';
  const metaHtml =
    `<div class="usage-meta-row">` +
      `<span>마지막 갱신: ${escapeHtml(relTime)}</span>` +
      `<span>출처: ${escapeHtml(source)}</span>` +
    `</div>`;

  return groupBlocks.join('') + metaHtml;
}

function renderAllModelsUsageTargets(usage) {
  const html = renderAllModelsUsageHtml(usage);
  ['settings-usage-list', 'modal-usage-list'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  });
}

function openAllUsageModal() {
  renderAllModelsUsageTargets(lastAgyUsageData);
  openModal('modal-all-usage');
  if (!lastAgyUsageData) {
    fetchAgyUsage(false);
  }
}

function openUsageInSettings() {
  closeModal('modal-all-usage', { skipHistoryBack: true });
  switchView('settings');
  setTimeout(() => {
    const el = document.getElementById('settings-group-usage');
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, 50);
}

async function refreshAllModelsUsage() {
  const btns = document.querySelectorAll('.js-usage-refresh-btn');
  btns.forEach(btn => {
    btn.disabled = true;
    btn.dataset.origText = btn.textContent;
    btn.textContent = '갱신 중...';
  });
  try {
    await fetchAgyUsage(true);
  } finally {
    btns.forEach(btn => {
      btn.disabled = false;
      btn.textContent = btn.dataset.origText || '새로고침';
    });
  }
}

function updateAvatarUsageBadge(usage) {
  lastAgyUsageData = usage || null;
  renderAllModelsUsageTargets(lastAgyUsageData);

  // 사이드바(데스크톱) + 상단바(모바일: 사이드바는 오프캔버스 드로어라 안 보임) 배지 모두 갱신
  const badges = document.querySelectorAll('.avatar-usage-badge');
  if (!badges.length) return;
  if (!usage || (!usage.five_hour && !usage.weekly && !usage.badge_text)) {
    badges.forEach(b => { b.style.display = 'none'; });
    return;
  }

  const items = [];

  // 5시간 세션 쿼터 (미니 슬림 바 + 퍼센트)
  // 자식 요소에 title 속성을 넣으면 상위 요소의 상세 툴팁이 가려지므로 상위 툴팁 단일화
  if (usage.five_hour && typeof usage.five_hour.pct === 'number') {
    const pct = Math.max(0, Math.min(100, Math.round(usage.five_hour.pct)));
    const cls = getQuotaStatusClass(pct);
    items.push(
      `<div class="quota-pill">` +
        `<span class="quota-tag">5h</span>` +
        `<span class="quota-track"><span class="quota-fill ${cls}" style="width:${pct}%"></span></span>` +
        `<span class="quota-num ${cls}">${pct}%</span>` +
      `</div>`
    );
  }

  // 주간 쿼터 (미니 슬림 바 + 퍼센트)
  if (usage.weekly && typeof usage.weekly.pct === 'number') {
    const pct = Math.max(0, Math.min(100, Math.round(usage.weekly.pct)));
    const cls = getQuotaStatusClass(pct);
    items.push(
      `<div class="quota-pill">` +
        `<span class="quota-tag">W</span>` +
        `<span class="quota-track"><span class="quota-fill ${cls}" style="width:${pct}%"></span></span>` +
        `<span class="quota-num ${cls}">${pct}%</span>` +
      `</div>`
    );
  }

  // 데이터 구조상 텍스트만 있는 경우 폴백
  if (items.length === 0 && usage.badge_text) {
    items.push(`<span class="quota-num">${escapeHtml(usage.badge_text)}</span>`);
  }

  if (items.length === 0) {
    badges.forEach(b => { b.style.display = 'none'; });
    return;
  }

  const html = items.join('');
  const tip = buildAgyUsageTooltip(usage);
  badges.forEach(badge => {
    badge.innerHTML = html;
    if (badge.getAttribute('data-topbar-hidden') === 'true') {
      badge.style.display = 'none';
    } else {
      badge.style.display = 'inline-flex';
    }
    badge.title = tip;
    // 마우스 호버 시 실시간 상대 시간 재계산 (1회 등록)
    if (!badge.dataset.hoverBound) {
      badge.dataset.hoverBound = 'true';
      badge.addEventListener('mouseenter', () => {
        if (lastAgyUsageData) badge.title = buildAgyUsageTooltip(lastAgyUsageData);
      });
    }
  });
}

let usagePollingTimer = null;
const USAGE_POLL_INTERVAL_MS = 45000; // 45초 주기 (30~60초 권고)

async function fetchAgyUsage(forceRefresh = false) {
  // 절전: 주기적 자동 폴링이고 문서가 비활성인 경우에만 스킵
  // 강제 갱신(forceRefresh)이거나 최초 로드 시에는 안드로이드 PWA 시작 시점의 hidden 여부와 무관하게 조회 진행
  if (!forceRefresh && document.hidden) return;
  try {
    const url = forceRefresh ? '/api/usage?refresh=1' : '/api/usage';
    const res = await fetch(url);
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.usage) {
      updateAvatarUsageBadge(data.usage);
    }
  } catch (_) {}
}

let _lastAppLifecycleSyncAt = 0;
function triggerAppLifecycleRoomSync(options = {}) {
  const opts = options || {};
  const minIntervalMs = typeof opts.minIntervalMs === 'number' ? opts.minIntervalMs : 3000;
  if (opts.includeUsage !== false && typeof fetchAgyUsage === 'function') {
    fetchAgyUsage(false);
  }
  const now = Date.now();
  if (!opts.force && (now - _lastAppLifecycleSyncAt) < minIntervalMs) {
    return Promise.resolve(false);
  }
  _lastAppLifecycleSyncAt = now;
  if (typeof loadChatRoomsFromServer === 'function') {
    return Promise.resolve(loadChatRoomsFromServer(false)).then(() => true).catch(() => false);
  }
  if (typeof syncRoomsWithServer === 'function') {
    return Promise.resolve(syncRoomsWithServer()).then(() => true).catch(() => false);
  }
  return Promise.resolve(false);
}

let usagePollingInitialized = false;
function initUsagePolling() {
  if (usagePollingInitialized) return;
  usagePollingInitialized = true;

  // 최초 로드 시 캐시 우선(SWR) 조회로 agy CLI 블로킹을 방지하고 만료 시 백그라운드 갱신
  fetchAgyUsage(false);

  if (usagePollingTimer) clearInterval(usagePollingTimer);
  usagePollingTimer = setInterval(() => {
    if (!document.hidden) {
      fetchAgyUsage(false);
    }
  }, USAGE_POLL_INTERVAL_MS);

  // 창 포커스 복원(focus)은 단일 디바운스 동기화 함수로 위임 (visibilitychange/pageshow 중복 방지)
  window.addEventListener('focus', () => {
    triggerAppLifecycleRoomSync({ includeUsage: true });
  });
}

if (typeof window.openRoom !== 'function') {
  window.openRoom = function(roomId, options) {
    if (typeof selectRoom === 'function') {
      return selectRoom(roomId, options);
    }
  };
}

function hideToast() {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.classList.remove('show');
  toast.classList.remove('clickable');
  if (toastTimer) {
    clearTimeout(toastTimer);
    toastTimer = null;
  }
}

function findRoomIdByTaskId(taskId) {
  if (!taskId) return null;
  const cleanId = String(taskId).trim();
  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const task = latestMasterTasks.find(t => t && (t.id === cleanId || t.taskId === cleanId));
    if (task && task.roomId) return task.roomId;
  }
  if (typeof chatRooms !== 'undefined' && Array.isArray(chatRooms)) {
    const room = chatRooms.find(r => r && (r.id === cleanId || r.taskId === cleanId));
    if (room && room.id) return room.id;
  }
  return null;
}

function showToast(msg, options = {}) {
  const toast = document.getElementById('toast');
  if (!toast) return;

  const opts = (typeof options === 'string') ? { type: options } : (options || {});
  let targetRoomId = opts.roomId || null;
  if (!targetRoomId && opts.taskId) {
    targetRoomId = findRoomIdByTaskId(opts.taskId);
  }

  const textMsg = String(msg || '').trim();
  if (!textMsg) return;

  // 상태 타입 파악 (success, error, warning, info)
  let statusType = opts.type || (opts.isError ? 'error' : null);
  if (!statusType) {
    const lower = textMsg.toLowerCase();
    if (lower.includes('실패') || lower.includes('오류') || lower.includes('에러') || lower.includes('error') || lower.includes('failed')) {
      statusType = 'error';
    } else if (lower.includes('경고') || lower.includes('주의') || lower.includes('warning')) {
      statusType = 'warning';
    } else if (lower.includes('완료') || lower.includes('성공') || lower.includes('저장') || lower.includes('복원') || lower.includes('연동 완료') || lower.includes('시작되었습니다')) {
      statusType = 'success';
    } else {
      statusType = 'info';
    }
  }

  toast.innerHTML = '';
  toast.className = ''; // 기존 상태 클래스 초기화
  toast.classList.add(`toast-${statusType}`);

  // 1. 상태별 SVG 아이콘 뱃지 박스
  const iconBox = document.createElement('div');
  iconBox.className = 'toast-icon-box';
  iconBox.setAttribute('aria-hidden', 'true');

  let iconSvg = '';
  if (statusType === 'error') {
    // Alert Circle
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="10" cy="10" r="8"></circle>
      <line x1="10" y1="6" x2="10" y2="10"></line>
      <line x1="10" y1="14" x2="10.01" y2="14"></line>
    </svg>`;
  } else if (statusType === 'warning') {
    // Triangle Alert
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M10.29 2.86L18.7 16.71c.36.6.01 1.29-.68 1.29H1.98c-.69 0-1.04-.69-.68-1.29L9.71 2.86a.79.79 0 0 1 1.38 0z"></path>
      <line x1="10" y1="8" x2="10" y2="12"></line>
      <line x1="10" y1="15" x2="10.01" y2="15"></line>
    </svg>`;
  } else if (statusType === 'success') {
    // Check
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="16 6 8.5 13.5 4 9"></polyline>
    </svg>`;
  } else {
    // Info / General
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="10" cy="10" r="8"></circle>
      <line x1="10" y1="14" x2="10" y2="10"></line>
      <line x1="10" y1="7" x2="10.01" y2="7"></line>
    </svg>`;
  }
  iconBox.innerHTML = iconSvg;
  toast.appendChild(iconBox);

  // 2. 텍스트 컨텐트 영역
  const contentEl = document.createElement('div');
  contentEl.className = 'toast-content';

  const msgEl = document.createElement('span');
  msgEl.className = 'toast-message';
  msgEl.textContent = textMsg;
  contentEl.appendChild(msgEl);
  toast.appendChild(contentEl);

  // 3. 액션 그룹 (이동 뱃지 + 닫기 버튼)
  const actionsEl = document.createElement('div');
  actionsEl.className = 'toast-actions';

  const hasTargetRoom = Boolean(targetRoomId);
  if (hasTargetRoom) {
    const actionBadge = document.createElement('span');
    actionBadge.className = 'toast-action-badge';
    actionBadge.innerHTML = `<span>이동</span><svg class="toast-action-arrow" viewBox="0 0 16 16" fill="none" stroke="currentColor" style="width: 11px; height: 11px;"><path d="M6 12L10 8L6 4" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    actionsEl.appendChild(actionBadge);
    toast.classList.add('clickable');
    toast.title = '클릭하여 해당 대화방으로 이동';
  } else {
    toast.classList.remove('clickable');
    toast.removeAttribute('title');
  }

  // 닫기(X) 버튼 추가 — 방 이동 없이 토스트만 닫히도록 이벤트 버블링 분리(stopPropagation)
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'toast-close-btn';
  closeBtn.setAttribute('aria-label', '닫기');
  closeBtn.innerHTML = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4l8 8M12 4l-8 8"></path></svg>`;
  closeBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    hideToast();
  });
  actionsEl.appendChild(closeBtn);

  toast.appendChild(actionsEl);

  // 토스트 본체 클릭 이벤트 — 하위 방이면 우측 스레드 미리보기 우선, 일반 방이면 화면 전환
  toast.onclick = (e) => {
    if (hasTargetRoom) {
      const targetRoom = typeof getRoomById === 'function' ? getRoomById(targetRoomId) : null;
      if (targetRoom && targetRoom.parentAgentId && typeof openThreadPanel === 'function') {
        openThreadPanel(null, targetRoomId, targetRoom.title || '하위 작업');
      } else if (typeof selectRoom === 'function') {
        selectRoom(targetRoomId);
      } else if (typeof openRoom === 'function') {
        openRoom(targetRoomId);
      }
      hideToast();
    } else if (typeof opts.onClick === 'function') {
      opts.onClick(e);
      hideToast();
    }
  };

  toast.classList.add('show');

  const duration = typeof opts.duration === 'number' ? opts.duration : (hasTargetRoom ? 4500 : 2800);
  if (toastTimer) clearTimeout(toastTimer);

  let remainingMs = duration;
  let timerStart = Date.now();

  const startTimer = (ms) => {
    toastTimer = setTimeout(() => {
      hideToast();
    }, ms);
    timerStart = Date.now();
    remainingMs = ms;
  };

  startTimer(duration);

  // 마우스 호버 시 사라지지 않도록 일시정지, 마우스 나갈 때 재개
  toast.onmouseenter = () => {
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
      remainingMs -= (Date.now() - timerStart);
      if (remainingMs < 1000) remainingMs = 1000;
    }
  };

  toast.onmouseleave = () => {
    if (toast.classList.contains('show')) {
      startTimer(remainingMs);
    }
  };
}

function copyToClipboard(text, label, raw = false) {
  if (!text || text === '조회 중...') return;
  const cleanText = raw
    ? String(text).trim()
    : String(text).replace(/\s*\(.*?\)\s*/g, '').trim();
  if (!cleanText) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cleanText).then(() => {
      showToast((label ? label + ' ' : '') + '복사됨');
    }).catch(() => fallbackCopyText(cleanText, label));
  } else {
    fallbackCopyText(cleanText, label);
  }
}

function copyFileLinkPath(btn) {
  const path = btn && btn.getAttribute('data-path');
  if (path) copyToClipboard(path, '파일 경로가', true);
}

function fallbackCopyText(text, label) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand('copy');
    showToast((label ? label + ' ' : '') + '복사됨');
  } catch (_) {
    showToast('복사에 실패했습니다.');
  }
  document.body.removeChild(ta);
}
