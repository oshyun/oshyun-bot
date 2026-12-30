// ─── 모바일 드로어 & 제스처 (화면 전체 스와이프 지원) ───
function _asGestureElement(target) {
  if (!target) return null;
  if (target.nodeType === 1) return target;
  return target.parentElement || null;
}

function _hasHorizontallyScrollableAncestor(target) {
  let el = _asGestureElement(target);
  while (el && el !== document.body && el !== document.documentElement) {
    if (el.scrollWidth !== undefined && el.clientWidth !== undefined && el.scrollWidth > el.clientWidth + 4) {
      const ox = typeof window.getComputedStyle === 'function' ? window.getComputedStyle(el).overflowX : '';
      if (ox === 'auto' || ox === 'scroll' || ox === 'overlay') {
        return true;
      }
    }
    el = el.parentElement;
  }
  return false;
}

function isAnyBlockingOverlayOpen() {
  if (typeof isImageLightboxOpen === 'function' && isImageLightboxOpen()) return true;
  if (document.querySelector('.image-lightbox.active, .modal-backdrop.open, .auto-modal-backdrop, #modal-prompts-center.open, .room-config-popover.open, .topbar-customizer-popover.open')) {
    return true;
  }
  const overlays = document.querySelectorAll('.modal-overlay');
  for (const el of overlays) {
    if (el.style.display === 'flex' || el.classList.contains('open')) return true;
  }
  return false;
}

function openRoomDrawer() {
  const sidebar = document.getElementById('room-sidebar');
  cleanCurrentIfUnusedEmpty();
  if (typeof closeFloatingPopoversAndMenus === 'function') closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  if (typeof closeSwipedRoom === 'function') closeSwipedRoom();
  sidebar?.classList.add('open');
  document.getElementById('drawer-backdrop')?.classList.add('open');
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('room-drawer', {
      close: (opts) => closeRoomDrawer({ ...(opts || {}), fromManager: true }),
    });
  }
}

function closeRoomDrawer(options = {}) {
  document.getElementById('room-sidebar')?.classList.remove('open');
  document.getElementById('drawer-backdrop')?.classList.remove('open');
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('room-drawer', options);
  }
}

