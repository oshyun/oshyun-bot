// ─── 메시지 말풍선 롱프레스 텍스트 선택 시트 & 우클릭 액션 메뉴 ───
let _activeMsgContextMenu = null;
let _activeMsgContextBackdrop = null;
let _activeMsgContextTarget = null;
let _msgContextOpenedAt = 0;
let _msgContextOpenVw = 0;
let _msgContextOpenVh = 0;
let _suppressMsgContextMenuUntil = 0;
let _suppressMsgClickUntil = 0;

let _activeMsgSelectOverlay = null;
let _activeMsgSelectTarget = null;
let _msgSelectOpenedAt = 0;
let _msgSelectSelectionListener = null;

const _SELECT_SKIP_SELECTOR = [
  '.msg-actions',
  '.assistant-head',
  '.steps',
  '.thread-card-action-bar',
  '.btn-open-thread-inline',
  '.bubble-expand-btn',
  '.code-copy-btn',
  '.a2ui-actions',
  '.msg-meta',
  '.msg-time',
  '.queue-status-tag',
  '.msg-user-footer',
  '.sr-only',
  'button',
  'svg',
  'script',
  'style',
].join(', ');

const _BLOCK_TAGS = new Set([
  'ADDRESS', 'ARTICLE', 'ASIDE', 'BLOCKQUOTE', 'BR', 'DD', 'DIV', 'DL', 'DT',
  'FIELDSET', 'FIGCAPTION', 'FIGURE', 'FOOTER', 'FORM', 'H1', 'H2', 'H3', 'H4',
  'H5', 'H6', 'HEADER', 'HR', 'LI', 'MAIN', 'NAV', 'OL', 'P', 'PRE', 'SECTION',
  'TABLE', 'TR', 'UL',
]);

