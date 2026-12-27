/* ═══════════════════════════════════════════════════════════════
   A2UI v1.0 (Agent-to-User Interface) 선언적 컴포넌트 렌더러
   - ```a2ui ... ``` JSON 블록을 모바일/데스크톱 친화적 라이트 UI 위젯으로 렌더링
   - 프로토콜 v1.0 엔벨로프(agent_to_renderer / createSurface / updateComponents / @accessibility) 호환
   - Strict XSS 방어: 모든 사용자/에이전트 텍스트는 escapeHtml() 후 제한적 **굵게**만 허용
   - Zero-dependency: 빌드 없이 Vanilla JS로 동작
   ═══════════════════════════════════════════════════════════════ */

const A2UI_PROTOCOL_VERSION = '1.0';
const A2UI_CATALOG_ID = 'oshyun.bot.cards.v1';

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

function _a2uiActionBtnClass(btn) {
  const s = String((btn && btn.style) || '').toLowerCase();
  if (s === 'danger' || s === 'error' || s === 'red') return ' is-danger';
  if (s === 'accent' || (btn && btn.primary)) return ' is-accent';
  return '';
}

function _renderA2uiActionButtons(btns, opts = {}) {
  const forceSelection = Boolean(opts.forceSelection);
  return btns.map(btn => {
    const lbl = btn.lbl || btn.label || '';
    const payload = btn.payload || btn.prompt || lbl;
    const styleCls = _a2uiActionBtnClass(btn);
    const target = btn.target || btn.from || btn.group || '';
    const withSelected = forceSelection
      || Boolean(btn.withSelected || btn.includeSelected || btn.requireSelected || target)
      || /\{\{(selected|count)\}\}/.test(String(payload));
    const requireSelected = withSelected ? (btn.requireSelected !== false) : false;

    const attrs = [
      'type="button"',
      `class="a2ui-action-btn${styleCls}"`,
      `data-a2ui-payload="${_a2uiEsc(payload)}"`,
    ];
    if (withSelected) attrs.push('data-a2ui-with-selected="1"');
    if (requireSelected) attrs.push('data-a2ui-require-selected="1"');
    if (target) attrs.push(`data-a2ui-target="${_a2uiEsc(target)}"`);
    attrs.push('onclick="handleA2uiAction(this)"');

    return `<button ${attrs.join(' ')}>${_a2uiEsc(lbl)}</button>`;
  }).join('');
}

