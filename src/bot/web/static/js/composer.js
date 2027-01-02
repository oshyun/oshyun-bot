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

function snapshotAttachmentFile(att) {
  if (!att || !att.file || typeof att.file.arrayBuffer !== 'function') {
    return Promise.resolve(att ? att.file : null);
  }
  const origFile = att.file;
  const origName = att.name || origFile.name || 'file';
  const origType = att.type || origFile.type || 'application/octet-stream';
  return origFile.arrayBuffer().then((buf) => {
    const blob = new Blob([buf], { type: origType });
    try {
      att.file = new File([blob], origName, {
        type: origType,
        lastModified: origFile.lastModified || Date.now(),
      });
    } catch (_) {
      att.file = blob;
    }
    att.size = buf.byteLength || att.size;
    att.snapshotted = true;
    return att.file;
  }).catch((err) => {
    console.warn('[Attachment Snapshot Fallback]', origName, err);
    return origFile;
  });
}

function addAttachmentFiles(files) {
  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    const isImageFile = Boolean(
      (file.type && file.type.startsWith('image/')) ||
      /\.(png|jpe?g|gif|webp|bmp|heic|heif|svg)$/i.test(file.name || '')
    );
    const previewUrl = isImageFile ? URL.createObjectURL(file) : '';
    const entry = {
      file: file,
      name: file.name,
      size: file.size,
      type: file.type || 'application/octet-stream',
      previewUrl: previewUrl,
      snapshotted: false,
      uploadedRecord: null,
      _snapshotPromise: null,
    };
    entry._snapshotPromise = snapshotAttachmentFile(entry);
    pendingAttachments.push(entry);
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

const ATTACHMENT_UPLOAD_TIMEOUT_MS = 30000;
const ATTACHMENT_UPLOAD_MAX_ATTEMPTS = 3;
const ATTACHMENT_UPLOAD_RETRY_BASE_MS = 800;

function isRetryableUploadError(err, statusCode) {
  if (typeof statusCode === 'number') {
    return statusCode === 408 || statusCode === 429 || statusCode >= 500;
  }
  if (!err) return false;
  if (err.name === 'AbortError' || err.name === 'TypeError') return true;
  const msg = String(err.message || err).toLowerCase();
  return (
    msg.includes('failed to fetch') ||
    msg.includes('networkerror') ||
    msg.includes('load failed') ||
    msg.includes('timeout') ||
    msg.includes('timed out')
  );
}

async function uploadSingleAttachmentWithRetry(att, index, totalCount) {
  if (att.uploadedRecord) return att.uploadedRecord;
  if (att._snapshotPromise) {
    await att._snapshotPromise;
  }

  let lastErr = null;
  for (let attempt = 1; attempt <= ATTACHMENT_UPLOAD_MAX_ATTEMPTS; attempt++) {
    const formData = new FormData();
    formData.append('file', att.file, att.name);

    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timerId = controller
      ? setTimeout(() => controller.abort(), ATTACHMENT_UPLOAD_TIMEOUT_MS)
      : null;

    let statusCode = null;
    try {
      const resp = await fetch('/api/upload', {
        method: 'POST',
        body: formData,
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
      });
      statusCode = resp.status;
      if (!resp.ok) {
        const errText = await resp.text().catch(() => '');
        const httpErr = new Error(`파일 업로드 실패 (HTTP ${resp.status}): ${errText}`);
        if (attempt < ATTACHMENT_UPLOAD_MAX_ATTEMPTS && isRetryableUploadError(httpErr, statusCode)) {
          lastErr = httpErr;
        } else {
          throw httpErr;
        }
      } else {
        const data = await resp.json();
        if (!data.ok || !Array.isArray(data.files) || !data.files.length) {
          throw new Error(data.error || '파일 업로드 처리 오류');
        }
        att.uploadedRecord = data.files[0];
        return att.uploadedRecord;
      }
    } catch (err) {
      const isAbort = err && err.name === 'AbortError';
      lastErr = isAbort
        ? new Error(`파일 업로드 시간 초과 (${Math.round(ATTACHMENT_UPLOAD_TIMEOUT_MS / 1000)}초)`)
        : err;
      if (attempt >= ATTACHMENT_UPLOAD_MAX_ATTEMPTS || !isRetryableUploadError(err, statusCode)) {
        if (typeof reportClientError === 'function') {
          reportClientError('ATTACHMENT_UPLOAD_FAILURE', lastErr, {
            fileName: att.name,
            fileSize: att.size,
            fileType: att.type,
            snapshotted: Boolean(att.snapshotted),
            fileIndex: index + 1,
            totalFiles: totalCount,
            attempts: attempt,
            statusCode: statusCode,
          });
        }
        throw lastErr;
      }
    } finally {
      if (timerId !== null) clearTimeout(timerId);
    }

    if (typeof showToast === 'function') {
      showToast(`첨부파일 재시도 중… (${attempt}/${ATTACHMENT_UPLOAD_MAX_ATTEMPTS - 1})`);
    }
    const backoffMs = ATTACHMENT_UPLOAD_RETRY_BASE_MS * Math.pow(2, attempt - 1);
    await new Promise((resolve) => setTimeout(resolve, backoffMs));
  }

  throw lastErr || new Error('파일 업로드 실패');
}

async function uploadPendingAttachments() {
  if (!pendingAttachments.length) return [];
  const uploaded = [];
  const total = pendingAttachments.length;
  for (let i = 0; i < total; i++) {
    const rec = await uploadSingleAttachmentWithRetry(pendingAttachments[i], i, total);
    uploaded.push(rec);
  }
  return uploaded;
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

let _lastChatInputSelection = null;

function captureChatInputSelection() {
  const input = document.getElementById('chat-input');
  if (!input) return null;
  if ('value' in input && input.tagName === 'TEXTAREA') {
    const val = input.value || '';
    const start = typeof input.selectionStart === 'number' ? input.selectionStart : val.length;
    const end = typeof input.selectionEnd === 'number' ? input.selectionEnd : start;
    const sel = { start: Math.min(start, end), end: Math.max(start, end), len: val.length };
    _lastChatInputSelection = sel;
    return sel;
  }
  if (typeof window === 'undefined' || typeof window.getSelection !== 'function' || typeof document.createRange !== 'function') {
    return null;
  }
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0) return null;
  const range = selection.getRangeAt(0);
  if (typeof input.contains === 'function' && !input.contains(range.commonAncestorContainer)) {
    return null;
  }
  try {
    const preRange = document.createRange();
    preRange.selectNodeContents(input);
    preRange.setEnd(range.startContainer, range.startOffset);
    const start = preRange.toString().length;
    const selectedLength = range.toString().length;
    const totalLen = (getRawChatInputTypedText(input) || '').length;
    const clampedStart = Math.max(0, Math.min(start, totalLen));
    const clampedEnd = Math.max(clampedStart, Math.min(start + selectedLength, totalLen));
    const sel = { start: clampedStart, end: clampedEnd, len: totalLen };
    _lastChatInputSelection = sel;
    return sel;
  } catch (_) {
    return null;
  }
}

function getChatInputSelectionOrLast(fallbackToEnd = true) {
  const input = document.getElementById('chat-input');
  const fullText = getRawChatInputTypedText(input);
  const fullLen = fullText.length;
  const live = captureChatInputSelection();
  if (live && document.activeElement === input) {
    return { start: live.start, end: live.end, text: fullText };
  }
  if (_lastChatInputSelection && _lastChatInputSelection.len === fullLen) {
    return {
      start: Math.max(0, Math.min(_lastChatInputSelection.start, fullLen)),
      end: Math.max(0, Math.min(_lastChatInputSelection.end, fullLen)),
      text: fullText,
    };
  }
  if (live) {
    return { start: live.start, end: live.end, text: fullText };
  }
  if (fallbackToEnd) {
    return { start: fullLen, end: fullLen, text: fullText };
  }
  return null;
}

function setChatInputCaretAt(input, offset) {
  if (!input || document.activeElement !== input) return;
  try {
    const text = ('value' in input && input.tagName === 'TEXTAREA')
      ? (input.value || '')
      : (input.textContent || '');
    const clamped = Math.max(0, Math.min(Number(offset) || 0, text.length));
    if ('value' in input && input.tagName === 'TEXTAREA') {
      input.setSelectionRange(clamped, clamped);
    } else if (typeof window !== 'undefined' && typeof window.getSelection === 'function' && typeof document.createRange === 'function') {
      const range = document.createRange();
      const firstChild = input.firstChild;
      if (firstChild && firstChild.nodeType === 3) {
        const nodeLen = (firstChild.nodeValue !== undefined ? firstChild.nodeValue : firstChild.textContent || '').length;
        range.setStart(firstChild, Math.min(clamped, nodeLen));
        range.collapse(true);
      } else {
        range.selectNodeContents(input);
        range.collapse(clamped <= 0);
      }
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
      }
    }
    _lastChatInputSelection = { start: clamped, end: clamped, len: text.length };
    input.scrollTop = input.scrollHeight;
  } catch (_) {}
}