function initMobileSwipeGestures() {
  let touchStartX = 0;
  let touchStartY = 0;
  let touchStartTime = 0;
  let isEligible = false;
  let axisLocked = null; // null | 'x' | 'y'

  window.addEventListener('touchstart', (e) => {
    axisLocked = null;
    if (isAnyBlockingOverlayOpen()) {
      isEligible = false;
      return;
    }
    // 드로어 모드 사이드바(1024px 이하)이거나 터치 디바이스일 때 스와이프 허용
    const isEligibleDevice = window.innerWidth <= 1024 || isTouchOrMobileDevice();
    if (!e.touches || e.touches.length !== 1 || !isEligibleDevice) {
      isEligible = false;
      return;
    }

    const targetEl = _asGestureElement(e.target);
    // 텍스트 입력창, 슬라이더, 코드 블록, 가로 테이블/칩, 모달, 대화방 스와이프 삭제 영역 및 상단 헤더 영역에서는 드로어 스와이프 배제
    if (targetEl && targetEl.closest && targetEl.closest('textarea, input, select, pre, code, .chat-input, [contenteditable="true"], .horizontal-scroll, .table-wrap, .composer-attachments, .settings-tabs-bar, .agent-cfg-selector-bar, .prompt-tabs-bar, .msb-agent-tabs, .msb-mem-card, .user-nav-rail, .room-item-wrap, [data-no-swipe], .topbar, #topbar, .topbar-actions-scroll, .image-lightbox, .modal-overlay, .modal-backdrop, .auto-modal-backdrop, [role="dialog"]')) {
      isEligible = false;
      return;
    }
    if (targetEl && _hasHorizontallyScrollableAncestor(targetEl)) {
      isEligible = false;
      return;
    }

    // 대화방 다중 선택 모드 시 스와이프 배제
    const sidebar = document.getElementById('room-sidebar');
    if (sidebar && sidebar.classList.contains('select-mode')) {
      isEligible = false;
      return;
    }

    touchStartX = e.touches[0].clientX;
    touchStartY = e.touches[0].clientY;
    touchStartTime = Date.now();
    isEligible = true;
  }, { passive: true });

  window.addEventListener('touchmove', (e) => {
    if (!isEligible) return;
    if (!e.touches || e.touches.length !== 1) {
      isEligible = false;
      axisLocked = null;
      return;
    }
    const dx = Math.abs(e.touches[0].clientX - touchStartX);
    const dy = Math.abs(e.touches[0].clientY - touchStartY);

    if (!axisLocked) {
      if (dx >= 10 && dx > dy * 1.15) {
        axisLocked = 'x';
      } else if (dy >= 20 && dy > dx * 1.35) {
        // 명확한 세로 스크롤 방향이 확정된 경우에만 수평 드로어 스와이프 배제
        axisLocked = 'y';
        isEligible = false;
        return;
      }
    }

    // 수평 스와이프 축이 잠기면 세로 스크롤/touchcancel 하이재킹을 선제 차단
    if (axisLocked === 'x' && e.cancelable) {
      e.preventDefault();
    }
  }, { passive: false });

  window.addEventListener('touchend', (e) => {
    if (isAnyBlockingOverlayOpen()) {
      isEligible = false;
      axisLocked = null;
      return;
    }
    if (!isEligible || !e.changedTouches || !e.changedTouches[0]) {
      axisLocked = null;
      return;
    }
    const wasLockedX = axisLocked === 'x';
    isEligible = false;
    axisLocked = null;

    const touchEndX = e.changedTouches[0].clientX;
    const touchEndY = e.changedTouches[0].clientY;
    const dx = touchEndX - touchStartX;
    const dy = Math.abs(touchEndY - touchStartY);
    const dt = Date.now() - touchStartTime;

    // 수평 스와이프 판정:
    // 축 잠금 시 자연스러운 엄지 호(arc)와 다소 느린 스와이프도 허용
    const minDx = wasLockedX ? 40 : 45;
    const minRatio = wasLockedX ? 1.15 : 1.25;
    const maxDt = wasLockedX ? 950 : 850;
    if (Math.abs(dx) >= minDx && Math.abs(dx) > dy * minRatio && dt < maxDt) {
      const sidebar = document.getElementById('room-sidebar');
      const isLeftOpen = sidebar ? sidebar.classList.contains('open') : false;
      const masterSidebar = document.getElementById('master-sidebar');
      const isRightOpen = masterSidebar ? masterSidebar.classList.contains('open') : false;
      const threadPanel = document.getElementById('thread-slide-panel');
      const isThreadOpen = threadPanel ? threadPanel.classList.contains('open') : false;
      const noteViewer = document.getElementById('note-viewer-panel');
      const isNoteOpen = noteViewer ? noteViewer.classList.contains('open') : false;

      if (isNoteOpen) {
        if (dx > 0 && typeof closeNoteViewer === 'function') closeNoteViewer();
      } else if (isThreadOpen) {
        if (dx > 0 && typeof closeThreadPanel === 'function') closeThreadPanel();
      } else if (isRightOpen) {
        // 우측 4계층 메모리 패널이 열려있을 때 오른쪽 스와이프: 닫기
        if (dx > 0) toggleMasterSidebar(false);
      } else if (isLeftOpen) {
        // 좌측 사이드바가 열려있을 때 왼쪽 스와이프: 닫기
        if (dx < 0) closeRoomDrawer();
      } else {
        // 둘 다 닫혀있을 때:
        if (dx > 0) {
          // 오른쪽 스와이프: 좌측 사이드바(대화방 목록 및 메뉴) 펼치기
          openRoomDrawer();
        } else if (dx < 0) {
          // 왼쪽으로 쓸어 오른쪽 빠른 패널 열기
          toggleMasterSidebar(true);
        }
      }
    }
  }, { passive: true });

  window.addEventListener('touchcancel', () => {
    isEligible = false;
    axisLocked = null;
  }, { passive: true });
}