function _renderA2uiSteps(d) {
  const items = Array.isArray(d.items) ? d.items : [];
  if (!items.length) return '';
  const nestedBtns = Array.isArray(d.actions) ? d.actions : (Array.isArray(d.btns) ? d.btns : []);
  const selectable = Boolean(d.selectable || nestedBtns.length);
  const checkable = Boolean(d.checkable || selectable);
  const groupId = String(d.id || d.group || '').trim();
  const showSelectAll = Boolean(selectable && d.showSelectAll !== false);
  const head = _a2uiCardHead(d.title, d.sub);

  const rows = items.map((item, idx) => {
    const k = item.k || item.title || item.name || '';
    const v = item.v || item.desc || item.description || '';
    const sub = item.sub || item.meta || '';
    const badge = item.badge || item.amount || '';
    const itemVal = item.id !== undefined ? item.id : (item.value !== undefined ? item.value : '');
    const checked = Boolean(selectable ? (item.selected || item.checked) : item.done);
    const numLabel = item.num !== undefined ? item.num : (idx + 1);
    const stateCls = selectable
      ? (checked ? ' is-selected' : '')
      : (checked ? ' is-done' : '');
    const cls = `a2ui-step-item${checkable ? ' is-checkable' : ''}${stateCls}`;
    const dataAttrs = [];
    if (k) dataAttrs.push(`data-a2ui-label="${_a2uiEsc(k)}"`);
    if (itemVal !== '') dataAttrs.push(`data-a2ui-value="${_a2uiEsc(itemVal)}"`);
    const clickAttr = checkable
      ? ` onclick="toggleA2uiStep(this)" onkeydown="handleA2uiStepKeydown(event, this)" role="checkbox" aria-checked="${checked ? 'true' : 'false'}" tabindex="0"`
      : '';
    const numEl = checkable
      ? `<span class="a2ui-step-num a2ui-step-check" data-orig-num="${_a2uiEsc(numLabel)}">${checked ? '✓' : (selectable ? '' : _a2uiEsc(numLabel))}</span>`
      : `<span class="a2ui-step-num">${_a2uiEsc(numLabel)}</span>`;
    const badgeEl = badge ? `<span class="a2ui-badge">${_a2uiEsc(badge)}</span>` : '';
    const subEl = sub ? `<div class="a2ui-step-sub">${_a2uiText(sub)}</div>` : '';
    const descEl = v ? `<div class="a2ui-step-desc">${_a2uiText(v)}</div>` : '';
    return `<div class="${cls}" ${dataAttrs.join(' ')}${clickAttr}>${numEl}<div class="a2ui-step-content"><div class="a2ui-step-top"><span class="a2ui-step-name">${_a2uiEsc(k)}</span>${badgeEl}</div>${subEl}${descEl}</div></div>`;
  }).join('');

  const cardAttrs = ['class="a2ui-card a2ui-steps"'];
  if (groupId) cardAttrs.push(`data-a2ui-group="${_a2uiEsc(groupId)}"`);
  if (selectable) cardAttrs.push('data-a2ui-selectable="1"');

  let footerHtml = '';
  if (nestedBtns.length) {
    const initialCount = items.filter(item => Boolean(item && (item.selected || item.checked))).length;
    const toggleAllBtn = showSelectAll
      ? `<button type="button" class="a2ui-select-all-btn" onclick="toggleA2uiSelectAll(this)">${initialCount === items.length ? '전체 해제' : '전체 선택'}</button>`
      : '';
    footerHtml = `<div class="a2ui-steps-footer"><div class="a2ui-selection-meta"><span class="a2ui-selection-count">${initialCount}개 선택됨</span>${toggleAllBtn}</div><div class="a2ui-actions a2ui-steps-actions">${_renderA2uiActionButtons(nestedBtns, { forceSelection: true })}</div><div class="a2ui-selection-hint" role="alert" aria-live="polite" hidden></div></div>`;
  }

  return `<div ${cardAttrs.join(' ')}>${head}<div class="a2ui-step-list">${rows}</div>${footerHtml}</div>`;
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
  return `<div class="a2ui-actions">${_renderA2uiActionButtons(btns)}</div>`;
}

const _A2UI_COMPONENT_TYPES = new Set([
  'callout', 'banner',
  'steps', 'steplist', 'checklist',
  'metrics', 'metricgrid',
  'kv', 'keyvalue',
  'accordion', 'details',
  'actions', 'actionbar',
]);

function _applyA2uiAccessibility(html, node) {
  if (!html || !node || typeof node !== 'object') return html;
  const a11y = node['@accessibility'];
  const label = a11y && typeof a11y === 'object' && a11y.label ? String(a11y.label).trim() : '';
  if (!label) return html;
  return html.replace(/^(<[a-z0-9-]+)/i, `$1 aria-label="${_a2uiEsc(label)}"`);
}