function setChatInputTextAndCaret(text, caretOffset) {
  const input = document.getElementById('chat-input');
  if (!input) return;
  const nextText = text || '';
  if ('value' in input && input.tagName === 'TEXTAREA') {
    input.value = nextText;
  } else if (!nextText) {
    input.innerHTML = '';
  } else {
    input.textContent = nextText;
  }
  if (typeof caretOffset === 'number') {
    const clamped = Math.max(0, Math.min(caretOffset, nextText.length));
    _lastChatInputSelection = { start: clamped, end: clamped, len: nextText.length };
    setChatInputCaretAt(input, clamped);
  } else if (nextText) {
    moveChatInputCaretToEnd(input);
  } else {
    _lastChatInputSelection = { start: 0, end: 0, len: 0 };
  }
}

function insertChatInputTextAtCursor(insertText, options = {}) {
  const input = document.getElementById('chat-input');
  if (!input) return { text: '', caret: 0 };
  const rawInsert = String(insertText || '');
  const sel = options.selection || getChatInputSelectionOrLast(true);
  const fullText = sel.text;
  const start = Math.max(0, Math.min(sel.start, fullText.length));
  const end = Math.max(start, Math.min(sel.end, fullText.length));
  const before = fullText.slice(0, start);
  const after = fullText.slice(end);
  const isAtEndWithoutSelection = (start === end && end === fullText.length);
  let textToInsert = rawInsert;
  if (options.spaceWhenAppending && isAtEndWithoutSelection && before && !/\s$/.test(before) && rawInsert && !/^\s/.test(rawInsert)) {
    textToInsert = ` ${rawInsert}`;
  }
  const nextText = `${before}${textToInsert}${after}`;
  const nextCaret = before.length + textToInsert.length;
  setChatInputTextAndCaret(nextText, nextCaret);
  return { text: nextText, caret: nextCaret, before, after, inserted: textToInsert };
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('selectionchange', () => {
    const input = document.getElementById('chat-input');
    if (input && document.activeElement === input) {
      captureChatInputSelection();
    }
  });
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
  if (typeof updateTimePromptChipsVisibility === 'function') {
    updateTimePromptChipsVisibility();
  }
}

