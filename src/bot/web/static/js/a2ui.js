/* ═══════════════════════════════════════════════════════════════
   A2UI (Agent-to-User Interface) 선언적 컴포넌트 렌더러
   - ```a2ui ... ``` JSON 블록을 모바일/데스크톱 친화적 라이트 UI 위젯으로 렌더링
   - Strict XSS 방어: 모든 사용자/에이전트 텍스트는 escapeHtml() 후 제한적 **굵게**만 허용
   - Zero-dependency: 빌드 없이 Vanilla JS로 동작
   ═══════════════════════════════════════════════════════════════ */

function _a2uiEsc(val) {
  if (val === null || val === undefined) return '';
  if (typeof escapeHtml === 'function') return escapeHtml(String(val));
  return String(val)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function _a2uiText(val) {
  const escaped = _a2uiEsc(val);
  return escaped
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\n/g, '<br>');
}

function _a2uiToneClass(tone) {
  const t = String(tone || '').toLowerCase();
  if (t === 'warn' || t === 'warning' || t === 'amber') return 'is-warn';
  if (t === 'danger' || t === 'error' || t === 'red') return 'is-danger';
  if (t === 'info' || t === 'blue') return 'is-info';
  return 'is-tip';
}

function _renderA2uiCallout(d) {
  const toneCls = _a2uiToneClass(d.t || d.tone);
  const title = d.title ? `<div class="a2ui-callout-title">${_a2uiEsc(d.title)}</div>` : '';
  const msg = d.m || d.message || d.text || '';
  const tags = Array.isArray(d.tags) && d.tags.length
    ? `<div class="a2ui-tag-row">${d.tags.map(tg => `<span class="a2ui-tag">${_a2uiEsc(tg)}</span>`).join('')}</div>`
    : '';
  return `<div class="a2ui-card a2ui-callout ${toneCls}">${title}<div class="a2ui-callout-body">${_a2uiText(msg)}</div>${tags}</div>`;
}

function _a2uiCardHead(title, sub) {
  if (!title && !sub) return '';
  return `<div class="a2ui-card-head">${title ? `<div class="a2ui-card-title">${_a2uiEsc(title)}</div>` : ''}${sub ? `<div class="a2ui-card-sub">${_a2uiEsc(sub)}</div>` : ''}</div>`;
}

function _renderA2uiSteps(d) {
  const items = Array.isArray(d.items) ? d.items : [];
  if (!items.length) return '';
  const checkable = Boolean(d.checkable);
  const head = _a2uiCardHead(d.title, d.sub);

  const rows = items.map((item, idx) => {
    const k = item.k || item.title || item.name || '';
    const v = item.v || item.desc || item.description || '';
    const sub = item.sub || item.meta || '';
    const badge = item.badge || item.amount || '';
    const done = Boolean(item.done);
    const numLabel = item.num !== undefined ? item.num : (idx + 1);
    const cls = `a2ui-step-item${checkable ? ' is-checkable' : ''}${done ? ' is-done' : ''}`;
    const clickAttr = checkable ? ' onclick="toggleA2uiStep(this)" role="checkbox" aria-checked="' + (done ? 'true' : 'false') + '" tabindex="0"' : '';
    const numEl = checkable
      ? `<span class="a2ui-step-num a2ui-step-check">${done ? '✓' : _a2uiEsc(numLabel)}</span>`
      : `<span class="a2ui-step-num">${_a2uiEsc(numLabel)}</span>`;
    const badgeEl = badge ? `<span class="a2ui-badge">${_a2uiEsc(badge)}</span>` : '';
    const subEl = sub ? `<div class="a2ui-step-sub">${_a2uiText(sub)}</div>` : '';
    const descEl = v ? `<div class="a2ui-step-desc">${_a2uiText(v)}</div>` : '';
    return `<div class="${cls}"${clickAttr}>${numEl}<div class="a2ui-step-content"><div class="a2ui-step-top"><span class="a2ui-step-name">${_a2uiEsc(k)}</span>${badgeEl}</div>${subEl}${descEl}</div></div>`;
  }).join('');

  return `<div class="a2ui-card a2ui-steps">${head}<div class="a2ui-step-list">${rows}</div></div>`;
}

function _renderA2uiMetrics(d) {
  const items = Array.isArray(d.items) ? d.items : [];
  if (!items.length) return '';
  const cols = Number(d.cols) === 3 ? 3 : 2;
  const head = _a2uiCardHead(d.title);

  const cards = items.map(item => {
    const k = item.k || item.label || '';
    const v = item.v !== undefined ? item.v : (item.value !== undefined ? item.value : '');
    const sub = item.sub || '';
    const hasProgress = typeof item.p === 'number' && !Number.isNaN(item.p);
    const pct = hasProgress ? Math.max(0, Math.min(100, item.p)) : 0;
    let tone = item.tone || '';
    if (!tone && hasProgress) {
      if (pct >= 90) tone = 'warn';
      else tone = 'accent';
    }
    const toneCls = tone === 'warn' ? 'is-warn' : (tone === 'danger' ? 'is-danger' : 'is-accent');
    const barHtml = hasProgress
      ? `<div class="a2ui-progress-track"><div class="a2ui-progress-fill ${toneCls}" style="width:${pct}%"></div></div>`
      : '';
    const subHtml = sub ? `<div class="a2ui-metric-sub">${_a2uiEsc(sub)}</div>` : '';
    return `<div class="a2ui-metric-cell"><div class="a2ui-metric-key">${_a2uiEsc(k)}</div><div class="a2ui-metric-val ${toneCls}">${_a2uiEsc(v)}</div>${barHtml}${subHtml}</div>`;
  }).join('');

  return `<div class="a2ui-card a2ui-metrics">${head}<div class="a2ui-metric-grid cols-${cols}">${cards}</div></div>`;
}

