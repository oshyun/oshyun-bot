// ─── 모바일 핀치 줌인/줌아웃 채팅방 본문 글자 크기 실시간 조절 및 visualViewport / IME 대응 (gestures.js에서 분리) ───

function initPinchZoomFontSize() {
  const hud = document.getElementById('pinch-font-hud');
  const hudSize = document.getElementById('pinch-hud-size');
  const hudBadge = document.getElementById('pinch-hud-badge');
  const hudFill = document.getElementById('pinch-hud-fill');

  let isPinching = false;
  let pinchStartDist = 0;
  let pinchStartFontSize = FONT_SIZE_DEFAULT;
  let pinchCurrentFontSize = FONT_SIZE_DEFAULT;
  let pinchRafId = null;
  let hudHideTimer = null;
  let hasMovedSignificantly = false;

  function getTouchDistance(t1, t2) {
    const dx = t1.clientX - t2.clientX;
    const dy = t1.clientY - t2.clientY;
    return Math.hypot(dx, dy);
  }

  function updateHud(size, isLimitMin, isLimitMax) {
    if (!hud) return;
    const rounded = Math.round(size * 2) / 2;
    if (hudSize) hudSize.textContent = formatFontSize(rounded);

    if (hudFill) {
      const pct = Math.max(0, Math.min(100, ((size - FONT_SIZE_MIN) / (FONT_SIZE_MAX - FONT_SIZE_MIN)) * 100));
      hudFill.style.width = pct + '%';
    }

    if (hudBadge) {
      if (isLimitMin) {
        hudBadge.textContent = '최소';
        hudBadge.className = 'pinch-hud-badge is-limit';
      } else if (isLimitMax) {
        hudBadge.textContent = '최대';
        hudBadge.className = 'pinch-hud-badge is-limit';
      } else if (rounded === FONT_SIZE_DEFAULT) {
        hudBadge.textContent = '기본값';
        hudBadge.className = 'pinch-hud-badge is-default';
      } else {
        hudBadge.textContent = '';
        hudBadge.className = 'pinch-hud-badge';
      }
    }
  }

  function showHud(size) {
    if (!hud) return;
    if (hudHideTimer) {
      clearTimeout(hudHideTimer);
      hudHideTimer = null;
    }
    updateHud(size, size <= FONT_SIZE_MIN, size >= FONT_SIZE_MAX);
    hud.classList.add('visible');
  }

  function hideHud() {
    if (!hud) return;
    if (hudHideTimer) clearTimeout(hudHideTimer);
    hudHideTimer = setTimeout(() => {
      hud.classList.remove('visible');
    }, 750);
  }

  window.addEventListener('touchstart', (e) => {
    if (!e.touches || e.touches.length !== 2) return;
    if (currentView !== 'chat') return;

    // 모달이나 사이드바가 열려 있으면 핀치 무시
    const sidebar = document.getElementById('room-sidebar');
    const masterSidebar = document.getElementById('master-sidebar');
    const modalBackdrop = document.querySelector('.modal-backdrop.open, .image-lightbox.active');
    if (modalBackdrop ||
        (typeof isImageLightboxOpen === 'function' && isImageLightboxOpen()) ||
        (sidebar && sidebar.classList.contains('open')) ||
        (masterSidebar && masterSidebar.classList.contains('open'))) {
      return;
    }

    // 대화창 영역 내부 터치인지 확인
    const targetEl = _asGestureElement(e.target);
    if (!targetEl || !targetEl.closest || !targetEl.closest('#chat-main-area, #messages-container, #view-chat')) {
      return;
    }

    const dist = getTouchDistance(e.touches[0], e.touches[1]);
    if (dist < 15) return;

    isPinching = true;
    hasMovedSignificantly = false;
    pinchStartDist = dist;
    pinchStartFontSize = getFontSize();
    pinchCurrentFontSize = pinchStartFontSize;

    document.body.classList.add('is-pinching-font');

    if (window.getSelection) {
      try { window.getSelection().removeAllRanges(); } catch (_) {}
    }

    if (e.cancelable) e.preventDefault();
    showHud(pinchCurrentFontSize);
  }, { passive: false });

  window.addEventListener('touchmove', (e) => {
    if (!isPinching) return;
    if (!e.touches || e.touches.length < 2) return;

    if (e.cancelable) e.preventDefault();

    const curDist = getTouchDistance(e.touches[0], e.touches[1]);
    if (Math.abs(curDist - pinchStartDist) > 5) {
      hasMovedSignificantly = true;
    }

    // 거리 비율에 댐핑 계수(0.85)를 적용하여 부드럽고 정밀한 실시간 조절
    const scale = curDist / pinchStartDist;
    const factor = 1 + (scale - 1) * 0.85;
    let targetSize = pinchStartFontSize * factor;
    targetSize = Math.min(FONT_SIZE_MAX, Math.max(FONT_SIZE_MIN, targetSize));
    pinchCurrentFontSize = targetSize;

    if (!pinchRafId) {
      pinchRafId = requestAnimationFrame(() => {
        pinchRafId = null;
        applyFontSize(pinchCurrentFontSize);
        const rounded = Math.round(pinchCurrentFontSize * 2) / 2;
        updateFontSizeUi(rounded);
        updateHud(pinchCurrentFontSize, pinchCurrentFontSize <= FONT_SIZE_MIN, pinchCurrentFontSize >= FONT_SIZE_MAX);
      });
    }
  }, { passive: false });

  function endPinch() {
    if (!isPinching) return;
    isPinching = false;
    document.body.classList.remove('is-pinching-font');

    if (pinchRafId) {
      cancelAnimationFrame(pinchRafId);
      pinchRafId = null;
    }

    if (hasMovedSignificantly) {
      const finalSize = normalizeFontSize(pinchCurrentFontSize);
      setFontSize(finalSize, true);

      if (typeof navigator !== 'undefined' && navigator.vibrate) {
        try { navigator.vibrate(12); } catch (_) {}
      }
    }

    hideHud();
  }

  window.addEventListener('touchend', (e) => {
    if (isPinching && (!e.touches || e.touches.length < 2)) {
      endPinch();
    }
  }, { passive: true });

  window.addEventListener('touchcancel', () => {
    if (isPinching) endPinch();
  }, { passive: true });

  // iOS Safari gesturestart/change/end 방지 (전체 뷰포트 확대 차단)
  const preventSafariGesture = (e) => {
    if (currentView === 'chat' && e.cancelable) {
      e.preventDefault();
    }
  };
  document.addEventListener('gesturestart', preventSafariGesture, { passive: false });
  document.addEventListener('gesturechange', preventSafariGesture, { passive: false });
  document.addEventListener('gestureend', preventSafariGesture, { passive: false });
}