// ─── 모바일 당겨서 새로고침 (Pull to Refresh - 상단 당김 & 하단 당김 통합 SSOT) ───
const PTR_MAX_VISUAL_PX = 68;         // 웹 인디케이터 최대 시각적 이동 한계
const PTR_DAMPING_K = 260;            // 지수 감쇠(Asymptotic Rubber-band) 저항 계수
const PTR_EDGE_TOLERANCE_PX = 6;      // 고해상도 DPR 서브픽셀 반올림 허용 오차 (상/하단 경계)
const PTR_SCROLL_CANCEL_PX = 3;       // 터치 중 실제 스크롤로 간주하는 최소 scrollTop 변화량
const PTR_OPPOSITE_CANCEL_PX = 14;    // 초기 미세 흔들림을 무시하고 반대 방향 스크롤로 취소하는 임계값
const PTR_HORIZONTAL_CANCEL_PX = 12;  // 명확한 수평 스와이프로 간주해 PTR을 취소하는 최소 X 이동량
const PTR_CAPTURE_SLOP_PX = 4;        // Android 8dp 터치 슬롭 전에 Chromium 스크롤/오버스크롤을 선점하는 임계값
const PTR_ANGLE_RATIO = 1.15;         // 수직 당김 방향 잠금 최소 비율 (한 손 엄지 대각선 당김 허용)

let _ptrResetTimer = null;

function resetPullToRefreshIndicator(immediate = false) {
  const ptrIndicator = document.getElementById('ptr-indicator');
  if (!ptrIndicator) return;
  if (_ptrResetTimer) {
    clearTimeout(_ptrResetTimer);
    _ptrResetTimer = null;
  }
  ptrIndicator.classList.remove('pulling', 'ready', 'refreshing');
  if (immediate) {
    ptrIndicator.classList.remove('returning', 'from-bottom');
    ptrIndicator.style.transition = 'none';
    ptrIndicator.style.transform = '';
    ptrIndicator.style.opacity = '';
    ptrIndicator.style.top = '';
    ptrIndicator.style.bottom = '';
    // 강제 리플로우 후 인라인 transition 제거하여 CSS 기본 트랜지션 복원
    void ptrIndicator.offsetHeight;
    ptrIndicator.style.transition = '';
    return;
  }
  ptrIndicator.classList.add('returning');
  ptrIndicator.style.transform = '';
  ptrIndicator.style.opacity = '';
  _ptrResetTimer = setTimeout(() => {
    _ptrResetTimer = null;
    ptrIndicator.classList.remove('returning', 'from-bottom');
    ptrIndicator.style.top = '';
    ptrIndicator.style.bottom = '';
  }, 240);
}

