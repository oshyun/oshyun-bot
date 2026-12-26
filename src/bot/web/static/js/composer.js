// ─── 대화 입력 & 전송 ───
let isImeComposing = false;
let lastSentMessageTime = 0;
let lastSentMessageText = '';
let pendingAttachments = []; // [{ file, name, size, type, previewUrl }]
let pendingLongPastes = []; // [{ text, charCount, lineCount, preview }]
const LONG_PASTE_CHAR_THRESHOLD = 2500;

let isFilePickerActive = false;
function triggerFileInput() {
  const fi = document.getElementById('file-input');
  if (fi) {
    isFilePickerActive = true;
    fi.value = '';
    fi.click();
  }
}

function handleFileSelect(e) {
  isFilePickerActive = false;
  const files = e.target.files;
  if (files && files.length > 0) {
    addAttachmentFiles(files);
  }
}

function addAttachmentFiles(files) {
  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    const previewUrl = file.type && file.type.startsWith('image/') ? URL.createObjectURL(file) : '';
    pendingAttachments.push({
      file: file,
      name: file.name,
      size: file.size,
      type: file.type || 'application/octet-stream',
      previewUrl: previewUrl,
    });
  }
  renderComposerAttachments();
  updateSendButtonState();
  focusChatInput();
}

function removeAttachment(idx) {
  if (idx >= 0 && idx < pendingAttachments.length) {
    const removed = pendingAttachments.splice(idx, 1)[0];
    if (removed && removed.previewUrl) {
      try { URL.revokeObjectURL(removed.previewUrl); } catch (_) {}
    }
    renderComposerAttachments();
    updateSendButtonState();
  }
}

function removeLongPaste(idx) {
  if (idx >= 0 && idx < pendingLongPastes.length) {
    pendingLongPastes.splice(idx, 1);
    renderComposerAttachments();
    updateSendButtonState();
  }
}

function clearComposerAttachments() {
  pendingAttachments.forEach(att => {
    if (att.previewUrl) {
      try { URL.revokeObjectURL(att.previewUrl); } catch (_) {}
    }
  });
  pendingAttachments = [];
  pendingLongPastes = [];
  renderComposerAttachments();
  updateSendButtonState();
}

function renderComposerAttachments() {
  const wrap = document.getElementById('composer-attachments');
  if (!wrap) return;
  if (!pendingAttachments.length && !pendingLongPastes.length) {
    wrap.innerHTML = '';
    return;
  }
  const longPasteHtml = pendingLongPastes.map((item, idx) => `
    <div class="attach-preview-item" title="${escapeHtml(item.preview || '붙여넣은 긴 텍스트')}">
      <div style="width:38px;height:38px;display:flex;align-items:center;justify-content:center;background:var(--bg-hover);border-radius:8px;font-size:17px;flex-shrink:0;">📋</div>
      <div class="attach-file-info">
        <span class="attach-file-name">긴 텍스트 (${item.charCount.toLocaleString()}자)</span>
        <span class="attach-file-size">${item.lineCount.toLocaleString()}줄 · 전송 시 자동 포함</span>
      </div>
      <button type="button" class="attach-del-btn" onclick="removeLongPaste(${idx})" title="삭제">✕</button>
    </div>
  `).join('');
  const attHtml = pendingAttachments.map((att, idx) => {
    const sizeKb = Math.round(att.size / 1024);
    const sizeStr = sizeKb >= 1024 ? (sizeKb / 1024).toFixed(1) + 'MB' : sizeKb + 'KB';
    const isImg = Boolean(att.previewUrl);
    const iconOrThumb = isImg
      ? `<img src="${att.previewUrl}" alt="${escapeHtml(att.name)}">`
      : `<div style="width:44px;height:44px;display:flex;align-items:center;justify-content:center;background:var(--bg-hover);border-radius:8px;font-size:18px;">📄</div>`;
    return `
      <div class="attach-preview-item" title="${escapeHtml(att.name)}">
        ${iconOrThumb}
        <div class="attach-file-info">
          <span class="attach-file-name">${escapeHtml(att.name)}</span>
          <span class="attach-file-size">${sizeStr}</span>
        </div>
        <button type="button" class="attach-del-btn" onclick="removeAttachment(${idx})" title="삭제">✕</button>
      </div>
    `;
  }).join('');
  wrap.innerHTML = longPasteHtml + attHtml;
}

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