const DEFAULT_SLASH_COMMANDS = [
  { cmd: '/npay', name: 'npay', alias: '/네이버페이', desc: '네이버페이 복붙 내역 선파싱·집계 (토큰 절약)', source: '내장', category: 'builtin' },
  { cmd: '/네이버페이', name: '네이버페이', alias: '/npay', desc: '네이버페이 수입·지출 복붙 내역 선파싱·집계', source: '내장', category: 'builtin' },
];
let _slashCommands = DEFAULT_SLASH_COMMANDS.slice();
let _slashCommandsLoadedAt = 0;
let _slashCommandsPromise = null;
const SLASH_COMMANDS_TTL_MS = 60000;
let _slashMenuIndex = 0;
let _slashPointerState = { x: 0, y: 0, moved: false, active: false };
let _slashMenuEventsBound = false;

async function fetchSlashCommands(force = false) {
  const now = Date.now();
  if (!force && _slashCommandsLoadedAt && (now - _slashCommandsLoadedAt) < SLASH_COMMANDS_TTL_MS) {
    return _slashCommands;
  }
  if (_slashCommandsPromise) return _slashCommandsPromise;
  const url = force ? '/api/skills?refresh=1' : '/api/skills';
  _slashCommandsPromise = fetch(url, { credentials: 'same-origin' })
    .then(resp => (resp.ok ? resp.json() : null))
    .then(data => {
      if (data && data.ok && Array.isArray(data.skills) && data.skills.length > 0) {
        _slashCommands = data.skills;
        _slashCommandsLoadedAt = Date.now();
      }
      return _slashCommands;
    })
    .catch(() => _slashCommands)
    .finally(() => {
      _slashCommandsPromise = null;
    });
  return _slashCommandsPromise;
}