function _extractCleanTextFromNode(root) {
  if (!root) return '';
  const parts = [];

  function walk(node) {
    if (!node) return;
    if (node.nodeType === 3) {
      parts.push(node.nodeValue || '');
      return;
    }
    if (node.nodeType !== 1) return;
    if (typeof node.matches === 'function' && node.matches(_SELECT_SKIP_SELECTOR)) return;

    const tag = node.tagName;
    if (tag === 'BR') {
      parts.push('\n');
      return;
    }

    const isBlock = _BLOCK_TAGS.has(tag);
    if (isBlock && parts.length > 0 && !parts[parts.length - 1].endsWith('\n')) {
      parts.push('\n');
    }

    const children = node.childNodes || [];
    for (let i = 0; i < children.length; i++) {
      walk(children[i]);
    }

    if (tag === 'TD' || tag === 'TH') {
      parts.push('\t');
    } else if (isBlock && parts.length > 0 && !parts[parts.length - 1].endsWith('\n')) {
      parts.push('\n');
    }
  }

  walk(root);
  return parts
    .join('')
    .replace(/\t+\n/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function _getRawMessageTextFromRoom(msgEl) {
  if (!msgEl || typeof msgEl.getAttribute !== 'function') return '';
  const idxAttr = msgEl.getAttribute('data-msg-idx');
  if (idxAttr === null || idxAttr === '') return '';
  const idx = Number(idxAttr);
  if (!Number.isFinite(idx) || idx < 0) return '';
  if (typeof getCurrentRoom !== 'function') return '';
  const room = getCurrentRoom();
  const msg = room && Array.isArray(room.messages) ? room.messages[idx] : null;
  return msg && typeof msg.text === 'string' ? msg.text.trim() : '';
}

function _extractMessageSelectableText(msgEl) {
  if (!msgEl) return '';

  // 사용자 말풍선은 접힘(.is-collapsed) 상태와 무관하게 원문 전체를 우선 반환
  if (msgEl.classList && msgEl.classList.contains('user')) {
    const rawUserText = _getRawMessageTextFromRoom(msgEl);
    if (rawUserText) return rawUserText;
    const bodyEl = msgEl.querySelector ? (msgEl.querySelector('.bubble-text-body') || msgEl.querySelector('.bubble')) : null;
    if (bodyEl) {
      const cleaned = _extractCleanTextFromNode(bodyEl);
      if (cleaned) return cleaned;
    }
  }

  // 어시스턴트/통합 말풍선은 렌더링된 본문(.md, .sub-agent-md, .slot-live-stream-rendered, .bubble)에서 UI 크롬을 제외한 가독성 텍스트 추출
  if (msgEl.querySelectorAll) {
    const contentNodes = Array.from(msgEl.querySelectorAll('.md, .sub-agent-md, .slot-live-stream-rendered, .bubble-text-body, .bubble'))
      .filter((el) => {
        if (el.closest('.msg') !== msgEl) return false;
        // 상위 노드도 이미 선택 목록에 포함된 경우 중복 추출 방지
        let p = el.parentElement;
        while (p && p !== msgEl) {
          if (p.matches && p.matches('.md, .sub-agent-md, .slot-live-stream-rendered, .bubble-text-body, .bubble')) return false;
          p = p.parentElement;
        }
        return true;
      });
    if (contentNodes.length > 0) {
      const chunks = contentNodes
        .map((node) => _extractCleanTextFromNode(node))
        .filter(Boolean);
      if (chunks.length > 0) return chunks.join('\n\n');
    }
  }

  const rawText = _getRawMessageTextFromRoom(msgEl);
  if (rawText) return rawText;

  return _extractCleanTextFromNode(msgEl);
}

function _isCopyActionButton(srcBtn, meta) {
  const label = ((meta && meta.label) || '').trim();
  const title = ((meta && meta.title) || '').trim();
  return label === '복사' || label === '메시지 복사' || title === '복사' || title === '메시지 복사';
}

function closeMessageSelectSheet(options = {}) {
  if (_msgSelectSelectionListener) {
    document.removeEventListener('selectionchange', _msgSelectSelectionListener);
    _msgSelectSelectionListener = null;
  }
  if (_activeMsgSelectOverlay) {
    _activeMsgSelectOverlay.remove();
    _activeMsgSelectOverlay = null;
  }
  if (typeof window !== 'undefined' && window.OshyunLongPress && typeof window.OshyunLongPress.clearTextSelection === 'function') {
    window.OshyunLongPress.clearTextSelection();
  }
  if (_activeMsgSelectTarget) {
    _activeMsgSelectTarget.classList.remove('is-context-active');
    _activeMsgSelectTarget = null;
  }
  document.querySelectorAll('.msg-select-overlay').forEach(el => el.remove());
  document.querySelectorAll('.msg.is-context-active').forEach(el => el.classList.remove('is-context-active'));

  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('msg-select-sheet', options);
  }
}

function _getSelectionTextInside(container) {
  if (!container || typeof window === 'undefined' || typeof window.getSelection !== 'function') return '';
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return '';
  const anchorNode = sel.anchorNode;
  const focusNode = sel.focusNode;
  const insideAnchor = anchorNode && container.contains(anchorNode);
  const insideFocus = focusNode && container.contains(focusNode);
  if (!insideAnchor && !insideFocus) return '';
  return String(sel.toString() || '');
}

function _selectAllTextInside(container) {
  if (!container || typeof window === 'undefined' || typeof window.getSelection !== 'function' || typeof document.createRange !== 'function') {
    return '';
  }
  try {
    const range = document.createRange();
    range.selectNodeContents(container);
    const sel = window.getSelection();
    if (sel) {
      sel.removeAllRanges();
      sel.addRange(range);
    }
    return String((sel && sel.toString()) || container.textContent || '');
  } catch (_) {
    return '';
  }
}

function openMessageSelectSheet(msgEl) {
  if (!msgEl) return false;
  const fullText = _extractMessageSelectableText(msgEl);
  if (!fullText) return false;

  closeMessageContextMenu();
  closeMessageSelectSheet({ skipHistoryBack: true });

  const { buttons, metaText } = _collectMessageActionButtons(msgEl);

  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay open msg-select-overlay';
  overlay.setAttribute('data-no-swipe', '1');

  const sheet = document.createElement('div');
  sheet.className = 'modal-card msg-select-sheet';
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  sheet.setAttribute('aria-label', '텍스트 선택');

  // 헤더
  const header = document.createElement('div');
  header.className = 'msg-select-header';

  const titleWrap = document.createElement('div');
  titleWrap.className = 'msg-select-title-wrap';

  const titleEl = document.createElement('div');
  titleEl.className = 'msg-select-title';
  titleEl.textContent = '텍스트 선택';

  const statusEl = document.createElement('div');
  statusEl.className = 'msg-select-status';
  statusEl.textContent = '드래그하거나 길게 눌러 원하는 부분만 선택';

  titleWrap.appendChild(titleEl);
  titleWrap.appendChild(statusEl);

  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'icon-btn msg-select-close-btn';
  closeBtn.setAttribute('aria-label', '닫기');
  closeBtn.title = '닫기';
  closeBtn.innerHTML = '<svg class="i" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  closeBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    closeMessageSelectSheet();
  });

  header.appendChild(titleWrap);
  header.appendChild(closeBtn);

  // 선택 가능한 본문 영역
  const bodyWrap = document.createElement('div');
  bodyWrap.className = 'msg-select-body-wrap';

  const bodyEl = document.createElement('div');
  bodyEl.className = 'msg-select-body';
  bodyEl.setAttribute('tabindex', '0');
  bodyEl.textContent = fullText;
  bodyWrap.appendChild(bodyEl);

  // 선택 액션 툴바
  const toolbar = document.createElement('div');
  toolbar.className = 'msg-select-toolbar';

  const copySelectedBtn = document.createElement('button');
  copySelectedBtn.type = 'button';
  copySelectedBtn.className = 'btn accent msg-select-copy-sel-btn';
  copySelectedBtn.textContent = '선택 복사';
  copySelectedBtn.disabled = true;

  const selectAllBtn = document.createElement('button');
  selectAllBtn.type = 'button';
  selectAllBtn.className = 'btn msg-select-all-btn';
  selectAllBtn.textContent = '전체 선택';

  const copyAllBtn = document.createElement('button');
  copyAllBtn.type = 'button';
  copyAllBtn.className = 'btn msg-select-copy-all-btn';
  copyAllBtn.textContent = '전체 복사';

  let cachedSelectedText = '';

  const syncSelectionState = (overrideText) => {
    const liveSel = typeof overrideText === 'string' ? overrideText : _getSelectionTextInside(bodyEl);
    const trimmedLen = liveSel.trim().length;
    if (trimmedLen > 0) {
      cachedSelectedText = liveSel;
      copySelectedBtn.disabled = false;
      copySelectedBtn.textContent = `선택 복사 (${trimmedLen}자)`;
      statusEl.textContent = `${trimmedLen}자 선택됨`;
      statusEl.classList.add('has-selection');
    } else {
      cachedSelectedText = '';
      copySelectedBtn.disabled = true;
      copySelectedBtn.textContent = '선택 복사';
      statusEl.textContent = '드래그하거나 길게 눌러 원하는 부분만 선택';
      statusEl.classList.remove('has-selection');
    }
  };

  // 모바일/데스크톱에서 버튼 탭 시 기존 텍스트 선택이 풀리지 않도록 포인터 다운 기본 동작 차단
  const preserveSelectionOnPress = (e) => {
    const live = _getSelectionTextInside(bodyEl);
    if (live.trim().length > 0) cachedSelectedText = live;
    e.preventDefault();
  };
  copySelectedBtn.addEventListener('mousedown', preserveSelectionOnPress);
  copySelectedBtn.addEventListener('pointerdown', preserveSelectionOnPress);
  selectAllBtn.addEventListener('mousedown', (e) => e.preventDefault());
  selectAllBtn.addEventListener('pointerdown', (e) => e.preventDefault());

  copySelectedBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const targetText = _getSelectionTextInside(bodyEl) || cachedSelectedText;
    if (!targetText || !targetText.trim()) return;
    if (typeof copyMessageText === 'function') {
      copyMessageText(targetText);
    }
    closeMessageSelectSheet();
  });

  selectAllBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const selected = _selectAllTextInside(bodyEl);
    syncSelectionState(selected || fullText);
  });

  copyAllBtn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (typeof copyMessageText === 'function') {
      copyMessageText(fullText);
    }
    closeMessageSelectSheet();
  });

  toolbar.appendChild(copySelectedBtn);
  toolbar.appendChild(selectAllBtn);
  toolbar.appendChild(copyAllBtn);

  sheet.appendChild(header);
  sheet.appendChild(bodyWrap);
  sheet.appendChild(toolbar);

  // 기존 메시지 액션(답장, 공유, 음성, 편집, 재시도, 스레드, 삭제 등) 하단 스트립 통합
  const secondaryActions = [];
  buttons.forEach((srcBtn) => {
    const meta = _buildContextMenuItemMeta(srcBtn);
    if (_isCopyActionButton(srcBtn, meta)) return;
    secondaryActions.push({ srcBtn, meta });
  });

  if (secondaryActions.length > 0 || metaText) {
    const footer = document.createElement('div');
    footer.className = 'msg-select-footer';

    if (secondaryActions.length > 0) {
      const strip = document.createElement('div');
      strip.className = 'msg-select-actions-strip';
      secondaryActions.forEach(({ srcBtn, meta }) => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'msg-select-action-chip' + (srcBtn.classList.contains('danger') ? ' danger' : '');
        if (meta.title) chip.title = meta.title;
        if (meta.svgEl) {
          chip.appendChild(meta.svgEl.cloneNode(true));
        } else if (meta.svgHtml) {
          chip.insertAdjacentHTML('beforeend', meta.svgHtml);
        }
        const span = document.createElement('span');
        span.textContent = meta.label || '작업';
        chip.appendChild(span);
        chip.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          closeMessageSelectSheet({ skipHistoryBack: true });
          srcBtn.click();
        });
        strip.appendChild(chip);
      });
      footer.appendChild(strip);
    }

    if (metaText) {
      const metaEl = document.createElement('div');
      metaEl.className = 'msg-select-meta';
      metaEl.textContent = metaText;
      metaEl.title = metaText;
      footer.appendChild(metaEl);
    }

    sheet.appendChild(footer);
  }

  overlay.appendChild(sheet);

  overlay.addEventListener('click', (e) => {
    if (e.target !== overlay) return;
    if (Date.now() - _msgSelectOpenedAt < 120) return;
    e.preventDefault();
    e.stopPropagation();
    closeMessageSelectSheet();
  });

  document.body.appendChild(overlay);

  msgEl.classList.add('is-context-active');
  _activeMsgSelectOverlay = overlay;
  _activeMsgSelectTarget = msgEl;
  _msgSelectOpenedAt = Date.now();

  _msgSelectSelectionListener = () => syncSelectionState();
  document.addEventListener('selectionchange', _msgSelectSelectionListener);

  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('msg-select-sheet', {
      close: (opts) => closeMessageSelectSheet({ ...(opts || {}), fromManager: true }),
    });
  }

  return true;
}