async function uploadPendingAttachments() {
  if (!pendingAttachments.length) return [];
  const formData = new FormData();
  for (const att of pendingAttachments) {
    formData.append('file', att.file, att.name);
  }
  const resp = await fetch('/api/upload', {
    method: 'POST',
    body: formData,
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`파일 업로드 실패 (HTTP ${resp.status}): ${errText}`);
  }
  const data = await resp.json();
  if (!data.ok || !data.files) {
    throw new Error(data.error || '파일 업로드 처리 오류');
  }
  return data.files;
}

function getRawChatInputTypedText(input) {
  if (!input) return '';
  if ('value' in input && input.tagName === 'TEXTAREA') return input.value || '';
  // 자식 HTML 노드가 없으면 textContent로 읽어 동기 레이아웃/리플로우(innerText)를 원천 차단
  const rawSource = input.childElementCount === 0 ? (input.textContent || '') : (input.innerText || '');
  const raw = rawSource.replace(/\u200B/g, '').replace(/\r\n/g, '\n');
  if (!raw.trim() && !input.querySelector('img')) {
    if ((input.textContent || '').replace(/\u200B/g, '') === '') return '';
  }
  return raw.replace(/\n$/, '');
}

function getChatInputText() {
  const input = document.getElementById('chat-input');
  const typed = getRawChatInputTypedText(input);
  if (!pendingLongPastes || pendingLongPastes.length === 0) return typed;
  const longPart = pendingLongPastes.map(p => p.text).join('\n\n');
  const trimmedTyped = typed.trim();
  if (!trimmedTyped) return longPart;
  // 슬래시 커맨드('/npay', '/네이버페이' 등)가 입력된 경우 커맨드가 맨 앞에 오도록 결합
  if (trimmedTyped.startsWith('/')) {
    return `${typed}\n\n${longPart}`;
  }
  return `${longPart}\n\n${typed}`;
}

function moveChatInputCaretToEnd(input) {
  if (!input || document.activeElement !== input) return;
  try {
    if ('value' in input && input.tagName === 'TEXTAREA') {
      const len = input.value.length;
      input.setSelectionRange(len, len);
    } else if (typeof window.getSelection === 'function' && typeof document.createRange === 'function') {
      const range = document.createRange();
      range.selectNodeContents(input);
      range.collapse(false);
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
      }
    }
    input.scrollTop = input.scrollHeight;
  } catch (_) {}
}

function setChatInputText(text) {
  const input = document.getElementById('chat-input');
  if (!input) return;
  const nextText = text || '';
  if ('value' in input && input.tagName === 'TEXTAREA') {
    input.value = nextText;
    if (nextText) moveChatInputCaretToEnd(input);
    return;
  }
  if (!nextText) {
    input.innerHTML = '';
  } else {
    input.textContent = nextText;
    moveChatInputCaretToEnd(input);
  }
}

function isSubRoomRoutedToMaster(roomId) {
  const rid = String(roomId || '').trim();
  const coreId = (typeof CORE_ROOM_ID !== 'undefined' && CORE_ROOM_ID) ? CORE_ROOM_ID : '__core__';
  return Boolean(rid && rid !== coreId);
}

function updateMasterRouteBanner(roomId) {
  const banner = document.getElementById('master-route-banner');
  const txt = document.getElementById('master-route-text');
  const targetId = String(roomId !== undefined ? roomId : currentRoomId || '').trim();
  const routed = isSubRoomRoutedToMaster(targetId);
  if (!routed) {
    if (banner) {
      banner.style.display = 'none';
      banner.classList.remove('is-active');
    }
    if (typeof setChatInputPlaceholder === 'function') {
      setChatInputPlaceholder('무엇이든 물어보세요');
    }
    return;
  }
  const room = (typeof getRoomById === 'function') ? getRoomById(targetId) : null;
  const rawTitle = (room && room.title && room.title !== '새 대화') ? String(room.title).trim() : '';
  const shortTitle = rawTitle.length > 22 ? `${rawTitle.slice(0, 22)}…` : rawTitle;
  if (txt) {
    txt.textContent = shortTitle
      ? `이 대화(${shortTitle})에 대해 마스터 에이전트에게 작업을 요청합니다.`
      : '이 대화에 대해 마스터 에이전트에게 작업을 요청합니다.';
  }
  if (banner) {
    banner.style.display = 'flex';
  }
  if (typeof setChatInputPlaceholder === 'function') {
    setChatInputPlaceholder('이 대화에 대해 마스터에게 작업 요청하기…');
  }
}

