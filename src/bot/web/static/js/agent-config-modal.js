// ─── 에이전트 레벨 설정 & 하위 채팅 프롬프트 투명 관리 / 신규 커스텀 에이전트 생성 ───
let currentAgentConfigTab = 'edit'; // 'edit' | 'preview'
let agentPromptPreviewTimer = null;

function syncAgentConfigsState(agentsList, orchestratorIds = null) {
  if (Array.isArray(agentsList)) {
    agentConfigs = agentsList.filter(a => a && typeof a === 'object' && a.id);
  }
  const nextOrchIds = new Set([CORE_ROOM_ID, EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID, EXPERT_CODING_ROOM_ID]);
  if (Array.isArray(orchestratorIds)) {
    orchestratorIds.forEach(id => {
      if (id) nextOrchIds.add(String(id).trim());
    });
  }
  if (Array.isArray(agentConfigs)) {
    agentConfigs.forEach(a => {
      if (a && a.id) nextOrchIds.add(String(a.id).trim());
    });
  }
  ORCHESTRATOR_ROOM_IDS = Array.from(nextOrchIds);

  ensureCoreRoom();
  updateCoreAgentSlotUi();
  if (typeof renderMsbMemoryAgentTabs === 'function') {
    renderMsbMemoryAgentTabs();
  }
  if (typeof renderRoomList === 'function') {
    renderRoomList();
  }
  if (typeof renderExpertProfilesInSettings === 'function') {
    renderExpertProfilesInSettings();
  }
  if (typeof updateSessionBar === 'function') {
    updateSessionBar({ skipMasterUi: true });
  }
}

async function loadAgentConfigsFromServer() {
  try {
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn('/api/orchestrator/agents', {}, 2500);
    const data = await res.json();
    if (data && data.ok && Array.isArray(data.agents)) {
      syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
    }
  } catch (err) {
    console.warn('에이전트 설정 목록 로드 실패:', err);
  }
}

function getModelOptionsHtmlForAgentConfig(selectedModel) {
  const serverModel = (serverStatus && serverStatus.model) || 'gemini-helium';
  let modelsList = [];
  if (serverStatus && Array.isArray(serverStatus.availableModels) && serverStatus.availableModels.length > 0) {
    modelsList = serverStatus.availableModels.filter(m => !isDeprecatedHydrogenModel(m));
  } else {
    modelsList = [
      { id: 'gemini-helium', label: 'Gemini Helium' },
      { id: 'gemini-4-carbon', label: 'Gemini 4 Carbon' },
      { id: 'gemini-4-neon', label: 'Gemini 4 Neon' }
    ];
  }

  const currentGlobalLabel = (() => {
    const foundGlobal = modelsList.find(m => m.id === serverModel);
    return foundGlobal ? (foundGlobal.label || foundGlobal.id) : serverModel;
  })();

  const cleanSel = (selectedModel !== undefined && selectedModel !== null) ? String(selectedModel).trim() : '';
  const isGlobalInherit = !cleanSel;

  let html = `<option value="" ${isGlobalInherit ? 'selected' : ''}>글로벌 모델 따름 (${escapeHtml(currentGlobalLabel)})</option>`;
  let found = isGlobalInherit;

  for (const m of modelsList) {
    const isSel = !isGlobalInherit && (m.id === cleanSel);
    if (isSel) found = true;
    html += `<option value="${escapeHtml(m.id)}" ${isSel ? 'selected' : ''}>${escapeHtml(m.label || m.id)}</option>`;
  }
  if (!isGlobalInherit && !found && cleanSel) {
    html += `<option value="${escapeHtml(cleanSel)}" selected>${escapeHtml(cleanSel)}</option>`;
  }
  return html;
}

