// ─── 대화방 길게 누르기 다중 선택 & 일괄 관리 ───
function syncRoomSelectionDom() {
  const sidebarEl = document.getElementById('room-sidebar');
  if (!sidebarEl) return false;
  const items = sidebarEl.querySelectorAll('.room-item[data-room-id], .sb-tree-item[data-room-id]');
  if (items.length === 0) return false;
  items.forEach(el => {
    const rid = el.getAttribute('data-room-id');
    el.classList.toggle('selected', Boolean(rid && selectedRoomIds.has(rid)));
  });
  return true;
}

function enterRoomSelectionMode(initialRoomId = null) {
  closeSwipedRoom();
  isRoomSelectionMode = true;
  if (initialRoomId) {
    selectedRoomIds.add(String(initialRoomId));
  }
  triggerHaptic(25);
  document.getElementById('room-sidebar')?.classList.add('select-mode');
  const btn = document.getElementById('btn-room-select-mode');
  if (btn) {
    btn.classList.add('active');
    btn.innerText = '취소';
  }
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function exitRoomSelectionMode() {
  isRoomSelectionMode = false;
  selectedRoomIds.clear();
  document.getElementById('room-sidebar')?.classList.remove('select-mode');
  const btn = document.getElementById('btn-room-select-mode');
  if (btn) {
    btn.classList.remove('active');
    btn.innerText = '선택';
  }
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function toggleRoomSelectionMode() {
  if (isRoomSelectionMode) exitRoomSelectionMode();
  else enterRoomSelectionMode();
}

function toggleRoomSelection(roomId, event) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const id = String(roomId || '').trim();
  if (!id) return;
  if (!isRoomSelectionMode) {
    enterRoomSelectionMode(id);
    return;
  }
  if (selectedRoomIds.has(id)) selectedRoomIds.delete(id);
  else selectedRoomIds.add(id);
  triggerHaptic(12);
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function extractLocalMatchSnippet(text, query, radius = 32) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  const idx = clean.toLowerCase().indexOf(query.toLowerCase());
  if (idx < 0) return clean.slice(0, 80);
  const start = Math.max(0, idx - radius);
  const end = Math.min(clean.length, idx + query.length + radius);
  let snippet = clean.slice(start, end);
  if (start > 0) snippet = '…' + snippet;
  if (end < clean.length) snippet = snippet + '…';
  return snippet;
}

function getFilteredUniqueRooms() {
  sortChatRooms();
  const seenIds = new Set();
  const uniqueRooms = [];
  const q = (roomSearchQuery || '').trim().toLowerCase();
  for (const r of chatRooms) {
    if (!r) continue;
    const rid = String(r.id || '').trim();
    if (rid === CORE_ROOM_ID || ORCHESTRATOR_ROOM_IDS.includes(rid)) continue;
    let sid = String(r.sessionId || '').trim();
    if (sid && ORCHESTRATOR_ROOM_IDS.includes(sid)) continue;
    if (sid === rid) sid = '';

    if ((rid && seenIds.has(rid)) || (sid && seenIds.has(sid))) continue;
    if (rid) seenIds.add(rid);
    if (sid) seenIds.add(sid);

    r._searchSnippet = '';
    if (q) {
      const titleMatch = (r.title || '').toLowerCase().includes(q);
      const previewMatch = (r.preview || '').toLowerCase().includes(q);
      const matchedLocalMsg = Array.isArray(r.messages)
        ? r.messages.find(m => (m.text || '').toLowerCase().includes(q))
        : null;
      const serverMatch = roomServerSearchResults
        ? (roomServerSearchResults.get(rid) || (sid ? roomServerSearchResults.get(sid) : null))
        : null;
      if (!titleMatch && !previewMatch && !matchedLocalMsg && !serverMatch) continue;
      if (serverMatch && serverMatch.matchSnippet) {
        r._searchSnippet = serverMatch.matchSnippet;
      } else if (matchedLocalMsg) {
        r._searchSnippet = extractLocalMatchSnippet(matchedLocalMsg.text, q);
      } else if (previewMatch && !titleMatch) {
        r._searchSnippet = extractLocalMatchSnippet(r.preview, q);
      }
    }
    uniqueRooms.push(r);
  }

  // 초기 목록(최근 50개)에 없던 과거 대화방도 서버 본문 검색 결과에 있으면 포함
  if (q && roomServerSearchResults) {
    for (const sRoom of roomServerSearchResults.values()) {
      if (!sRoom) continue;
      const rid = String(sRoom.id || sRoom.roomId || '').trim();
      if (!rid || rid === CORE_ROOM_ID || ORCHESTRATOR_ROOM_IDS.includes(rid)) continue;
      let sid = String(sRoom.sessionId || '').trim();
      if (sid && ORCHESTRATOR_ROOM_IDS.includes(sid)) continue;
      if (sid === rid) sid = '';
      if (seenIds.has(rid) || (sid && seenIds.has(sid))) continue;
      seenIds.add(rid);
      if (sid) seenIds.add(sid);
      uniqueRooms.push({
        id: rid,
        roomId: rid,
        title: sRoom.title || '새 대화',
        preview: sRoom.preview || '',
        sessionId: sid,
        createdAt: sRoom.createdAt,
        updatedAt: sRoom.updatedAt,
        lastMessageAt: sRoom.lastMessageAt || null,
        lastChannel: sRoom.lastChannel || 'web',
        isArchived: Boolean(sRoom.isArchived),
        isOrchestratorChild: Boolean(sRoom.isOrchestratorChild),
        parentAgentId: sRoom.parentAgentId || null,
        model: sRoom.model || null,
        effort: sRoom.effort || null,
        workdir: sRoom.workdir || null,
        messageCount: sRoom.messageCount || 0,
        messages: [],
        _searchSnippet: sRoom.matchSnippet || '',
      });
    }
  }
  return uniqueRooms;
}

function toggleSelectAllRooms() {
  const visible = getFilteredUniqueRooms();
  if (visible.length === 0) return;
  const allSelected = visible.every(r => selectedRoomIds.has(String(r.id)));
  if (allSelected) {
    visible.forEach(r => selectedRoomIds.delete(String(r.id)));
  } else {
    visible.forEach(r => selectedRoomIds.add(String(r.id)));
  }
  triggerHaptic(15);
  updateRoomSelectionUi();
  if (!syncRoomSelectionDom()) renderRoomList();
}

function updateRoomSelectionUi() {
  const count = selectedRoomIds.size;
  const countEl = document.getElementById('room-selected-count');
  if (countEl) countEl.innerText = `${count}개 선택됨`;

  const visible = getFilteredUniqueRooms();
  const selectAllBtn = document.getElementById('btn-select-all-rooms');
  if (selectAllBtn) {
    const allSelected = visible.length > 0 && visible.every(r => selectedRoomIds.has(String(r.id)));
    selectAllBtn.innerText = allSelected ? '선택 해제' : '전체 선택';
  }

  const pinBtn = document.getElementById('btn-bulk-pin');
  const renameBtn = document.getElementById('btn-bulk-rename');
  const deleteBtn = document.getElementById('btn-bulk-delete');
  const deleteLabel = document.getElementById('btn-bulk-delete-label');

  if (pinBtn) {
    pinBtn.disabled = count === 0;
    const selectedTargets = count > 0 ? chatRooms.filter(r => r && selectedRoomIds.has(String(r.id))) : [];
    const allPinned = selectedTargets.length > 0 && selectedTargets.every(r => Boolean(r.pinned));
    pinBtn.classList.toggle('is-unpin', allPinned);
    pinBtn.title = allPinned ? '선택한 대화 상단 고정 해제' : '선택한 대화 상단 고정';
    pinBtn.innerHTML = allPinned
      ? `${UNPIN_ICON_SVG}<span>고정 해제</span>`
      : `${PIN_ICON_SVG}<span>고정</span>`;
  }
  if (renameBtn) renameBtn.disabled = count !== 1;
  if (deleteBtn) deleteBtn.disabled = count === 0;
  if (deleteLabel) deleteLabel.innerText = count > 0 ? `삭제 (${count})` : '삭제';
}

function deleteSelectedRooms() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length === 0) return;
  const desc = ids.length === 1
    ? '선택한 1개의 대화를 삭제하시겠습니까?'
    : `선택한 ${ids.length}개의 대화를 한 번에 삭제하시겠습니까? 삭제된 대화는 복구할 수 없습니다.`;
  openConfirmModal(
    `${ids.length}개 대화 일괄 삭제`,
    desc,
    `${ids.length}개 삭제`,
    () => executeBatchDeleteRooms(ids)
  );
}

