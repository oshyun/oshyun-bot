// ─── 모바일 드로어 & 제스처 (화면 전체 스와이프 지원) ───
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
  cleanCurrentIfUnusedEmpty();
  if (typeof closeFloatingPopoversAndMenus === 'function') closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  if (typeof closeSwipedRoom === 'function') closeSwipedRoom();
  document.getElementById('room-sidebar')?.classList.add('open');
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

  window.addEventListener('touchstart', (e) => {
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

    const target = e.target;
    // 텍스트 입력창, 슬라이더, 코드 블록, 가로 테이블/칩, 모달, 대화방 스와이프 삭제 영역 및 상단 헤더 영역에서는 드로어 스와이프 배제
    if (target && target.closest && target.closest('textarea, input, select, pre, code, .chat-input, [contenteditable="true"], .horizontal-scroll, .table-wrap, .composer-attachments, .settings-tabs-bar, .agent-cfg-selector-bar, .prompt-tabs-bar, .msb-agent-tabs, .msb-mem-card, .room-item-wrap, [data-no-swipe], .topbar, #topbar, .topbar-actions-scroll, .image-lightbox, .modal-overlay, .modal-backdrop, .auto-modal-backdrop, [role="dialog"]')) {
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
      return;
    }
    const dx = Math.abs(e.touches[0].clientX - touchStartX);
    const dy = Math.abs(e.touches[0].clientY - touchStartY);
    // 세로 스크롤로 이미 방향이 잡힌 제스처가 끝날 때 수평 드로어가 열리는 오작동 방지
    if (dy > 14 && dy > dx * 1.15) {
      isEligible = false;
    }
  }, { passive: true });

  window.addEventListener('touchend', (e) => {
    if (isAnyBlockingOverlayOpen()) {
      isEligible = false;
      return;
    }
    if (!isEligible || !e.changedTouches || !e.changedTouches[0]) return;
    isEligible = false;

    const touchEndX = e.changedTouches[0].clientX;
    const touchEndY = e.changedTouches[0].clientY;
    const dx = touchEndX - touchStartX;
    const dy = Math.abs(touchEndY - touchStartY);
    const dt = Date.now() - touchStartTime;

    // 수평 스와이프 판정:
    // 1) 45px 이상 가로 이동
    // 2) 가로 이동이 세로 이동보다 1.3배 이상 지배적 (세로 스크롤 오작동 방지)
    // 3) 650ms 이내의 자연스러운 제스처
    if (Math.abs(dx) >= 45 && Math.abs(dx) > dy * 1.3 && dt < 650) {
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
          // 우측 스와이프 (화면 오른쪽에서 안쪽으로 쓸어넘김): 전역 4계층 메모리 패널 열기 (모든 화면/뷰 공통)
          openMasterMemoryInspector();
        }
      }
    }
  }, { passive: true });

  window.addEventListener('touchcancel', () => {
    isEligible = false;
  }, { passive: true });
}

