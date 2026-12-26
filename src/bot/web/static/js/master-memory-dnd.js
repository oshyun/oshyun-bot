// ─── 마스터 메모리 카드 드래그·터치 DnD 및 오버레이 정리 (master-memory.js에서 분리) ───
let msbMemoryDndInitialized = false;
let _cleanupMsbMemoryDragFn = null;
function cleanupMsbMemoryDrag() {
  if (_cleanupMsbMemoryDragFn) {
    _cleanupMsbMemoryDragFn();
    return;
  }
  document.querySelectorAll('.msb-mem-drag-ghost').forEach(el => el.remove());
  document.querySelectorAll('.msb-mem-card.is-dragging').forEach(el => el.classList.remove('is-dragging'));
  const pipelineEl = document.getElementById('msb-mem-pipeline');
  if (pipelineEl) {
    pipelineEl.classList.remove('is-drag-active');
    pipelineEl.querySelectorAll('.msb-mem-node').forEach(node => {
      node.classList.remove('is-source-tier', 'drag-over');
    });
  }
}
function cleanupMsbMemoryTouchDrag() {
  cleanupMsbMemoryDrag();
}

function initMsbMemoryDragAndDrop() {
  if (msbMemoryDndInitialized) return;
  const listEl = document.getElementById('msb-memory-list');
  const pipelineEl = document.getElementById('msb-mem-pipeline');
  if (!listEl || !pipelineEl) return;
  msbMemoryDndInitialized = true;

  const sidebarEl = document.getElementById('master-sidebar');
  let activeDrag = null; // { itemId, fromTier, cardEl }
  let touchState = null; // { timer, active, itemId, fromTier, cardEl, startX, startY, ghostEl, hoveredNode }

  function isMsbSidebarOpen() {
    if (document.hidden) return false;
    if (!sidebarEl) return true;
    return sidebarEl.isConnected && sidebarEl.classList.contains('open');
  }

  function setPipelineDragState(isActive, sourceTier = '') {
    pipelineEl.classList.toggle('is-drag-active', isActive);
    pipelineEl.querySelectorAll('.msb-mem-node').forEach(node => {
      node.classList.toggle('is-source-tier', isActive && node.dataset.tier === sourceTier);
      if (!isActive) node.classList.remove('drag-over');
    });
  }

  function createMemoryDragGhost(cardEl) {
    const ghost = document.createElement('div');
    ghost.className = 'msb-mem-drag-ghost';
    const titleEl = cardEl.querySelector('.msb-mem-card-head');
    ghost.textContent = titleEl ? titleEl.textContent.replace('⋮⋮', '').trim() : '메모리 이동';
    return ghost;
  }

  const lpApi = window.OshyunLongPress || null;
  const LONG_PRESS_HOLD_MS = lpApi ? lpApi.DEFAULTS.LONG_PRESS_MS : 450;
  const MOVE_TOLERANCE_PX = lpApi ? lpApi.DEFAULTS.MOVE_TOLERANCE_PX : 9;
  const cardPressCtrl = lpApi ? lpApi.createController({
    holdMs: LONG_PRESS_HOLD_MS,
    visualDelayMs: -1,
    moveTolerance: MOVE_TOLERANCE_PX,
    haptic: false, // activateTouchDrag 에서 단일 햅틱 처리
    clearSelection: true,
    onLongPress: (ctx) => {
      activateTouchDrag({ clientX: ctx.startX, clientY: ctx.startY });
    },
    onCancel: (_ctx, reason) => {
      if (reason !== 'cleanup' && reason !== 'restart' && touchState && !touchState.active) {
        cleanupAllDragState();
      }
    },
  }) : null;

  function cleanupAllDragState() {
    if (cardPressCtrl) cardPressCtrl.cancel('cleanup');
    if (touchState) {
      if (touchState.timer) clearTimeout(touchState.timer);
      if (touchState.hoveredNode) touchState.hoveredNode.classList.remove('drag-over');
      if (touchState.ghostEl && touchState.ghostEl.parentNode) {
        touchState.ghostEl.parentNode.removeChild(touchState.ghostEl);
      }
      if (touchState.cardEl) touchState.cardEl.classList.remove('is-dragging');
      touchState = null;
    }
    if (activeDrag) {
      if (activeDrag.cardEl) activeDrag.cardEl.classList.remove('is-dragging');
      activeDrag = null;
    }
    setPipelineDragState(false);
    listEl.querySelectorAll('.msb-mem-card.is-dragging').forEach(el => el.classList.remove('is-dragging'));
    document.querySelectorAll('.msb-mem-drag-ghost').forEach(el => el.remove());
  }
  _cleanupMsbMemoryDragFn = cleanupAllDragState;

  // 데스크톱 HTML5 Drag & Drop (카드 리스트 위임)
  listEl.addEventListener('dragstart', e => {
    const card = e.target.closest('.msb-mem-card[draggable="true"]');
    if (!card || !isMsbSidebarOpen()) return;
    const itemId = card.dataset.itemId;
    const fromTier = card.dataset.tier;
    if (!itemId || !fromTier) return;

    cleanupAllDragState();
    activeDrag = { itemId, fromTier, cardEl: card };
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', itemId);
      if (typeof e.dataTransfer.setDragImage === 'function') {
        const ghost = createMemoryDragGhost(card);
        ghost.classList.add('is-native-preview');
        document.body.appendChild(ghost);
        e.dataTransfer.setDragImage(ghost, 24, 16);
        requestAnimationFrame(() => {
          if (ghost.parentNode) ghost.parentNode.removeChild(ghost);
        });
      }
    }
    requestAnimationFrame(() => {
      if (!activeDrag || activeDrag.cardEl !== card || !isMsbSidebarOpen()) {
        cleanupAllDragState();
        return;
      }
      card.classList.add('is-dragging');
      setPipelineDragState(true, fromTier);
    });
  });

  listEl.addEventListener('dragend', cleanupAllDragState);

  // 상단 계층 슬롯 Drop Target
  const canDropOnNode = node => Boolean(activeDrag && node.dataset.tier && node.dataset.tier !== activeDrag.fromTier);
  pipelineEl.querySelectorAll('.msb-mem-node').forEach(node => {
    node.addEventListener('dragenter', e => {
      if (!canDropOnNode(node)) return;
      e.preventDefault();
      node.classList.add('drag-over');
    });

    node.addEventListener('dragover', e => {
      if (!canDropOnNode(node)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      node.classList.add('drag-over');
    });

    node.addEventListener('dragleave', e => {
      if (!node.contains(e.relatedTarget)) {
        node.classList.remove('drag-over');
      }
    });

    node.addEventListener('drop', e => {
      e.preventDefault();
      const toTier = node.dataset.tier;
      const itemId = (activeDrag && activeDrag.itemId) || (e.dataTransfer && e.dataTransfer.getData('text/plain'));
      const fromTier = activeDrag && activeDrag.fromTier;
      cleanupAllDragState();
      if (itemId && toTier && toTier !== fromTier) {
        moveMasterMemoryItem(itemId, toTier);
      }
    });
  });

  // 모바일 터치 드래그 지원 (핸들 즉시 드래그 / 카드 공통 롱프레스 드래그)
  function activateTouchDrag(touch) {
    if (!touchState || touchState.active) return;
    if (!isMsbSidebarOpen() || !touchState.cardEl || !touchState.cardEl.isConnected) {
      cleanupAllDragState();
      return;
    }
    touchState.active = true;
    touchState.cardEl.classList.add('is-dragging');
    setPipelineDragState(true, touchState.fromTier);
    if (lpApi) {
      lpApi.clearTextSelection();
      lpApi.triggerHaptic(false, 15);
    } else if (navigator.vibrate) {
      try { navigator.vibrate(15); } catch (_) {}
    }
    const ghost = createMemoryDragGhost(touchState.cardEl);
    ghost.style.left = `${touch.clientX}px`;
    ghost.style.top = `${touch.clientY}px`;
    document.body.appendChild(ghost);
    touchState.ghostEl = ghost;
  }

  listEl.addEventListener('touchstart', e => {
    cleanupAllDragState();
    if (e.touches.length !== 1 || !isMsbSidebarOpen()) return;
    if (e.target.closest('button')) return;
    const card = e.target.closest('.msb-mem-card[data-item-id]');
    if (!card) return;
    const touch = e.touches[0];
    const isHandle = Boolean(e.target.closest('.msb-mem-drag-handle'));
    touchState = {
      timer: null,
      active: false,
      itemId: card.dataset.itemId,
      fromTier: card.dataset.tier,
      cardEl: card,
      startX: touch.clientX,
      startY: touch.clientY,
      ghostEl: null,
      hoveredNode: null,
    };
    if (isHandle) {
      activateTouchDrag(touch);
    } else if (cardPressCtrl) {
      cardPressCtrl.markTouch();
      cardPressCtrl.start({
        clientX: touch.clientX,
        clientY: touch.clientY,
        fromMouse: false,
        target: card,
      });
    } else {
      touchState.timer = setTimeout(() => activateTouchDrag(touch), LONG_PRESS_HOLD_MS);
    }
  }, { passive: true });

  listEl.addEventListener('touchmove', e => {
    if (!touchState) return;
    if (e.touches.length !== 1 || !isMsbSidebarOpen() || !touchState.cardEl || !touchState.cardEl.isConnected) {
      cleanupAllDragState();
      return;
    }
    const touch = e.touches[0];
    if (!touchState.active) {
      if (cardPressCtrl) {
        if (cardPressCtrl.move(touch.clientX, touch.clientY)) cleanupAllDragState();
      } else {
        const dx = Math.abs(touch.clientX - touchState.startX);
        const dy = Math.abs(touch.clientY - touchState.startY);
        if (Math.hypot(dx, dy) > MOVE_TOLERANCE_PX) {
          cleanupAllDragState();
        }
      }
      return;
    }
    e.preventDefault();
    if (touchState.ghostEl) {
      touchState.ghostEl.style.left = `${touch.clientX}px`;
      touchState.ghostEl.style.top = `${touch.clientY}px`;
    }
    const hitEl = document.elementFromPoint(touch.clientX, touch.clientY);
    const targetNode = hitEl ? hitEl.closest('#msb-mem-pipeline .msb-mem-node') : null;
    if (touchState.hoveredNode && touchState.hoveredNode !== targetNode) {
      touchState.hoveredNode.classList.remove('drag-over');
    }
    if (targetNode && targetNode.dataset.tier !== touchState.fromTier) {
      targetNode.classList.add('drag-over');
      touchState.hoveredNode = targetNode;
    } else {
      touchState.hoveredNode = null;
    }
  }, { passive: false });

  listEl.addEventListener('contextmenu', e => {
    if (touchState || (cardPressCtrl && cardPressCtrl.shouldSuppressContextMenu())) {
      e.preventDefault();
    }
  });

  document.addEventListener('scroll', () => {
    if (touchState && !touchState.active) {
      cleanupAllDragState();
    }
  }, { passive: true, capture: true });

  const finishTouchDrag = () => {
    if (cardPressCtrl) cardPressCtrl.finish();
    if (!touchState) return;
    const targetTier = touchState.active && touchState.hoveredNode ? touchState.hoveredNode.dataset.tier : null;
    const itemId = touchState.itemId;
    const fromTier = touchState.fromTier;
    cleanupAllDragState();
    if (targetTier && targetTier !== fromTier && itemId) {
      moveMasterMemoryItem(itemId, targetTier);
    }
  };

  window.addEventListener('touchend', finishTouchDrag, { passive: true });
  window.addEventListener('touchcancel', cleanupAllDragState, { passive: true });
  window.addEventListener('pointercancel', cleanupAllDragState, { passive: true });
  window.addEventListener('blur', cleanupAllDragState);
  window.addEventListener('pagehide', cleanupAllDragState);
  window.addEventListener('resize', () => {
    if (!isMsbSidebarOpen()) cleanupAllDragState();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) cleanupAllDragState();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && (activeDrag || touchState)) {
      cleanupAllDragState();
    }
  });

  if (sidebarEl && typeof MutationObserver === 'function') {
    const classObserver = new MutationObserver(() => {
      if (!isMsbSidebarOpen()) cleanupAllDragState();
    });
    classObserver.observe(sidebarEl, { attributes: true, attributeFilter: ['class', 'style', 'hidden'] });
    if (sidebarEl.parentNode) {
      const unmountObserver = new MutationObserver(() => {
        if (!sidebarEl.isConnected) {
          cleanupAllDragState();
          classObserver.disconnect();
          unmountObserver.disconnect();
        }
      });
      unmountObserver.observe(sidebarEl.parentNode, { childList: true });
    }
  }
}
