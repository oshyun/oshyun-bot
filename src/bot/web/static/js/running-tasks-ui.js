// ─── 실행 중 태스크 UX (Topbar Floating Pill · Inline Card · Live Elapsed Timer) ───

let _rtTimerInterval = null;

function formatTaskElapsed(startedAtMs) {
  const startNum = Number(startedAtMs || 0);
  if (!Number.isFinite(startNum) || startNum <= 0) return '0:00';
  const normalizedMs = startNum < 1e12 ? startNum * 1000 : startNum;
  const diffSec = Math.max(0, Math.floor((Date.now() - normalizedMs) / 1000));
  const hrs = Math.floor(diffSec / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  const secs = diffSec % 60;
  const ss = secs < 10 ? `0${secs}` : String(secs);
  if (hrs > 0) {
    const mm = mins < 10 ? `0${mins}` : String(mins);
    return `${hrs}:${mm}:${ss}`;
  }
  return `${mins}:${ss}`;
}

function getTaskStartMs(roomId, fallbackCreatedAt = 0) {
  if (roomId && typeof roomLiveStates !== 'undefined' && roomLiveStates && roomLiveStates[roomId]) {
    const live = roomLiveStates[roomId];
    if (live.startedAt && Number(live.startedAt) > 0) {
      return Number(live.startedAt);
    }
  }
  if (roomId && typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns)) {
    const run = serverStatus.activeRuns.find(r => r && (r.roomId === roomId || r.id === roomId));
    if (run && run.startedAt && Number(run.startedAt) > 0) {
      return Number(run.startedAt);
    }
  }
  const fb = Number(fallbackCreatedAt || 0);
  if (Number.isFinite(fb) && fb > 0) return fb < 1e12 ? fb * 1000 : fb;
  if (fallbackCreatedAt) {
    const parsed = Date.parse(String(fallbackCreatedAt));
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  return 0;
}

function deriveFriendlyPhaseHeadline(live, isRunning, isQueued = false, isError = false) {
  if (isError) return '작업이 중단되었어요.';
  if (!isRunning) return '작업을 마쳤어요.';
  if (isQueued) return '순서를 기다리고 있어요.';
  if (live && typeof live.streamText === 'string' && live.streamText.trim()) {
    return '응답을 작성하고 있어요.';
  }
  const feed = String((live && live.feed) || '').toLowerCase();
  const steps = (live && Array.isArray(live.steps)) ? live.steps : [];
  if (steps.length === 0 && (!feed || feed.includes('생각') || feed.includes('준비') || feed.includes('시작'))) {
    return '일을 시작하고 있어요.';
  }
  if (feed.includes('검색') || feed.includes('search') || feed.includes('grep') || feed.includes('find') || feed.includes('조회')) {
    return '관련 내용을 찾고 있어요.';
  }
  if (feed.includes('읽') || feed.includes('read') || feed.includes('열람')) {
    return '자료를 확인하고 있어요.';
  }
  if (feed.includes('수정') || feed.includes('작성') || feed.includes('edit') || feed.includes('write')) {
    return '내용을 수정하고 있어요.';
  }
  if (feed.includes('실행') || feed.includes('command') || feed.includes('테스트') || feed.includes('test')) {
    return '명령을 실행하고 있어요.';
  }
  return '작업을 진행하고 있어요.';
}

function getRunningTaskEntries() {
  const byRoom = new Map();
  const coreId = (typeof CORE_ROOM_ID !== 'undefined' && CORE_ROOM_ID) ? CORE_ROOM_ID : '__core__';

  if (typeof roomLiveStates !== 'undefined' && roomLiveStates) {
    for (const [rid, live] of Object.entries(roomLiveStates)) {
      if (!live || !live.isRunning) continue;
      if (rid === coreId) continue;
      const room = typeof getRoomById === 'function' ? getRoomById(rid) : null;
      byRoom.set(rid, {
        roomId: rid,
        taskId: live.taskId || '',
        title: (room && room.title) || live.title || '하위 작업',
        feed: live.feed || '작업을 진행하고 있어요…',
        startedAt: live.startedAt || 0,
        stepsCount: Array.isArray(live.steps) ? live.steps.length : 0,
        isStreaming: Boolean(live.streamText && live.streamText.trim()),
      });
    }
  }

  if (typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns)) {
    for (const run of serverStatus.activeRuns) {
      if (!run || run.isRunning === false) continue;
      const rid = String(run.roomId || run.id || '').trim();
      if (!rid || rid === coreId) continue;
      if (byRoom.has(rid)) continue;
      const room = typeof getRoomById === 'function' ? getRoomById(rid) : null;
      byRoom.set(rid, {
        roomId: rid,
        taskId: run.taskId || '',
        title: (room && room.title) || run.title || (run.userText ? String(run.userText).slice(0, 28) : '하위 작업'),
        feed: run.feed || '작업을 진행하고 있어요…',
        startedAt: run.startedAt || 0,
        stepsCount: Array.isArray(run.steps) ? run.steps.length : 0,
        isStreaming: Boolean(run.streamText && String(run.streamText).trim()),
      });
    }
  }

  return Array.from(byRoom.values()).sort((a, b) => (b.startedAt || 0) - (a.startedAt || 0));
}

