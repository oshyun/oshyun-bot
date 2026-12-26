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

function _extractCompleteTopLevelJsonObjects(str, startPos = 0) {
  const objects = [];
  const len = str.length;
  let i = startPos;
  while (i < len) {
    // 다음 '{' 탐색 (문자열 바깥)
    while (i < len && str[i] !== '{') i++;
    if (i >= len) break;
    const objStart = i;
    let depth = 0;
    let inString = false;
    let escaped = false;
    let closedAt = -1;
    for (; i < len; i++) {
      const ch = str[i];
      if (inString) {
        if (escaped) {
          escaped = false;
        } else if (ch === '\\') {
          escaped = true;
        } else if (ch === '"') {
          inString = false;
        }
        continue;
      }
      if (ch === '"') {
        inString = true;
      } else if (ch === '{') {
        depth++;
      } else if (ch === '}') {
        depth--;
        if (depth === 0) {
          closedAt = i;
          i++;
          break;
        }
      }
    }
    if (closedAt !== -1) {
      const slice = str.slice(objStart, closedAt + 1);
      try {
        const parsed = JSON.parse(slice);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          objects.push(parsed);
        }
      } catch (_) {}
    } else {
      break;
    }
  }
  return objects;
}

function _extractProgressiveA2uiNodes(rawJson) {
  const trimmed = String(rawJson || '').trim();
  if (!trimmed) return [];
  // 이미 완전한 JSON 이면 그대로 파싱
  try {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed)) return parsed;
    if (parsed && Array.isArray(parsed.components)) return parsed.components;
    if (parsed && typeof parsed === 'object') return [parsed];
  } catch (_) {}

  // 스트리밍 중인 미완성 JSON 배열 `[ {...}, {...}, {미완성...` 또는 `{"components": [ {...}, ...`
  if (trimmed.startsWith('[')) {
    return _extractCompleteTopLevelJsonObjects(trimmed, 1);
  }
  if (trimmed.startsWith('{')) {
    const compMatch = trimmed.match(/"components"\s*:\s*\[/);
    if (compMatch && compMatch.index !== undefined) {
      return _extractCompleteTopLevelJsonObjects(trimmed, compMatch.index + compMatch[0].length);
    }
    return _extractCompleteTopLevelJsonObjects(trimmed, 0);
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