function getAgentMonolineIconSvg(agentId, className = 'i') {
  if (agentId === CORE_ROOM_ID || agentId === 'master') {
    return `<svg class="${className}" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/><line x1="12" y1="3" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="21"/><line x1="3" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="21" y2="12"/></svg>`;
  }
  if (agentId === EXPERT_GENERAL_ROOM_ID || agentId === 'general') {
    return `<svg class="${className}" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>`;
  }
  if (agentId === EXPERT_VAULT_ROOM_ID || agentId === 'second_brain') {
    return `<svg class="${className}" viewBox="0 0 24 24"><path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 4.44-2.04"/><path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-4.44-2.04"/></svg>`;
  }
  if (agentId === EXPERT_CODING_ROOM_ID || agentId === 'bot_dev') {
    return `<svg class="${className}" viewBox="0 0 24 24"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`;
  }
  return `<svg class="${className}" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="10" rx="2"/><circle cx="12" cy="5" r="2"/><path d="M12 7v4"/><line x1="8" y1="16" x2="8" y2="16"/><line x1="16" y1="16" x2="16" y2="16"/></svg>`;
}

function getDescendantAgentIds(targetId) {
  const descendants = new Set();
  const queue = [targetId];
  while (queue.length > 0) {
    const cur = queue.shift();
    for (const a of (agentConfigs || [])) {
      if (a && a.id && a.parentAgentId === cur && !descendants.has(a.id)) {
        descendants.add(a.id);
        queue.push(a.id);
      }
    }
  }
  return descendants;
}

function renderAgentConfigSelectorBar(activeId) {
  const bar = document.getElementById('agent-cfg-selector-bar');
  if (!bar) return;
  const list = Array.isArray(agentConfigs) && agentConfigs.length > 0
    ? agentConfigs
    : [
        { id: CORE_ROOM_ID, name: '마스터 오케스트레이터', builtin: true },
        { id: EXPERT_GENERAL_ROOM_ID, name: '일반 대화', builtin: true },
        { id: EXPERT_VAULT_ROOM_ID, name: '세컨브레인', builtin: true },
        { id: EXPERT_CODING_ROOM_ID, name: '봇개발', builtin: true },
      ];

  const chipsHtml = list.map(a => {
    const isSel = (activeId && a.id === activeId);
    const safeId = escapeHtml(a.id);
    const name = escapeHtml(a.name || a.id);
    const iconHtml = getAgentMonolineIconSvg(a.id);
    return `
      <button type="button" class="agent-cfg-chip ${isSel ? 'active' : ''}" onclick="openAgentConfigModal('${safeId}')">
        <span class="agent-cfg-chip-icon">${iconHtml}</span>
        <span>${name}</span>
      </button>
    `;
  }).join('');

  const isNewMode = !activeId;
  const addBtnHtml = `
    <button type="button" class="agent-cfg-chip is-new ${isNewMode ? 'active' : ''}" onclick="openAgentConfigModal(null)">
      <svg class="i" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
      <span>새 에이전트 추가</span>
    </button>
  `;
  bar.innerHTML = chipsHtml + addBtnHtml;
}