function renderA2uiComponent(node) {
  if (!node || typeof node !== 'object') return '';
  let c = String(node.c || node.type || '').toLowerCase().trim();
  if (!c && typeof node.t === 'string') {
    const tCand = node.t.toLowerCase().trim();
    if (_A2UI_COMPONENT_TYPES.has(tCand)) c = tCand;
  }
  const d = (node.d && typeof node.d === 'object') ? node.d : node;
  let rendered = '';
  switch (c) {
    case 'callout':
    case 'banner':
      rendered = _renderA2uiCallout(d);
      break;
    case 'steps':
    case 'steplist':
    case 'checklist':
      rendered = _renderA2uiSteps(d);
      break;
    case 'metrics':
    case 'metricgrid':
      rendered = _renderA2uiMetrics(d);
      break;
    case 'kv':
    case 'keyvalue':
      rendered = _renderA2uiKv(d);
      break;
    case 'accordion':
    case 'details':
      rendered = _renderA2uiAccordion(d);
      break;
    case 'actions':
    case 'actionbar':
      rendered = _renderA2uiActions(d);
      break;
    default:
      return '';
  }
  return _applyA2uiAccessibility(rendered, node);
}

function _appendParsedA2uiValue(value, nodes) {
  if (Array.isArray(value)) {
    for (const item of value) {
      if (item && typeof item === 'object' && !Array.isArray(item)) nodes.push(item);
    }
  } else if (value && typeof value === 'object') {
    if (value.agent_to_renderer && typeof value.agent_to_renderer === 'object') {
      const before = nodes.length;
      _appendParsedA2uiValue(value.agent_to_renderer, nodes);
      if (nodes.length > before) return;
    }
    for (const key of ['createSurface', 'updateComponents']) {
      const surface = value[key];
      if (surface && typeof surface === 'object' && Array.isArray(surface.components)) {
        for (const item of surface.components) {
          if (item && typeof item === 'object' && !Array.isArray(item)) nodes.push(item);
        }
        return;
      }
    }
    if (Array.isArray(value.components)) {
      for (const item of value.components) {
        if (item && typeof item === 'object' && !Array.isArray(item)) nodes.push(item);
      }
    } else {
      nodes.push(value);
    }
  }
}