const PINNED_ROOMS_STORAGE_KEY = 'oshyun_pinned_room_ids_v1';
const PIN_ICON_SVG = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><line x1="12" y1="17" x2="12" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/></svg>';
const UNPIN_ICON_SVG = '<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><line x1="2" y1="2" x2="22" y2="22"/><line x1="12" y1="17" x2="12" y2="22"/><path d="M9 9v1.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V17h12"/><path d="M15 9.34V6h1a2 2 0 0 0 0-4H7.89"/></svg>';

function loadPinnedRoomIds() {
  try {
    const raw = localStorage.getItem(PINNED_ROOMS_STORAGE_KEY);
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? new Set(arr.map(x => String(x))) : new Set();
  } catch (_) {
    return new Set();
  }
}

function savePinnedRoomIds(idSet) {
  try {
    localStorage.setItem(PINNED_ROOMS_STORAGE_KEY, JSON.stringify(Array.from(idSet || [])));
  } catch (_) {}
}

function _applyPinStateToRooms(targets, shouldPin) {
  if (!Array.isArray(targets) || targets.length === 0) return;
  const pinnedSet = loadPinnedRoomIds();
  targets.forEach(r => {
    r.pinned = Boolean(shouldPin);
    const rid = String(r.id);
    if (shouldPin) pinnedSet.add(rid);
    else pinnedSet.delete(rid);
  });
  savePinnedRoomIds(pinnedSet);
  if (typeof saveChatRoomsToStorage === 'function') saveChatRoomsToStorage();
}