function populateAgentConfigForm(targetAgentId = null) {
  editingAgentId = targetAgentId ? String(targetAgentId).trim() : null;
  const cfg = editingAgentId ? getAgentConfigById(editingAgentId) : null;
  const isBuiltin = Boolean(cfg && cfg.builtin) || [CORE_ROOM_ID, EXPERT_GENERAL_ROOM_ID, EXPERT_VAULT_ROOM_ID, EXPERT_CODING_ROOM_ID].includes(editingAgentId);

  renderAgentConfigSelectorBar(editingAgentId);

  const avatarEl = document.getElementById('agent-cfg-modal-avatar');
  const titleEl = document.getElementById('agent-cfg-modal-title');
  const subEl = document.getElementById('agent-cfg-modal-subtitle');

  const defaultVaultDir = (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) || '';

  const formVals = cfg ? {
    id: cfg.id,
    name: cfg.name || '',
    emoji: cfg.emoji || '',
    parentAgentId: cfg.parentAgentId || CORE_ROOM_ID,
    roleDescription: cfg.roleDescription || '',
    workdir: cfg.workdir || defaultVaultDir,
    addDirs: Array.isArray(cfg.addDirs) ? cfg.addDirs : [],
    model: cfg.model || '',
    effort: cfg.effort || 'medium',
    childModel: cfg.childModel || '',
    childEffort: cfg.childEffort || cfg.effort || 'medium',
    injectChildTemplate: cfg.injectChildTemplate !== false,
    delegationMode: cfg.delegationMode || 'pure_orchestrator',
    canSpawnChildren: cfg.canSpawnChildren !== false,
    childPromptTemplate: cfg.childPromptTemplate || '',
    systemPrompt: cfg.systemPrompt || '',
  } : {
    id: '',
    name: '',
    emoji: '',
    parentAgentId: CORE_ROOM_ID,
    roleDescription: '',
    workdir: defaultVaultDir,
    addDirs: [],
    model: '',
    effort: 'medium',
    childModel: '',
    childEffort: 'medium',
    injectChildTemplate: true,
    delegationMode: 'pure_orchestrator',
    canSpawnChildren: true,
    childPromptTemplate: `[하위 워커 동작 규칙]\n1. 지정된 작업 디렉토리 내에서 요청된 과업을 정확하고 신속하게 수행하라.\n2. 결론과 핵심 수치를 첫 줄에 두괄식으로 요약하여 보고하라.`,
    systemPrompt: `# 전문 에이전트 지침\n\n너는 oshyun-bot의 전문 에이전트다.\n\n## 행동 원칙\n1. 사용자의 실무 과업 및 위임 지시(~시켜, ~해줘, ~작성해봐, 위임해, 스폰해 등) 접수 시 즉시 하위 세션(session-ctl spawn)으로 비동기 위임하라.\n2. 사전 탐색(파일 열람/검색)으로 세션을 블로킹하지 말고 도구 호출 단 1회로 즉시 스폰한 뒤 착수 보고 후 턴을 종료하라.\n3. 단순 인사나 상태 확인에 한해서만 1초 내에 직접 응답하라.\n4. 사용자에게 항상 명확하고 간결하게 핵심 결론부터 한국어로 보고한다.`,
  };

  if (avatarEl) {
    if (!editingAgentId) {
      avatarEl.innerHTML = `<svg class="i" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
    } else {
      avatarEl.innerHTML = getAgentMonolineIconSvg(editingAgentId);
    }
  }

  if (titleEl) {
    titleEl.textContent = editingAgentId
      ? `${formVals.name || editingAgentId} 프로필 설정`
      : '새 전문가 프로필 추가';
  }
  const profileBar = document.getElementById('agent-cfg-profile-bar');
  const openRoomBtn = document.getElementById('btn-agent-cfg-open-room');
  if (profileBar) {
    profileBar.style.display = editingAgentId ? 'flex' : 'none';
  }
  if (openRoomBtn) {
    openRoomBtn.style.display = (editingAgentId && editingAgentId !== CORE_ROOM_ID) ? 'inline-flex' : 'none';
  }
  if (subEl) {
    if (editingAgentId) {
      let typeBadge;
      if (editingAgentId === CORE_ROOM_ID) {
        typeBadge = `<span class="agent-cfg-type-pill master">마스터 오케스트레이터</span>`;
      } else {
        const parentCfg = getAgentConfigById(formVals.parentAgentId);
        const parentName = parentCfg ? (parentCfg.name || formVals.parentAgentId) : '마스터';
        typeBadge = `<span class="agent-cfg-type-pill expert">소속: ${escapeHtml(parentName)} 산하</span>`;
      }
      subEl.innerHTML = `
        <span class="agent-cfg-id-badge">${escapeHtml(editingAgentId)}</span>
        ${typeBadge}
        <span class="agent-cfg-sub-desc">하위 세션 스폰 시 결합되는 프롬프트와 동작 정책을 투명하게 제어합니다</span>
      `;
    } else {
      subEl.innerHTML = `
        <span class="agent-cfg-type-pill new">신규 생성</span>
        <span class="agent-cfg-sub-desc">새로운 전문 에이전트의 역할, 작업 경로, 하위 세션 전달 프롬프트를 정의합니다</span>
      `;
    }
  }

  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val !== undefined && val !== null ? String(val) : '';
  };

  setVal('agent-cfg-id', formVals.id);
  const idInput = document.getElementById('agent-cfg-id');
  if (idInput) {
    idInput.value = formVals.id || '';
    idInput.readOnly = Boolean(editingAgentId);
  }
  setVal('agent-cfg-name', formVals.name);
  setVal('agent-cfg-role', formVals.roleDescription);
  setVal('agent-cfg-workdir', formVals.workdir);
  const addDirsText = Array.isArray(formVals.addDirs) ? formVals.addDirs.join('\n') : (formVals.addDirs || '');
  setVal('agent-cfg-add-dirs', addDirsText);
  setVal('agent-cfg-child-prompt', formVals.childPromptTemplate);
  setVal('agent-cfg-sys-prompt', formVals.systemPrompt);

  const parentSel = document.getElementById('agent-cfg-parent');
  if (parentSel) {
    if (editingAgentId === CORE_ROOM_ID) {
      parentSel.innerHTML = `<option value="">(최상위 루트 오케스트레이터)</option>`;
      parentSel.value = '';
      parentSel.disabled = true;
    } else {
      const forbiddenIds = editingAgentId ? getDescendantAgentIds(editingAgentId) : new Set();
      if (editingAgentId) forbiddenIds.add(editingAgentId);

      const parentOptions = [
        `<option value="${CORE_ROOM_ID}">마스터 직속 (${CORE_ROOM_ID})</option>`
      ];

      (agentConfigs || []).forEach(a => {
        if (!a || !a.id || a.id === CORE_ROOM_ID || forbiddenIds.has(a.id)) return;
        const label = `${a.name || a.id} 산하 (${a.id})`;
        parentOptions.push(`<option value="${escapeHtml(a.id)}">${escapeHtml(label)}</option>`);
      });

      parentSel.innerHTML = parentOptions.join('');
      parentSel.value = formVals.parentAgentId || CORE_ROOM_ID;
      parentSel.disabled = isBuiltin;
    }
  }

  const modelSel = document.getElementById('agent-cfg-model');
  if (modelSel) {
    modelSel.innerHTML = getModelOptionsHtmlForAgentConfig(formVals.model);
    modelSel.value = formVals.model;
  }
  const childModelSel = document.getElementById('agent-cfg-child-model');
  if (childModelSel) {
    childModelSel.innerHTML = getModelOptionsHtmlForAgentConfig(formVals.childModel);
    childModelSel.value = formVals.childModel;
  }
  setVal('agent-cfg-effort', formVals.effort);
  setVal('agent-cfg-child-effort', formVals.childEffort);

  const injectChk = document.getElementById('agent-cfg-inject-child');
  if (injectChk) injectChk.checked = Boolean(formVals.injectChildTemplate);

  setVal('agent-cfg-delegation-mode', formVals.delegationMode || 'pure_orchestrator');
  const canSpawnChk = document.getElementById('agent-cfg-can-spawn');
  if (canSpawnChk) {
    canSpawnChk.checked = Boolean(formVals.canSpawnChildren);
    canSpawnChk.disabled = (formVals.delegationMode === 'pure_orchestrator');
  }

  const subWrap = document.getElementById('agent-cfg-sub-experts-wrap');
  const subList = document.getElementById('agent-cfg-sub-experts-list');
  if (subWrap && subList) {
    const descIds = editingAgentId ? getDescendantAgentIds(editingAgentId) : new Set();
    const descAgents = (agentConfigs || []).filter(a => a && descIds.has(a.id));
    if (descAgents.length > 0) {
      subWrap.style.display = 'block';
      subList.innerHTML = descAgents.map(a => (
        `<button type="button" class="btn xs ghost" style="display:inline-flex;align-items:center;gap:5px;border:1px solid var(--border);background:var(--bg);color:var(--text);" onclick="openAgentConfigModal('${escapeHtml(a.id)}')">` +
        `<span class="agent-cfg-chip-icon">${getAgentMonolineIconSvg(a.id)}</span>` +
        `<span>${escapeHtml(a.name || a.id)}</span>` +
        `<span style="color:var(--text-3);font-size:11px;">(${escapeHtml(a.id)})</span>` +
        `</button>`
      )).join('');
    } else {
      subWrap.style.display = 'none';
      subList.innerHTML = '';
    }
  }

  const resetBtn = document.getElementById('btn-agent-cfg-reset-builtin');
  if (resetBtn) resetBtn.style.display = isBuiltin ? 'inline-flex' : 'none';

  const delBtn = document.getElementById('btn-agent-cfg-delete-custom');
  if (delBtn) delBtn.style.display = (editingAgentId && editingAgentId !== CORE_ROOM_ID) ? 'inline-flex' : 'none';

  const saveBtn = document.getElementById('btn-agent-cfg-save');
  if (saveBtn) saveBtn.textContent = editingAgentId ? '설정 저장' : '새 에이전트 생성';

  refreshAgentPromptPreview();
}

async function openAgentConfigModal(agentId = null, event = null) {
  if (event && typeof event.stopPropagation === 'function') {
    event.stopPropagation();
  }
  if (!Array.isArray(agentConfigs) || agentConfigs.length === 0) {
    await loadAgentConfigsFromServer();
  }
  const modal = document.getElementById('modal-agent-config');
  if (modal) modal.style.display = 'flex';
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('modal-agent-config', {
      close: (opts) => closeAgentConfigModal({ ...(opts || {}), fromManager: true }),
    });
  }
  switchAgentConfigTab('edit');
  populateAgentConfigForm(agentId);
}

function openCurrentRoomAgentConfigModal() {
  let targetId = CORE_ROOM_ID;
  if (currentRoomId && isOrchestratorAgentRoomId(currentRoomId)) {
    targetId = currentRoomId;
  } else {
    const curRoom = getCurrentRoom();
    if (curRoom && curRoom.parentAgentId && isOrchestratorAgentRoomId(curRoom.parentAgentId)) {
      targetId = curRoom.parentAgentId;
    }
  }
  openAgentConfigModal(targetId);
}

function closeAgentConfigModal(options = {}) {
  const modal = document.getElementById('modal-agent-config');
  if (modal) modal.style.display = 'none';
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('modal-agent-config', options);
  }
}

function openExpertMemoryFromProfile(event, agentId) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  if (typeof closeRoomDrawer === 'function') closeRoomDrawer({ skipHistoryBack: true });
  const targetId = agentId || CORE_ROOM_ID;
  const scope = (typeof getMemoryScopeForAgentRoomId === 'function' ? getMemoryScopeForAgentRoomId(targetId) : null) || 'master';
  if (typeof openMasterMemoryInspector === 'function') {
    openMasterMemoryInspector(scope);
  }
}

function openEditingAgentMemory() {
  if (!editingAgentId) return;
  const targetId = editingAgentId;
  closeAgentConfigModal({ skipHistoryBack: true });
  openExpertMemoryFromProfile(null, targetId);
}

function openEditingAgentSchedules() {
  if (!editingAgentId) return;
  const targetId = editingAgentId;
  closeAgentConfigModal({ skipHistoryBack: true });
  if (typeof openAutomationForAgent === 'function') {
    openAutomationForAgent(targetId);
  } else if (typeof switchView === 'function') {
    switchView('automation');
  }
}

function resetEditingAgentSession() {
  if (!editingAgentId) return;
  if (typeof resetCoreOrchestratorRoom === 'function') {
    resetCoreOrchestratorRoom(null, editingAgentId);
  }
}

function openEditingAgentOriginalRoom() {
  if (!editingAgentId) return;
  const targetId = editingAgentId;
  if (typeof openOriginalSubRoom === 'function') {
    openOriginalSubRoom(targetId);
  } else {
    closeAgentConfigModal({ skipHistoryBack: true });
    if (typeof selectRoom === 'function') selectRoom(targetId);
  }
}

function switchAgentConfigTab(tabName) {
  currentAgentConfigTab = (tabName === 'preview') ? 'preview' : 'edit';
  const editBtn = document.getElementById('tab-agent-cfg-edit');
  const prevBtn = document.getElementById('tab-agent-cfg-preview');
  const editPane = document.getElementById('agent-cfg-pane-edit');
  const prevPane = document.getElementById('agent-cfg-pane-preview');

  if (editBtn) editBtn.classList.toggle('active', currentAgentConfigTab === 'edit');
  if (prevBtn) prevBtn.classList.toggle('active', currentAgentConfigTab === 'preview');
  if (editPane) editPane.style.display = currentAgentConfigTab === 'edit' ? 'block' : 'none';
  if (prevPane) prevPane.style.display = currentAgentConfigTab === 'preview' ? 'block' : 'none';

  if (currentAgentConfigTab === 'preview') {
    refreshAgentPromptPreview();
  }
}

function setAgentConfigWorkdirPreset(preset) {
  const workdirInput = document.getElementById('agent-cfg-workdir');
  if (!workdirInput) return;
  if (preset === 'code') {
    workdirInput.value = (serverStatus && (serverStatus.codeDir || serverStatus.codedir || serverStatus.vaultDir)) || '';
  } else {
    workdirInput.value = (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) || '';
  }
  onAgentConfigFieldInput();
}

function addAgentConfigDirPreset(preset) {
  const textarea = document.getElementById('agent-cfg-add-dirs');
  if (!textarea) return;
  let targetPath = '';
  if (preset === 'scripts') {
    const rootPath = (serverStatus && (serverStatus.codeDir || serverStatus.codedir)) || '';
    targetPath = rootPath ? `${rootPath.replace(/\/+$/, '')}/scripts` : 'scripts';
  } else if (preset === 'vault') {
    targetPath = (serverStatus && (serverStatus.vaultDir || serverStatus.workdir)) || '';
  } else if (preset === 'code') {
    targetPath = (serverStatus && (serverStatus.codeDir || serverStatus.codedir)) || '';
  }
  if (!targetPath) return;

  const currentLines = textarea.value.split('\n').map(s => s.trim()).filter(Boolean);
  if (!currentLines.includes(targetPath)) {
    currentLines.push(targetPath);
    textarea.value = currentLines.join('\n');
    onAgentConfigFieldInput();
  }
}

function collectAgentConfigFormDraft() {
  const idVal = (document.getElementById('agent-cfg-id')?.value || '').trim();
  const nameVal = (document.getElementById('agent-cfg-name')?.value || '').trim();
  const existingCfg = editingAgentId ? getAgentConfigById(editingAgentId) : null;
  const emojiVal = '';
  const parentVal = (document.getElementById('agent-cfg-parent')?.value || '').trim();
  const roleVal = (document.getElementById('agent-cfg-role')?.value || '').trim();
  const workdirVal = (document.getElementById('agent-cfg-workdir')?.value || '').trim();
  const addDirsRaw = (document.getElementById('agent-cfg-add-dirs')?.value || '');
  const addDirsList = addDirsRaw.split('\n').map(s => s.trim()).filter(s => s.length > 0 && !s.startsWith('#'));
  const modelVal = (document.getElementById('agent-cfg-model')?.value || '').trim();
  const effortVal = (document.getElementById('agent-cfg-effort')?.value || 'medium').trim();
  const childModelVal = (document.getElementById('agent-cfg-child-model')?.value || '').trim();
  const childEffortVal = (document.getElementById('agent-cfg-child-effort')?.value || effortVal).trim();
  const injectChild = Boolean(document.getElementById('agent-cfg-inject-child')?.checked);
  const delegationMode = (document.getElementById('agent-cfg-delegation-mode')?.value || 'pure_orchestrator').trim();
  const canSpawnChildren = delegationMode === 'pure_orchestrator'
    ? true
    : Boolean(document.getElementById('agent-cfg-can-spawn')?.checked);
  const childPrompt = document.getElementById('agent-cfg-child-prompt')?.value || '';
  const sysPrompt = document.getElementById('agent-cfg-sys-prompt')?.value || '';

  return {
    id: idVal || editingAgentId || '',
    name: nameVal,
    emoji: emojiVal,
    parentAgentId: idVal === CORE_ROOM_ID ? null : (parentVal || CORE_ROOM_ID),
    roleDescription: roleVal,
    workdir: workdirVal,
    addDirs: addDirsList,
    model: modelVal || null,
    effort: effortVal,
    childModel: childModelVal || null,
    childEffort: childEffortVal,
    injectChildTemplate: injectChild,
    delegationMode: delegationMode,
    canSpawnChildren: canSpawnChildren,
    childPromptTemplate: childPrompt,
    systemPrompt: sysPrompt,
  };
}

function onAgentConfigDelegationModeChange() {
  const mode = (document.getElementById('agent-cfg-delegation-mode')?.value || 'pure_orchestrator').trim();
  const canSpawnChk = document.getElementById('agent-cfg-can-spawn');
  if (canSpawnChk) {
    if (mode === 'pure_orchestrator') {
      canSpawnChk.checked = true;
      canSpawnChk.disabled = true;
    } else if (mode === 'direct') {
      canSpawnChk.checked = false;
      canSpawnChk.disabled = false;
    } else {
      canSpawnChk.checked = true;
      canSpawnChk.disabled = false;
    }
  }
  onAgentConfigFieldInput();
}

function onAgentConfigFieldInput() {
  const draft = collectAgentConfigFormDraft();
  const avatarEl = document.getElementById('agent-cfg-modal-avatar');
  if (avatarEl) {
    if (!editingAgentId) {
      avatarEl.innerHTML = `<svg class="i" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
    } else {
      avatarEl.innerHTML = getAgentMonolineIconSvg(editingAgentId);
    }
  }

  if (agentPromptPreviewTimer) clearTimeout(agentPromptPreviewTimer);
  agentPromptPreviewTimer = setTimeout(() => {
    refreshAgentPromptPreview();
  }, 150);
}

