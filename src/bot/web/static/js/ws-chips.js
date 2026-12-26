// ─── 인라인 채팅방 링크 칩 탐색·상태 해석·DOM 동기화 (ws.js에서 분리) ───

function navigateToChatRoom(roomIdOrTitle, preferThreadPanel = true) {
  const query = String(roomIdOrTitle || '').trim();
  if (!query) return;

  const room = findChatRoom(query);
  const targetId = (room && room.id) || (/^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null);
  const targetTitle = (room && room.title) || query;
  const isChild = isSubtaskOrChildRoom(room, targetId || query);

  // 하위 작업/서브세션 룸인 경우 화면 이동 대신 우측 스레드 패널에서 열람하도록 기본 동작 통일
  if (preferThreadPanel && isChild && typeof openThreadPanel === 'function') {
    openThreadPanel(null, targetId, targetTitle);
    return;
  }

  if (room && room.id) {
    selectRoom(room.id);
    showToast(`'${room.title || query}' 채팅방으로 이동했습니다.`);
    return;
  }

  // 만약 query 자체가 room-xxx 형식인 경우
  if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
    if (preferThreadPanel && typeof openThreadPanel === 'function') {
      openThreadPanel(null, query, targetTitle);
      return;
    }
    selectRoom(query);
    showToast(`대화방(${query})으로 이동했습니다.`);
    return;
  }

  // 만약 아직 chatRooms 에 동기화되지 않은 신규 세션일 수 있으므로 서버 동기화 후 재시도
  if (typeof syncRoomsWithServer === 'function') {
    syncRoomsWithServer().then(() => {
      const reRoom = findChatRoom(query);
      const reTargetId = (reRoom && reRoom.id) || (/^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null);
      const reTargetTitle = (reRoom && reRoom.title) || query;
      const reIsChild = isSubtaskOrChildRoom(reRoom, reTargetId || query);

      if (preferThreadPanel && reIsChild && typeof openThreadPanel === 'function') {
        openThreadPanel(null, reTargetId, reTargetTitle);
        return;
      }
      if (reRoom && reRoom.id) {
        selectRoom(reRoom.id);
        showToast(`'${reRoom.title || query}' 채팅방으로 이동했습니다.`);
      } else if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
        selectRoom(query);
        showToast(`대화방(${query})으로 이동했습니다.`);
      } else {
        showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
      }
    }).catch(() => {
      if (preferThreadPanel && isSubtaskOrChildRoom(null, query) && typeof openThreadPanel === 'function') {
        openThreadPanel(null, /^room-[a-zA-Z0-9_\-]+$/.test(query) ? query : null, query);
        return;
      }
      if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
        selectRoom(query);
      } else {
        showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
      }
    });
  } else if (/^room-[a-zA-Z0-9_\-]+$/.test(query)) {
    selectRoom(query);
  } else {
    showToast(`'${query}' 대화방을 찾을 수 없습니다.`);
  }
}