function togglePinRoom(event, roomId) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const rid = String(roomId || '').trim();
  if (!rid) return;
  const target = chatRooms.find(r => r && String(r.id) === rid);
  if (!target) return;
  const shouldPin = !Boolean(target.pinned);
  _applyPinStateToRooms([target], shouldPin);
  if (typeof renderRoomList === 'function') renderRoomList();
  if (typeof showToast === 'function') {
    showToast(shouldPin ? '대화를 상단에 고정했습니다.' : '상단 고정을 해제했습니다.');
  }
}

function togglePinContainer(event, containerId) {
  if (event && typeof event.stopPropagation === 'function') event.stopPropagation();
  const cid = String(containerId || '').trim();
  if (!cid) return;
  const targets = chatRooms.filter(r => r && String(r.containerId || '').trim() === cid);
  if (targets.length === 0) return;
  const shouldPin = targets.some(r => !r.pinned);
  _applyPinStateToRooms(targets, shouldPin);
  if (typeof renderRoomList === 'function') renderRoomList();
  if (typeof showToast === 'function') {
    showToast(shouldPin ? `컨테이너(${targets.length}건)를 상단에 고정했습니다.` : '컨테이너 상단 고정을 해제했습니다.');
  }
}

function togglePinSelectedRooms() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length === 0) return;
  const targets = chatRooms.filter(r => r && selectedRoomIds.has(String(r.id)));
  if (targets.length === 0) return;
  const shouldPin = targets.some(r => !r.pinned);
  _applyPinStateToRooms(targets, shouldPin);
  exitRoomSelectionMode();
  showToast(shouldPin ? `${targets.length}개 대화를 상단에 고정했습니다.` : '상단 고정을 해제했습니다.');
}

function openRenameSelectedRoomModal() {
  const ids = Array.from(selectedRoomIds);
  if (ids.length !== 1) return;
  openRenameRoomModal(ids[0]);
}

function openRenameRoomModal(roomId) {
  const room = getRoomById(roomId || currentRoomId);
  if (!room) return;
  renamingRoomId = room.id;
  const modal = document.getElementById('modal-rename-room');
  const input = document.getElementById('input-rename-room');
  if (input) input.value = room.title || '';
  if (modal) modal.style.display = 'flex';
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('modal-rename-room', {
      close: (opts) => closeRenameRoomModal({ ...(opts || {}), fromManager: true }),
    });
  }
  setTimeout(() => {
    if (input) {
      try { input.focus({ preventScroll: true }); } catch (_) { input.focus(); }
      input.select();
    }
  }, 40);
}

function closeRenameRoomModal(options = {}) {
  const modal = document.getElementById('modal-rename-room');
  if (modal) modal.style.display = 'none';
  renamingRoomId = null;
  if (!(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('modal-rename-room', options);
  }
}

async function submitRenameRoom() {
  const input = document.getElementById('input-rename-room');
  const newTitle = (input ? input.value : '').trim();
  if (!newTitle) {
    showToast('대화 제목을 입력해 주세요.');
    return;
  }
  const room = getRoomById(renamingRoomId || currentRoomId);
  if (!room) {
    closeRenameRoomModal();
    return;
  }
  room.title = newTitle;
  room.updatedAt = Date.now();
  saveChatRoomsToStorage();
  closeRenameRoomModal();
  if (isRoomSelectionMode) exitRoomSelectionMode();
  else renderRoomList();
  updateTopbarTitle();
  if (typeof updatePwaManifestForRoom === 'function') {
    updatePwaManifestForRoom(room.id);
  }

  fetch('/api/chat/room/rename', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      roomId: room.id,
      sessionId: room.sessionId || null,
      title: newTitle
    })
  }).catch(() => {});
  showToast('대화 이름이 변경되었습니다.');
}