async function refreshAgentPromptPreview() {
  const draft = collectAgentConfigFormDraft();
  const sampleTask = (document.getElementById('agent-cfg-preview-sample')?.value || '').trim()
    || '이번 달 지출 내역을 점검하고 특이사항을 요약해줘.';

  const badgeEl = document.getElementById('agent-preview-inject-badge');
  if (badgeEl) {
    const active = Boolean(draft.injectChildTemplate && draft.childPromptTemplate.trim());
    badgeEl.textContent = active ? '하위 지침 자동 주입 ON' : '원문 지시만 전달 (주입 OFF)';
    badgeEl.classList.toggle('is-off', !active);
  }

  try {
    const res = await fetch('/api/orchestrator/agents/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agentId: draft.id || CORE_ROOM_ID,
        sampleTask: sampleTask,
        draft: draft,
      })
    });
    const data = await res.json();
    if (data && data.ok && data.preview) {
      const p = data.preview;
      const assembledEl = document.getElementById('agent-preview-assembled-prompt');
      if (assembledEl) assembledEl.textContent = p.assembledChildUserPrompt || '';

      const cliEl = document.getElementById('agent-preview-cli-cmd');
      if (cliEl) {
        cliEl.textContent = [
          `# 1) 상위 에이전트가 하위 세션을 스폰할 때 호출하는 명령:`,
          p.spawnCliExample || '',
          ``,
          `# 2) 백엔드 에이전트 엔진이 실제 실행하는 하위 세션 CLI:`,
          p.childCliInvocation || '',
          `# 작업 디렉토리(cwd): ${p.childWorkdir || draft.workdir || ''}`,
          `# 기본 모델/Effort: ${p.childModel || draft.childModel} (${p.childEffort || draft.childEffort})`,
        ].join('\n');
      }

      const sysEl = document.getElementById('agent-preview-agent-sys');
      if (sysEl) sysEl.textContent = p.agentRuntimeSystemPrompt || draft.systemPrompt || '';
    }
  } catch (err) {
    console.warn('프롬프트 미리보기 조회 실패:', err);
  }
}

