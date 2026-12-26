// ─── 대화방 AI 모델·추론 강도 설정 팝오버 및 모델 표시 정규화 ───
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
