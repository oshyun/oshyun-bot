// ─── 상태 및 설정 ───
function applyStatusPayload(data) {
  if (!data) return;
  serverStatus = data;

  if (Array.isArray(data.agents) && typeof syncAgentConfigsState === 'function') {
    syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
  }
  if (typeof renderExpertProfilesInSettings === 'function') {
    renderExpertProfilesInSettings();
  }

  const agentNameEl = document.getElementById('avatar-agent-name');
  if (agentNameEl) {
    agentNameEl.innerText = data.engineLabel || 'AGY';
  }

  const selModel = document.getElementById('select-model');
  if (selModel && Array.isArray(data.availableModels)) {
    const filteredModels = data.availableModels.filter(m =>
      !(typeof isDeprecatedHydrogenModel === 'function' && isDeprecatedHydrogenModel(m))
    );
    selModel.innerHTML = filteredModels.map(m =>
      `<option value="${escapeHtml(m.id)}" ${m.id === data.model ? 'selected' : ''}>${escapeHtml(m.label)}</option>`
    ).join('');
  }

  const selEffort = document.getElementById('select-effort');
  if (selEffort) {
    if (Array.isArray(data.supportedEfforts) && data.supportedEfforts.length > 0) {
      selEffort.disabled = false;
      selEffort.innerHTML = data.supportedEfforts.map(eff => {
        const labels = { low: 'Low · 빠른 응답', medium: 'Medium · 균형', high: 'High · 심층 추론', max: 'Max · 최대 추론' };
        return `<option value="${escapeHtml(eff)}" ${eff === (data.effort || 'medium') ? 'selected' : ''}>${labels[eff] || eff}</option>`;
      }).join('');
    } else if (Array.isArray(data.supportedEfforts) && data.supportedEfforts.length === 0) {
      selEffort.innerHTML = `<option value="">미지원 (기본값)</option>`;
      selEffort.disabled = true;
    } else if (data.effort) {
      selEffort.disabled = false;
      selEffort.value = data.effort;
    }
  }

  const selTts = document.getElementById('select-tts-voice');
  let savedVoice = null;
  try { savedVoice = localStorage.getItem(STORAGE_KEY_TTS_VOICE); } catch (_) {}
  const targetVoice = savedVoice || data.ttsVoice || data.defaultTtsVoice;
  if (selTts && Array.isArray(data.ttsVoices)) {
    selTts.innerHTML = data.ttsVoices.map(v =>
      `<option value="${escapeHtml(v.id)}" ${v.id === targetVoice ? 'selected' : ''}>${escapeHtml(v.label)}</option>`
    ).join('');
  }

  updateTtsUi();
  updateMobileAutofocusUi();
  if (typeof updateShowRawPromptUi === 'function') {
    updateShowRawPromptUi();
  }
  updateUiFontSizeUi();
  updateFontSizeUi();
  if (typeof updatePtrThresholdUi === 'function') {
    updatePtrThresholdUi();
  }
  if (typeof renderTopbarSettingsManager === 'function') {
    renderTopbarSettingsManager();
  }

  const clientIpEl = document.getElementById('client-ip-display');
  if (clientIpEl && data.clientIp) clientIpEl.innerText = data.clientIp;
  const clientMacEl = document.getElementById('client-mac-display');
  if (clientMacEl && data.clientMac) clientMacEl.innerText = data.clientMac;
  const clientDescEl = document.getElementById('client-ip-desc');
  if (clientDescEl && data.ipDescription) clientDescEl.innerText = data.ipDescription;
  const loopbackNotice = document.getElementById('nat-loopback-notice');
  if (loopbackNotice) loopbackNotice.style.display = data.ipType === 'nat_loopback' ? 'block' : 'none';

  if (Array.isArray(data.activeRuns)) {
    applyActiveRunsSnapshot(data.activeRuns, true);
  }
  if ('activeBurnJob' in data) {
    if (typeof renderRoomList === 'function') renderRoomList();
    if (typeof setAgentAvatarStatus === 'function') setAgentAvatarStatus('ok');
    if (typeof syncRunningTasksUi === 'function') syncRunningTasksUi();
  }
  if ('usage' in data) {
    updateAvatarUsageBadge(data.usage);
  }
  updateRoomConfigBar();
}

async function loadStatusAndSettings() {
  try {
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn('/api/status', {}, 2500);
    applyStatusPayload(await res.json());
  } catch (_) {}
}