function copyAgentPreviewAssembledPrompt() {
  const el = document.getElementById('agent-preview-assembled-prompt');
  if (el && el.textContent) {
    copyToClipboard(el.textContent, '하위 채팅 조립 프롬프트가', true);
  }
}

async function saveAgentConfigModal() {
  const draft = collectAgentConfigFormDraft();
  if (!draft.name) {
    showToast('에이전트 이름을 입력해 주세요.');
    document.getElementById('agent-cfg-name')?.focus();
    return;
  }

  const saveBtn = document.getElementById('btn-agent-cfg-save');
  if (saveBtn) saveBtn.disabled = true;

  try {
    const res = await fetch('/api/orchestrator/agents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        action: 'upsert',
        ...draft,
      })
    });
    const data = await res.json();
    if (data && data.ok && data.agent) {
      syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
      populateAgentConfigForm(data.agent.id);
      showToast(`'${data.agent.name}' 에이전트 설정이 저장되었습니다.`);
    } else {
      showToast('저장 실패: ' + ((data && data.error) || '알 수 없는 오류'));
    }
  } catch (err) {
    showToast('저장 요청 중 오류: ' + (err.message || String(err)));
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function resetCurrentBuiltinAgentConfig() {
  if (!editingAgentId) return;
  const cfg = getAgentConfigById(editingAgentId);
  const label = (cfg && cfg.name) || editingAgentId;
  openConfirmModal(
    '에이전트 설정 초기값 복원',
    `'${label}' 에이전트의 역할, 모델, 시스템 지침 및 하위 채팅 프롬프트 템플릿을 모두 초기 기본값으로 되돌리시겠습니까?`,
    '기본값 복원',
    async () => {
      try {
        const res = await fetch('/api/orchestrator/agents', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action: 'reset',
            agentId: editingAgentId,
          })
        });
        const data = await res.json();
        if (data && data.ok && data.agent) {
          syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
          populateAgentConfigForm(data.agent.id);
          if (typeof updateRoomConfigBar === 'function') {
            updateRoomConfigBar();
          }
          showToast(`'${data.agent.name}' 설정을 초기 기본값으로 복원했습니다.`);
        } else {
          showToast('복원 실패: ' + ((data && data.error) || '오류'));
        }
      } catch (err) {
        showToast('복원 중 오류: ' + err.message);
      }
    }
  );
}