function initPullToRefresh() {
  const ptrIndicator = document.getElementById('ptr-indicator');
  const ptrText = document.getElementById('ptr-text');
  if (!ptrIndicator || !ptrText) return;

  const PTR_BLOCKED_CONTAINERS_SELECTOR =
    '#room-sidebar, .sidebar, #master-sidebar, .master-sidebar, #thread-slide-panel, .thread-sidebar, #note-viewer-panel, .note-sidebar, .drawer-backdrop, .master-drawer-backdrop, .thread-drawer-backdrop, .modal-overlay, .modal-backdrop, .auto-modal-backdrop, #modal-prompts-center, .image-lightbox, [role="dialog"]';
  const PTR_INTERACTIVE_SELECTOR =
    'textarea, input, select, button, pre, [contenteditable="true"], .composer-wrap, .topbar, .icon-btn, .btn, ' +
    PTR_BLOCKED_CONTAINERS_SELECTOR;

  let startY = 0;
  let startX = 0;
  let startScrollTop = 0;
  let startDistFromBottom = 0;
  let startedAtTop = false;
  let startedAtBottom = false;
  let hasScrolledDuringTouch = false;
  let isEligible = false;
  let isPulling = false;
  let isReadyState = false;
  let pullDirection = null; // 'top' | 'bottom' | null
  let activeScroller = null;
  let trackedScrollers = [];
  let nativeRafId = null;
  let pendingNativeUpdate = null;

  const normalizeEventElement = _asGestureElement;

  function isScrollableElement(el) {
    if (!el || el === document.body || el === document.documentElement) return false;
    const ov = window.getComputedStyle(el).overflowY;
    if (ov !== 'auto' && ov !== 'scroll' && ov !== 'overlay') return false;
    return (
      el.scrollHeight > el.clientHeight + 1 ||
      el.id === 'messages-container' ||
      el.id === 'view-automation' ||
      el.id === 'vault-preview' ||
      el.id === 'vault-tree-container' ||
      el.classList.contains('page-scroll')
    );
  }

  function collectScrollableAncestors(touchTarget) {
    const list = [];
    let el = normalizeEventElement(touchTarget);
    while (el && el !== document.body && el !== document.documentElement) {
      if (isScrollableElement(el)) {
        list.push(el);
      }
      el = el.parentElement;
    }
    if (list.length > 0) return list;

    let fallback = null;
    if (typeof currentView !== 'undefined' && currentView === 'chat') {
      fallback = document.getElementById('messages-container');
    } else if (typeof currentView !== 'undefined' && currentView === 'vault') {
      const previewEl = document.getElementById('vault-preview');
      fallback = (previewEl && previewEl.style.display !== 'none')
        ? previewEl
        : (document.getElementById('vault-tree-container') || document.getElementById('view-vault'));
    } else {
      const activeView = (typeof currentView !== 'undefined' ? document.getElementById('view-' + currentView) : null) ||
        document.querySelector('.view.active');
      fallback = activeView ? (activeView.querySelector('.page-scroll') || activeView) : document.querySelector('.main');
    }
    return fallback ? [fallback] : [];
  }

  function getActiveScrollable(touchTarget) {
    const chain = collectScrollableAncestors(touchTarget);
    return chain.length > 0 ? chain[0] : null;
  }

  function areAllScrollersAtTop(scrollers) {
    return scrollers.length > 0 && scrollers.every((s) => getScrollTop(s) <= PTR_EDGE_TOLERANCE_PX);
  }

  function areAllScrollersAtBottom(scrollers) {
    return scrollers.length > 0 && scrollers.every((s) => getDistFromBottom(s) <= PTR_EDGE_TOLERANCE_PX);
  }

  function getScrollTop(scroller) {
    if (!scroller) return 0;
    return scroller.scrollTop !== undefined ? scroller.scrollTop : (window.scrollY || document.documentElement.scrollTop || 0);
  }

  function getDistFromBottom(scroller) {
    if (!scroller) return 0;
    if (scroller.scrollHeight !== undefined && scroller.clientHeight !== undefined) {
      return Math.max(0, scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight);
    }
    const docH = document.documentElement.scrollHeight;
    const winH = window.innerHeight;
    const scrollY = window.scrollY || document.documentElement.scrollTop || 0;
    return Math.max(0, docH - scrollY - winH);
  }

  function getBottomOffset() {
    if (currentView === 'chat') {
      const comp = document.querySelector('.composer-wrap');
      const compH = comp ? comp.offsetHeight : 0;
      return compH + 12;
    }
    return 16;
  }

  function calcDampedPullDist(effectiveDy) {
    if (effectiveDy <= 0) return 0;
    return PTR_MAX_VISUAL_PX * (1 - Math.exp(-effectiveDy / PTR_DAMPING_K));
  }

  function restoreScrollerAnchor() {
    if (!activeScroller || !pullDirection) return;
    if (pullDirection === 'top' && activeScroller.scrollTop !== undefined && activeScroller.scrollTop <= PTR_EDGE_TOLERANCE_PX) {
      activeScroller.scrollTop = 0;
    } else if (pullDirection === 'bottom' && activeScroller.scrollTop !== undefined) {
      const maxTop = Math.max(0, activeScroller.scrollHeight - activeScroller.clientHeight);
      if (maxTop - activeScroller.scrollTop <= PTR_EDGE_TOLERANCE_PX) {
        activeScroller.scrollTop = maxTop;
      }
    }
  }

  function isPtrBlockedByOverlay() {
    const sidebar = document.getElementById('room-sidebar');
    const masterSidebar = document.getElementById('master-sidebar');
    const threadPanel = document.getElementById('thread-slide-panel');
    const noteViewer = document.getElementById('note-viewer-panel');
    return (
      isAnyBlockingOverlayOpen() ||
      Boolean(sidebar && (sidebar.classList.contains('open') || sidebar.classList.contains('select-mode'))) ||
      Boolean(masterSidebar && masterSidebar.classList.contains('open')) ||
      Boolean(threadPanel && threadPanel.classList.contains('open')) ||
      Boolean(noteViewer && noteViewer.classList.contains('open'))
    );
  }

  function isPtrInteractiveTarget(target) {
    const el = normalizeEventElement(target);
    return Boolean(el && el.closest && el.closest(PTR_INTERACTIVE_SELECTOR));
  }

  function isBlockedContainer(el) {
    return Boolean(el && el.closest && el.closest(PTR_BLOCKED_CONTAINERS_SELECTOR));
  }

  const isAndroidNative = typeof isAndroidNativeApp === 'function' && isAndroidNativeApp();
  const hasNativeOverlayPtr = Boolean(
    isAndroidNative &&
    window.OshyunAndroid &&
    typeof window.OshyunAndroid.updatePullToRefresh === 'function' &&
    typeof window.OshyunAndroid.finishPullToRefresh === 'function' &&
    typeof window.OshyunAndroid.cancelPullToRefresh === 'function'
  );

  // 구버전 APK(SwipeRefreshLayout 인터셉트 방식)와 공존 시 사이드바 오작동 방지를 위해 레거시 플래그는 항상 false 유지
  if (isAndroidNative && window.OshyunAndroid && typeof window.OshyunAndroid.setPullToRefreshEnabled === 'function') {
    try {
      window.OshyunAndroid.setPullToRefreshEnabled(false);
    } catch (_) {}
  }

  if (hasNativeOverlayPtr && document.body) {
    document.body.classList.add('native-ptr-enabled');
  }

  function flushNativePtrUpdate() {
    nativeRafId = null;
    if (!hasNativeOverlayPtr || !pendingNativeUpdate) return;
    const payload = pendingNativeUpdate;
    pendingNativeUpdate = null;
    try {
      window.OshyunAndroid.updatePullToRefresh(
        payload.direction,
        payload.progress,
        payload.ready,
        payload.bottomOffset
      );
    } catch (_) {}
  }

  function emitNativePtrProgress(direction, progress, ready, bottomOffset) {
    if (!hasNativeOverlayPtr) return;
    pendingNativeUpdate = { direction, progress, ready, bottomOffset };
    if (!nativeRafId) {
      nativeRafId = requestAnimationFrame(flushNativePtrUpdate);
    }
  }

  function emitNativePtrCancel() {
    if (nativeRafId) {
      cancelAnimationFrame(nativeRafId);
      nativeRafId = null;
    }
    pendingNativeUpdate = null;
    if (!hasNativeOverlayPtr) return;
    try {
      window.OshyunAndroid.cancelPullToRefresh();
    } catch (_) {}
  }

  function emitNativePtrFinish(direction, shouldTrigger, bottomOffset) {
    if (nativeRafId) {
      cancelAnimationFrame(nativeRafId);
      nativeRafId = null;
    }
    pendingNativeUpdate = null;
    if (!hasNativeOverlayPtr) return;
    try {
      window.OshyunAndroid.finishPullToRefresh(direction, Boolean(shouldTrigger), bottomOffset);
    } catch (_) {}
  }

  function triggerPtrHaptic(style) {
    if (isAndroidNative && window.OshyunAndroid && typeof window.OshyunAndroid.performHaptic === 'function') {
      try {
        window.OshyunAndroid.performHaptic(style || 'light');
        return;
      } catch (_) {}
    }
    if (navigator.vibrate) {
      try { navigator.vibrate(style === 'tick' ? 15 : 10); } catch (_) {}
    }
  }

  function cancelPull() {
    isEligible = false;
    isReadyState = false;
    if (isPulling || pullDirection) {
      isPulling = false;
      if (hasNativeOverlayPtr) {
        emitNativePtrCancel();
      } else {
        resetPullToRefreshIndicator(false);
      }
    }
    pullDirection = null;
    activeScroller = null;
    trackedScrollers = [];
  }

  window.syncNativePullToRefresh = () => {
    if (isPtrBlockedByOverlay()) {
      cancelPull();
    }
  };

  if (typeof MutationObserver === 'function') {
    const ptrObserver = new MutationObserver(() => {
      if (isPtrBlockedByOverlay()) {
        cancelPull();
      }
    });
    ['room-sidebar', 'master-sidebar', 'thread-slide-panel', 'note-viewer-panel'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        ptrObserver.observe(el, { attributes: true, attributeFilter: ['class', 'style'] });
      }
    });
  }

  // 터치 진행 중 실제 스크롤 이벤트가 경계 반대쪽으로 이탈한 경우에만 일반 스크롤 제스처로 확정해 PTR 영구 취소
  // (상단 1~4px -> 0px 또는 하단 1~4px -> maxScroll 서브픽셀 정착 스크롤로 오취소되는 회귀 차단)
  window.addEventListener('scroll', (e) => {
    if (!isEligible || pullDirection) return;
    const targetEl = normalizeEventElement(e.target);
    if (!targetEl) return;
    if (isBlockedContainer(targetEl)) {
      hasScrolledDuringTouch = true;
      cancelPull();
      return;
    }
    if (!trackedScrollers.includes(targetEl) || !activeScroller) return;

    const curScrollTop = getScrollTop(activeScroller);
    const curDistBottom = getDistFromBottom(activeScroller);
    const nowAtTop = areAllScrollersAtTop(trackedScrollers);
    const nowAtBottom = areAllScrollersAtBottom(trackedScrollers);
    const movedAwayFromTop = (curScrollTop - startScrollTop) > PTR_SCROLL_CANCEL_PX;
    const movedAwayFromBottom = (curDistBottom - startDistFromBottom) > PTR_SCROLL_CANCEL_PX;

    if (
      (!nowAtTop && !nowAtBottom) ||
      (startedAtTop && !startedAtBottom && movedAwayFromTop) ||
      (startedAtBottom && !startedAtTop && movedAwayFromBottom)
    ) {
      hasScrolledDuringTouch = true;
      cancelPull();
      return;
    }

    if (curScrollTop < startScrollTop) startScrollTop = curScrollTop;
    if (curDistBottom < startDistFromBottom) startDistFromBottom = curDistBottom;
  }, { passive: true, capture: true });

  window.addEventListener('touchstart', (e) => {
    // 단일 터치 제스처일 때 데스크톱/태블릿/모바일 크기와 무관하게 당겨서 새로고침(PTR) 상시 유지 (핀치 줌 등 멀티터치 즉시 제외)
    if (!e.touches || e.touches.length !== 1) {
      cancelPull();
      return;
    }

    // 이전 복귀 애니메이션이 진행 중이었다면 즉시 정지 및 클린업하여 타이머/트랜스폼 경합 원천 방지
    if (!hasNativeOverlayPtr && (_ptrResetTimer || ptrIndicator.classList.contains('returning'))) {
      resetPullToRefreshIndicator(true);
    }

    // 모바일 사이드바·우측 슬라이드 패널·모달이 열려 있거나 다중 선택 모드이면 즉시 차단
    if (isPtrBlockedByOverlay()) {
      isEligible = false;
      return;
    }

    // 입력창, 컴포저, 모달, 버튼, 코드블록(pre), 슬라이드 패널, 사이드바 등 인터랙티브/차단 영역 터치 시 즉시 차단
    const target = e.target;
    if (isPtrInteractiveTarget(target)) {
      isEligible = false;
      return;
    }

    // 터치 지점의 모든 중첩 스크롤 조상을 수집해 사이드바·오버레이 소속 여부와 경계 상태를 동기 검증
    const scrollers = collectScrollableAncestors(target);
    if (scrollers.length === 0 || scrollers.some((s) => isBlockedContainer(s))) {
      isEligible = false;
      return;
    }

    const scroller = scrollers[0];
    const scrollTop = getScrollTop(scroller);
    const distFromBottom = getDistFromBottom(scroller);

    // 모든 중첩 스크롤 조상이 최상단(<= 4px) 또는 최하단(<= 4px)에 정지해 있을 때만 시작 자격 부여
    startedAtTop = areAllScrollersAtTop(scrollers);
    startedAtBottom = areAllScrollersAtBottom(scrollers);

    if (!startedAtTop && !startedAtBottom) {
      isEligible = false;
      return;
    }

    trackedScrollers = scrollers;
    activeScroller = scroller;
    startY = e.touches[0].clientY;
    startX = e.touches[0].clientX;
    startScrollTop = scrollTop;
    startDistFromBottom = distFromBottom;
    hasScrolledDuringTouch = false;
    isEligible = true;
    isPulling = false;
    isReadyState = false;
    pullDirection = null;
  }, { passive: true });

  window.addEventListener('touchmove', (e) => {
    if (!isEligible || !activeScroller || !e.touches || e.touches.length !== 1) return;

    if (isPtrBlockedByOverlay()) {
      cancelPull();
      return;
    }

    const currentY = e.touches[0].clientY;
    const currentX = e.touches[0].clientX;
    const totalDy = currentY - startY;
    const totalDx = Math.abs(currentX - startX);

    // 실시간 중첩 스크롤 위치 재검증
    const curScrollTop = getScrollTop(activeScroller);
    const curDistBottom = getDistFromBottom(activeScroller);
    const nowAtTop = areAllScrollersAtTop(trackedScrollers);
    const nowAtBottom = areAllScrollersAtBottom(trackedScrollers);
    const movedFromTop = (curScrollTop - startScrollTop) > PTR_SCROLL_CANCEL_PX;
    const movedFromBottom = (curDistBottom - startDistFromBottom) > PTR_SCROLL_CANCEL_PX;

    // 아직 당기기 방향이 잠기지 않았을 때만 스크롤 이탈 검사 수행
    // (짧은 화면에서 startedAtTop && startedAtBottom이 동시에 true여도 드래그 반대쪽 경계 흔들림으로 취소되지 않게 함)
    if (!pullDirection) {
      if (totalDy > 0 && startedAtTop && !nowAtTop && movedFromTop) {
        hasScrolledDuringTouch = true;
      } else if (totalDy < 0 && startedAtBottom && !nowAtBottom && movedFromBottom) {
        hasScrolledDuringTouch = true;
      } else if (!nowAtTop && !nowAtBottom && (movedFromTop || movedFromBottom)) {
        hasScrolledDuringTouch = true;
      }
      if (hasScrolledDuringTouch) {
        cancelPull();
        return;
      }

      // 수평 이동이 명확히 우세하면(사이드바 드로어/메모리 패널 스와이프 등) 즉시 PTR 취소
      if (totalDx > PTR_HORIZONTAL_CANCEL_PX && totalDx > Math.abs(totalDy) * 1.25) {
        cancelPull();
        return;
      }

      // 스크롤 가능한 방향으로 임계값 이상 밀면 일반 스크롤로 간주하여 PTR 영구 취소
      const canCurrentlyScrollDown = curDistBottom > PTR_EDGE_TOLERANCE_PX;
      const canCurrentlyScrollUp = curScrollTop > PTR_EDGE_TOLERANCE_PX;
      if (
        (canCurrentlyScrollDown && (totalDy < -PTR_OPPOSITE_CANCEL_PX || movedFromTop)) ||
        (canCurrentlyScrollUp && (totalDy > PTR_OPPOSITE_CANCEL_PX || movedFromBottom))
      ) {
        cancelPull();
        return;
      }
    }

    const thresholdPx = typeof getPtrTriggerThresholdPx === 'function' ? getPtrTriggerThresholdPx() : 160;
    const deadzonePx = typeof getPtrDeadzonePx === 'function'
      ? getPtrDeadzonePx(thresholdPx)
      : Math.min(24, Math.max(12, Math.round(thresholdPx * 0.1)));

    // 경계 방향의 의도적 수직 당김이 슬롭(10px)을 넘으면 즉시 preventDefault()로 Chromium 스크롤/오버스크롤 선점
    const pullingDownFromTop = startedAtTop && nowAtTop && totalDy >= PTR_CAPTURE_SLOP_PX && totalDy > totalDx * PTR_ANGLE_RATIO;
    const pullingUpFromBottom = startedAtBottom && nowAtBottom && -totalDy >= PTR_CAPTURE_SLOP_PX && -totalDy > totalDx * PTR_ANGLE_RATIO;
    if (!pullDirection && (pullingDownFromTop || pullingUpFromBottom)) {
      if (e.cancelable) e.preventDefault();
    }

    // 데드존을 넘기 전까지는 방향을 잠그지 않아 미세 탭/스크롤과 충돌 방지
    if (!pullDirection) {
      if (startedAtTop && nowAtTop && totalDy >= deadzonePx && totalDy > totalDx * PTR_ANGLE_RATIO) {
        pullDirection = 'top';
        if (!hasNativeOverlayPtr) {
          ptrIndicator.classList.remove('from-bottom', 'returning');
          ptrIndicator.style.top = '';
          ptrIndicator.style.bottom = '';
        }
      } else if (startedAtBottom && nowAtBottom && -totalDy >= deadzonePx && -totalDy > totalDx * PTR_ANGLE_RATIO) {
        pullDirection = 'bottom';
        if (!hasNativeOverlayPtr) {
          ptrIndicator.classList.remove('returning');
          ptrIndicator.classList.add('from-bottom');
          ptrIndicator.style.bottom = `${getBottomOffset()}px`;
          ptrIndicator.style.top = 'auto';
        }
      } else {
        return;
      }
    }

    const isBottom = pullDirection === 'bottom';
    const signedDy = isBottom ? -totalDy : totalDy;

    // 당기던 중 다시 데드존 이하로 손가락을 되돌리면 인디케이터를 숨기고 잠금 해제
    if (signedDy < deadzonePx) {
      if (isPulling) {
        isPulling = false;
        isReadyState = false;
        if (hasNativeOverlayPtr) {
          emitNativePtrCancel();
        } else {
          ptrIndicator.classList.remove('pulling', 'ready');
          ptrIndicator.style.transform = '';
          ptrIndicator.style.opacity = '';
        }
      }
      pullDirection = null;
      return;
    }

    // 인디케이터가 노출되는 동안 네이티브 바운스/스크롤 차단 및 앵커 고정
    if (e.cancelable) e.preventDefault();
    restoreScrollerAnchor();

    isPulling = true;
    const effectiveDy = signedDy - deadzonePx;
    const effectiveSpan = Math.max(40, thresholdPx - deadzonePx);
    const progress = effectiveDy / effectiveSpan;
    const nextReady = signedDy >= thresholdPx;

    if (nextReady && !isReadyState) {
      isReadyState = true;
      triggerPtrHaptic('light');
    } else if (!nextReady && isReadyState) {
      isReadyState = false;
    }

    if (hasNativeOverlayPtr) {
      emitNativePtrProgress(pullDirection, progress, isReadyState, getBottomOffset());
    } else {
      ptrIndicator.classList.add('pulling');
      const pullDist = calcDampedPullDist(effectiveDy);
      const offsetY = isBottom ? (50 - pullDist) : (pullDist - 50);
      ptrIndicator.style.transform = `translate3d(0, ${offsetY}px, 0)`;
      ptrIndicator.style.opacity = String(Math.min(effectiveDy / 32, 1));

      if (isReadyState) {
        ptrIndicator.classList.add('ready');
        ptrText.innerText = '놓아서 새로고침';
      } else {
        ptrIndicator.classList.remove('ready');
        ptrText.innerText = isBottom ? '올려서 새로고침' : '당겨서 새로고침';
      }
    }
  }, { passive: false });

  function finishPull(isCancelledEvent = false) {
    if (!isEligible && !isPulling && !pullDirection) return;
    isEligible = false;

    const currentDir = pullDirection;
    const wasReady = !isCancelledEvent && isPulling && isReadyState;
    isReadyState = false;

    if (currentDir || isPulling) {
      isPulling = false;
      restoreScrollerAnchor();

      if (hasNativeOverlayPtr) {
        emitNativePtrFinish(currentDir || 'top', wasReady, getBottomOffset());
      } else {
        ptrIndicator.classList.remove('pulling');
        if (wasReady) {
          ptrIndicator.classList.remove('ready', 'returning');
          ptrIndicator.classList.add('refreshing');
          ptrText.innerText = '새로고치는 중…';

          if (currentDir === 'bottom') {
            ptrIndicator.style.transform = 'translate3d(0, -12px, 0)';
          } else {
            ptrIndicator.style.transform = 'translate3d(0, 12px, 0)';
          }
          ptrIndicator.style.opacity = '1';

          triggerPtrHaptic('tick');

          const isOffline = (typeof navigator !== 'undefined' && navigator.onLine === false) ||
            (typeof socket !== 'undefined' && socket && socket.readyState !== WebSocket.OPEN);
          if (isOffline) {
            // 오프라인 상태에서 하드 리로드하면 화면이 날아가며 깜박이므로 부드럽게 재연결만 시도
            if (typeof connectWs === 'function') connectWs();
            if (typeof syncRoomsWithServer === 'function') syncRoomsWithServer().catch(() => {});
            if (typeof showToast === 'function') showToast('서버에 다시 연결하는 중입니다…');
            setTimeout(() => resetPullToRefreshIndicator(false), 450);
          } else {
            setTimeout(() => {
              window.location.reload();
            }, 260);
          }
        } else {
          // 취소 또는 임계값 미달 복귀 시: returning 트랜지션을 활성화하여 잔존 없이 부드럽게 원복
          resetPullToRefreshIndicator(false);
        }
      }
    }
    pullDirection = null;
    activeScroller = null;
    trackedScrollers = [];
  }

  window.addEventListener('touchend', () => finishPull(false), { passive: true });
  window.addEventListener('touchcancel', () => finishPull(true), { passive: true });
}

// ─── 모바일 핀치 줌인/줌아웃 채팅방 본문 글자 크기 실시간 조절 ───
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
