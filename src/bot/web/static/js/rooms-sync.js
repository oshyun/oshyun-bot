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
      if ([CORE_ROOM_ID, EXPERT_VAULT_ROOM_ID, EXPERT_CODING_ROOM_ID].includes(cfg.id)) continue;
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
    { id: CORE_ROOM_ID, name: '마스터', shortName: '마스터', roleDescription: '모든 하위 에이전트 및 채팅방을 총괄 조율하는 마스터 에이전트', color: '#10b981', builtin: true },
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
  if (!r) return CORE_ROOM_ID;
  const p = String(r.parentAgentId || '').trim();
  if (p && agentIdSet && agentIdSet.has(p)) return p;
  return CORE_ROOM_ID;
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
      if (!alreadyLoaded) focusChatInput({ isInitialLoad: true });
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
      focusChatInput({ isInitialLoad: true });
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