async function deleteCurrentCustomAgentConfig() {
  if (!editingAgentId) return;
  const cfg = getAgentConfigById(editingAgentId);
  if (!cfg || editingAgentId === CORE_ROOM_ID) {
    showToast('마스터 에이전트(__core__)는 삭제할 수 없습니다.');
    return;
  }
  const targetId = editingAgentId;
  const label = cfg.name || targetId;
  openConfirmModal(
    '에이전트 삭제',
    `'${label}'(${targetId}) 에이전트를 삭제하시겠습니까?\n(등록된 지침과 설정이 제거되며, 산하 대화방 및 하위 에이전트는 마스터 직속으로 안전하게 보존됩니다)`,
    '에이전트 삭제',
    async () => {
      try {
        const res = await fetch('/api/orchestrator/agents/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            agentId: targetId,
            deleteRoom: true,
          })
        });
        const data = await res.json();
        if (data && data.ok) {
          chatRooms = chatRooms.filter(r => r && r.id !== targetId);
          syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
          if (currentRoomId === targetId) {
            selectRoom(CORE_ROOM_ID);
          }
          closeAgentConfigModal();
          showToast(`'${label}' 에이전트가 삭제되었습니다.`);
        } else {
          showToast('삭제 실패: ' + ((data && data.error) || '오류'));
        }
      } catch (err) {
        showToast('삭제 중 오류: ' + err.message);
      }
    }
  );
}