function onChatInputFocusChange(isFocused) {
  const banner = document.getElementById('master-route-banner');
  if (!banner) return;
  if (isFocused && isSubRoomRoutedToMaster(currentRoomId)) {
    banner.classList.add('is-active');
    updateMasterRouteBanner(currentRoomId);
  } else {
    banner.classList.remove('is-active');
  }
}

function openMasterFromSubRoom() {
  const coreId = (typeof CORE_ROOM_ID !== 'undefined' && CORE_ROOM_ID) ? CORE_ROOM_ID : '__core__';
  if (typeof selectRoom === 'function') {
    selectRoom(coreId);
  }
}

function setChatInputPlaceholder(text) {
  const input = document.getElementById('chat-input');
  if (!input) return;
  if (input.tagName === 'TEXTAREA') {
    input.placeholder = text || '';
  } else {
    input.setAttribute('data-placeholder', text || '');
  }
}

function dataUrlToFile(dataUrl, filenamePrefix = 'pasted') {
  try {
    const parts = dataUrl.split(',');
    if (parts.length < 2) return null;
    const mimeMatch = parts[0].match(/:(.*?);/);
    const mime = mimeMatch ? mimeMatch[1] : 'image/png';
    const bstr = atob(parts[1]);
    let n = bstr.length;
    const u8arr = new Uint8Array(n);
    while (n--) u8arr[n] = bstr.charCodeAt(n);
    const ext = (mime.split('/')[1] || 'png').replace('jpeg', 'jpg').split('+')[0];
    const filename = `${filenamePrefix}-${Date.now()}.${ext}`;
    return new File([u8arr], filename, { type: mime });
  } catch (_) {
    return null;
  }
}

async function extractEmbeddedChatImages(input) {
  if (!input || input.tagName === 'TEXTAREA') return;
  const imgs = Array.from(input.querySelectorAll('img'));
  if (imgs.length === 0) return;
  const files = [];
  for (const img of imgs) {
    const src = img.getAttribute('src') || '';
    img.remove();
    if (src.startsWith('data:image/')) {
      const f = dataUrlToFile(src, 'clipboard');
      if (f) files.push(f);
    } else if (src.startsWith('blob:')) {
      try {
        const resp = await fetch(src);
        const blob = await resp.blob();
        if (blob && blob.type && blob.type.startsWith('image/')) {
          const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
          files.push(new File([blob], `clipboard-${Date.now()}.${ext}`, { type: blob.type }));
        }
      } catch (_) {}
    }
  }
  if (files.length > 0) {
    addAttachmentFiles(files);
    showToast(`${files.length}개의 클립보드 이미지가 첨부되었습니다.`);
  }
}

function onChatInput() {
  const input = document.getElementById('chat-input');
  if (!input) return;
  if (input.tagName !== 'TEXTAREA') {
    if (input.querySelector('img')) {
      extractEmbeddedChatImages(input);
    }
    // contenteditable에서 텍스트를 모두 지운 뒤 남는 <br> 정리 (placeholder 복원)
    const txt = (input.textContent || '').replace(/\u200B/g, '');
    if (!txt && !input.querySelector('img') && input.innerHTML !== '') {
      input.innerHTML = '';
    }
  } else {
    input.style.height = '36px';
    if (input.value && input.value.trim()) {
      input.style.height = Math.min(Math.max(input.scrollHeight, 36), 200) + 'px';
    }
  }
  if (typeof isVoiceRecording !== 'undefined' && isVoiceRecording && typeof syncVoiceBufferFromManualEdit === 'function') {
    syncVoiceBufferFromManualEdit();
  }
  updateSendButtonState();
  updateSlashCommandMenu();
}

const SLASH_COMMANDS = [
  { cmd: '/npay', alias: '/네이버페이', desc: '네이버페이 복붙 내역 선파싱·집계 (토큰 절약)' },
  { cmd: '/네이버페이', alias: '/npay', desc: '네이버페이 수입·지출 복붙 내역 선파싱·집계' },
];
let _slashMenuIndex = 0;

