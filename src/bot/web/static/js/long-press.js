// ─── 공통 롱프레스(Long-Press) UX 유틸리티 ───
// 스크롤/스와이프 중 오발동 차단, 멀티터치 취소, 포인터/터치 중복 발화 방지,
// 전역 scroll(capture:true)/blur/visibilitychange/pointercancel/touchcancel 일괄 정리.
(function initOshyunLongPress(global) {
  'use strict';

  if (global.OshyunLongPress) return;

  const DEFAULTS = Object.freeze({
    LONG_PRESS_MS: 450,
    VISUAL_DELAY_MS: 180,
    MOVE_TOLERANCE_PX: 9,
    TOUCH_MOUSE_GUARD_MS: 700,
    CLICK_SUPPRESS_MS: 400,
    CONTEXT_SUPPRESS_MS: 1200,
  });

  const activePendingControllers = new Set();
  let globalListenersBound = false;

  function cancelAllPending(reason) {
    if (!activePendingControllers.size) return;
    for (const ctrl of Array.from(activePendingControllers)) {
      try {
        ctrl.cancel(reason || 'global');
      } catch (_) {}
    }
  }

  function ensureGlobalListeners() {
    if (globalListenersBound || typeof document === 'undefined' || typeof window === 'undefined') return;
    globalListenersBound = true;

    const onScroll = () => cancelAllPending('scroll');
    const onBlur = () => cancelAllPending('blur');
    const onPageHide = () => cancelAllPending('pagehide');
    const onPointerCancel = () => cancelAllPending('pointercancel');
    const onTouchCancel = () => cancelAllPending('touchcancel');
    const onVisibilityChange = () => {
      if (document.hidden) cancelAllPending('visibility');
    };

    document.addEventListener('scroll', onScroll, { passive: true, capture: true });
    window.addEventListener('blur', onBlur);
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pointercancel', onPointerCancel, { passive: true });
    window.addEventListener('touchcancel', onTouchCancel, { passive: true });
    document.addEventListener('visibilitychange', onVisibilityChange);
  }

  function clearTextSelection() {
    try {
      if (typeof window !== 'undefined' && typeof window.getSelection === 'function') {
        const sel = window.getSelection();
        if (sel && typeof sel.removeAllRanges === 'function') sel.removeAllRanges();
      }
    } catch (_) {}
  }

  function triggerLongPressHaptic(fromMouse, ms) {
    if (fromMouse) return;
    const isAndroidUa = typeof navigator !== 'undefined' && /Android/i.test(navigator.userAgent || '');
    const isAndroidNative = typeof document !== 'undefined' && document.body && document.body.classList.contains('android-native');
    // Android Chrome/WebView는 자체 롱프레스(contextmenu) 시스템 햅틱을 1회 발생시키므로 JS 중복 진동 생략
    if (isAndroidUa || isAndroidNative) return;
    const duration = typeof ms === 'number' ? ms : 12;
    if (typeof global.triggerHaptic === 'function') {
      try { global.triggerHaptic(duration); } catch (_) {}
      return;
    }
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      try { navigator.vibrate(duration); } catch (_) {}
    }
  }

  function createController(options) {
    const opts = options || {};
    const defaultHoldMs = typeof opts.holdMs === 'number' ? opts.holdMs : DEFAULTS.LONG_PRESS_MS;
    const defaultVisualDelayMs = typeof opts.visualDelayMs === 'number' ? opts.visualDelayMs : DEFAULTS.VISUAL_DELAY_MS;
    const defaultMoveTolerance = typeof opts.moveTolerance === 'number' ? opts.moveTolerance : DEFAULTS.MOVE_TOLERANCE_PX;
    const clickSuppressMs = typeof opts.clickSuppressMs === 'number' ? opts.clickSuppressMs : DEFAULTS.CLICK_SUPPRESS_MS;
    const contextSuppressMs = typeof opts.contextSuppressMs === 'number' ? opts.contextSuppressMs : DEFAULTS.CONTEXT_SUPPRESS_MS;
    const touchMouseGuardMs = typeof opts.touchMouseGuardMs === 'number' ? opts.touchMouseGuardMs : DEFAULTS.TOUCH_MOUSE_GUARD_MS;

    let pressTimer = null;
    let visualTimer = null;
    let ctx = null;
    let visualShown = false;
    let firedThisPress = false;
    let lastTouchTime = 0;
    let lastLongPressTime = 0;
    let suppressClickUntil = 0;
    let suppressContextMenuUntil = 0;

    function clearTimersOnly() {
      if (pressTimer) {
        clearTimeout(pressTimer);
        pressTimer = null;
      }
      if (visualTimer) {
        clearTimeout(visualTimer);
        visualTimer = null;
      }
    }

    function hideVisual(targetCtx) {
      if (!visualShown) return;
      visualShown = false;
      if (typeof opts.onVisualEnd === 'function') {
        try { opts.onVisualEnd(targetCtx); } catch (_) {}
      }
    }

    const controller = {
      start(params) {
        ensureGlobalListeners();
        controller.cancel('restart');

        const p = params || {};
        const holdMs = typeof p.holdMs === 'number' ? p.holdMs : defaultHoldMs;
        const visualDelayMs = typeof p.visualDelayMs === 'number' ? p.visualDelayMs : defaultVisualDelayMs;
        const moveTolerance = typeof p.moveTolerance === 'number' ? p.moveTolerance : defaultMoveTolerance;

        ctx = {
          startX: p.clientX || 0,
          startY: p.clientY || 0,
          clientX: p.clientX || 0,
          clientY: p.clientY || 0,
          fromMouse: Boolean(p.fromMouse),
          target: p.target || null,
          data: p.data,
          moveTolerance,
        };
        firedThisPress = false;
        suppressClickUntil = 0;
        activePendingControllers.add(controller);

        if (visualDelayMs >= 0 && typeof opts.onVisualStart === 'function') {
          visualTimer = setTimeout(() => {
            visualTimer = null;
            if (!ctx || firedThisPress) return;
            visualShown = true;
            try { opts.onVisualStart(ctx); } catch (_) {}
          }, visualDelayMs);
        }

        pressTimer = setTimeout(() => {
          pressTimer = null;
          if (visualTimer) {
            clearTimeout(visualTimer);
            visualTimer = null;
          }
          const firedCtx = ctx;
          activePendingControllers.delete(controller);
          if (!firedCtx) return;

          hideVisual(firedCtx);
          firedThisPress = true;
          lastLongPressTime = Date.now();
          suppressClickUntil = lastLongPressTime + clickSuppressMs + 400;
          if (!firedCtx.fromMouse) {
            suppressContextMenuUntil = lastLongPressTime + contextSuppressMs;
          }
          if (opts.clearSelection !== false) clearTextSelection();
          if (opts.haptic !== false) triggerLongPressHaptic(firedCtx.fromMouse, opts.hapticMs);

          if (typeof opts.onLongPress === 'function') {
            opts.onLongPress(firedCtx);
          }
          ctx = null;
        }, holdMs);
      },

      move(clientX, clientY) {
        if (!ctx) return false;
        ctx.clientX = clientX;
        ctx.clientY = clientY;
        const dx = clientX - ctx.startX;
        const dy = clientY - ctx.startY;
        if (Math.hypot(dx, dy) > ctx.moveTolerance) {
          controller.cancel('move');
          return true;
        }
        return false;
      },

      cancel(reason) {
        const hadPending = Boolean(pressTimer || visualTimer || ctx);
        const prevCtx = ctx;
        clearTimersOnly();
        activePendingControllers.delete(controller);
        ctx = null;
        hideVisual(prevCtx);
        if (hadPending && typeof opts.onCancel === 'function') {
          try { opts.onCancel(prevCtx, reason || 'manual'); } catch (_) {}
        }
      },

      finish() {
        clearTimersOnly();
        activePendingControllers.delete(controller);
        const prevCtx = ctx;
        ctx = null;
        hideVisual(prevCtx);

        if (firedThisPress) {
          const now = Date.now();
          suppressClickUntil = Math.max(suppressClickUntil, now + clickSuppressMs);
          if (!prevCtx || !prevCtx.fromMouse) {
            suppressContextMenuUntil = Math.max(suppressContextMenuUntil, now + 500);
          }
          firedThisPress = false;
          if (opts.clearSelection !== false) clearTextSelection();
          return true;
        }
        return false;
      },

      isPending() {
        return Boolean(pressTimer && ctx);
      },

      isActiveTouch() {
        return Boolean(ctx && !ctx.fromMouse);
      },

      isFired() {
        return firedThisPress;
      },

      getContext() {
        return ctx;
      },

      markTouch() {
        lastTouchTime = Date.now();
      },

      isRecentTouch(guardMs) {
        const windowMs = typeof guardMs === 'number' ? guardMs : touchMouseGuardMs;
        return Date.now() - lastTouchTime < windowMs;
      },

      getLastTouchTime() {
        return lastTouchTime;
      },

      getLastLongPressTime() {
        return lastLongPressTime;
      },

      shouldSuppressClick() {
        return firedThisPress || Date.now() < suppressClickUntil;
      },

      consumeClickSuppression() {
        if (Date.now() < suppressClickUntil) {
          suppressClickUntil = 0;
          return true;
        }
        return false;
      },

      shouldSuppressContextMenu() {
        return firedThisPress || Date.now() < suppressContextMenuUntil;
      },

      resetSuppression() {
        firedThisPress = false;
        suppressClickUntil = 0;
      },
    };

    return controller;
  }

  ensureGlobalListeners();

  global.OshyunLongPress = {
    DEFAULTS,
    createController,
    cancelAllPending,
    clearTextSelection,
    triggerHaptic: triggerLongPressHaptic,
  };
})(typeof window !== 'undefined' ? window : globalThis);
