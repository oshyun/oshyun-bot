// ─── 이미지 라이트박스 모달 뷰어 (멀티 이미지 캐러셀·스와이프·히스토리 격리) ───
const _lightboxState = {
  isOpen: false,
  items: [],
  index: 0,
  historyPushed: false,
  historyToken: null,
  closingFromUI: false,
  closingTimer: null,
  justDragged: false,
  lastDragEndAt: 0,
  swipeBound: false,
};

function isImageLightboxOpen() {
  const modal = document.getElementById('image-lightbox-modal');
  return _lightboxState.isOpen && Boolean(modal && modal.classList.contains('active'));
}

function _collectLightboxItems(urlOrItems, triggerOrIndex) {
  if (Array.isArray(urlOrItems)) {
    const items = urlOrItems
      .map(item => (typeof item === 'string' ? { url: item, alt: '첨부 이미지 확대' } : item))
      .filter(item => item && item.url);
    const idx = Math.max(0, Math.min(items.length - 1, Number(triggerOrIndex) || 0));
    return { items, index: idx };
  }

  if (triggerOrIndex && typeof triggerOrIndex === 'object' && triggerOrIndex.nodeType === 1) {
    const group = triggerOrIndex.closest('.msg-attachments, [data-lightbox-group]');
    if (group) {
      const imgEls = Array.from(group.querySelectorAll('.msg-attachment-item img, img[data-lightbox-src]'));
      const items = imgEls
        .map(el => ({
          url: el.getAttribute('src') || el.dataset.lightboxSrc || '',
          alt: el.getAttribute('alt') || '첨부 이미지 확대',
        }))
        .filter(item => item.url);
      if (items.length > 0) {
        const clickedImg = triggerOrIndex.tagName === 'IMG' ? triggerOrIndex : triggerOrIndex.querySelector('img');
        const idx = clickedImg ? Math.max(0, imgEls.indexOf(clickedImg)) : 0;
        return { items, index: idx };
      }
    }
  }

  const singleUrl = typeof urlOrItems === 'string' ? urlOrItems : '';
  return {
    items: singleUrl ? [{ url: singleUrl, alt: '첨부 이미지 확대' }] : [],
    index: 0,
  };
}

function _updateImageLightboxView(animate = false) {
  const track = document.getElementById('image-lightbox-track');
  const counter = document.getElementById('image-lightbox-counter');
  const prevBtn = document.getElementById('image-lightbox-prev');
  const nextBtn = document.getElementById('image-lightbox-next');
  const total = _lightboxState.items.length;
  const idx = _lightboxState.index;

  if (track) {
    if (!animate) {
      track.classList.add('is-dragging');
    } else {
      track.classList.remove('is-dragging');
    }
    track.style.transform = `translate3d(${-idx * 100}%, 0, 0)`;
    if (!animate) {
      // 강제 리플로우 후 트랜지션 복원
      void track.offsetWidth;
      track.classList.remove('is-dragging');
    }
  }

  const isMulti = total > 1;
  if (counter) {
    counter.style.display = isMulti ? 'block' : 'none';
    if (isMulti) counter.textContent = `${idx + 1} / ${total}`;
  }
  if (prevBtn) {
    prevBtn.style.display = isMulti ? 'flex' : 'none';
    prevBtn.disabled = idx <= 0;
  }
  if (nextBtn) {
    nextBtn.style.display = isMulti ? 'flex' : 'none';
    nextBtn.disabled = idx >= total - 1;
  }
}