function closeMessageContextMenu() {
  if (_activeMsgContextMenu) {
    _activeMsgContextMenu.remove();
    _activeMsgContextMenu = null;
  }
  if (_activeMsgContextBackdrop) {
    _activeMsgContextBackdrop.remove();
    _activeMsgContextBackdrop = null;
  }
  if (_activeMsgContextTarget) {
    _activeMsgContextTarget.classList.remove('is-context-active');
    _activeMsgContextTarget = null;
  }
  document.querySelectorAll('.msg-context-menu, .msg-context-backdrop').forEach(el => el.remove());
  document.querySelectorAll('.msg.is-context-active').forEach(el => el.classList.remove('is-context-active'));
}

function _collectMessageActionButtons(msgEl) {
  if (!msgEl) return { buttons: [], metaText: '' };
  const isAndroidNative = document.body.classList.contains('android-native');
  const actionsContainers = Array.from(msgEl.querySelectorAll('.thread-card-action-bar, .msg-actions'))
    .filter(el => el.closest('.msg') === msgEl);

  const buttons = [];
  let hasThreadBtn = false;
  let metaText = '';
  for (const container of actionsContainers) {
    const btns = container.querySelectorAll('button');
    for (const btn of btns) {
      if (btn.classList.contains('android-only-btn') && !isAndroidNative) continue;
      if (btn.classList.contains('is-thread')) hasThreadBtn = true;
      buttons.push(btn);
    }
    if (!metaText) {
      const metaEl = container.querySelector('.msg-meta');
      if (metaEl && metaEl.textContent) {
        metaText = metaEl.textContent.trim();
      }
    }
  }

  if (!hasThreadBtn) {
    const inlineThreadBtn = Array.from(msgEl.querySelectorAll('.btn-open-thread-inline'))
      .find(el => el.closest('.msg') === msgEl);
    if (inlineThreadBtn) {
      buttons.unshift(inlineThreadBtn);
    }
  }
  return { buttons, metaText };
}