function getMatchingSlashCommands(typed) {
  const s = (typed || '').trimStart();
  if (!s.startsWith('/') || /\s/.test(s)) return [];
  const q = s.toLowerCase();
  return SLASH_COMMANDS.filter(item =>
    item.cmd.toLowerCase().startsWith(q) || item.alias.toLowerCase().startsWith(q)
  );
}

function hideSlashCommandMenu() {
  const menu = document.getElementById('slash-command-menu');
  if (menu) {
    menu.style.display = 'none';
    menu.innerHTML = '';
  }
  _slashMenuIndex = 0;
}

function selectSlashCommand(cmd) {
  const input = document.getElementById('chat-input');
  if (!input) return;
  setChatInputText(`${cmd} `);
  hideSlashCommandMenu();
  updateSendButtonState();
  if (typeof focusChatInput === 'function') focusChatInput();
  // 커서를 텍스트 끝으로 이동
  try {
    const sel = window.getSelection();
    if (sel && input.tagName !== 'TEXTAREA') {
      const range = document.createRange();
      range.selectNodeContents(input);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    }
  } catch (_) {}
}

function updateSlashCommandMenu() {
  const menu = document.getElementById('slash-command-menu');
  const input = document.getElementById('chat-input');
  if (!menu || !input) return;
  const typed = getRawChatInputTypedText(input);
  const matches = getMatchingSlashCommands(typed);
  if (!matches.length) {
    hideSlashCommandMenu();
    return;
  }
  if (_slashMenuIndex >= matches.length) _slashMenuIndex = 0;
  menu.innerHTML = matches.map((item, idx) => `
    <div class="slash-command-item${idx === _slashMenuIndex ? ' active' : ''}" role="option" aria-selected="${idx === _slashMenuIndex}" onpointerdown="event.preventDefault(); selectSlashCommand('${item.cmd}')">
      <div>
        <span class="slash-command-name">${escapeHtml(item.cmd)}</span>
        <span class="slash-command-alias">${escapeHtml(item.alias)}</span>
      </div>
      <span class="slash-command-desc">${escapeHtml(item.desc)}</span>
    </div>
  `).join('');
  menu.style.display = 'flex';
}

function updateSendButtonState() {
  const btn = document.getElementById('btn-send');
  const input = document.getElementById('chat-input');
  if (!btn || !input) return;
  const live = roomLiveStates[currentRoomId];
  const isRunning = Boolean(live && live.isRunning);
  const typedRaw = (input.tagName === 'TEXTAREA' ? (input.value || '') : (input.textContent || '')).replace(/\u200B/g, '');
  const hasLongPastes = Boolean(pendingLongPastes && pendingLongPastes.length > 0);
  const hasText = Boolean(typedRaw.trim()) || hasLongPastes;
  const hasAttachments = Boolean(pendingAttachments && pendingAttachments.length > 0);
  const canSend = hasText || hasAttachments;

  if (isRunning && !canSend) {
    btn.disabled = false;
    btn.classList.add('stop');
    btn.classList.remove('queue');
    btn.title = '생성 중단';
    if (btn.dataset.iconState !== 'stop') {
      btn.dataset.iconState = 'stop';
      btn.innerHTML = ICONS.stop;
    }
  } else {
    btn.disabled = !canSend;
    btn.classList.remove('stop');
    btn.classList.toggle('queue', isRunning && canSend);
    btn.title = isRunning ? '대기열에 추가' : '전송';
    if (btn.dataset.iconState !== 'arrowUp') {
      btn.dataset.iconState = 'arrowUp';
      btn.innerHTML = ICONS.arrowUp;
    }
  }
}

function onSendButtonClick() {
  const live = roomLiveStates[currentRoomId];
  const hasAttachments = Boolean(pendingAttachments && pendingAttachments.length > 0);
  const hasText = Boolean(getChatInputText().trim()) || hasAttachments;
  if (live && live.isRunning && !hasText) {
    abortCurrentSession(currentRoomId);
  } else {
    sendUserMessage();
  }
}

let _nextSendOptions = null;