function initVisualViewportHandler() {
  // 키보드, 여러 줄 입력, 추천 목록으로 대화 영역 높이가 바뀔 때 하단 고정 상태만 유지한다.
  const messages = document.getElementById('messages-container');
  const keepChatPosition = () => {
    if (currentView !== 'chat' || !messages || window.innerWidth > 1024) return;
    if (messages.scrollHeight - messages.clientHeight - messages.scrollTop > 1) scrollToBottomIfNear();
  };
  if (messages && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(keepChatPosition).observe(messages);
  }

  const updateViewportHeight = () => {
    if (window.visualViewport) {
      const h = window.visualViewport.height;
      document.documentElement.style.setProperty('--app-height', `${h}px`);
      const heightDrop = window.innerHeight - h;
      // 네이티브에서 이미 키보드 높이를 뺀 경우에도 탭이 다시 나타나지 않게 한다.
      const isKbOpen = window.OshyunNativeBridge?.imeOpen ??
        ((window.innerWidth <= 1024 || isTouchOrMobileDevice()) && h < window.innerHeight * 0.85 && heightDrop > 100);
      const wasKbOpen = document.body.classList.contains('kb-open');
      document.body.classList.toggle('kb-open', isKbOpen);
      // 레이아웃까지 줄어드는 WebView에서는 스크롤 이벤트가 ResizeObserver보다 먼저 온다.
      if (isKbOpen || document.activeElement?.id === 'chat-input') keepChatPosition();
      if (isKbOpen && !wasKbOpen) {
        const activeEl = document.activeElement;
        if (activeEl && activeEl.closest && activeEl.closest('.modal-card, .auto-modal, .prompts-center-modal-card') && typeof activeEl.scrollIntoView === 'function') {
          requestAnimationFrame(() => {
            try { activeEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {}
          });
        }
      }
      if (window.visualViewport.offsetTop > 0 || window.scrollY !== 0 || window.scrollX !== 0) {
        window.scrollTo(0, 0);
      }
    } else {
      document.documentElement.style.setProperty('--app-height', `${window.innerHeight}px`);
    }
  };

  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', updateViewportHeight);
    window.visualViewport.addEventListener('scroll', updateViewportHeight);
  }
  window.addEventListener('resize', updateViewportHeight);
  updateViewportHeight();

  // 키보드/단축키 바 닫힘 시(focusout) Safari 하단 잔여 흰색 공백 버그 강제 치유 및 레이아웃 재계산
  document.addEventListener('focusout', (e) => {
    if (isEditableElement(e.target)) {
      setTimeout(() => {
        window.scrollTo(0, 0);
        updateViewportHeight();
        window.dispatchEvent(new Event('resize'));
      }, 80);
    }
  });
}