function getMatchingSlashCommands(typed) {
  const s = (typed || '').trimStart();
  if (!s.startsWith('/') || /\s/.test(s)) return [];
  const q = s.toLowerCase();
  if (q === '/') return _slashCommands.slice();
  const qPlain = q.slice(1);
  const prefixMatches = [];
  const subMatches = [];
  for (const item of _slashCommands) {
    const cmd = (item.cmd || '').toLowerCase();
    const alias = (item.alias || '').toLowerCase();
    const name = (item.name || '').toLowerCase();
    const desc = (item.desc || '').toLowerCase();
    if (cmd.startsWith(q) || (alias && alias.startsWith(q)) || (name && name.startsWith(qPlain))) {
      prefixMatches.push(item);
    } else if (cmd.includes(qPlain) || (alias && alias.includes(qPlain)) || desc.includes(qPlain)) {
      subMatches.push(item);
    }
  }
  return prefixMatches.concat(subMatches);
}

function hideSlashCommandMenu() {
  const menu = document.getElementById('slash-command-menu');
  if (menu) {
    menu.style.display = 'none';
    menu.innerHTML = '';
  }
  _slashMenuIndex = 0;
}

function _moveChatInputCursorToEnd(input) {
  try {
    if (input.tagName === 'TEXTAREA') {
      const end = input.value.length;
      input.setSelectionRange(end, end);
      return;
    }
    const sel = window.getSelection();
    if (sel) {
      const range = document.createRange();
      range.selectNodeContents(input);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    }
  } catch (_) {}
}

function selectSlashCommand(cmd) {
  const input = document.getElementById('chat-input');
  if (!input || !cmd) return;
  const raw = getRawChatInputTypedText(input);
  const trimmedStart = raw.trimStart();
  let nextText = `${cmd} `;
  if (trimmedStart.startsWith('/')) {
    const afterCmd = trimmedStart.replace(/^\/\S*\s*/, '');
    nextText = afterCmd ? `${cmd} ${afterCmd}` : `${cmd} `;
  } else if (raw.trim()) {
    nextText = `${cmd} ${trimmedStart}`;
  }
  setChatInputText(nextText);
  hideSlashCommandMenu();
  updateSendButtonState();
  if (typeof focusChatInput === 'function') focusChatInput();
  _moveChatInputCursorToEnd(input);
}

function _bindSlashCommandMenuEvents(menu) {
  if (!menu || _slashMenuEventsBound || typeof menu.addEventListener !== 'function') return;
  _slashMenuEventsBound = true;
  menu.addEventListener('pointerdown', (e) => {
    _slashPointerState = { x: e.clientX || 0, y: e.clientY || 0, moved: false, active: true };
  }, { passive: true });
  menu.addEventListener('pointermove', (e) => {
    if (!_slashPointerState.active || _slashPointerState.moved) return;
    if (Math.hypot((e.clientX || 0) - _slashPointerState.x, (e.clientY || 0) - _slashPointerState.y) > 8) {
      _slashPointerState.moved = true;
    }
  }, { passive: true });
  menu.addEventListener('pointercancel', () => {
    _slashPointerState.moved = true;
    _slashPointerState.active = false;
  }, { passive: true });
  menu.addEventListener('scroll', () => {
    _slashPointerState.moved = true;
  }, { passive: true });
  menu.addEventListener('mousedown', (e) => {
    if (e.button === 0) e.preventDefault();
  });
  menu.addEventListener('click', (e) => {
    const item = e.target && e.target.closest ? e.target.closest('.slash-command-item') : null;
    const wasMoved = _slashPointerState.moved;
    _slashPointerState = { x: 0, y: 0, moved: false, active: false };
    if (!item || wasMoved) return;
    selectSlashCommand(item.dataset.cmd);
  });
}