async function sendUserMessage(textOverride, isVoiceTurn = false, options = {}) {
  const effectiveVoiceTurn = Boolean(isVoiceTurn || isVoiceRecording);
  const skipFocus = Boolean(effectiveVoiceTurn || (options && options.skipFocus));
  maybeRequestNotificationPermission();
  let text = (textOverride !== undefined ? textOverride : getChatInputText()).trim();
  if (effectiveVoiceTurn && textOverride === undefined && typeof stripVoiceSendTrigger === 'function') {
    text = stripVoiceSendTrigger(text).text;
  }
  const hasAttachments = Boolean(pendingAttachments && pendingAttachments.length > 0);
  if (!text && !hasAttachments) return;

  if (isVoiceRecording || recognition) {
    hasDispatchedSpeech = true;
    currentSpeechTranscript = '';
    if (typeof voiceCommittedBuffer !== 'undefined') voiceCommittedBuffer = '';
    stopVoiceRecording(true);
  }

  const now = Date.now();
  if (!hasAttachments && (now - lastSentMessageTime < 1500) && text === lastSentMessageText) {
    setChatInputText(''); isImeComposing = false; onChatInput();
    return;
  }
  if (!textOverride && !hasAttachments && (now - lastSentMessageTime < 500)) {
    if (lastSentMessageText && lastSentMessageText.endsWith(text) && text.length <= 4) {
      setChatInputText(''); isImeComposing = false; onChatInput();
      return;
    }
  }

  const capturedOpts = (options && options.sendOptions && typeof options.sendOptions === 'object')
    ? { ...options.sendOptions }
    : ((_nextSendOptions && typeof _nextSendOptions === 'object') ? { ..._nextSendOptions } : {});
  const capturedReplyCtx = (options && options.replyContext && typeof options.replyContext === 'object')
    ? { ...options.replyContext }
    : ((typeof window !== 'undefined' && window._replyContext && typeof window._replyContext === 'object')
      ? { ...window._replyContext }
      : null);
  const targetRoomOverride = (options && options.targetRoomId) ? String(options.targetRoomId).trim() : '';
  const initialSourceRoom = targetRoomOverride ? getRoomById(targetRoomOverride) : getCurrentRoom();
  const capturedSourceRoomId = initialSourceRoom ? initialSourceRoom.id : (targetRoomOverride || CORE_ROOM_ID);
  const capturedSourceRoomTitle = (initialSourceRoom && initialSourceRoom.title && initialSourceRoom.title !== '새 대화')
    ? String(initialSourceRoom.title).trim()
    : '';

  if (!socket || socket.readyState !== WebSocket.OPEN) {
    if (!hasAttachments && text) {
      _nextSendOptions = null;
      if (capturedReplyCtx && typeof clearReplyContext === 'function') {
        clearReplyContext();
      }
      pendingChatQueue.push({
        text,
        isVoiceTurn: effectiveVoiceTurn,
        roomId: capturedSourceRoomId || currentRoomId,
        sendOptions: Object.keys(capturedOpts).length > 0 ? capturedOpts : null,
        replyContext: capturedReplyCtx,
        directSubRoom: Boolean(options && options.directSubRoom),
      });
      setChatInputText('');
      isImeComposing = false;
      onChatInput();
      showToast('서버 연결 중… 연결 즉시 자동 전송됩니다.');
      connectWs();
      return;
    }
    showToast('서버에 연결되지 않았습니다. 재연결을 시도합니다…');
    connectWs();
    return;
  }

  _nextSendOptions = null;

  let uploadedFiles = [];
  if (hasAttachments) {
    try {
      showToast('사진/파일 업로드 중…');
      uploadedFiles = await uploadPendingAttachments();
    } catch (uploadErr) {
      console.error('[Upload Error]', uploadErr);
      showToast('첨부파일 업로드 실패: ' + (uploadErr.message || String(uploadErr)));
      return;
    }
  }

  const sendNow = Date.now();
  lastSentMessageTime = sendNow;
  lastSentMessageText = text;
  currentSpeechTranscript = '';
  if (typeof voiceCommittedBuffer !== 'undefined') voiceCommittedBuffer = '';

  const input = document.getElementById('chat-input');
  setChatInputText('');
  isImeComposing = false;
  onChatInput();
  if (skipFocus && input && document.activeElement === input) {
    input.blur();
  }
  clearComposerAttachments();

  const clientMsgId = 'c-' + sendNow + '-' + Math.random().toString(36).slice(2, 7);
  const opts = capturedOpts;
  const sourceRoom = getRoomById(capturedSourceRoomId) || initialSourceRoom;
  const sourceRoomId = capturedSourceRoomId;
  const sourceRoomTitle = capturedSourceRoomTitle;

  // 마스터 단일 창구 라우팅: 하위 채팅방에서 보낸 사용자 요청은 해당 방 맥락을 첨부해 마스터(__core__)로 전달
  const shouldRouteToMaster = Boolean(
    !opts.rawPrompt &&
    !(options && options.directSubRoom) &&
    isSubRoomRoutedToMaster(sourceRoomId)
  );
  const room = shouldRouteToMaster ? (getRoomById(CORE_ROOM_ID) || sourceRoom) : sourceRoom;
  const targetRoomId = shouldRouteToMaster ? CORE_ROOM_ID : sourceRoomId;
  const targetSessionId = room ? (room.sessionId || null) : null;
  const hasPriorMessages = Boolean(
    room && ((Array.isArray(room.messages) && room.messages.length > 0) || Number(room.messageCount || 0) > 0)
  );
  const isNew = shouldRouteToMaster
    ? false
    : Boolean(!room || (!hasPriorMessages && (room.isNewSession === true || !targetSessionId)));
  const replyCtx = capturedReplyCtx;
  const isExplicitReply = Boolean(
    !isNew &&
    replyCtx &&
    (!replyCtx.roomId || replyCtx.roomId === sourceRoomId || replyCtx.roomId === targetRoomId) &&
    (replyCtx.containerId || replyCtx.groupId || replyCtx.childRoomId)
  );
  // 지연 병합(Lazy Grouping): 명시적 답장(스와이프/후속 지시) 외에는 최초 인입 시 containerId/groupId 를 null 로 즉시 실행
  const targetGroupId = (!shouldRouteToMaster && isExplicitReply) ? (replyCtx.containerId || replyCtx.groupId || '') : null;
  const replyChildRoomId = (isExplicitReply && replyCtx.childRoomId)
    ? String(replyCtx.childRoomId).trim()
    : (shouldRouteToMaster ? sourceRoomId : '');
  const replyThreadTitle = (isExplicitReply && replyCtx.threadTitle)
    ? String(replyCtx.threadTitle).trim()
    : (shouldRouteToMaster ? sourceRoomTitle : '');
  if (targetGroupId && room && typeof setTurnCollapsed === 'function') {
    setTurnCollapsed(room.id, (replyCtx && replyCtx.turnId) || `turn_g_${targetGroupId}`, false);
  }
  if (typeof clearReplyContext === 'function') {
    clearReplyContext();
  }
  if (!isExplicitReply && room) {
    room.activeGroupId = null;
  }

  const isFlatTimeline = typeof FLAT_CHAT_TIMELINE_MODE !== 'undefined' && FLAT_CHAT_TIMELINE_MODE;
  const optimisticGroupId = (isExplicitReply && !isFlatTimeline) ? (targetGroupId || null) : null;

  if (room) {
    const liveState = ensureRoomLiveState(room.id);
    const existingQueuedCount = getQueuedMessagesCount(room);
    const isQueuedSend = Boolean(liveState.isRunning || existingQueuedCount > 0);
    const userMsg = {
      clientMsgId: clientMsgId,
      sender: 'user',
      role: 'user',
      text: text,
      attachments: uploadedFiles,
      groupId: optimisticGroupId,
      containerId: optimisticGroupId,
      replyToGroupId: (isExplicitReply && targetGroupId) ? targetGroupId : undefined,
      createdAt: sendNow
    };
    if (isQueuedSend) {
      userMsg.queued = true;
      userMsg.queuePos = existingQueuedCount + 1;
      userMsg._localPendingAt = sendNow;
      liveState.queueCount = existingQueuedCount + 1;
    } else {
      liveState.isRunning = true;
      liveState.jobId = '';
      liveState.asstMsgId = null;
      liveState.replyGroupId = targetGroupId || null;
      liveState.feed = '생각하는 중…';
      liveState.steps = [];
      liveState.streamText = '';
      liveState.startedAt = sendNow;
      liveState.queueCount = 0;
      liveState.optimisticPendingAt = sendNow;
      syncLiveElapsedTimer();
    }
    upsertRoomMessage(room, userMsg);
    room.isNewSession = false;
    room.messageCount = room.messages.length;
    room.updatedAt = sendNow;
    room.lastMessageAt = sendNow;
    delete room.userCreatedEmpty;
    if (room.title === '새 대화' || !room.title) {
      const titleBase = text || (uploadedFiles.length ? `${uploadedFiles[0].name} 분석` : '사진 분석');
      room.title = titleBase.slice(0, 22) + (titleBase.length > 22 ? '…' : '');
    }
    sortChatRooms();
  }

  if (shouldRouteToMaster) {
    currentRoomId = CORE_ROOM_ID;
    if (typeof syncRoomHistory === 'function') {
      syncRoomHistory(CORE_ROOM_ID, 'push');
    }
    if (typeof closeRoomDrawer === 'function') {
      closeRoomDrawer();
    }
    if (typeof updateSessionBar === 'function') {
      updateSessionBar();
    } else {
      updateMasterRouteBanner(CORE_ROOM_ID);
    }
    showToast(
      sourceRoomTitle
        ? `"${sourceRoomTitle}" 대화를 바탕으로 마스터 에이전트에게 요청했습니다.`
        : '이 대화를 바탕으로 마스터 에이전트에게 작업을 요청했습니다.'
    );
  }

  saveChatRoomsToStorage();
  try {
    renderRoomList();
    updateTopbarTitle();
    renderMessagesForCurrentRoom(true);
    updateComposerStatusBar();
    updateSendButtonState();
  } catch (uiErr) {
    console.error('[sendUserMessage UI]', uiErr);
  }

  const isVoice = Boolean(isVoiceTurn);
  lastRequestedRoomId = targetRoomId;

  const attachedPaths = uploadedFiles.map(f => f.path).filter(Boolean);
  let dispatchTs = sendNow;
  if (room) {
    const lsBeforeSend = roomLiveStates[room.id];
    if (lsBeforeSend && lsBeforeSend.isRunning && !lsBeforeSend.jobId && lsBeforeSend.optimisticPendingAt === sendNow) {
      dispatchTs = Date.now();
      lsBeforeSend.startedAt = dispatchTs;
      lsBeforeSend.optimisticPendingAt = dispatchTs;
    }
  }
  try {
    socket.send(JSON.stringify({
      type: 'chat',
      text: text,
      prompt: text,
      clientMsgId: clientMsgId,
      voiceMode: effectiveVoiceTurn,
      roomId: targetRoomId,
      sessionId: targetSessionId,
      groupId: targetGroupId || undefined,
      replyToGroupId: (isExplicitReply && targetGroupId) ? targetGroupId : undefined,
      replyToChildRoomId: replyChildRoomId || undefined,
      replyToThreadTitle: replyThreadTitle || undefined,
      routedFromRoomId: shouldRouteToMaster ? sourceRoomId : undefined,
      routedFromTitle: shouldRouteToMaster ? (sourceRoomTitle || undefined) : undefined,
      newSession: isNew,
      attachments: uploadedFiles,
      attachedFiles: attachedPaths,
      ttsVoice: (document.getElementById('select-tts-voice') ? document.getElementById('select-tts-voice').value : '') || 'ko-KR-SunHiNeural',
      model: opts.model || ((!shouldRouteToMaster && room && room.model) ? room.model : undefined),
      effort: opts.effort || ((!shouldRouteToMaster && room && room.effort) ? room.effort : undefined),
      rawPrompt: Boolean(opts.rawPrompt),
      slashCommands: Boolean(opts.slashCommands),
      orchestrator: (opts.orchestrator !== undefined) ? Boolean(opts.orchestrator) : undefined
    }));
  } catch (err) {
    if (room) {
      if (Array.isArray(room.messages)) {
        room.messages = room.messages.filter(m => !(m && m.clientMsgId === clientMsgId && m.queued));
      }
      const ls = roomLiveStates[room.id];
      if (ls && !ls.jobId && (ls.optimisticPendingAt === dispatchTs || ls.optimisticPendingAt === sendNow)) {
        if (typeof clearRoomLiveState === 'function') clearRoomLiveState(room.id);
        else ls.isRunning = false;
        if (typeof syncLiveElapsedTimer === 'function') syncLiveElapsedTimer();
        if (typeof setOrbState === 'function') setOrbState('idle', '전송 실패');
      } else if (ls) {
        ls.queueCount = typeof renumberQueuedMessages === 'function' ? renumberQueuedMessages(room) : 0;
      }
      saveChatRoomsToStorage();
      renderRoomList();
      renderMessagesForCurrentRoom();
      updateComposerStatusBar();
      updateSendButtonState();
    }
    showToast('메시지 전송 실패: ' + (err.message || String(err)));
  }
  if (!skipFocus) {
    focusChatInput();
  }
}