function onTopbarTitleClick() {
  if (currentView !== 'chat' || currentRoomId === CORE_ROOM_ID) return;
  openRenameRoomModal(currentRoomId);
}

function onRoomSearchInput() {
  const input = document.getElementById('room-search-input');
  roomSearchQuery = input ? input.value : '';
  const trimmed = roomSearchQuery.trim();
  const clearBtn = document.getElementById('btn-clear-room-search');
  if (clearBtn) clearBtn.classList.toggle('show', Boolean(trimmed));

  if (roomSearchDebounceTimer) {
    clearTimeout(roomSearchDebounceTimer);
    roomSearchDebounceTimer = null;
  }
  roomSearchSeq += 1;
  const mySeq = roomSearchSeq;

  if (!trimmed) {
    roomServerSearchResults = null;
    renderRoomList();
    if (isRoomSelectionMode) updateRoomSelectionUi();
    return;
  }

  // 1차: 로컬 캐시 기준 즉시 필터링
  renderRoomList();
  if (isRoomSelectionMode) updateRoomSelectionUi();

  // 2차: 서버 SQLite 전체 메시지 본문 검색 (디바운스)
  roomSearchDebounceTimer = setTimeout(async () => {
    try {
      const res = await fetch('/api/chat/rooms/search?q=' + encodeURIComponent(trimmed));
      const data = await res.json();
      if (mySeq !== roomSearchSeq || roomSearchQuery.trim() !== trimmed) return;
      if (data && data.ok && Array.isArray(data.rooms)) {
        const map = new Map();
        for (const r of data.rooms) {
          if (!r) continue;
          const rid = String(r.id || r.roomId || '').trim();
          const sid = String(r.sessionId || '').trim();
          if (rid) map.set(rid, r);
          if (sid && sid !== rid) map.set(sid, r);
        }
        roomServerSearchResults = map;
        renderRoomList();
        if (isRoomSelectionMode) updateRoomSelectionUi();
      }
    } catch (_) {}
  }, 180);
}

function clearRoomSearch() {
  const input = document.getElementById('room-search-input');
  if (input) input.value = '';
  roomSearchQuery = '';
  roomServerSearchResults = null;
  roomSearchSeq += 1;
  if (roomSearchDebounceTimer) {
    clearTimeout(roomSearchDebounceTimer);
    roomSearchDebounceTimer = null;
  }
  document.getElementById('btn-clear-room-search')?.classList.remove('show');
  renderRoomList();
  if (isRoomSelectionMode) updateRoomSelectionUi();
}

function openModal(modalId) {
  if (!modalId) return;
  if (typeof closeFloatingPopoversAndMenus === 'function') closeFloatingPopoversAndMenus({ skipHistoryBack: true });
  const modal = typeof modalId === 'string' ? document.getElementById(modalId) : modalId;
  const resolvedId = typeof modalId === 'string' ? modalId : (modal && modal.id);
  if (modal) modal.style.display = 'flex';
  if (resolvedId && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open(resolvedId, {
      close: (opts) => closeModal(resolvedId, { ...(opts || {}), fromManager: true }),
    });
  }
}

function closeModal(modalId, options = {}) {
  if (!modalId) return;
  const modal = typeof modalId === 'string' ? document.getElementById(modalId) : modalId;
  const resolvedId = typeof modalId === 'string' ? modalId : (modal && modal.id);
  if (modal) modal.style.display = 'none';
  if (resolvedId && !(options && options.fromManager) && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close(resolvedId, options);
  }
}

function onModalBackdropClick(event, modalId) {
  if (event.target && event.target.id === modalId) {
    if (modalId === 'modal-confirm') { closeConfirmModal(); return; }
    if (modalId === 'modal-rename-room') { closeRenameRoomModal(); return; }
    if (modalId === 'modal-room-shortcut' && typeof closeRoomShortcutModal === 'function') { closeRoomShortcutModal(); return; }
    if (modalId === 'modal-agent-config' && typeof closeAgentConfigModal === 'function') { closeAgentConfigModal(); return; }
    if (modalId === 'modal-prompts-center' && typeof closePromptsCenterModal === 'function') { closePromptsCenterModal(); return; }
    closeModal(modalId);
  }
}