function _buildContextMenuItemMeta(srcBtn) {
  const rawText = (srcBtn.textContent || '').trim();
  const titleAttr = (srcBtn.getAttribute('title') || srcBtn.getAttribute('aria-label') || '').trim();
  const svgEl = srcBtn.querySelector('svg');

  if (srcBtn.classList.contains('thread-card-btn')) {
    if (srcBtn.classList.contains('is-followup')) {
      return {
        label: rawText.replace(/^[↩↪]\s*/, '').trim() || '후속 지시',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
      };
    }
    if (srcBtn.classList.contains('is-open-room')) {
      return {
        label: rawText.replace(/\s*[↗]+$/, '').trim() || '원본 방 열기',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>',
      };
    }
    if (srcBtn.classList.contains('is-thread')) {
      return {
        label: rawText || '스레드 상세',
        title: titleAttr,
        svgHtml: '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
      };
    }
  }

  if (srcBtn.classList.contains('btn-open-thread-inline')) {
    return {
      label: '스레드 상세',
      title: titleAttr,
      svgEl,
    };
  }

  return {
    label: titleAttr || rawText || '작업',
    title: titleAttr,
    svgEl,
  };
}

function openMessageContextMenu(msgEl, clientX, clientY) {
  if (!msgEl) return;
  const { buttons, metaText } = _collectMessageActionButtons(msgEl);
  if (!buttons.length && !metaText) return;

  closeMessageContextMenu();

  const backdrop = document.createElement('div');
  backdrop.className = 'msg-context-backdrop';
  let backdropPressed = false;
  backdrop.addEventListener('pointerdown', (e) => {
    if (e.button !== undefined && e.button !== 0) return;
    if (e.isPrimary === false) return;
    if (Date.now() - _msgContextOpenedAt < 80) return;
    backdropPressed = true;
  });
  backdrop.addEventListener('pointercancel', () => {
    backdropPressed = false;
  });
  backdrop.addEventListener('pointerup', (e) => {
    if (!backdropPressed) return;
    e.preventDefault();
    e.stopPropagation();
    backdropPressed = false;
    _suppressMsgClickUntil = Date.now() + 350;
    closeMessageContextMenu();
  });
  backdrop.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (!backdropPressed) return;
    backdropPressed = false;
    closeMessageContextMenu();
  });
  backdrop.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (Date.now() < _suppressMsgContextMenuUntil || Date.now() - _msgContextOpenedAt < 400) {
      return;
    }
    closeMessageContextMenu();
  });

  const menu = document.createElement('div');
  menu.className = 'msg-context-menu';
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', '메시지 작업 메뉴');

  if (_extractMessageSelectableText(msgEl)) {
    const selectItem = document.createElement('button');
    selectItem.type = 'button';
    selectItem.className = 'msg-context-item is-select-text';
    selectItem.setAttribute('role', 'menuitem');
    selectItem.title = '텍스트 부분 선택 및 복사';
    selectItem.insertAdjacentHTML(
      'beforeend',
      '<svg class="i" viewBox="0 0 24 24"><path d="M4 7V4h16v3"/><path d="M9 20h6"/><path d="M12 4v16"/></svg>'
    );
    const selectLabel = document.createElement('span');
    selectLabel.className = 'msg-context-item-label';
    selectLabel.textContent = '텍스트 선택';
    selectItem.appendChild(selectLabel);
    selectItem.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      closeMessageContextMenu();
      openMessageSelectSheet(msgEl);
    });
    menu.appendChild(selectItem);
  }

  buttons.forEach((srcBtn) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'msg-context-item' + (srcBtn.classList.contains('danger') ? ' danger' : '');
    item.setAttribute('role', 'menuitem');

    const { label, title, svgEl, svgHtml } = _buildContextMenuItemMeta(srcBtn);
    if (title) item.title = title;

    if (svgEl) {
      item.appendChild(svgEl.cloneNode(true));
    } else if (svgHtml) {
      item.insertAdjacentHTML('beforeend', svgHtml);
    }
    const labelSpan = document.createElement('span');
    labelSpan.className = 'msg-context-item-label';
    labelSpan.textContent = label || '작업';
    item.appendChild(labelSpan);

    item.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      closeMessageContextMenu();
      srcBtn.click();
    });
    menu.appendChild(item);
  });

  if (metaText) {
    const metaDiv = document.createElement('div');
    metaDiv.className = 'msg-context-meta';
    metaDiv.textContent = metaText;
    metaDiv.title = metaText;
    menu.appendChild(metaDiv);
  }

  document.body.appendChild(backdrop);
  document.body.appendChild(menu);

  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const rect = menu.getBoundingClientRect();
  const pad = 12;

  let left = clientX - rect.width / 2;
  left = Math.max(pad, Math.min(left, vw - rect.width - pad));

  let top = clientY - rect.height - 14;
  if (top < pad) {
    top = Math.min(vh - rect.height - pad, clientY + 14);
    menu.style.transformOrigin = 'center top';
  } else {
    menu.style.transformOrigin = 'center bottom';
  }

  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  msgEl.classList.add('is-context-active');
  _msgContextOpenedAt = Date.now();
  _msgContextOpenVw = vw;
  _msgContextOpenVh = vh;
  _activeMsgContextBackdrop = backdrop;
  _activeMsgContextMenu = menu;
  _activeMsgContextTarget = msgEl;

  requestAnimationFrame(() => {
    if (_activeMsgContextMenu === menu) {
      menu.classList.add('open');
    }
  });
}