function _bindImageLightboxSwipe() {
  if (_lightboxState.swipeBound) return;
  const modal = document.getElementById('image-lightbox-modal');
  const viewport = document.getElementById('image-lightbox-viewport');
  const track = document.getElementById('image-lightbox-track');
  if (!modal || !viewport || !track) return;

  _lightboxState.swipeBound = true;

  let startX = 0;
  let startY = 0;
  let startTime = 0;
  let currentDx = 0;
  let axisLocked = null;
  let isDragging = false;

  // 모달 내부 터치가 window 레벨 배경 제스처로 전파되지 않도록 격리
  const stopBgPropagation = (e) => { e.stopPropagation(); };
  modal.addEventListener('touchstart', stopBgPropagation, { passive: true });
  modal.addEventListener('touchmove', stopBgPropagation, { passive: true });
  modal.addEventListener('touchend', stopBgPropagation, { passive: true });
  modal.addEventListener('touchcancel', stopBgPropagation, { passive: true });

  viewport.addEventListener('touchstart', (e) => {
    if (!e.touches || e.touches.length !== 1) {
      if (isDragging) {
        isDragging = false;
        currentDx = 0;
        track.classList.remove('is-dragging');
        _updateImageLightboxView(true);
      }
      axisLocked = null;
      return;
    }
    startX = e.touches[0].clientX;
    startY = e.touches[0].clientY;
    startTime = Date.now();
    currentDx = 0;
    axisLocked = null;
    isDragging = false;
  }, { passive: true });

  viewport.addEventListener('touchmove', (e) => {
    if (!e.touches || e.touches.length !== 1) return;
    if (_lightboxState.items.length <= 1) return;

    const dx = e.touches[0].clientX - startX;
    const dy = e.touches[0].clientY - startY;

    if (!axisLocked) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      axisLocked = Math.abs(dx) >= Math.abs(dy) ? 'x' : 'y';
      if (axisLocked === 'x') {
        isDragging = true;
        track.classList.add('is-dragging');
      }
    }

    if (!isDragging) return;
    if (e.cancelable) e.preventDefault();

    const idx = _lightboxState.index;
    const lastIdx = _lightboxState.items.length - 1;
    let effectiveDx = dx;
    if ((idx === 0 && dx > 0) || (idx === lastIdx && dx < 0)) {
      effectiveDx = dx * 0.28;
    }
    currentDx = effectiveDx;
    track.style.transform = `translate3d(calc(${-idx * 100}% + ${currentDx}px), 0, 0)`;
  }, { passive: false });

  const finishSwipe = () => {
    if (!isDragging) {
      axisLocked = null;
      return;
    }
    isDragging = false;
    axisLocked = null;
    track.classList.remove('is-dragging');

    const dt = Math.max(1, Date.now() - startTime);
    const velocity = currentDx / dt;
    const width = viewport.clientWidth || window.innerWidth || 360;
    const threshold = Math.min(80, width * 0.22);

    if ((currentDx < -threshold || velocity < -0.35) && _lightboxState.index < _lightboxState.items.length - 1) {
      _lightboxState.index += 1;
    } else if ((currentDx > threshold || velocity > 0.35) && _lightboxState.index > 0) {
      _lightboxState.index -= 1;
    }

    _updateImageLightboxView(true);
    _lightboxState.justDragged = true;
    _lightboxState.lastDragEndAt = Date.now();
    setTimeout(() => { _lightboxState.justDragged = false; }, 350);
  };

  viewport.addEventListener('touchend', finishSwipe, { passive: true });
  viewport.addEventListener('touchcancel', finishSwipe, { passive: true });
}

function openImageLightbox(urlOrItems, triggerOrIndex) {
  const modal = document.getElementById('image-lightbox-modal');
  const track = document.getElementById('image-lightbox-track');
  if (!modal || !track) return;

  const { items, index } = _collectLightboxItems(urlOrItems, triggerOrIndex);
  if (!items.length) return;

  const wasOpen = isImageLightboxOpen();
  _lightboxState.items = items;
  _lightboxState.index = index;
  _lightboxState.justDragged = false;

  track.innerHTML = items.map((item) => `
    <div class="image-lightbox-slide">
      <img src="${escapeHtml(item.url)}" alt="${escapeHtml(item.alt || '첨부 이미지 확대')}" draggable="false" onclick="event.stopPropagation()">
    </div>
  `).join('');

  _bindImageLightboxSwipe();
  _updateImageLightboxView(false);

  if (!wasOpen) {
    _lightboxState.isOpen = true;
    if (_lightboxState.closingTimer) {
      clearTimeout(_lightboxState.closingTimer);
      _lightboxState.closingTimer = null;
    }
    _lightboxState.closingFromUI = false;

    if (typeof OverlayHistoryManager !== 'undefined') {
      const token = OverlayHistoryManager.open('image-lightbox', {
        close: () => {
          _lightboxState.historyPushed = false;
          _lightboxState.historyToken = null;
          _closeImageLightboxDomOnly();
        },
      });
      _lightboxState.historyPushed = Boolean(token);
      _lightboxState.historyToken = token;
    } else if (window.history && typeof window.history.pushState === 'function') {
      try {
        const baseState = (window.history.state && typeof window.history.state === 'object') ? window.history.state : {};
        const token = 'lb-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
        window.history.pushState({ ...baseState, imageLightbox: true, imageLightboxToken: token }, '', window.location.href);
        _lightboxState.historyPushed = true;
        _lightboxState.historyToken = token;
      } catch (_) {
        _lightboxState.historyPushed = false;
        _lightboxState.historyToken = null;
      }
    }

    if (document.activeElement && typeof document.activeElement.blur === 'function') {
      try { document.activeElement.blur(); } catch (_) {}
    }
    document.body.classList.add('image-lightbox-open');
    modal.classList.add('active');
  }
}

