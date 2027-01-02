// ─── 자동화 (단일 스케줄 관리) — 100% BE API 기반 렌더링 ───
(function () {
  let showScheduleForm = false;
  let scheduleNlMode = true;
  let cachedSchedules = [];
  let cachedModels = [];
  let cachedBurnStatus = null;
  let editingScheduleId = null;
  let filterAgentId = '';

  const EFFORT_OPTIONS = [
    { value: '', label: '(기본 정책 따름)' },
    { value: 'low', label: 'Low · 빠른 응답' },
    { value: 'medium', label: 'Medium · 균형' },
    { value: 'high', label: 'High · 심층 추론' },
    { value: 'max', label: 'Max · 최대 추론' },
  ];

  const CRON_PRESETS = [
    { label: '매시 정각', cron: '0 * * * *' },
    { label: '매일 08:00', cron: '0 8 * * *' },
    { label: '평일 09:00', cron: '0 9 * * 1-5' },
    { label: '매일 22:00', cron: '0 22 * * *' },
  ];

  function esc(str) {
    const raw = String(str ?? '');
    if (typeof escapeHtml === 'function') {
      return escapeHtml(raw).replace(/'/g, '&#39;');
    }
    return raw
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  async function apiJson(url, options = {}) {
    const token = typeof getGatewayToken === 'function' ? getGatewayToken() : '';
    const headers = Object.assign(
      { 'Content-Type': 'application/json' },
      token ? { 'X-Auth-Token': token } : {},
      options.headers || {}
    );
    const res = await fetch(url, Object.assign({}, options, { headers }));
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function showAutoToast(msg, isError = false) {
    if (typeof showToast === 'function') {
      showToast(msg, isError ? 'error' : 'info');
    } else {
      alert(msg);
    }
  }

  async function ensureModelsLoaded() {
    if (cachedModels.length > 0) return;
    try {
      const token = typeof getGatewayToken === 'function' ? getGatewayToken() : '';
      const headers = token ? { 'X-Auth-Token': token } : {};
      const res = await fetch('/api/status', { headers });
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data.availableModels)) {
          cachedModels = data.availableModels.filter(m =>
            !(typeof isDeprecatedHydrogenModel === 'function' && isDeprecatedHydrogenModel(m))
          );
        }
      }
    } catch (_) {}
  }

  window.loadAutomationData = async function () {
    const root = document.getElementById('automation-root');
    if (!root) return;
    root.innerHTML = `<div id="auto-body" class="auto-empty">불러오는 중…</div>`;
    try {
      const [data, burnData] = await Promise.all([
        apiJson('/api/schedules'),
        apiJson('/api/burn/status').catch(() => null),
        ensureModelsLoaded(),
      ]);
      cachedSchedules = data.items || [];
      cachedBurnStatus = burnData;
      renderSchedules(cachedSchedules);
    } catch (err) {
      const body = document.getElementById('auto-body');
      if (body) body.innerHTML = `<div class="auto-empty">불러오기 실패: ${esc(err.message)}</div>`;
    }
  };

  function buildModelOptionsHtml(selectedModel) {
    const options = [`<option value="">(기본 정책 따름)</option>`];
    const seen = new Set(['']);
    for (const m of cachedModels) {
      const id = String(m.id || '');
      if (!id || seen.has(id)) continue;
      seen.add(id);
      options.push(
        `<option value="${esc(id)}" ${id === selectedModel ? 'selected' : ''}>${esc(m.label || id)}</option>`
      );
    }
    if (selectedModel && !seen.has(selectedModel)) {
      options.push(`<option value="${esc(selectedModel)}" selected>${esc(selectedModel)}</option>`);
    }
    return options.join('');
  }

  const BUILTIN_AGENT_NAMES = {
    '__core__': '마스터',
    '__expert_general__': '일반 대화',
    '__expert_vault__': '세컨브레인',
    '__expert_coding__': '봇개발',
  };

  function getAvailableAgents() {
    const fallback = [
      { id: '__core__', name: BUILTIN_AGENT_NAMES['__core__'] },
      { id: '__expert_vault__', name: BUILTIN_AGENT_NAMES['__expert_vault__'] },
      { id: '__expert_coding__', name: BUILTIN_AGENT_NAMES['__expert_coding__'] },
    ];
    if (typeof agentConfigs !== 'undefined' && Array.isArray(agentConfigs) && agentConfigs.length > 0) {
      return agentConfigs.filter(a => a && a.id);
    }
    return fallback;
  }

  function getAgentLabel(agentId) {
    const target = String(agentId || '__core__').trim() || '__core__';
    const found = getAvailableAgents().find(a => a.id === target);
    if (found && found.name) return found.name;
    return BUILTIN_AGENT_NAMES[target] || target;
  }

  function buildAgentOptionsHtml(selectedAgentId) {
    const sel = String(selectedAgentId || '__core__').trim() || '__core__';
    const list = getAvailableAgents();
    const seen = new Set();
    const options = list.map(a => {
      seen.add(a.id);
      return `<option value="${esc(a.id)}" ${a.id === sel ? 'selected' : ''}>${esc(a.name || a.id)}</option>`;
    });
    if (!seen.has(sel)) {
      options.push(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }
    return options.join('');
  }

  function buildEffortOptionsHtml(selectedEffort) {
    const seen = new Set();
    const options = EFFORT_OPTIONS.map((opt) => {
      seen.add(opt.value);
      return `<option value="${esc(opt.value)}" ${opt.value === (selectedEffort || '') ? 'selected' : ''}>${esc(opt.label)}</option>`;
    });
    if (selectedEffort && !seen.has(selectedEffort)) {
      options.push(`<option value="${esc(selectedEffort)}" selected>${esc(selectedEffort)}</option>`);
    }
    return options.join('');
  }

  window.openAutomationForAgent = function (agentId, event) {
    if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
    filterAgentId = String(agentId || '').trim();
    if (typeof closeRoomDrawer === 'function') closeRoomDrawer({ skipHistoryBack: true });
    if (typeof switchView === 'function') switchView('automation');
    window.loadAutomationData();
  };

  window.setAutomationAgentFilter = function (agentId) {
    filterAgentId = String(agentId || '').trim();
    renderSchedules(cachedSchedules);
  };

  function renderAgentFilterBar(items) {
    const agents = getAvailableAgents();
    const counts = new Map();
    for (const s of items) {
      const aid = String(s.targetAgent || '__core__').trim() || '__core__';
      counts.set(aid, (counts.get(aid) || 0) + 1);
    }
    const allBtn = `<button type="button" class="auto-filter-chip ${!filterAgentId ? 'active' : ''}" onclick="setAutomationAgentFilter('')">전체 (${items.length})</button>`;
    const agentBtns = agents.map(a => {
      const cnt = counts.get(a.id) || 0;
      const isAct = filterAgentId === a.id;
      return `<button type="button" class="auto-filter-chip ${isAct ? 'active' : ''}" onclick="setAutomationAgentFilter('${esc(a.id)}')">${esc(a.name || a.id)} (${cnt})</button>`;
    }).join('');
    return `<div class="auto-agent-filter-bar" data-no-swipe role="tablist" aria-label="에이전트별 스케줄 필터">${allBtn}${agentBtns}</div>`;
  }

  function renderActiveBurnBanner() {
    if (!cachedBurnStatus || !cachedBurnStatus.isRunning) return '';
    const job = cachedBurnStatus.activeJob || {};
    const title = esc(job.title || '토큰 버닝 자율 개선');
    const sessionId = esc(job.session_id || (cachedBurnStatus.lock && cachedBurnStatus.lock.session_id) || '');
    const pid = job.pid || (cachedBurnStatus.lock && cachedBurnStatus.lock.pid) || '';
    const weekly = cachedBurnStatus.weeklyPct != null ? `주간 잔여 ${cachedBurnStatus.weeklyPct}%` : '';
    const meta = [sessionId ? `세션 ${sessionId}` : '', pid ? `PID ${pid}` : '', weekly].filter(Boolean).join(' · ');
    return `
      <div class="auto-card" style="margin-bottom: 12px; border-color: var(--selection-border, var(--accent)); background: var(--bg-card);">
        <div class="auto-row auto-info">
          <span class="auto-badge on">토큰 버닝 실행 중</span>
          ${cachedBurnStatus.hoursLeftLabel ? `<span class="auto-mono">${esc(cachedBurnStatus.hoursLeftLabel)}</span>` : ''}
        </div>
        <div class="auto-title">${title}</div>
        ${meta ? `<div class="auto-sub">${esc(meta)}</div>` : ''}
      </div>
    `;
  }

  function renderSchedules(items) {
    const body = document.getElementById('auto-body');
    if (!body) return;
    body.className = '';
    const filtered = filterAgentId
      ? items.filter(s => (String(s.targetAgent || '__core__').trim() || '__core__') === filterAgentId)
      : items;
    body.innerHTML = `
      ${renderActiveBurnBanner()}
      <div class="auto-header">
        <span class="auto-title">스케줄 (${filtered.length}건${filterAgentId ? ` / 전체 ${items.length}건` : ''})</span>
        <span style="flex:1"></span>
        <button class="auto-btn auto-refresh" onclick="loadAutomationData()" aria-label="스케줄 새로고침">${ICONS.refresh}<span>새로고침</span></button>
        <button class="auto-btn primary" onclick="toggleScheduleForm()">${showScheduleForm ? '닫기' : '+ 새 스케줄'}</button>
      </div>
      ${renderAgentFilterBar(items)}
      ${showScheduleForm ? renderScheduleForm() : ''}
      ${filtered.length === 0
        ? `<div class="auto-empty">${filterAgentId ? `${esc(getAgentLabel(filterAgentId))}에 연결된 스케줄이 없습니다.` : '등록된 스케줄이 없습니다.'}</div>`
        : filtered.map(item => `
          <div class="auto-card" style="margin-bottom: 10px;">
            <div class="auto-row auto-info">
              <span class="auto-badge ${item.enabled ? 'on' : ''}">${esc(item.statusLabel)}</span>
              <div class="auto-meta">
                <span class="auto-badge">${item.targetAgent && item.targetAgent !== '__core__' ? `마스터 → ${esc(item.targetAgentLabel || getAgentLabel(item.targetAgent))}` : '마스터 자율 위임'}</span>
                <span class="auto-mono">${esc(item.cron)}</span>
                ${item.model ? `<span class="auto-badge">${esc(item.model)}</span>` : ''}
                ${item.effort ? `<span class="auto-badge">${esc(item.effort)}</span>` : ''}
              </div>
              <div class="auto-actions">
                <button class="auto-btn" onclick="openEditScheduleModal('${esc(item.id)}')">수정</button>
                <button class="auto-btn auto-toggle-btn" onclick="toggleScheduleEnabled('${esc(item.id)}', ${!item.enabled})">${item.enabled ? '일시중지' : '활성화'}</button>
                <button class="auto-btn" onclick="runScheduleNow('${esc(item.id)}')">▶ 실행</button>
                <button class="auto-btn danger" onclick="deleteScheduleItem('${esc(item.id)}')">삭제</button>
              </div>
            </div>
            <div class="auto-title">${esc(item.description)}</div>
            <div class="auto-sub">${esc(item.prompt)}</div>
          </div>
        `).join('')}
      ${editingScheduleId ? renderEditScheduleModal() : ''}
    `;
  }

  function renderScheduleForm() {
    return `
      <div class="auto-form" style="margin-bottom: 14px;">
        <div class="auto-row">
          <button class="auto-tab-btn ${scheduleNlMode ? 'active' : ''}" onclick="setScheduleNlMode(true)">자연어로 등록</button>
          <button class="auto-tab-btn ${!scheduleNlMode ? 'active' : ''}" onclick="setScheduleNlMode(false)">직접 Cron 입력</button>
          <span style="flex:1"></span>
          <button type="button" class="auto-btn" onclick="addGmailSchedulePresetFromAuto()">Gmail 정기 수신 추가</button>
        </div>
        ${scheduleNlMode ? `
          <textarea id="auto-nl-input" class="auto-textarea" rows="3" placeholder="예: 매일 아침 8시에 오늘 캘린더 일정과 할 일 요약해줘"></textarea>
        ` : `
          <input id="auto-cron-input" class="auto-input" placeholder="Cron (분 시 일 월 요일, 예: 0 8 * * *)">
          <input id="auto-desc-input" class="auto-input" placeholder="설명 (선택)">
          <textarea id="auto-prompt-input" class="auto-textarea" rows="3" placeholder="에이전트 실행 프롬프트"></textarea>
        `}
        <div class="auto-field-group">
          <label class="auto-field-label" for="auto-target-agent">추천 에이전트</label>
          <select id="auto-target-agent" class="auto-select">${buildAgentOptionsHtml(filterAgentId || '__core__')}</select>
          <span class="auto-field-hint">마스터가 작업을 맡기고 결과를 마스터 대화에 알려드립니다.</span>
        </div>
        <div class="auto-row" style="justify-content: flex-end;">
          <button class="auto-btn primary" onclick="submitNewSchedule()">등록</button>
        </div>
      </div>
    `;
  }

  function renderEditScheduleModal() {
    const item = cachedSchedules.find(s => s.id === editingScheduleId);
    if (!item) return '';
    return `
      <div id="auto-edit-modal" class="auto-modal-backdrop" onclick="if (event.target === this) closeEditScheduleModal()">
        <div class="auto-modal" role="dialog" aria-modal="true" aria-label="스케줄 수정">
          <div class="auto-modal-head">
            <span class="auto-modal-title">스케줄 수정 <span class="auto-mono">${esc(item.id)}</span></span>
            <button type="button" class="auto-btn" onclick="closeEditScheduleModal()">✕</button>
          </div>
          <div class="auto-field-group">
            <label class="auto-field-label" for="edit-sched-desc">설명</label>
            <input id="edit-sched-desc" class="auto-input" value="${esc(item.description)}" placeholder="스케줄 한 줄 설명">
          </div>
          <div class="auto-field-group">
            <label class="auto-field-label" for="edit-sched-cron">실행 주기 (Cron)</label>
            <input id="edit-sched-cron" class="auto-input auto-mono" value="${esc(item.cron)}" placeholder="분 시 일 월 요일 (예: 0 8 * * *)">
            <div class="auto-presets">
              ${CRON_PRESETS.map(p => `<button type="button" class="auto-preset-chip" onclick="applyEditCronPreset('${esc(p.cron)}')">${esc(p.label)} (${esc(p.cron)})</button>`).join('')}
            </div>
            <span class="auto-field-hint">5필드 cron 형식: 분(0-59) 시(0-23) 일(1-31) 월(1-12) 요일(0-6, 0=일)</span>
          </div>
          <div class="auto-field-group">
            <label class="auto-field-label" for="edit-sched-prompt">실행 프롬프트</label>
            <textarea id="edit-sched-prompt" class="auto-textarea" rows="4" placeholder="에이전트에게 시킬 작업 지시">${esc(item.prompt)}</textarea>
          </div>
          <div class="auto-field-group">
            <label class="auto-field-label" for="edit-sched-target-agent">추천 에이전트</label>
            <select id="edit-sched-target-agent" class="auto-select">${buildAgentOptionsHtml(item.targetAgent || '__core__')}</select>
            <span class="auto-field-hint">마스터가 작업을 맡기고 결과를 마스터 대화에 알려드립니다.</span>
          </div>
          <div class="auto-grid-2">
            <div class="auto-field-group">
              <label class="auto-field-label" for="edit-sched-model">지정 모델</label>
              <select id="edit-sched-model" class="auto-select">${buildModelOptionsHtml(item.model || '')}</select>
            </div>
            <div class="auto-field-group">
              <label class="auto-field-label" for="edit-sched-effort">추론 강도 (Effort)</label>
              <select id="edit-sched-effort" class="auto-select">${buildEffortOptionsHtml(item.effort || '')}</select>
            </div>
          </div>
          <label class="auto-checkbox-row">
            <input type="checkbox" id="edit-sched-enabled" ${item.enabled ? 'checked' : ''}>
            <span>스케줄 활성화</span>
          </label>
          <div class="auto-row" style="justify-content: flex-end; margin-top: 4px;">
            <button type="button" class="auto-btn" onclick="closeEditScheduleModal()">취소</button>
            <button type="button" id="btn-save-edit-sched" class="auto-btn primary" onclick="submitEditSchedule('${esc(item.id)}')">저장</button>
          </div>
        </div>
      </div>
    `;
  }

  window.openEditScheduleModal = async function (id) {
    await ensureModelsLoaded();
    editingScheduleId = id;
    renderSchedules(cachedSchedules);
    if (typeof OverlayHistoryManager !== 'undefined') {
      OverlayHistoryManager.open('auto-edit-modal', {
        close: (opts) => window.closeEditScheduleModal({ ...(opts || {}), fromManager: true }),
      });
    }
    setTimeout(() => {
      document.getElementById('edit-sched-desc')?.focus();
    }, 0);
  };

  window.closeEditScheduleModal = function (options = {}) {
    editingScheduleId = null;
    renderSchedules(cachedSchedules);
    if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
      OverlayHistoryManager.close('auto-edit-modal', options);
    }
  };

  window.applyEditCronPreset = function (cronExpr) {
    const input = document.getElementById('edit-sched-cron');
    if (input) input.value = cronExpr;
  };

  window.submitEditSchedule = async function (id) {
    const description = (document.getElementById('edit-sched-desc')?.value || '').trim();
    const cron = (document.getElementById('edit-sched-cron')?.value || '').trim();
    const prompt = (document.getElementById('edit-sched-prompt')?.value || '').trim();
    const model = (document.getElementById('edit-sched-model')?.value || '').trim();
    const effort = (document.getElementById('edit-sched-effort')?.value || '').trim();
    const targetAgent = (document.getElementById('edit-sched-target-agent')?.value || '__core__').trim();
    const enabled = Boolean(document.getElementById('edit-sched-enabled')?.checked);

    if (!cron || !prompt) {
      showAutoToast('실행 주기(cron)와 작업 프롬프트를 모두 입력해 주세요.', true);
      return;
    }

    const saveBtn = document.getElementById('btn-save-edit-sched');
    if (saveBtn) saveBtn.disabled = true;
    try {
      await apiJson(`/api/schedules/${encodeURIComponent(id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ description, cron, prompt, model, effort, targetAgent, enabled }),
      });
      editingScheduleId = null;
      showAutoToast('스케줄이 수정되었습니다.');
      await window.loadAutomationData();
    } catch (err) {
      showAutoToast(err.message, true);
      if (saveBtn) saveBtn.disabled = false;
    }
  };

  window.toggleScheduleForm = function () { showScheduleForm = !showScheduleForm; window.loadAutomationData(); };
  window.setScheduleNlMode = function (val) { scheduleNlMode = val; window.loadAutomationData(); };

  window.submitNewSchedule = async function () {
    try {
      const targetAgent = (document.getElementById('auto-target-agent')?.value || '__core__').trim();
      const payload = scheduleNlMode
        ? {
            naturalText: (document.getElementById('auto-nl-input')?.value || '').trim(),
            targetAgent,
          }
        : {
            cron: (document.getElementById('auto-cron-input')?.value || '').trim(),
            description: (document.getElementById('auto-desc-input')?.value || '').trim(),
            prompt: (document.getElementById('auto-prompt-input')?.value || '').trim(),
            targetAgent,
          };
      await apiJson('/api/schedules', { method: 'POST', body: JSON.stringify(payload) });
      showScheduleForm = false;
      showAutoToast('스케줄이 등록되었습니다.');
      window.loadAutomationData();
    } catch (err) {
      showAutoToast(err.message, true);
    }
  };

  window.toggleScheduleEnabled = async function (id, enabled) {
    try {
      await apiJson(`/api/schedules/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ enabled }) });
      window.loadAutomationData();
    } catch (err) { showAutoToast(err.message, true); }
  };

  window.runScheduleNow = async function (id) {
    try {
      const res = await apiJson(`/api/schedules/${encodeURIComponent(id)}/run`, { method: 'POST' });
      showAutoToast(res.message || '실행을 시작했습니다.');
    } catch (err) { showAutoToast(err.message, true); }
  };

  window.deleteScheduleItem = async function (id) {
    try {
      await apiJson(`/api/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' });
      showAutoToast('스케줄을 삭제했습니다.');
      window.loadAutomationData();
    } catch (err) { showAutoToast(err.message, true); }
  };

  window.addGmailSchedulePresetFromAuto = async function () {
    try {
      const res = await apiJson('/api/schedules/ensure-gmail', {
        method: 'POST',
        body: JSON.stringify({ cron: '0 8 * * *' }),
      });
      showAutoToast(res.message || 'Gmail 정기 수신 스케줄이 등록되었습니다.');
      window.loadAutomationData();
    } catch (err) {
      showAutoToast(err.message, true);
    }
  };
})();