function _renderSlashCommandMenu(matches, scrollActive = false) {
  const menu = document.getElementById('slash-command-menu');
  if (!menu) return;
  _bindSlashCommandMenuEvents(menu);
  if (_slashMenuIndex >= matches.length) _slashMenuIndex = 0;
  menu.innerHTML = matches.map((item, idx) => {
    const isActive = idx === _slashMenuIndex;
    const isBuiltin = item.category === 'builtin';
    const srcLabel = item.source ? `<span class="slash-command-source${isBuiltin ? ' is-builtin' : ''}">${escapeHtml(item.source)}</span>` : '';
    const aliasLabel = item.alias ? `<span class="slash-command-alias">${escapeHtml(item.alias)}</span>` : '';
    return `
    <div class="slash-command-item${isActive ? ' active' : ''}" role="option" aria-selected="${isActive}" data-cmd="${escapeHtml(item.cmd)}">
      <div class="slash-command-left">
        <span class="slash-command-name">${escapeHtml(item.cmd)}</span>
        ${aliasLabel}
        ${srcLabel}
      </div>
      <span class="slash-command-desc">${escapeHtml(item.desc || '')}</span>
    </div>`;
  }).join('');
  menu.style.display = 'flex';
  if (scrollActive) {
    const activeEl = menu.querySelector('.slash-command-item.active');
    if (activeEl && typeof activeEl.scrollIntoView === 'function') {
      activeEl.scrollIntoView({ block: 'nearest' });
    }
  }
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
  _renderSlashCommandMenu(matches);
  if (!_slashCommandsLoadedAt || (Date.now() - _slashCommandsLoadedAt) >= SLASH_COMMANDS_TTL_MS) {
    fetchSlashCommands().then(() => {
      const stillMatches = getMatchingSlashCommands(getRawChatInputTypedText(input));
      if (stillMatches.length && (menu.style.display !== 'none' || getRawChatInputTypedText(input).trimStart().startsWith('/'))) {
        _renderSlashCommandMenu(stillMatches);
      }
    });
  }
}

if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('pointerdown', (e) => {
    const menu = document.getElementById('slash-command-menu');
    if (!menu || menu.style.display === 'none' || menu.style.display === '') return;
    if (menu.contains(e.target)) return;
    if (e.target.closest && e.target.closest('#chat-input')) return;
    hideSlashCommandMenu();
  });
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
    if (window._composerUploadInFlight) {
      showToast('첨부파일 업로드가 진행 중입니다…');
      return;
    }
    window._composerUploadInFlight = true;
    try {
      showToast('사진/파일 업로드 중…');
      uploadedFiles = await uploadPendingAttachments();
    } catch (uploadErr) {
      console.error('[Upload Error]', uploadErr);
      showToast('첨부파일 업로드 실패: ' + (uploadErr.message || String(uploadErr)));
      return;
    } finally {
      window._composerUploadInFlight = false;
    }
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      showToast('연결이 끊어져 전송하지 못했습니다. 재연결 후 다시 시도해 주세요.');
      connectWs();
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
  const replyPreview = (isExplicitReply && replyCtx.previewText)
    ? String(replyCtx.previewText).trim()
    : (replyThreadTitle || '');
  const replyMeta = (isExplicitReply && (targetGroupId || replyChildRoomId || replyThreadTitle || replyPreview))
    ? {
      ...(targetGroupId ? { groupId: targetGroupId } : {}),
      ...(replyChildRoomId ? { childRoomId: replyChildRoomId } : {}),
      ...(replyThreadTitle ? { threadTitle: replyThreadTitle } : {}),
      ...(replyPreview ? { preview: replyPreview } : {}),
    }
    : undefined;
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
      replyMeta: replyMeta,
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
      replyToPreview: replyPreview || undefined,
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
        _renderSlashCommandMenu(matches, true);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        _slashMenuIndex = (_slashMenuIndex - 1 + matches.length) % matches.length;
        _renderSlashCommandMenu(matches, true);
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
