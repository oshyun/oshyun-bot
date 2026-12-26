// ─── 토스트 알림 & 클립보드 복사 유틸리티 (rooms-sync.js에서 분리) ───

if (typeof window !== 'undefined' && typeof window.openRoom !== 'function') {
  window.openRoom = function(roomId, options) {
    if (typeof selectRoom === 'function') {
      return selectRoom(roomId, options);
    }
  };
}

function hideToast() {
  const toast = document.getElementById('toast');
  if (!toast) return;
  toast.classList.remove('show');
  toast.classList.remove('clickable');
  if (toastTimer) {
    clearTimeout(toastTimer);
    toastTimer = null;
  }
}

function findRoomIdByTaskId(taskId) {
  if (!taskId) return null;
  const cleanId = String(taskId).trim();
  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const task = latestMasterTasks.find(t => t && (t.id === cleanId || t.taskId === cleanId));
    if (task && task.roomId) return task.roomId;
  }
  if (typeof chatRooms !== 'undefined' && Array.isArray(chatRooms)) {
    const room = chatRooms.find(r => r && (r.id === cleanId || r.taskId === cleanId));
    if (room && room.id) return room.id;
  }
  return null;
}

function showToast(msg, options = {}) {
  const toast = document.getElementById('toast');
  if (!toast) return;

  const opts = (typeof options === 'string') ? { type: options } : (options || {});
  let targetRoomId = opts.roomId || null;
  if (!targetRoomId && opts.taskId) {
    targetRoomId = findRoomIdByTaskId(opts.taskId);
  }

  const textMsg = String(msg || '').trim();
  if (!textMsg) return;

  // 상태 타입 파악 (success, error, warning, info)
  let statusType = opts.type || (opts.isError ? 'error' : null);
  if (!statusType) {
    const lower = textMsg.toLowerCase();
    if (lower.includes('실패') || lower.includes('오류') || lower.includes('에러') || lower.includes('error') || lower.includes('failed')) {
      statusType = 'error';
    } else if (lower.includes('경고') || lower.includes('주의') || lower.includes('warning')) {
      statusType = 'warning';
    } else if (lower.includes('완료') || lower.includes('성공') || lower.includes('저장') || lower.includes('복원') || lower.includes('연동 완료') || lower.includes('시작되었습니다')) {
      statusType = 'success';
    } else {
      statusType = 'info';
    }
  }

  toast.innerHTML = '';
  toast.className = ''; // 기존 상태 클래스 초기화
  toast.classList.add(`toast-${statusType}`);

  // 1. 상태별 SVG 아이콘 뱃지 박스
  const iconBox = document.createElement('div');
  iconBox.className = 'toast-icon-box';
  iconBox.setAttribute('aria-hidden', 'true');

  let iconSvg = '';
  if (statusType === 'error') {
    // Alert Circle
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="10" cy="10" r="8"></circle>
      <line x1="10" y1="6" x2="10" y2="10"></line>
      <line x1="10" y1="14" x2="10.01" y2="14"></line>
    </svg>`;
  } else if (statusType === 'warning') {
    // Triangle Alert
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M10.29 2.86L18.7 16.71c.36.6.01 1.29-.68 1.29H1.98c-.69 0-1.04-.69-.68-1.29L9.71 2.86a.79.79 0 0 1 1.38 0z"></path>
      <line x1="10" y1="8" x2="10" y2="12"></line>
      <line x1="10" y1="15" x2="10.01" y2="15"></line>
    </svg>`;
  } else if (statusType === 'success') {
    // Check
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
      <polyline points="16 6 8.5 13.5 4 9"></polyline>
    </svg>`;
  } else {
    // Info / General
    iconSvg = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="10" cy="10" r="8"></circle>
      <line x1="10" y1="14" x2="10" y2="10"></line>
      <line x1="10" y1="7" x2="10.01" y2="7"></line>
    </svg>`;
  }
  iconBox.innerHTML = iconSvg;
  toast.appendChild(iconBox);

  // 2. 텍스트 컨텐트 영역
  const contentEl = document.createElement('div');
  contentEl.className = 'toast-content';

  const msgEl = document.createElement('span');
  msgEl.className = 'toast-message';
  msgEl.textContent = textMsg;
  contentEl.appendChild(msgEl);
  toast.appendChild(contentEl);

  // 3. 액션 그룹 (이동 뱃지 + 닫기 버튼)
  const actionsEl = document.createElement('div');
  actionsEl.className = 'toast-actions';

  const hasTargetRoom = Boolean(targetRoomId);
  if (hasTargetRoom) {
    const actionBadge = document.createElement('span');
    actionBadge.className = 'toast-action-badge';
    actionBadge.innerHTML = `<span>이동</span><svg class="toast-action-arrow" viewBox="0 0 16 16" fill="none" stroke="currentColor" style="width: 11px; height: 11px;"><path d="M6 12L10 8L6 4" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    actionsEl.appendChild(actionBadge);
    toast.classList.add('clickable');
    toast.title = '클릭하여 해당 대화방으로 이동';
  } else {
    toast.classList.remove('clickable');
    toast.removeAttribute('title');
  }

  // 닫기(X) 버튼 추가 — 방 이동 없이 토스트만 닫히도록 이벤트 버블링 분리(stopPropagation)
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'toast-close-btn';
  closeBtn.setAttribute('aria-label', '닫기');
  closeBtn.innerHTML = `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4l8 8M12 4l-8 8"></path></svg>`;
  closeBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    hideToast();
  });
  actionsEl.appendChild(closeBtn);

  toast.appendChild(actionsEl);

  // 토스트 본체 클릭 이벤트 — 하위 방이면 우측 스레드 미리보기 우선, 일반 방이면 화면 전환
  toast.onclick = (e) => {
    if (hasTargetRoom) {
      const targetRoom = typeof getRoomById === 'function' ? getRoomById(targetRoomId) : null;
      if (targetRoom && targetRoom.parentAgentId && typeof openThreadPanel === 'function') {
        openThreadPanel(null, targetRoomId, targetRoom.title || '하위 작업');
      } else if (typeof selectRoom === 'function') {
        selectRoom(targetRoomId);
      } else if (typeof openRoom === 'function') {
        openRoom(targetRoomId);
      }
      hideToast();
    } else if (typeof opts.onClick === 'function') {
      opts.onClick(e);
      hideToast();
    }
  };

  toast.classList.add('show');

  const duration = typeof opts.duration === 'number' ? opts.duration : (hasTargetRoom ? 4500 : 2800);
  if (toastTimer) clearTimeout(toastTimer);

  let remainingMs = duration;
  let timerStart = Date.now();

  const startTimer = (ms) => {
    toastTimer = setTimeout(() => {
      hideToast();
    }, ms);
    timerStart = Date.now();
    remainingMs = ms;
  };

  startTimer(duration);

  // 마우스 호버 시 사라지지 않도록 일시정지, 마우스 나갈 때 재개
  toast.onmouseenter = () => {
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
      remainingMs -= (Date.now() - timerStart);
      if (remainingMs < 1000) remainingMs = 1000;
    }
  };

  toast.onmouseleave = () => {
    if (toast.classList.contains('show')) {
      startTimer(remainingMs);
    }
  };
}

function copyToClipboard(text, label, raw = false) {
  if (!text || text === '조회 중...') return;
  const cleanText = raw
    ? String(text).trim()
    : String(text).replace(/\s*\(.*?\)\s*/g, '').trim();
  if (!cleanText) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cleanText).then(() => {
      showToast((label ? label + ' ' : '') + '복사됨');
    }).catch(() => fallbackCopyText(cleanText, label));
  } else {
    fallbackCopyText(cleanText, label);
  }
}

function copyFileLinkPath(btn) {
  const path = btn && btn.getAttribute('data-path');
  if (path) copyToClipboard(path, '파일 경로가', true);
}

function fallbackCopyText(text, label) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand('copy');
    showToast((label ? label + ' ' : '') + '복사됨');
  } catch (_) {
    showToast('복사에 실패했습니다.');
  }
  document.body.removeChild(ta);
}