function setReplyContext(groupId, previewText = '', turnId = '', extra = {}) {
  const gid = String(groupId || '').trim();
  const childRoomId = extra && extra.childRoomId ? String(extra.childRoomId).trim() : '';
  if (!gid && !childRoomId) return;
  const threadTitle = extra && extra.threadTitle ? String(extra.threadTitle).trim() : '';
  const taskId = extra && extra.taskId ? String(extra.taskId).trim() : '';
  const cleanPreview = String(previewText || threadTitle || '').replace(/\s+/g, ' ').trim();
  const shortPreview = cleanPreview.length > 36 ? `${cleanPreview.slice(0, 36)}…` : (cleanPreview || '이전 대화');
  window._replyContext = {
    groupId: gid,
    roomId: currentRoomId,
    previewText: shortPreview,
    turnId: String(turnId || ''),
    childRoomId,
    threadTitle,
    taskId,
  };
  const bar = document.getElementById('reply-context-bar');
  const txt = document.getElementById('reply-context-text');
  if (txt) {
    if (childRoomId) {
      const label = threadTitle || shortPreview;
      const isChildRunning = Boolean(
        typeof roomLiveStates !== 'undefined' && roomLiveStates[childRoomId] && roomLiveStates[childRoomId].isRunning
      );
      txt.textContent = isChildRunning
        ? `"${label}" 스레드에 후속 지시 · 실행 중 (완료 후 대기열 반영)`
        : `"${label}" 스레드에 후속 지시`;
    } else {
      txt.textContent = `"${shortPreview}" 에 이어서 답장`;
    }
  }
  if (bar) bar.style.display = 'flex';
  const input = document.getElementById('chat-input');
  if (input && typeof input.focus === 'function' && !isTouchOrMobileDevice()) {
    input.focus({ preventScroll: true });
  }
}