function buildRunningTaskInlineCardHtml(opts = {}) {
  const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
  const title = String(opts.title || opts.agentName || '하위 작업').trim();
  const agentName = String(opts.agentName || '').trim();
  const showAgentTag = Boolean(agentName && agentName !== title && agentName !== '어시스턴트');
  const feed = String(opts.feed || '작업을 진행하고 있어요…').trim();
  const roomId = String(opts.roomId || '').trim();
  const isQueued = Boolean(opts.isQueued);
  const startMs = opts.startedAt || getTaskStartMs(roomId, opts.createdAt);
  const elapsedStr = startMs > 0 ? formatTaskElapsed(startMs) : '0:00';
  const livePreviewHtml = opts.livePreviewHtml || '';
  const showHint = opts.showHint !== false;
  const dotCls = isQueued ? 'rt-pulse-dot is-queued' : 'rt-pulse-dot';

  return `
    <div class="rt-inline-card">
      <div class="rt-inline-main">
        <div class="rt-inline-info">
          <div class="rt-inline-title-row">
            <span class="${dotCls}" aria-hidden="true"></span>
            <span class="rt-inline-title">${esc(title)}</span>
            ${showAgentTag ? `<span class="rt-inline-agent-tag">${esc(agentName)}</span>` : ''}
          </div>
          <div class="rt-inline-status-row">
            <span class="rt-inline-feed slot-live-feed-text">${esc(feed)}</span>
            <span class="rt-inline-sep" aria-hidden="true">·</span>
            <span class="rt-inline-timer" data-rt-timer-room="${esc(roomId)}" data-rt-start="${startMs}">${esc(elapsedStr)}</span>
          </div>
        </div>
        <svg class="i rt-inline-chev" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
      </div>
      <div class="slot-live-preview-body"${roomId ? ` data-child-room-id="${esc(roomId)}"` : ''}>${livePreviewHtml}</div>
      ${showHint ? `
        <div class="rt-inline-hint">
          <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          <span>그동안 다른 얘기 하셔도 돼요</span>
        </div>
      ` : ''}
    </div>
  `;
}

function updateTopbarRunningPill() {
  if (typeof document === 'undefined') return;
  const barEl = document.getElementById('topbar-running-bar');
  if (!barEl) return;

  const entries = getRunningTaskEntries();
  if (entries.length === 0) {
    barEl.classList.remove('is-visible');
    barEl.innerHTML = '';
    return;
  }

  const primary = entries[0];
  const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
  const extraCount = entries.length - 1;
  const elapsedStr = primary.startedAt > 0 ? formatTaskElapsed(primary.startedAt) : '0:00';

  barEl.innerHTML = `
    <button type="button" class="topbar-running-pill" data-task-id="${esc(primary.taskId)}" data-room-id="${esc(primary.roomId)}" data-title="${esc(primary.title)}" onclick="openThreadPanel(this.dataset.taskId, this.dataset.roomId, this.dataset.title)" title="클릭하여 실행 중인 작업 상세 보기">
      <span class="rt-pulse-dot" aria-hidden="true"></span>
      <span class="topbar-running-pill-title">${esc(primary.title)}</span>
      <span class="topbar-running-pill-sep" aria-hidden="true">·</span>
      <span class="topbar-running-pill-timer" data-rt-timer-room="${esc(primary.roomId)}" data-rt-start="${primary.startedAt || 0}">${esc(elapsedStr)}</span>
      ${extraCount > 0 ? `<span class="topbar-running-pill-extra">+${extraCount}</span>` : ''}
      <svg class="i topbar-running-pill-chev" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
    </button>
  `;
  barEl.classList.add('is-visible');
}

function getActiveBurnJob() {
  const job = (typeof serverStatus !== 'undefined' && serverStatus) ? serverStatus.activeBurnJob : null;
  if (!job || typeof job !== 'object') return null;
  if (job.status && job.status !== 'running') return null;
  return job;
}

function _tickRunningTasksTimers() {
  if (typeof document === 'undefined') return;
  const entries = getRunningTaskEntries();
  const hasAny = entries.length > 0 || Boolean(getActiveBurnJob());

  document.querySelectorAll('[data-rt-timer-room]').forEach((el) => {
    const rid = el.getAttribute('data-rt-timer-room') || '';
    const live = rid && typeof roomLiveStates !== 'undefined' ? roomLiveStates[rid] : null;
    if (live && !live.isRunning) return;
    const rawStart = Number(el.getAttribute('data-rt-start') || 0);
    const startMs = (live && live.startedAt) ? live.startedAt : rawStart;
    if (startMs > 0) {
      const next = formatTaskElapsed(startMs);
      if (el.textContent !== next) el.textContent = next;
    }
  });

  if (!hasAny && _rtTimerInterval) {
    clearInterval(_rtTimerInterval);
    _rtTimerInterval = null;
  }
}

function ensureRunningTasksTimer() {
  const entries = getRunningTaskEntries();
  if (entries.length > 0 || Boolean(getActiveBurnJob())) {
    if (!_rtTimerInterval && typeof setInterval === 'function') {
      _rtTimerInterval = setInterval(_tickRunningTasksTimers, 1000);
    }
  } else if (_rtTimerInterval) {
    clearInterval(_rtTimerInterval);
    _rtTimerInterval = null;
  }
}

function syncRunningTasksUi() {
  updateTopbarRunningPill();
  ensureRunningTasksTimer();
  _tickRunningTasksTimers();
  if (typeof syncThreadTaskSwitcher === 'function') {
    syncThreadTaskSwitcher();
  }
}
