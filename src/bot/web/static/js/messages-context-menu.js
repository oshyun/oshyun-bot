// ─── 메시지 말풍선 롱프레스 & 우클릭 액션 메뉴 ───
let _activeMsgContextMenu = null;
let _activeMsgContextBackdrop = null;
let _activeMsgContextTarget = null;
let _msgContextOpenedAt = 0;
let _msgContextOpenVw = 0;
let _msgContextOpenVh = 0;
let _suppressMsgContextMenuUntil = 0;
let _suppressMsgClickUntil = 0;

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
      openMessageContextMenu(targetMsg, ctx.startX, ctx.startY);
    },
  });

  const isIgnoredPressTarget = (target) => {
    if (!target || !target.closest) return true;
    return Boolean(target.closest(
      '.msg-context-menu, .msg-context-backdrop, button, a, input, textarea, select, summary, .bubble-expand-btn, .thread-card-action-bar'
    ));
  };

  const startLongPress = (msgEl, x, y, fromMouse) => {
    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText) return;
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
    if (isIgnoredPressTarget(e.target)) return;
    const msgEl = e.target.closest('.msg');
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
    if (isIgnoredPressTarget(e.target)) return;
    const msgEl = e.target.closest('.msg');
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
    if (e.target && e.target.closest && e.target.closest('input, textarea, [contenteditable="true"]')) return;
    if (pressCtrl.isActiveTouch() || _activeMsgContextMenu || Date.now() < _suppressMsgClickUntil || pressCtrl.shouldSuppressClick()) {
      e.preventDefault();
    }
  });

  document.addEventListener('contextmenu', (e) => {
    if (Date.now() < _suppressMsgContextMenuUntil || pressCtrl.shouldSuppressContextMenu()) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (e.target && e.target.closest && e.target.closest('.msg-context-backdrop, .msg-context-menu')) {
      return;
    }
    const msgEl = e.target && e.target.closest ? e.target.closest('.msg') : null;
    if (!msgEl) return;
    if (e.target.closest('a, input, textarea, select')) return;

    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && sel.toString().trim().length > 0) return;

    const { buttons, metaText } = _collectMessageActionButtons(msgEl);
    if (!buttons.length && !metaText) return;

    e.preventDefault();
    pressCtrl.cancel('contextmenu');
    openMessageContextMenu(msgEl, e.clientX, e.clientY);
  }, true);

  document.addEventListener('click', (e) => {
    if (Date.now() < _suppressMsgClickUntil || pressCtrl.consumeClickSuppression()) {
      e.preventDefault();
      e.stopPropagation();
      _suppressMsgClickUntil = 0;
    }
  }, true);

  document.addEventListener('keydown', (e) => {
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
    if (_activeMsgContextMenu && Date.now() - _msgContextOpenedAt > 150 && e.target && !e.target.closest?.('.msg-context-menu')) {
      closeMessageContextMenu();
    }
  }, { passive: true, capture: true });
  window.addEventListener('blur', closeMessageContextMenu);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) closeMessageContextMenu();
  });
}