function bindMessageLongPressEvents() {
  if (window._msgLongPressBound) return;
  const lpApi = window.OshyunLongPress;
  if (!lpApi) return;
  window._msgLongPressBound = true;
  const pressCtrl = lpApi.createController({
    holdMs: lpApi.DEFAULTS.LONG_PRESS_MS,
    visualDelayMs: lpApi.DEFAULTS.VISUAL_DELAY_MS,
    moveTolerance: lpApi.DEFAULTS.MOVE_TOLERANCE_PX,
    haptic: true,
    hapticMs: 12,
    clearSelection: true,
    onVisualStart: (ctx) => {
      if (ctx && ctx.target) ctx.target.classList.add('is-pressing');
    },
    onVisualEnd: (ctx) => {
      if (ctx && ctx.target) ctx.target.classList.remove('is-pressing');
    },
    onLongPress: (ctx) => {
      const targetMsg = ctx && ctx.target;
      if (!targetMsg) return;
      _suppressMsgClickUntil = Date.now() + 800;
      if (!ctx.fromMouse) {
        _suppressMsgContextMenuUntil = Date.now() + lpApi.DEFAULTS.CONTEXT_SUPPRESS_MS;
      }
      if (!openMessageSelectSheet(targetMsg)) {
        openMessageContextMenu(targetMsg, ctx.startX, ctx.startY);
      }
    },
  });

  const asMsgElement = (target) => {
    if (!target) return null;
    if (target.nodeType === 1) return target;
    return target.parentElement || null;
  };

  const isIgnoredPressTarget = (target) => {
    const el = asMsgElement(target);
    if (!el || !el.closest) return true;
    return Boolean(el.closest(
      '.msg-select-overlay, .msg-select-sheet, .msg-context-menu, .msg-context-backdrop, button, a, input, textarea, select, summary, .bubble-expand-btn, .thread-card-action-bar'
    ));
  };

  const startLongPress = (msgEl, x, y, fromMouse) => {
    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText && !_extractMessageSelectableText(msgEl)) return;
    pressCtrl.start({
      clientX: x,
      clientY: y,
      fromMouse,
      target: msgEl,
    });
  };

  document.addEventListener('touchstart', (e) => {
    pressCtrl.markTouch();
    _suppressMsgClickUntil = 0;
    if (!e.touches || e.touches.length !== 1) {
      pressCtrl.cancel('multitouch');
      return;
    }
    const targetEl = asMsgElement(e.target);
    if (!targetEl || isIgnoredPressTarget(targetEl)) return;
    const msgEl = targetEl.closest('.msg');
    if (!msgEl) return;
    startLongPress(msgEl, e.touches[0].clientX, e.touches[0].clientY, false);
  }, { passive: true });

  document.addEventListener('touchmove', (e) => {
    if (!pressCtrl.isPending()) return;
    if (!e.touches || e.touches.length !== 1) {
      pressCtrl.cancel('multitouch');
      return;
    }
    pressCtrl.move(e.touches[0].clientX, e.touches[0].clientY);
  }, { passive: true });

  const endTouchPress = () => {
    pressCtrl.markTouch();
    if (pressCtrl.finish()) {
      _suppressMsgClickUntil = Date.now() + lpApi.DEFAULTS.CLICK_SUPPRESS_MS;
      _suppressMsgContextMenuUntil = Date.now() + 500;
    }
  };
  document.addEventListener('touchend', endTouchPress, { passive: true });
  document.addEventListener('touchcancel', () => {
    pressCtrl.markTouch();
    pressCtrl.cancel('touchcancel');
    pressCtrl.finish();
  }, { passive: true });

  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || pressCtrl.isRecentTouch()) return;
    _suppressMsgClickUntil = 0;
    const targetEl = asMsgElement(e.target);
    if (!targetEl || isIgnoredPressTarget(targetEl)) return;
    const msgEl = targetEl.closest('.msg');
    if (!msgEl) return;
    startLongPress(msgEl, e.clientX, e.clientY, true);
  });

  document.addEventListener('mousemove', (e) => {
    const ctx = pressCtrl.getContext();
    if (!ctx || !ctx.fromMouse) return;
    pressCtrl.move(e.clientX, e.clientY);
  }, { passive: true });

  document.addEventListener('mouseup', () => {
    const ctx = pressCtrl.getContext();
    if (pressCtrl.finish() && ctx && ctx.fromMouse) {
      _suppressMsgClickUntil = Date.now() + lpApi.DEFAULTS.CLICK_SUPPRESS_MS;
    }
  });

  document.addEventListener('selectstart', (e) => {
    const targetEl = asMsgElement(e.target);
    if (targetEl && targetEl.closest && targetEl.closest('input, textarea, [contenteditable="true"], .msg-select-overlay, .msg-select-sheet')) return;
    if (pressCtrl.isActiveTouch() || _activeMsgContextMenu || Date.now() < _suppressMsgClickUntil || pressCtrl.shouldSuppressClick()) {
      e.preventDefault();
    }
  });

  document.addEventListener('contextmenu', (e) => {
    const targetEl = asMsgElement(e.target);
    if (targetEl && targetEl.closest && targetEl.closest('.msg-select-overlay, .msg-select-sheet')) {
      return;
    }
    if (Date.now() < _suppressMsgContextMenuUntil || pressCtrl.shouldSuppressContextMenu()) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (targetEl && targetEl.closest && targetEl.closest('.msg-context-backdrop, .msg-context-menu')) {
      return;
    }
    const msgEl = targetEl && targetEl.closest ? targetEl.closest('.msg') : null;
    if (!msgEl) return;
    if (targetEl.closest('a, input, textarea, select')) return;

    const isTouchLongPressContext = pressCtrl.isActiveTouch() || pressCtrl.isRecentTouch(900);
    if (isTouchLongPressContext) {
      if (isIgnoredPressTarget(targetEl)) return;
      const { buttons, metaText } = _collectMessageActionButtons(msgEl);
      if (!buttons.length && !metaText && !_extractMessageSelectableText(msgEl)) return;
      e.preventDefault();
      e.stopPropagation();
      pressCtrl.cancel('touch-contextmenu');
      _suppressMsgClickUntil = Date.now() + 800;
      _suppressMsgContextMenuUntil = Date.now() + lpApi.DEFAULTS.CONTEXT_SUPPRESS_MS;
      if (typeof lpApi.clearTextSelection === 'function') lpApi.clearTextSelection();
      if (!openMessageSelectSheet(msgEl)) {
        openMessageContextMenu(msgEl, e.clientX, e.clientY);
      }
      return;
    }

    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && sel.toString().trim().length > 0) return;

    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText && !_extractMessageSelectableText(msgEl)) return;

    e.preventDefault();
    pressCtrl.cancel('contextmenu');
    openMessageContextMenu(msgEl, e.clientX, e.clientY);
  }, true);

  document.addEventListener('click', (e) => {
    const targetEl = asMsgElement(e.target);
    if (targetEl && targetEl.closest && targetEl.closest('.msg-select-overlay, .msg-select-sheet')) {
      return;
    }
    if (Date.now() < _suppressMsgClickUntil || pressCtrl.consumeClickSuppression()) {
      e.preventDefault();
      e.stopPropagation();
      _suppressMsgClickUntil = 0;
    }
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && _activeMsgSelectOverlay) {
      e.preventDefault();
      e.stopPropagation();
      closeMessageSelectSheet();
      return;
    }
    if (e.key === 'Escape' && _activeMsgContextMenu) {
      e.preventDefault();
      e.stopPropagation();
      closeMessageContextMenu();
    }
  }, true);

  window.addEventListener('resize', () => {
    if (!_activeMsgContextMenu) return;
    if (Date.now() - _msgContextOpenedAt < 250) return;
    if (Math.abs(window.innerWidth - _msgContextOpenVw) <= 20 && Math.abs(window.innerHeight - _msgContextOpenVh) <= 80) {
      return;
    }
    closeMessageContextMenu();
  }, { passive: true });
  document.addEventListener('scroll', (e) => {
    const targetEl = asMsgElement(e.target);
    if (_activeMsgContextMenu && Date.now() - _msgContextOpenedAt > 150 && targetEl && !targetEl.closest?.('.msg-context-menu')) {
      closeMessageContextMenu();
    }
  }, { passive: true, capture: true });
  window.addEventListener('blur', closeMessageContextMenu);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) closeMessageContextMenu();
  });
}