function _findBalancedJsonEnd(str, startPos) {
  const opener = str[startPos];
  const closer = opener === '{' ? '}' : ']';
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = startPos; i < str.length; i++) {
    const ch = str[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') inString = true;
    else if (ch === opener) depth++;
    else if (ch === closer) {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function _nextA2uiLineStart(str, fromIdx) {
  let pos = fromIdx;
  const len = str.length;
  while (pos < len) {
    const nl = str.indexOf('\n', pos);
    if (nl === -1) return -1;
    let j = nl + 1;
    while (j < len && (str[j] === ' ' || str[j] === '\t' || str[j] === '\r')) j++;
    if (j < len && (str[j] === '{' || str[j] === '[')) return j;
    pos = nl + 1;
  }
  return -1;
}

function _mergeJsStringConcat(str) {
  let out = '';
  let i = 0;
  const len = str.length;
  while (i < len) {
    if (str[i] === '"') {
      out += '"';
      i++;
      while (i < len) {
        const ch = str[i];
        if (ch === '\\' && i + 1 < len) {
          out += ch + str[i + 1];
          i += 2;
          continue;
        }
        if (ch === '"') {
          let j = i + 1;
          while (j < len && (str[j] === ' ' || str[j] === '\t' || str[j] === '\r' || str[j] === '\n')) j++;
          if (j < len && str[j] === '+') {
            j++;
            while (j < len && (str[j] === ' ' || str[j] === '\t' || str[j] === '\r' || str[j] === '\n')) j++;
            if (j < len && str[j] === '"') {
              i = j + 1;
              continue;
            }
          }
          out += '"';
          i++;
          break;
        }
        out += ch;
        i++;
      }
    } else {
      out += str[i];
      i++;
    }
  }
  return out;
}

function _tryParseA2uiJson(raw) {
  try {
    return JSON.parse(raw);
  } catch (_) {
    if (raw.includes('+')) {
      const merged = _mergeJsStringConcat(raw);
      if (merged !== raw) {
        return JSON.parse(merged);
      }
    }
    throw new Error('invalid json');
  }
}

function parseA2uiNodesAndFallbacks(rawJson) {
  const trimmed = String(rawJson || '').trim();
  if (!trimmed) return { nodes: [], fallbacks: [] };

  // 1) 표준 단일 JSON / 배열 / {"components": [...]} (+ JS식 문자열 연결 복구) 빠른 경로
  try {
    const parsed = _tryParseA2uiJson(trimmed);
    const nodes = [];
    _appendParsedA2uiValue(parsed, nodes);
    if (nodes.length > 0 || (parsed && typeof parsed === 'object')) {
      return { nodes, fallbacks: [] };
    }
  } catch (_) {}

  // 2) 최상위 배열이 부분 손상된 경우 껍데기를 벗겨 내부 정상 카드를 개별 복구
  if (trimmed.startsWith('[')) {
    const inner = trimmed.endsWith(']') ? trimmed.slice(1, -1).trim() : trimmed.slice(1).trim();
    if (inner && inner.startsWith('{')) {
      return parseA2uiNodesAndFallbacks(inner);
    }
  }

  // 3) 관대한 연속 JSON 스캔 (JSONL, 공백 구분 객체, 들여쓴 다중 줄 객체, 부분 손상 허용)
  const nodes = [];
  const fallbacks = [];
  const len = trimmed.length;
  let i = 0;
  while (i < len) {
    while (i < len && (trimmed[i] === ' ' || trimmed[i] === '\t' || trimmed[i] === '\r' || trimmed[i] === '\n' || trimmed[i] === ',')) {
      i++;
    }
    if (i >= len) break;

    if (trimmed[i] === '{' || trimmed[i] === '[') {
      const endIdx = _findBalancedJsonEnd(trimmed, i);
      if (endIdx !== -1) {
        const slice = trimmed.slice(i, endIdx + 1);
        try {
          const parsedFrag = _tryParseA2uiJson(slice);
          const before = nodes.length;
          _appendParsedA2uiValue(parsedFrag, nodes);
          if (nodes.length === before && !(parsedFrag && typeof parsedFrag === 'object')) {
            fallbacks.push(slice);
          }
        } catch (_) {
          fallbacks.push(slice);
        }
        i = endIdx + 1;
        continue;
      }

      const nextStart = _nextA2uiLineStart(trimmed, i + 1);
      if (nextStart !== -1) {
        const chunk = trimmed.slice(i, nextStart).trim();
        if (chunk) fallbacks.push(chunk);
        i = nextStart;
        continue;
      }
      const tail = trimmed.slice(i).trim();
      if (tail) fallbacks.push(tail);
      break;
    }

    const nextStart = _nextA2uiLineStart(trimmed, i);
    if (nextStart !== -1) {
      const chunk = trimmed.slice(i, nextStart).trim();
      if (chunk) fallbacks.push(chunk);
      i = nextStart;
      continue;
    }
    const tail = trimmed.slice(i).trim();
    if (tail) fallbacks.push(tail);
    break;
  }
  return { nodes, fallbacks };
}

function _extractProgressiveA2uiNodes(rawJson) {
  const trimmed = String(rawJson || '').trim();
  if (!trimmed) return [];
  const parsed = parseA2uiNodesAndFallbacks(trimmed);
  if (parsed.nodes.length > 0) return parsed.nodes;

  // 미완성 JSON 배열 `[ {...}, {...}, {미완성...` 또는 `{"components": [ {...}, ...`
  if (trimmed.startsWith('[')) {
    return parseA2uiNodesAndFallbacks(trimmed.slice(1)).nodes;
  }
  if (trimmed.startsWith('{')) {
    const compMatch = trimmed.match(/"components"\s*:\s*\[/);
    if (compMatch && compMatch.index !== undefined) {
      return parseA2uiNodesAndFallbacks(trimmed.slice(compMatch.index + compMatch[0].length)).nodes;
    }
  }
  return [];
}

function renderA2uiBlock(rawJson, isClosed = true) {
  if (!isClosed) {
    const partialNodes = _extractProgressiveA2uiNodes(rawJson);
    const partialRendered = partialNodes.map(renderA2uiComponent).filter(Boolean);
    if (partialRendered.length > 0) {
      return `<div class="a2ui-stack is-streaming-a2ui">${partialRendered.join('')}<div class="a2ui-skeleton is-streaming-tail" aria-busy="true"><div class="a2ui-skeleton-dot"></div><span>다음 UI 카드 구성 중…</span></div></div>`;
    }
    return '<div class="a2ui-skeleton" aria-busy="true"><div class="a2ui-skeleton-dot"></div><span>UI 카드 구성 중...</span></div>';
  }
  const trimmed = String(rawJson || '').trim();
  if (!trimmed) return null;
  const { nodes, fallbacks } = parseA2uiNodesAndFallbacks(trimmed);
  const rendered = nodes.map(renderA2uiComponent).filter(Boolean);
  if (!rendered.length) return null;
  const fallbackHtml = fallbacks
    .map(raw => `<pre class="a2ui-fallback-raw"><code>${_a2uiEsc(raw)}</code></pre>`)
    .join('');
  return `<div class="a2ui-stack">${rendered.join('')}${fallbackHtml}</div>`;
}

function _syncA2uiSelectionMeta(card) {
  if (!card) return;
  const allItems = card.querySelectorAll('.a2ui-step-item.is-checkable');
  const selectedCount = card.querySelectorAll('.a2ui-step-item.is-selected, .a2ui-step-item.is-done').length;
  const countEl = card.querySelector('.a2ui-selection-count');
  if (countEl) countEl.textContent = `${selectedCount}개 선택됨`;
  const toggleBtn = card.querySelector('.a2ui-select-all-btn');
  if (toggleBtn && allItems.length) {
    toggleBtn.textContent = selectedCount === allItems.length ? '전체 해제' : '전체 선택';
  }
  const hintEl = card.querySelector('.a2ui-selection-hint');
  if (hintEl && selectedCount > 0) {
    hintEl.textContent = '';
    hintEl.hidden = true;
  }
}

function _setA2uiStepChecked(el, checked) {
  if (!el) return;
  const card = el.closest ? el.closest('.a2ui-steps') : null;
  const isSelectable = Boolean(card && card.getAttribute('data-a2ui-selectable') === '1');
  if (isSelectable) {
    el.classList.toggle('is-selected', checked);
  } else {
    el.classList.toggle('is-done', checked);
  }
  el.setAttribute('aria-checked', checked ? 'true' : 'false');
  const numEl = el.querySelector('.a2ui-step-check');
  if (numEl) {
    if (checked) {
      if (!numEl.dataset.origNum && numEl.textContent !== '✓') {
        numEl.dataset.origNum = numEl.textContent;
      }
      numEl.textContent = '✓';
    } else {
      numEl.textContent = isSelectable ? '' : (numEl.dataset.origNum || '');
    }
  }
}

function toggleA2uiStep(el) {
  if (!el) return;
  const card = el.closest ? el.closest('.a2ui-steps') : null;
  const isSelectable = Boolean(card && card.getAttribute('data-a2ui-selectable') === '1');
  const nextChecked = isSelectable
    ? !el.classList.contains('is-selected')
    : !el.classList.contains('is-done');
  _setA2uiStepChecked(el, nextChecked);
  if (card) _syncA2uiSelectionMeta(card);
}

function handleA2uiStepKeydown(event, el) {
  if (!event || !el) return;
  if (event.key === ' ' || event.key === 'Enter') {
    event.preventDefault();
    toggleA2uiStep(el);
  }
}

function toggleA2uiSelectAll(btn) {
  if (!btn || !btn.closest) return;
  const card = btn.closest('.a2ui-steps');
  if (!card) return;
  const items = Array.from(card.querySelectorAll('.a2ui-step-item.is-checkable'));
  if (!items.length) return;
  const allChecked = items.every(item => item.classList.contains('is-selected') || item.classList.contains('is-done'));
  items.forEach(item => _setA2uiStepChecked(item, !allChecked));
  _syncA2uiSelectionMeta(card);
}

function _findA2uiTargetStepsCard(btn) {
  if (!btn || !btn.closest) return null;
  const ownCard = btn.closest('.a2ui-steps');
  if (ownCard) return ownCard;
  const stack = btn.closest('.a2ui-stack');
  const targetGroup = btn.getAttribute('data-a2ui-target') || '';
  if (stack) {
    if (targetGroup) {
      const matched = Array.from(stack.querySelectorAll('.a2ui-steps[data-a2ui-group]')).find(
        c => c.getAttribute('data-a2ui-group') === targetGroup
      );
      if (matched) return matched;
    }
    const candidates = Array.from(stack.querySelectorAll('.a2ui-steps')).filter(
      card => card.querySelector('.a2ui-step-item.is-checkable')
    );
    if (candidates.length === 1) return candidates[0];
    const actionsBar = btn.closest('.a2ui-actions');
    if (actionsBar && candidates.length > 1) {
      let prev = actionsBar.previousElementSibling;
      while (prev) {
        if (prev.matches && prev.matches('.a2ui-steps') && prev.querySelector('.a2ui-step-item.is-checkable')) {
          return prev;
        }
        prev = prev.previousElementSibling;
      }
      return candidates[candidates.length - 1];
    }
  }
  return null;
}

function _collectA2uiSelectedItems(card) {
  if (!card) return [];
  return Array.from(card.querySelectorAll('.a2ui-step-item.is-selected, .a2ui-step-item.is-done')).map(el => {
    const label = (el.getAttribute('data-a2ui-label') || (el.querySelector('.a2ui-step-name') ? el.querySelector('.a2ui-step-name').textContent : '')).trim();
    const value = (el.getAttribute('data-a2ui-value') || '').trim();
    return { label, value };
  }).filter(item => item.label || item.value);
}

function _buildA2uiSelectionPayload(template, selected) {
  const lines = selected.map(item => {
    if (item.value && item.value !== item.label) {
      return `- ${item.label} (${item.value})`;
    }
    return `- ${item.label || item.value}`;
  });
  const listText = lines.join('\n');
  let finalPayload = String(template || '').trim();
  if (/\{\{selected\}\}|\{\{count\}\}/.test(finalPayload)) {
    finalPayload = finalPayload
      .replace(/\{\{selected\}\}/g, listText)
      .replace(/\{\{count\}\}/g, String(selected.length));
    return finalPayload.trim();
  }
  return `${finalPayload}\n\n${listText}`.trim();
}

function handleA2uiAction(btn) {
  if (!btn) return;
  const payload = btn.getAttribute('data-a2ui-payload') || '';
  if (!payload.trim()) return;

  const withSelected = btn.getAttribute('data-a2ui-with-selected') === '1';
  let finalPayload = payload;
  if (withSelected) {
    const requireSelected = btn.getAttribute('data-a2ui-require-selected') === '1';
    const card = _findA2uiTargetStepsCard(btn);
    const selected = _collectA2uiSelectedItems(card);
    if (!selected.length) {
      if (requireSelected) {
        const msg = '선택된 항목이 없습니다. 먼저 체크박스를 선택해 주세요.';
        if (card) {
          const hintEl = card.querySelector('.a2ui-selection-hint');
          if (hintEl) {
            hintEl.textContent = msg;
            hintEl.hidden = false;
          }
        }
        if (typeof showToast === 'function') {
          showToast(msg, 'warn');
        }
        return;
      }
      finalPayload = payload
        .replace(/\{\{selected\}\}/g, '없음')
        .replace(/\{\{count\}\}/g, '0')
        .trim();
    } else {
      finalPayload = _buildA2uiSelectionPayload(payload, selected);
    }
  }

  if (!finalPayload) return;
  if (typeof sendUserMessage === 'function') {
    sendUserMessage(finalPayload);
  }
}
