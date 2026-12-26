// ─── AGY 사용량·쿼터 포맷팅, 배지 갱신 및 라이프사이클 폴링 (rooms-sync.js에서 분리) ───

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