function resolveChatRoomStatus(room, roomIdOrDisplay = '') {
  let roomId = room ? (room.id || '') : '';
  if (!roomId && typeof roomIdOrDisplay === 'string') {
    if (roomIdOrDisplay.startsWith('room-')) {
      roomId = roomIdOrDisplay;
    } else if (typeof findChatRoom === 'function') {
      const found = findChatRoom(roomIdOrDisplay);
      if (found && found.id) roomId = found.id;
    }
  }

  // 0. Fail-safe: 현재 대화방 타임라인 내에 해당 하위 작업의 바이패스 보고 메시지가 이미 도착해 있는지 확인
  // 바이패스 완료/오류 메시지가 존재한다는 것은 해당 하위 작업이 이미 끝났음을 나타내는 절대적 증거이다.
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (curRoom && Array.isArray(curRoom.messages) && (roomId || roomIdOrDisplay)) {
    const checkTargetId = roomId;
    const checkTargetTitle = String(roomIdOrDisplay || (room && room.title) || '').trim().toLowerCase();
    // 재사용된 하위 방은 같은 roomId 의 바이패스 보고가 여러 건 쌓이므로,
    // 가장 오래된 건(과거 실패 보고)이 아니라 '가장 최근' 보고를 기준으로 상태를 판정한다.
    // 최신 건이 아직 슬롯 플레이스홀더(미완료)면 아래 실행 중 판정 단계로 넘어간다.
    const isBypassMatch = (m => {
      if (!m) return false;
      if (checkTargetId && m.bypassedFromRoomId === checkTargetId) return true;
      if (Array.isArray(m.steps)) {
        if (checkTargetId && m.steps.some(s => s && (s.roomId === checkTargetId || s.bypassedFromRoomId === checkTargetId))) return true;
        if (checkTargetTitle && checkTargetTitle.length >= 2 && m.steps.some(s => s && s.title && String(s.title).trim().toLowerCase() === checkTargetTitle)) return true;
      }
      if (checkTargetTitle && checkTargetTitle.length >= 2 && m.subagentTitle && String(m.subagentTitle).trim().toLowerCase() === checkTargetTitle) return true;
      return false;
    });
    let bypassMsg = null;
    for (let i = curRoom.messages.length - 1; i >= 0; i--) {
      if (isBypassMatch(curRoom.messages[i])) { bypassMsg = curRoom.messages[i]; break; }
    }
    if (bypassMsg && !bypassMsg.isSlotPlaceholder && String(bypassMsg.text || '').trim()) {
      const checkLive = (checkTargetId && typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[checkTargetId] : null;
      const bypassTid = (typeof bypassMsg.slotTaskId === 'string' && bypassMsg.slotTaskId.trim())
        ? bypassMsg.slotTaskId.trim()
        : ((Array.isArray(bypassMsg.steps) && bypassMsg.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass') && s.taskId) || {}).taskId || '');
      const isLiveForNewerTask = Boolean(
        checkLive && checkLive.isRunning && (
          (typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(checkLive)) ||
          (checkLive.taskId && bypassTid && String(checkLive.taskId) !== String(bypassTid))
        )
      );
      if (isLiveForNewerTask) {
        return 'running';
      }
      const isErr = Boolean(bypassMsg.isError || (typeof bypassMsg.text === 'string' && (bypassMsg.text.startsWith('⚠️') || bypassMsg.text.startsWith('🛑'))));
      return isErr ? 'failed' : 'done';
    }
  }

  // 1. 실시간 실행 중 여부 확인
  if (roomId) {
    const live = (typeof roomLiveStates !== 'undefined' && roomLiveStates) ? roomLiveStates[roomId] : null;
    const hasServerActive = Boolean(typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns));
    const isActiveInServer = hasServerActive && serverStatus.activeRuns.some(r => r && (r.roomId === roomId || r.id === roomId));

    if (live && live.isRunning) {
      if (hasServerActive && !isActiveInServer) {
        const keepOpt = typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(live);
        if (keepOpt) return 'running';
      } else {
        return 'running';
      }
    }
    if (isActiveInServer) return 'running';
  }

  // 2. masterTasks 확인 (재사용 하위 방은 가장 최근 작업 상태를 기준으로 판정)
  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    let task = null;
    for (let ti = latestMasterTasks.length - 1; ti >= 0; ti--) {
      const candidate = latestMasterTasks[ti];
      if (candidate && (candidate.roomId === roomId || (roomId && candidate.id === roomId))) {
        task = candidate;
        break;
      }
    }
    if (task) {
      const tStatus = String(task.status || '').toLowerCase();
      if (tStatus === 'running' || tStatus === 'in_progress' || tStatus === 'processing') return 'running';
      if (tStatus === 'failed' || tStatus === 'error' || tStatus === 'stalled' || tStatus === 'cancelled') return 'failed';
      if (tStatus === 'done' || tStatus === 'completed' || tStatus === 'success') return 'done';
    }
  }

  // 3. room 객체 자체 상태 확인
  if (room) {
    const rStatus = String(room.status || room.task_status || '').toLowerCase();
    if (rStatus === 'running') return 'running';
    if (rStatus === 'failed' || rStatus === 'error' || rStatus === 'cancelled') return 'failed';
    if (rStatus === 'done' || rStatus === 'completed' || rStatus === 'success') return 'done';

    // 만약 하위 세션/채팅(isSubtaskOrChildRoom)이라면: 실행 중이 아니면 기본적으로 완료
    if (typeof isSubtaskOrChildRoom === 'function' && isSubtaskOrChildRoom(room, roomId || roomIdOrDisplay)) {
      if (room.isFailed || room.hasError) return 'failed';
      return 'done';
    }
  } else if (roomId && /^room-[a-zA-Z0-9_\-]+$/.test(roomId)) {
    if (typeof getRoomById === 'function') {
      const targetRoom = getRoomById(roomId);
      if (targetRoom) return resolveChatRoomStatus(targetRoom, roomId);
    }
  }

  return '';
}

function updateInlineChatChipsStatus(targetRoomId, explicitStatus = null, targetTitle = '') {
  if (!targetRoomId && !targetTitle) return;
  const selectors = [];
  if (targetRoomId) selectors.push(`.md-link-chip[data-room-id="${targetRoomId}"]`);
  if (targetTitle) selectors.push(`.md-link-chip[data-title="${targetTitle}"]`);
  const chips = document.querySelectorAll(selectors.join(','));
  if (!chips || chips.length === 0) return;

  let nextStatus = explicitStatus;
  if (!nextStatus && targetRoomId) {
    const r = typeof getRoomById === 'function' ? getRoomById(targetRoomId) : null;
    nextStatus = resolveChatRoomStatus(r, targetRoomId);
  }

  chips.forEach(chip => {
    if (nextStatus) {
      chip.setAttribute('data-status', nextStatus);
    } else {
      chip.removeAttribute('data-status');
    }
    // title 속성 툴팁도 상태에 맞게 동기화
    const curTitle = chip.getAttribute('title') || '';
    if (curTitle) {
      let updatedTitle = curTitle.replace(/ · 상태: (?:실행 중|완료|실패)/g, '');
      if (nextStatus === 'running') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실행 중$1');
      else if (nextStatus === 'done') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 완료$1');
      else if (nextStatus === 'failed') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실패$1');
      chip.setAttribute('title', updatedTitle);
    }
  });
}

function updateAllInlineChatChips() {
  const chips = document.querySelectorAll('.md-link-chip[data-room-id], .md-link-chip[data-title]');
  if (!chips || chips.length === 0) return;
  chips.forEach(chip => {
    const rId = chip.getAttribute('data-room-id');
    const title = chip.getAttribute('data-title');
    const r = (rId && typeof getRoomById === 'function') ? getRoomById(rId) : null;
    const st = resolveChatRoomStatus(r, rId || title);
    if (st) {
      chip.setAttribute('data-status', st);
    } else {
      chip.removeAttribute('data-status');
    }
    const curTitle = chip.getAttribute('title') || '';
    if (curTitle) {
      let updatedTitle = curTitle.replace(/ · 상태: (?:실행 중|완료|실패)/g, '');
      if (st === 'running') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실행 중$1');
      else if (st === 'done') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 완료$1');
      else if (st === 'failed') updatedTitle = updatedTitle.replace(/(\s*\(클릭 시)/, ' · 상태: 실패$1');
      chip.setAttribute('title', updatedTitle);
    }
  });
}

function buildChatRoomChipHtml(room, explicitLabel = '') {
  const roomId = room ? (room.id || '') : '';
  const roomTitle = room ? (room.title || '') : '';
  const display = String(explicitLabel || roomTitle || roomId || '채팅방').trim();
  const isChild = isSubtaskOrChildRoom(room, roomId || display);
  const status = resolveChatRoomStatus(room, roomId || display);

  let statusText = '';
  if (status === 'running') statusText = ' · 상태: 실행 중';
  else if (status === 'done') statusText = ' · 상태: 완료';
  else if (status === 'failed') statusText = ' · 상태: 실패';

  const titleAttr = roomTitle
    ? `${roomTitle}${statusText} (클릭 시 ${isChild ? '우측 사이드 패널에서 열람' : '해당 채팅방으로 이동'})`
    : `${display}${statusText} (클릭 시 ${isChild ? '우측 사이드 패널에서 열람' : '해당 채팅방으로 이동'})`;

  let iconSvg = ICONS.chat || '<svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
  let roleClass = 'is-room';
  let metaText = '';

  if (roomId === CORE_ROOM_ID) {
    iconSvg = ICONS.spark;
    roleClass += ' is-core';
    metaText = '마스터';
  } else if (roomId === EXPERT_VAULT_ROOM_ID) {
    iconSvg = ICONS.brain;
    roleClass += ' is-expert-vault';
    metaText = '세컨브레인';
  } else if (roomId === EXPERT_CODING_ROOM_ID) {
    iconSvg = ICONS.terminal;
    roleClass += ' is-expert-coding';
    metaText = '봇개발';
  } else if (display.length < 18) {
    metaText = '채팅';
  }

  const jsTarget = String(roomId || display).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const jsTitle = String(roomTitle || display).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const metaHtml = metaText
    ? `<span class="md-link-meta">· ${escapeHtml(metaText)}</span>`
    : '';

  const clickHandler = isChild
    ? `if(typeof openThreadPanel==='function'){openThreadPanel(null, '${escapeHtml(roomId)}', '${escapeHtml(jsTitle)}');}else{navigateToChatRoom('${escapeHtml(jsTarget)}');}`
    : `navigateToChatRoom('${escapeHtml(jsTarget)}')`;

  const statusHtml = `
    <span class="chip-status-wrap" aria-hidden="true">
      <span class="chip-status-icon is-running" title="실행 중"><span class="chip-spin-wheel"></span></span>
      <span class="chip-status-icon is-done" title="완료"><svg class="i chip-status-svg" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg></span>
      <span class="chip-status-icon is-failed" title="실패"><svg class="i chip-status-svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg></span>
    </span>
  `;

  const statusAttr = status ? ` data-status="${escapeHtml(status)}"` : '';
  const roomIdAttr = roomId ? ` data-room-id="${escapeHtml(roomId)}"` : '';
  const titleAttrProp = display ? ` data-title="${escapeHtml(display)}"` : '';

  return `<button type="button" class="md-link-chip ${roleClass}"${roomIdAttr}${titleAttrProp}${statusAttr} onclick="${clickHandler}" title="${escapeHtml(titleAttr)}">${iconSvg}<span class="md-link-label">${escapeHtml(display)}</span>${metaHtml}${statusHtml}<svg class="i ext-arrow" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg></button>`;
}