function navigateImageLightbox(delta) {
  if (!isImageLightboxOpen() || _lightboxState.items.length <= 1) return;
  const nextIdx = Math.max(0, Math.min(_lightboxState.items.length - 1, _lightboxState.index + delta));
  if (nextIdx === _lightboxState.index) return;
  _lightboxState.index = nextIdx;
  _updateImageLightboxView(true);
}

function onImageLightboxBackdropClick(event) {
  if (_lightboxState.justDragged || (Date.now() - (_lightboxState.lastDragEndAt || 0) < 350)) return;
  const target = event && event.target;
  if (target) {
    if (target.tagName === 'IMG') return;
    if (target.closest && target.closest('.image-lightbox-topbar, .image-lightbox-nav, .image-lightbox-btn, .image-lightbox-counter, img')) return;
  }
  closeImageLightbox();
}

function dismissImageLightboxForNavigation() {
  if (!isImageLightboxOpen()) return false;
  const hadPushed = Boolean(_lightboxState.historyPushed);
  _lightboxState.historyPushed = false;
  _lightboxState.historyToken = null;
  _closeImageLightboxDomOnly();
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('image-lightbox', { skipHistoryBack: true });
  }
  return hadPushed;
}

function _closeImageLightboxDomOnly() {
  const modal = document.getElementById('image-lightbox-modal');
  const track = document.getElementById('image-lightbox-track');
  _lightboxState.isOpen = false;
  _lightboxState.items = [];
  _lightboxState.index = 0;
  _lightboxState.justDragged = false;
  document.body.classList.remove('image-lightbox-open');
  if (modal) modal.classList.remove('active');
  if (track) {
    track.classList.remove('is-dragging');
    track.style.transform = '';
    track.innerHTML = '';
  }
}

function closeImageLightbox() {
  const modal = document.getElementById('image-lightbox-modal');
  if (!_lightboxState.isOpen) {
    if (modal && modal.classList.contains('active')) {
      _closeImageLightboxDomOnly();
    }
    return;
  }

  _closeImageLightboxDomOnly();

  if (typeof OverlayHistoryManager !== 'undefined') {
    _lightboxState.historyPushed = false;
    _lightboxState.historyToken = null;
    OverlayHistoryManager.close('image-lightbox', { fromHistory: false });
    return;
  }

  if (_lightboxState.historyPushed && window.history && typeof window.history.back === 'function') {
    _lightboxState.historyPushed = false;
    _lightboxState.closingFromUI = true;
    if (_lightboxState.closingTimer) clearTimeout(_lightboxState.closingTimer);
    _lightboxState.closingTimer = setTimeout(() => {
      _lightboxState.closingFromUI = false;
      _lightboxState.closingTimer = null;
    }, 350);
    try {
      window.history.back();
    } catch (_) {
      _lightboxState.closingFromUI = false;
    }
  }
}

function handleImageLightboxPopState(event) {
  if (_lightboxState.closingFromUI) {
    _lightboxState.closingFromUI = false;
    _lightboxState.historyToken = null;
    if (_lightboxState.closingTimer) {
      clearTimeout(_lightboxState.closingTimer);
      _lightboxState.closingTimer = null;
    }
    return true;
  }
  if (_lightboxState.isOpen) {
    _lightboxState.historyPushed = false;
    _lightboxState.historyToken = null;
    _closeImageLightboxDomOnly();
    return true;
  }
  if (event && event.state && event.state.imageLightbox && window.history && typeof window.history.replaceState === 'function') {
    try {
      window.history.replaceState({ ...event.state, imageLightbox: false, imageLightboxToken: null }, '', window.location.href);
    } catch (_) {}
  }
  return false;
}