function clearReplyContext() {
  window._replyContext = null;
  const bar = document.getElementById('reply-context-bar');
  if (bar) bar.style.display = 'none';
}

function handleInputKeyDown(e) {
  const slashMenu = document.getElementById('slash-command-menu');
  const isSlashMenuOpen = Boolean(slashMenu && slashMenu.style.display !== 'none');
  if (isSlashMenuOpen) {
    const input = document.getElementById('chat-input');
    const matches = getMatchingSlashCommands(getRawChatInputTypedText(input));
    if (matches.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        _slashMenuIndex = (_slashMenuIndex + 1) % matches.length;
        updateSlashCommandMenu();
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        _slashMenuIndex = (_slashMenuIndex - 1 + matches.length) % matches.length;
        updateSlashCommandMenu();
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        hideSlashCommandMenu();
        return;
      }
      if ((e.key === 'Tab' || e.key === 'Enter') && !e.shiftKey && !e.isComposing && e.keyCode !== 229 && !isImeComposing) {
        e.preventDefault();
        selectSlashCommand(matches[_slashMenuIndex].cmd);
        return;
      }
    }
  }
  if (e.key === 'Enter') {
    if (e.isComposing || e.keyCode === 229 || isImeComposing) return;
    // 모바일/터치 기기에서는 Enter가 줄바꿈으로 동작 (전송은 전송 버튼 또는 Ctrl/Cmd+Enter)
    if (isTouchOrMobileDevice()) {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        sendUserMessage();
      }
      return;
    }
    // 데스크탑: Enter 전송, Shift+Enter 줄바꿈
    if (!e.shiftKey) {
      e.preventDefault();
      sendUserMessage();
    }
  }
}