async function saveSettings() {
  const ttsVoice = document.getElementById('select-tts-voice')?.value || '';
  const ttsMode = getTtsMode();
  if (ttsVoice) {
    try { localStorage.setItem(STORAGE_KEY_TTS_VOICE, ttsVoice); } catch (_) {}
  }
  const payload = {
    engine: 'agy',
    model: document.getElementById('select-model')?.value,
    effort: document.getElementById('select-effort')?.value,
    ttsVoice,
    ttsMode
  };
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.ok) {
      showToast('설정이 저장되었습니다.');
      loadStatusAndSettings();
    }
  } catch (_) {}
}

// ─── 브라우저 / 시스템 알림 (Notification API & Service Worker) ───

// ─── 상단 헤더(Topbar) 설정 화면 전용 상세 매니저 ───
let topbarDragSourceIndex = null;

function renderTopbarSettingsManager() {
  const container = document.getElementById('topbar-items-manager');
  if (!container) return;
  if (typeof getTopbarConfigList !== 'function') return;

  const config = getTopbarConfigList();
  container.innerHTML = '';

  const TOPBAR_ITEM_DESCS = {
    title: '대화방 제목 및 음성 상태 표시등',
    usage: '모바일 상단바 실시간 사용량 게이지',
    workdir: '현재 에이전트 작업 경로 표시 및 전환',
    model: '현재 방의 모델·추론 강도 설정',
    'agent-config': '에이전트 프롬프트·모델 상세 설정',
    shortcut: '홈 화면 바로가기 링크 생성',
    cli: '현재 방 세션 CLI 실행 명령 복사',
    memory: '작업·볼트·메모리 열기 · 모바일에서는 대화 탐색과 본문 크기 조절',
  };

  config.forEach((item, index) => {
    const def = TOPBAR_ACTION_ITEMS.find(i => i.id === item.id) || { label: item.id, icon: '' };
    const descText = TOPBAR_ITEM_DESCS[item.id] || '';
    const row = document.createElement('div');
    row.className = 'topbar-item-row';
    row.draggable = true;
    row.dataset.index = String(index);
    row.dataset.id = item.id;

    row.innerHTML = `
      <div class="topbar-item-drag-handle" title="드래그하여 순서 변경" aria-label="드래그 핸들">
        <svg class="i" viewBox="0 0 24 24" style="width:14px;height:14px;"><line x1="4" y1="8" x2="20" y2="8"/><line x1="4" y1="16" x2="20" y2="16"/></svg>
      </div>
      <label class="topbar-item-check" for="topbar-settings-check-${item.id}">
        <input type="checkbox" id="topbar-settings-check-${item.id}" ${item.visible ? 'checked' : ''}>
        <div class="topbar-item-info">
          <span class="topbar-item-title">${escapeHtml(def.label)}</span>
          ${descText && descText !== def.label ? `<span class="topbar-item-desc">${escapeHtml(descText)}</span>` : ''}
        </div>
      </label>
      <div class="topbar-item-actions">
        <button type="button" class="topbar-item-btn" title="위로 이동" ${index === 0 ? 'disabled' : ''}>
          <svg class="i" viewBox="0 0 24 24"><polyline points="18 15 12 9 6 15"/></svg>
        </button>
        <button type="button" class="topbar-item-btn" title="아래로 이동" ${index === config.length - 1 ? 'disabled' : ''}>
          <svg class="i" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
      </div>
    `;

    const chk = row.querySelector(`#topbar-settings-check-${item.id}`);
    if (chk) {
      chk.addEventListener('change', (e) => {
        const cur = getTopbarConfigList();
        const target = cur.find(c => c.id === item.id);
        if (target) {
          target.visible = e.target.checked;
          saveTopbarVisibilityPreferences(cur);
          applyTopbarVisibility();
          renderTopbarSettingsManager();
          if (typeof renderTopbarCustomizerList === 'function') {
            renderTopbarCustomizerList();
          }
          showToast(`'${def.label}' 항목이 ${target.visible ? '표시' : '숨김'} 처리되었습니다.`);
        }
      });
    }

    const [btnUp, btnDown] = row.querySelectorAll('.topbar-item-btn');
    if (btnUp) {
      btnUp.addEventListener('click', () => moveTopbarItem(index, -1));
    }
    if (btnDown) {
      btnDown.addEventListener('click', () => moveTopbarItem(index, 1));
    }

    // 드래그 앤 드롭
    row.addEventListener('dragstart', (e) => {
      topbarDragSourceIndex = index;
      row.classList.add('dragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', String(index));
      }
    });

    row.addEventListener('dragend', () => {
      row.classList.remove('dragging');
      document.querySelectorAll('.topbar-item-row').forEach(el => el.classList.remove('drag-over'));
      topbarDragSourceIndex = null;
    });

    row.addEventListener('dragover', (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      row.classList.add('drag-over');
    });

    row.addEventListener('dragleave', () => {
      row.classList.remove('drag-over');
    });

    row.addEventListener('drop', (e) => {
      e.preventDefault();
      row.classList.remove('drag-over');
      if (topbarDragSourceIndex !== null && topbarDragSourceIndex !== index) {
        reorderTopbarItems(topbarDragSourceIndex, index);
      }
    });

    container.appendChild(row);
  });
}