function _renderA2uiKv(d) {
  const items = Array.isArray(d.items) ? d.items : [];
  if (!items.length) return '';
  const head = _a2uiCardHead(d.title);
  const rows = items.map(item => {
    const k = item.k || item.key || '';
    const v = item.v !== undefined ? item.v : (item.value !== undefined ? item.value : '');
    const badge = item.badge ? `<span class="a2ui-badge">${_a2uiEsc(item.badge)}</span>` : '';
    return `<div class="a2ui-kv-row"><div class="a2ui-kv-key">${_a2uiEsc(k)}</div><div class="a2ui-kv-val">${_a2uiText(v)}${badge}</div></div>`;
  }).join('');
  return `<div class="a2ui-card a2ui-kv">${head}<div class="a2ui-kv-list">${rows}</div></div>`;
}

function _renderA2uiAccordion(d) {
  const title = d.title || '상세 내용';
  const sub = d.sub ? `<span class="a2ui-badge">${_a2uiEsc(d.sub)}</span>` : '';
  const content = d.content || d.body || '';
  const openAttr = d.open ? ' open' : '';
  return `<details class="a2ui-card a2ui-accordion"${openAttr}><summary class="a2ui-accordion-head"><span class="a2ui-accordion-title">${_a2uiEsc(title)}</span><span class="a2ui-accordion-meta">${sub}<span class="a2ui-chevron" aria-hidden="true">▾</span></span></summary><div class="a2ui-accordion-body">${_a2uiText(content)}</div></details>`;
}

function _renderA2uiActions(d) {
  const btns = Array.isArray(d.btns) ? d.btns : (Array.isArray(d.buttons) ? d.buttons : []);
  if (!btns.length) return '';
  const html = btns.map(btn => {
    const lbl = btn.lbl || btn.label || '';
    const payload = btn.payload || btn.prompt || lbl;
    const styleCls = (btn.style === 'accent' || btn.primary) ? ' is-accent' : '';
    return `<button type="button" class="a2ui-action-btn${styleCls}" data-a2ui-payload="${_a2uiEsc(payload)}" onclick="handleA2uiAction(this)">${_a2uiEsc(lbl)}</button>`;
  }).join('');
  return `<div class="a2ui-actions">${html}</div>`;
}

function renderA2uiComponent(node) {
  if (!node || typeof node !== 'object') return '';
  const c = String(node.c || node.type || '').toLowerCase().trim();
  const d = (node.d && typeof node.d === 'object') ? node.d : node;
  switch (c) {
    case 'callout':
    case 'banner':
      return _renderA2uiCallout(d);
    case 'steps':
    case 'steplist':
    case 'checklist':
      return _renderA2uiSteps(d);
    case 'metrics':
    case 'metricgrid':
      return _renderA2uiMetrics(d);
    case 'kv':
    case 'keyvalue':
      return _renderA2uiKv(d);
    case 'accordion':
    case 'details':
      return _renderA2uiAccordion(d);
    case 'actions':
    case 'actionbar':
      return _renderA2uiActions(d);
    default:
      return '';
  }
}

function renderA2uiBlock(rawJson, isClosed = true) {
  if (!isClosed) {
    return '<div class="a2ui-skeleton" aria-busy="true"><div class="a2ui-skeleton-dot"></div><span>UI 카드 구성 중...</span></div>';
  }
  const trimmed = String(rawJson || '').trim();
  if (!trimmed) return null;
  let parsed;
  try {
    parsed = JSON.parse(trimmed);
  } catch (_) {
    return null;
  }

  const list = Array.isArray(parsed)
    ? parsed
    : (Array.isArray(parsed.components) ? parsed.components : [parsed]);
  const rendered = list.map(renderA2uiComponent).filter(Boolean);
  if (!rendered.length) return null;
  return `<div class="a2ui-stack">${rendered.join('')}</div>`;
}

function toggleA2uiStep(el) {
  if (!el) return;
  const isDone = el.classList.toggle('is-done');
  el.setAttribute('aria-checked', isDone ? 'true' : 'false');
  const numEl = el.querySelector('.a2ui-step-check');
  if (numEl) {
    if (isDone) {
      if (!numEl.dataset.origNum) numEl.dataset.origNum = numEl.textContent;
      numEl.textContent = '✓';
    } else if (numEl.dataset.origNum) {
      numEl.textContent = numEl.dataset.origNum;
    }
  }
}

function handleA2uiAction(btn) {
  if (!btn) return;
  const payload = btn.getAttribute('data-a2ui-payload') || '';
  if (!payload.trim()) return;
  if (typeof sendUserMessage === 'function') {
    sendUserMessage(payload);
  }
}