// ─── 모바일 당겨서 새로고침 (Pull to Refresh - 상단 당김 & 하단 당김 지원) ───
const PTR_MAX_VISUAL_PX = 68;         // 인디케이터 최대 시각적 이동 한계
const PTR_DAMPING_K = 260;            // 지수 감쇠(Asymptotic Rubber-band) 저항 계수
const PTR_EDGE_TOLERANCE_PX = 4;      // 고해상도 DPR 서브픽셀 반올림 허용 오차 (상/하단 경계)
const PTR_SCROLL_CANCEL_PX = 4;       // 터치 중 실제 스크롤로 간주하는 최소 scrollTop 변화량
const PTR_OPPOSITE_CANCEL_PX = 16;    // 초기 미세 흔들림을 무시하고 반대 방향 스크롤로 취소하는 임계값
const PTR_HORIZONTAL_CANCEL_PX = 18;  // 명확한 수평 스와이프로 간주해 PTR을 취소하는 최소 X 이동량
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

  let startY = 0;
  let startX = 0;
  let startScrollTop = 0;
  let startDistFromBottom = 0;
  let startedAtTop = false;
  let startedAtBottom = false;
  let hasScrolledDuringTouch = false;
  let isEligible = false;
  let isPulling = false;
  let pullDirection = null; // 'top' | 'bottom' | null
  let activeScroller = null;

  function getActiveScrollable(touchTarget) {
    // 1) 터치 대상에서 가장 가까운 실제 스크롤 가능 조상 우선 탐색
    let el = touchTarget && touchTarget.nodeType === 1 ? touchTarget : (touchTarget && touchTarget.parentElement ? touchTarget.parentElement : null);
    while (el && el !== document.body && el !== document.documentElement) {
      const ov = window.getComputedStyle(el).overflowY;
      if (ov === 'auto' || ov === 'scroll' || ov === 'overlay') {
        if (
          el.scrollHeight > el.clientHeight + 1 ||
          el.id === 'messages-container' ||
          el.id === 'view-automation' ||
          el.id === 'vault-preview' ||
          el.id === 'vault-tree-container' ||
          el.classList.contains('page-scroll')
        ) {
          return el;
        }
      }
      el = el.parentElement;
    }
    if (currentView === 'chat') {
      return document.getElementById('messages-container');
    }
    if (currentView === 'vault') {
      const previewEl = document.getElementById('vault-preview');
      if (previewEl && previewEl.style.display !== 'none') return previewEl;
      return document.getElementById('vault-tree-container') ||
             document.getElementById('view-vault');
    }
    const activeView = document.getElementById('view-' + currentView) || document.querySelector('.view.active');
    if (activeView) {
      return activeView.querySelector('.page-scroll') || activeView;
    }
    return document.querySelector('.main');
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
    return Boolean(
      target &&
      target.closest &&
      target.closest(
        'textarea, input, select, button, pre, [contenteditable="true"], .composer-wrap, .topbar, .icon-btn, .btn, .modal-overlay, .modal-backdrop, .auto-modal-backdrop, .image-lightbox, #room-sidebar, .sidebar, #master-sidebar, .master-sidebar, .master-drawer-backdrop, #thread-slide-panel, #note-viewer-panel, .thread-drawer-backdrop'
      )
    );
  }

  const hasNativePtr = (
    typeof isAndroidNativeApp === 'function' &&
    isAndroidNativeApp() &&
    window.OshyunAndroid &&
    typeof window.OshyunAndroid.setPullToRefreshEnabled === 'function'
  );
  if (hasNativePtr) {
    if (document.body) {
      document.body.classList.add('native-ptr-enabled');
    }
    let lastNativePtrEnabled = null;
    const pushNativePtrState = (enabled) => {
      const next = Boolean(enabled);
      if (lastNativePtrEnabled === next) return;
      lastNativePtrEnabled = next;
      try {
        window.OshyunAndroid.setPullToRefreshEnabled(next);
      } catch (_) {}
    };
    const isNativePtrBlockedTarget = (target) => Boolean(
      target &&
      target.closest &&
      target.closest(
        'textarea, input, select, pre, [contenteditable="true"], .composer-wrap, .modal-overlay, .modal-backdrop, .auto-modal-backdrop, .image-lightbox, #room-sidebar, .sidebar, #master-sidebar, .master-sidebar, .master-drawer-backdrop, #thread-slide-panel, #note-viewer-panel, .thread-drawer-backdrop'
      )
    );
    const syncNativePtrState = (target) => {
      if (isPtrBlockedByOverlay() || isNativePtrBlockedTarget(target)) {
        pushNativePtrState(false);
        return;
      }
      // 사이드바/내부 스크롤 컨테이너에서 스크롤이 진행 중이거나 최상단이 아니면 차단
      const scroller = getActiveScrollable(target);
      if (!scroller) {
        pushNativePtrState(false);
        return;
      }
      if (
        scroller.closest &&
        scroller.closest('#room-sidebar, .sidebar, #master-sidebar, .master-sidebar, #thread-slide-panel, #note-viewer-panel')
      ) {
        pushNativePtrState(false);
        return;
      }
      pushNativePtrState(getScrollTop(scroller) <= PTR_EDGE_TOLERANCE_PX);
    };
    window.addEventListener('touchstart', (e) => {
      if (!e.touches || e.touches.length !== 1) {
        pushNativePtrState(false);
        return;
      }
      syncNativePtrState(e.target);
    }, { passive: true });
    window.addEventListener('scroll', (e) => {
      const target = e.target;
      if (
        target &&
        target.nodeType === 1 &&
        target.closest &&
        target.closest('#room-sidebar, .sidebar, #master-sidebar, .master-sidebar, #thread-slide-panel, #note-viewer-panel')
      ) {
        pushNativePtrState(false);
        return;
      }
      syncNativePtrState(null);
    }, { passive: true, capture: true });
    const scheduleNativePtrResync = () => {
      requestAnimationFrame(() => syncNativePtrState(null));
    };
    window.addEventListener('touchend', scheduleNativePtrResync, { passive: true });
    window.addEventListener('touchcancel', scheduleNativePtrResync, { passive: true });
    window.addEventListener('resize', scheduleNativePtrResync, { passive: true });
    window.addEventListener('load', scheduleNativePtrResync, { passive: true });
    document.addEventListener('visibilitychange', scheduleNativePtrResync);
    window.syncNativePullToRefresh = () => syncNativePtrState(null);
    if (typeof MutationObserver === 'function') {
      const ptrObserver = new MutationObserver(() => {
        syncNativePtrState(null);
      });
      ['room-sidebar', 'master-sidebar', 'thread-slide-panel', 'note-viewer-panel'].forEach((id) => {
        const el = document.getElementById(id);
        if (el) {
          ptrObserver.observe(el, { attributes: true, attributeFilter: ['class', 'style'] });
        }
      });
    }
    syncNativePtrState(null);
    setTimeout(scheduleNativePtrResync, 300);
    // 상단 당김은 네이티브 SwipeRefreshLayout이 담당하고, 하단(위로 당김)은 아래 웹 PTR 로직에서 계속 처리
  }

  window.addEventListener('touchstart', (e) => {
    // 단일 터치 제스처일 때 데스크톱/태블릿/모바일 크기와 무관하게 당겨서 새로고침(PTR) 상시 유지
    if (!e.touches || e.touches.length !== 1) {
      isEligible = false;
      return;
    }

    // 이전 복귀 애니메이션이 진행 중이었다면 즉시 정지 및 클린업하여 타이머/트랜스폼 경합 원천 방지
    if (_ptrResetTimer || ptrIndicator.classList.contains('returning')) {
      resetPullToRefreshIndicator(true);
    }

    // 모바일 사이드바·우측 슬라이드 패널·모달이 열려 있거나 다중 선택 모드이면 무시
    if (isPtrBlockedByOverlay()) {
      isEligible = false;
      return;
    }

    // 입력창, 컴포저, 모달, 버튼, 코드블록(pre), 슬라이드 패널, 사이드바 등 인터랙티브 영역 터치 시 무시
    // (인라인 a/code는 단순 탭에 간섭하지 않으므로 허용해 채팅 본문 위에서도 자연스럽게 당길 수 있게 함)
    const target = e.target;
    if (isPtrInteractiveTarget(target)) {
      isEligible = false;
      return;
    }

    // 유효한 활성 스크롤러가 없으면 무시
    const scroller = getActiveScrollable(target);
    if (!scroller) {
      isEligible = false;
      return;
    }

    const scrollTop = getScrollTop(scroller);
    const distFromBottom = getDistFromBottom(scroller);

    // 고해상도 DPR 반올림 오차(1~3px)를 고려해 최상단/최하단 정지 여부를 판정
    // 네이티브 SwipeRefreshLayout 활성 시 상단 당김(top)은 네이티브에 위임하고 하단(bottom)만 웹에서 처리
    startedAtTop = hasNativePtr ? false : (scrollTop <= PTR_EDGE_TOLERANCE_PX);
    startedAtBottom = distFromBottom <= PTR_EDGE_TOLERANCE_PX;

    if (!startedAtTop && !startedAtBottom) {
      isEligible = false;
      return;
    }

    activeScroller = scroller;
    startY = e.touches[0].clientY;
    startX = e.touches[0].clientX;
    startScrollTop = scrollTop;
    startDistFromBottom = distFromBottom;
    hasScrolledDuringTouch = false;
    isEligible = true;
    isPulling = false;
    pullDirection = null;
  }, { passive: true });

  function cancelPull() {
    isEligible = false;
    if (isPulling || pullDirection) {
      isPulling = false;
      resetPullToRefreshIndicator(false);
    }
    pullDirection = null;
    activeScroller = null;
  }

  window.addEventListener('touchmove', (e) => {
    if (!isEligible || !activeScroller || !e.touches || e.touches.length !== 1) return;

    const currentY = e.touches[0].clientY;
    const currentX = e.touches[0].clientX;
    const totalDy = currentY - startY;
    const totalDx = Math.abs(currentX - startX);

    // 실시간 스크롤 위치 재검증
    const curScrollTop = getScrollTop(activeScroller);
    const curDistBottom = getDistFromBottom(activeScroller);
    const nowAtTop = curScrollTop <= PTR_EDGE_TOLERANCE_PX;
    const nowAtBottom = curDistBottom <= PTR_EDGE_TOLERANCE_PX;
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

      // 스크롤 가능한 방향으로 임계값 이상 밀면 일반 스크롤로 간주하여 PTR 취소
      // (엄지 첫 터치의 4~5px 미세 흔들림으로 오취소되지 않도록 여유 확보)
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

    const thresholdPx = typeof getPtrTriggerThresholdPx === 'function' ? getPtrTriggerThresholdPx() : 240;
    const deadzonePx = typeof getPtrDeadzonePx === 'function'
      ? getPtrDeadzonePx(thresholdPx)
      : Math.min(36, Math.max(18, Math.round(thresholdPx * 0.14)));

    // 데드존을 넘기 전까지는 방향을 잠그지 않아 일반 스크롤/탭과 충돌 방지
    if (!pullDirection) {
      if (startedAtTop && nowAtTop && totalDy >= deadzonePx && totalDy > totalDx * PTR_ANGLE_RATIO) {
        pullDirection = 'top';
        ptrIndicator.classList.remove('from-bottom', 'returning');
        ptrIndicator.style.top = '';
        ptrIndicator.style.bottom = '';
      } else if (startedAtBottom && nowAtBottom && -totalDy >= deadzonePx && -totalDy > totalDx * PTR_ANGLE_RATIO) {
        pullDirection = 'bottom';
        ptrIndicator.classList.remove('returning');
        ptrIndicator.classList.add('from-bottom');
        ptrIndicator.style.bottom = `${getBottomOffset()}px`;
        ptrIndicator.style.top = 'auto';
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
        ptrIndicator.classList.remove('pulling', 'ready');
        ptrIndicator.style.transform = '';
        ptrIndicator.style.opacity = '';
      }
      pullDirection = null;
      return;
    }

    // 데드존을 확실히 넘어 인디케이터가 노출되는 시점부터만 네이티브 바운스 차단
    if (e.cancelable) e.preventDefault();
    restoreScrollerAnchor();

    isPulling = true;
    ptrIndicator.classList.add('pulling');
    const effectiveDy = signedDy - deadzonePx;
    const pullDist = calcDampedPullDist(effectiveDy);
    const offsetY = isBottom ? (50 - pullDist) : (pullDist - 50);
    ptrIndicator.style.transform = `translate3d(0, ${offsetY}px, 0)`;
    ptrIndicator.style.opacity = String(Math.min(effectiveDy / 32, 1));

    if (signedDy >= thresholdPx) {
      if (!ptrIndicator.classList.contains('ready')) {
        ptrIndicator.classList.add('ready');
        ptrText.innerText = '놓아서 새로고침';
        if (navigator.vibrate) {
          try { navigator.vibrate(10); } catch (_) {}
        }
      }
    } else {
      ptrIndicator.classList.remove('ready');
      ptrText.innerText = isBottom ? '올려서 새로고침' : '당겨서 새로고침';
    }
  }, { passive: false });

  function finishPull() {
    if (!isEligible && !isPulling && !pullDirection) return;
    isEligible = false;

    if (pullDirection || isPulling) {
      const wasReady = isPulling && ptrIndicator.classList.contains('ready');
      isPulling = false;
      ptrIndicator.classList.remove('pulling');
      restoreScrollerAnchor();

      if (wasReady) {
        ptrIndicator.classList.remove('ready', 'returning');
        ptrIndicator.classList.add('refreshing');
        ptrText.innerText = '새로고치는 중…';

        if (pullDirection === 'bottom') {
          ptrIndicator.style.transform = 'translate3d(0, -12px, 0)';
        } else {
          ptrIndicator.style.transform = 'translate3d(0, 12px, 0)';
        }
        ptrIndicator.style.opacity = '1';

        if (navigator.vibrate) {
          try { navigator.vibrate(15); } catch (_) {}
        }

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
    pullDirection = null;
    activeScroller = null;
  }

  window.addEventListener('touchend', finishPull, { passive: true });
  window.addEventListener('touchcancel', finishPull, { passive: true });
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
    const target = e.target;
    if (!target || !target.closest || !target.closest('#chat-main-area, #messages-container, #view-chat')) {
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
  const updateViewportHeight = () => {
    if (window.visualViewport) {
      const h = window.visualViewport.height;
      document.documentElement.style.setProperty('--app-height', `${h}px`);
      const heightDrop = window.innerHeight - h;
      const isKbOpen = (window.innerWidth <= 1024 || isTouchOrMobileDevice()) && h < window.innerHeight * 0.85 && heightDrop > 100;
      const wasKbOpen = document.body.classList.contains('kb-open');
      document.body.classList.toggle('kb-open', isKbOpen);
      if (isKbOpen && currentView === 'chat') {
        scrollToBottomIfNear(true);
      }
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