function renderExpertProfilesInSettings() {
  const grid = document.getElementById('settings-expert-profiles-grid');
  if (!grid) return;
  const coreId = typeof CORE_ROOM_ID !== 'undefined' ? CORE_ROOM_ID : '__core__';
  const list = (typeof getAllSidebarAgents === 'function' ? getAllSidebarAgents() : (Array.isArray(agentConfigs) ? agentConfigs : []))
    .filter(a => a && a.id && a.id !== coreId);
  const delegationLabels = {
    pure_orchestrator: '위임 전용',
    hybrid: '병행 전문가',
    direct: '직접 실행',
  };
  if (list.length === 0) {
    grid.innerHTML = '<div class="sb-empty">등록된 전문가 프로필이 없습니다.</div>';
    return;
  }
  grid.innerHTML = list.map(a => {
    const safeId = escapeHtml(a.id);
    const name = escapeHtml(a.name || a.id);
    const desc = escapeHtml(a.roleDescription || '도메인별 지침·메모리·정기작업 프로필');
    const modeLabel = delegationLabels[a.delegationMode] || '위임 전용';
    const modelLabel = a.model ? (typeof formatShortModelName === 'function' ? formatShortModelName(a.model) : a.model) : '기본 모델';
    const color = escapeHtml(a.color || '#10b981');
    const iconHtml = typeof getAgentSlotIconHtml === 'function'
      ? getAgentSlotIconHtml(a.id)
      : (typeof getAgentMonolineIconSvg === 'function' ? getAgentMonolineIconSvg(a.id) : '');
    return `
      <div class="expert-profile-card" data-agent-id="${safeId}">
        <div class="expert-profile-card-head">
          <div class="expert-profile-card-icon" style="background:${color}1f;color:${color};">${iconHtml}</div>
          <div class="expert-profile-card-title-wrap">
            <div class="expert-profile-card-name">${name}</div>
            <div class="expert-profile-card-badges">
              <span class="expert-profile-badge">${escapeHtml(modeLabel)}</span>
              <span class="expert-profile-badge">${escapeHtml(modelLabel)}</span>
            </div>
          </div>
        </div>
        <div class="expert-profile-card-desc">${desc}</div>
        <div class="expert-profile-card-actions">
          <button type="button" class="btn sm" onclick="openAgentConfigModal('${safeId}')">지침 · 설정</button>
          <button type="button" class="btn sm ghost" onclick="openExpertMemoryFromProfile(event, '${safeId}')">메모리</button>
          <button type="button" class="btn sm ghost" onclick="openAutomationForAgent('${safeId}', event)">정기작업</button>
          <button type="button" class="expert-profile-deep-link" onclick="openOriginalSubRoom('${safeId}')" title="심화 작업 전용: 원본 전문가 대화방으로 직접 진입">원본 방 ↗</button>
        </div>
      </div>
    `;
  }).join('');
}

// ─── 설정 화면 탭 전환 ───
const STORAGE_KEY_SETTINGS_TAB = 'oshyun_settings_tab';
const SETTINGS_VALID_TABS = ['general', 'agent', 'integrations', 'system'];

function switchSettingsTab(tabName) {
  const target = SETTINGS_VALID_TABS.includes(tabName) ? tabName : 'general';
  const scroller = document.querySelector('#view-settings .page-scroll');
  if (scroller && window.innerWidth <= 1024) scroller.scrollTop = 0;
  document.querySelectorAll('#settings-tabs-bar .settings-tab-btn').forEach(btn => {
    const active = btn.getAttribute('data-settings-tab') === target;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  document.querySelectorAll('#view-settings .settings-tab-panel').forEach(panel => {
    const active = panel.getAttribute('data-settings-tab') === target;
    panel.classList.toggle('active', active);
  });
  if (target === 'agent' && typeof renderExpertProfilesInSettings === 'function') {
    renderExpertProfilesInSettings();
  }
  try {
    localStorage.setItem(STORAGE_KEY_SETTINGS_TAB, target);
  } catch (_) {}
}

function initSettingsTabs() {
  let saved = 'general';
  try {
    const raw = localStorage.getItem(STORAGE_KEY_SETTINGS_TAB);
    if (raw && SETTINGS_VALID_TABS.includes(raw)) saved = raw;
  } catch (_) {}
  switchSettingsTab(saved);
}
