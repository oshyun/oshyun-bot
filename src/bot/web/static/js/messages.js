// ─── 스마트 스크롤 락 (Smart Scroll Lock) 상태 관리 ───
let isAutoScrollPinned = true;       // 바닥 고정(스트리밍 중 자동 스크롤) 활성 여부
let isProgrammaticScroll = false;     // 코드에 의한 스크롤 이벤트 플래그
let _lastScrollTop = 0;              // 스크롤 방향(위/아래) 감지용 직전 위치
let _scrollRetryTimeout = null;       // 폰트/이미지 렌더링 지연 보정용 타이머

// 스크롤 임계값 상수
const SCROLL_DETACH_THRESHOLD = 80;   // 바닥에서 80px 이상 벗어나면 auto-scroll 해제 (자유 탐색 모드)
const SCROLL_REATTACH_THRESHOLD = 35; // 바닥 35px 이내로 스크롤하면 auto-scroll 재활성화
const SCROLL_BUTTON_THRESHOLD = 120;  // 맨 아래로 버튼 표시 거리

function updateScrollBottomButton() {
  const container = document.getElementById('messages-container');
  const btn = document.getElementById('btn-scroll-bottom');
  if (!container || !btn) return;
  const dist = Math.max(0, container.scrollHeight - container.scrollTop - container.clientHeight);
  // 바닥에서 일정 거리 이상 떨어졌거나 자동 스크롤이 풀린 상태면 플로팅 버튼 표시
  btn.classList.toggle('show', dist > SCROLL_BUTTON_THRESHOLD || (!isAutoScrollPinned && dist > 50));
}

function onMessagesScroll() {
  const container = document.getElementById('messages-container');
  if (!container) return;

  if (isProgrammaticScroll) {
    isProgrammaticScroll = false;
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
    return;
  }

  const dist = Math.max(0, container.scrollHeight - container.scrollTop - container.clientHeight);
  const currentScrollTop = container.scrollTop;
  const isScrollingUp = currentScrollTop < _lastScrollTop - 2;
  _lastScrollTop = currentScrollTop;

  // 사용자가 위로 스크롤하거나 바닥에서 임계값 이상 떨어지면 자동 스크롤 락 해제
  if (isScrollingUp || dist > SCROLL_DETACH_THRESHOLD) {
    if (dist > 15) { // 서브픽셀 렌더링 오차 방어
      isAutoScrollPinned = false;
    }
  } else if (dist <= SCROLL_REATTACH_THRESHOLD) {
    // 사용자가 다시 바닥 근처로 돌아오면 자동 스크롤 재개
    isAutoScrollPinned = true;
  }

  updateScrollBottomButton();
}

function scrollToBottom(smooth = false, retry = false) {
  const container = document.getElementById('messages-container');
  if (!container) return;

  if (_scrollRetryTimeout) {
    clearTimeout(_scrollRetryTimeout);
    _scrollRetryTimeout = null;
  }

  isProgrammaticScroll = true;
  if (smooth && typeof container.scrollTo === 'function') {
    container.scrollTo({ top: container.scrollHeight, behavior: 'smooth' });
  } else {
    container.scrollTop = container.scrollHeight;
  }
  _lastScrollTop = container.scrollTop;
  updateScrollBottomButton();

  // 방 전환/초기 렌더링 시 레이아웃 시프트 지연 보정
  if (retry) {
    _scrollRetryTimeout = setTimeout(() => {
      _scrollRetryTimeout = null;
      if (isAutoScrollPinned && container) {
        isProgrammaticScroll = true;
        container.scrollTop = container.scrollHeight;
        _lastScrollTop = container.scrollTop;
        updateScrollBottomButton();
      }
    }, 100);
  }
}

function scrollToBottomIfNear(force = false, smooth = false) {
  const container = document.getElementById('messages-container');
  if (!container) return;

  if (force) {
    isAutoScrollPinned = true;
    scrollToBottom(smooth, true);
    return;
  }

  // 사용자가 위로 스크롤한 상태(isAutoScrollPinned === false)에서는 절대 강제 스크롤하지 않음
  if (isAutoScrollPinned) {
    scrollToBottom(false, false);
  } else {
    updateScrollBottomButton();
  }
}

function initMessagesScrollListeners() {
  const container = document.getElementById('messages-container');
  if (!container || container._hasScrollListeners) return;
  container._hasScrollListeners = true;

  // 1. 마우스/트랙패드 휠: 위로 올리는 휠 입력 시 즉시 auto-scroll 해제
  container.addEventListener('wheel', (e) => {
    if (e.deltaY < -1) {
      isAutoScrollPinned = false;
      updateScrollBottomButton();
    }
  }, { passive: true });

  // 2. 터치 제스처: 터치로 아래로 당기는(위쪽 내용 확인) 동작 시 즉시 auto-scroll 해제
  let touchStartY = 0;
  container.addEventListener('touchstart', (e) => {
    if (e.touches && e.touches.length > 0) {
      touchStartY = e.touches[0].clientY;
    }
  }, { passive: true });

  container.addEventListener('touchmove', (e) => {
    if (e.touches && e.touches.length > 0) {
      const currentY = e.touches[0].clientY;
      if (currentY - touchStartY > 4) {
        isAutoScrollPinned = false;
        updateScrollBottomButton();
      }
    }
  }, { passive: true });
}

function isSubAgentReportMessage(m) {
  if (!m || typeof m !== 'object') return false;
  const role = m.sender || m.role || '';
  if (role === 'assistant' || role === 'model') return false;
  if (role === 'sub-agent' || m.channel === 'task_report') return true;
  const t = String(m.text || '').trimStart();
  return t.startsWith('[하위 작업 완료 보고]')
    || t.startsWith('[하위 작업 중단/오류 보고]')
    || t.startsWith('[System Event] 서브 태스크');
}

function parseSubAgentReport(m) {
  const rawText = String((m && m.text) || '').trim();
  const lines = rawText.split(/\r?\n/);
  let roomTitle = '';
  let roomId = '';
  let taskId = '';
  let elapsed = '';
  let verdict = '';
  let eventType = '';
  let attempt = '';
  let statusKind = 'info';
  let statusBadge = '보고';
  let extractedReason = '';
  let collectingSummary = false;
  const summaryLines = [];
  const extraLines = [];

  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (i === 0 && trimmed.startsWith('[하위 작업 완료 보고]')) {
      statusKind = 'done';
      statusBadge = '완료';
      const rest = trimmed.slice('[하위 작업 완료 보고]'.length).trim();
      const bracketMatch = rest.match(/^\[([^\]]+)\]\s*(.*)$/);
      if (bracketMatch) {
        roomTitle = bracketMatch[1].trim();
        const tail = bracketMatch[2].trim();
        if (tail && tail !== '세션 작업 완료') extraLines.push(tail);
      } else if (rest && rest !== '세션 작업 완료') {
        extraLines.push(rest);
      }
      continue;
    }
    if (i === 0 && trimmed.startsWith('[하위 작업 중단/오류 보고]')) {
      statusKind = 'error';
      statusBadge = '중단/오류';
      const rest = trimmed.slice('[하위 작업 중단/오류 보고]'.length).trim();
      const bracketMatch = rest.match(/^\[([^\]]+)\]\s*(.*)$/);
      if (bracketMatch) {
        roomTitle = bracketMatch[1].trim();
        const tail = bracketMatch[2].trim();
        if (tail && tail !== '세션 작업 중단') extraLines.push(tail);
      } else if (rest && rest !== '세션 작업 중단') {
        extraLines.push(rest);
      }
      continue;
    }
    if (i === 0 && trimmed.startsWith('[System Event] 서브 태스크')) {
      const evMatch = trimmed.match(/^\[System Event\] 서브 태스크\s+(\S+?)의 보고가 도착했습니다\s*(?:\(([^,]+),\s*Attempt\s*#(\d+)\))?/);
      if (evMatch) {
        taskId = evMatch[1].trim();
        eventType = (evMatch[2] || '').trim();
        attempt = (evMatch[3] || '').trim();
        if (eventType === 'COMPLETED') {
          statusKind = 'done';
          statusBadge = '완료';
        } else if (eventType === 'FAILED' || eventType === 'PARTIAL_SUCCESS') {
          statusKind = 'error';
          statusBadge = eventType === 'FAILED' ? '실패' : '부분 완료';
        } else if (eventType) {
          statusBadge = eventType;
        }
      }
      continue;
    }

    if (trimmed.startsWith('※ 마스터 지침:')) {
      collectingSummary = false;
      continue;
    }

    const roomMatch = trimmed.match(/^[•\-]\s*대상 방:\s*(.+)$/);
    if (roomMatch) {
      collectingSummary = false;
      const val = roomMatch[1].trim();
      const idMatch = val.match(/^(.*?)\s*\(Room ID:\s*([^)]+)\)\s*$/);
      if (idMatch) {
        if (!roomTitle) roomTitle = idMatch[1].trim();
        roomId = idMatch[2].trim();
      } else if (!roomTitle) {
        roomTitle = val;
      }
      continue;
    }

    const taskMatch = trimmed.match(/^[•\-]\s*작업 ID:\s*(\S+)(?:\s*\(상태:\s*([^)]+)\))?/);
    if (taskMatch) {
      collectingSummary = false;
      taskId = taskMatch[1].trim();
      const st = (taskMatch[2] || '').trim().toLowerCase();
      if (st === 'done') {
        statusKind = 'done';
        statusBadge = '완료';
      } else if (st === 'failed' || st === 'lost' || st === 'error') {
        statusKind = 'error';
        statusBadge = '중단/오류';
      }
      continue;
    }

    const stateMatch = trimmed.match(/^[•\-]\s*상태:\s*(.+)$/);
    if (stateMatch) {
      collectingSummary = false;
      const stText = stateMatch[1].trim();
      if (stText.includes('정상 완료')) {
        statusKind = 'done';
        statusBadge = '완료';
      } else if (stText.includes('중단') || stText.includes('오류') || stText.includes('실패')) {
        statusKind = 'error';
        statusBadge = '중단/오류';
      }
      continue;
    }

    const elapsedMatch = trimmed.match(/^[•\-]\s*소요 시간:\s*(.+)$/);
    if (elapsedMatch) {
      collectingSummary = false;
      elapsed = elapsedMatch[1].trim();
      continue;
    }

    const verdictMatch = trimmed.match(/^[•\-]\s*판정\(Verdict\):\s*(.+)$/);
    if (verdictMatch) {
      collectingSummary = false;
      verdict = verdictMatch[1].trim();
      if (verdict === 'PASS') {
        statusKind = 'done';
        statusBadge = '완료';
      } else if (verdict === 'FAIL') {
        statusKind = 'error';
        statusBadge = '실패';
      }
      continue;
    }

    const summaryStartMatch = trimmed.match(/^[•\-]\s*(?:하위 에이전트 응답 요약|핵심 요약|내용):\s*(.*)$/);
    if (summaryStartMatch) {
      collectingSummary = true;
      const inlineBody = summaryStartMatch[1].trim();
      if (inlineBody && inlineBody !== '(요약 없음)') {
        summaryLines.push(inlineBody);
      }
      continue;
    }

    const sysIgnoreMatch = trimmed.match(/^[•\-]\s*(Wrapper 조치|산출물 포인터(?:\s*\([^)]*\))?|마스터 개입 필요 여부|artifact_path|raw_log_path):\s*(.*)$/);
    if (sysIgnoreMatch) {
      collectingSummary = false;
      continue;
    }

    const reasonMatch = trimmed.match(/^[•\-]\s*(?:미흡\/중단 사유|실패 사유|오류 사유|사유):\s*(.*)$/);
    if (reasonMatch) {
      collectingSummary = false;
      const reasonVal = reasonMatch[1].trim();
      if (reasonVal) {
        extractedReason = reasonVal;
        extraLines.push(`> ⚠️ **중단/오류 사유**: ${reasonVal}`);
      }
      continue;
    }

    if (collectingSummary) {
      summaryLines.push(rawLine);
    } else if (trimmed) {
      extraLines.push(rawLine);
    }
  }

  let bodyMarkdown = summaryLines.join('\n').trim();
  if (extraLines.length > 0) {
    const extraBlock = extraLines.join('\n').trim();
    bodyMarkdown = bodyMarkdown ? `${bodyMarkdown}\n\n${extraBlock}` : extraBlock;
  }
  if (!bodyMarkdown) {
    bodyMarkdown = rawText.replace(/\n*※ 마스터 지침:[^\n]*/g, '').trim() || rawText;
  }

  const metaParts = [];
  if (verdict && verdict !== '-') metaParts.push(attempt ? `${verdict} #${attempt}` : verdict);
  if (elapsed) metaParts.push(elapsed);
  if (statusBadge) metaParts.push(statusBadge);

  const tagParts = [];
  if (roomTitle) tagParts.push(roomTitle);
  else if (roomId) tagParts.push(roomId);
  if (taskId) tagParts.push(taskId);
  tagParts.push(...metaParts);

  return {
    roomTitle,
    roomId,
    taskId,
    statusKind,
    statusBadge,
    metaBadge: metaParts.join(' · ') || '보고',
    badgeLabel: tagParts.join(' · ') || '하위 작업 보고',
    badgeTitle: [roomId ? `Room ID: ${roomId}` : '', extractedReason ? `사유: ${extractedReason}` : ''].filter(Boolean).join(' · '),
    bodyMarkdown
  };
}

/**
 * 주어진 ID가 유효한 하위(서브) 에이전트 대화방 ID인지 검증한다.
 * 마스터 및 고정 전문가 방, 현재 활성 방은 제외한다.
 */
function isValidChildRoomId(id) {
  if (!id || typeof id !== 'string') return false;
  const clean = id.trim();
  if (!clean) return false;
  const orchIds = (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && Array.isArray(ORCHESTRATOR_ROOM_IDS))
    ? ORCHESTRATOR_ROOM_IDS
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__', '__expert_general__'];
  if (orchIds.includes(clean)) return false;
  if (clean === CORE_ROOM_ID || clean === EXPERT_VAULT_ROOM_ID || clean === EXPERT_CODING_ROOM_ID || clean === EXPERT_GENERAL_ROOM_ID) return false;
  if (typeof currentRoomId !== 'undefined' && clean === currentRoomId) return false;
  if (/^room-[a-zA-Z0-9_\-]+$/.test(clean)) return true;
  if (typeof chatRooms !== 'undefined' && Array.isArray(chatRooms)) {
    return chatRooms.some(r => r && r.id === clean);
  }
  return false;
}

/**
 * 메시지 객체 및 파싱 결과로부터 이동 가능한 대상 하위 에이전트 방 ID(childRoomId)를 추출한다.
 */
function getChildAgentRoomId(m, parsed = null) {
  if (!m || typeof m !== 'object') return null;

  // 1. 서브에이전트 보고서 파싱 결과에서 확인
  const report = parsed || (isSubAgentReportMessage(m) ? parseSubAgentReport(m) : null);
  if (report) {
    const rId = String(report.roomId || '').trim();
    if (rId && isValidChildRoomId(rId)) {
      return rId;
    }
    if (report.roomTitle) {
      const found = (typeof findChatRoom === 'function' ? findChatRoom(report.roomTitle) : null)
        || (Array.isArray(chatRooms) ? chatRooms.find(r => r && isValidChildRoomId(r.id) && r.title && r.title.trim().toLowerCase() === report.roomTitle.trim().toLowerCase()) : null);
      if (found && found.id && isValidChildRoomId(found.id)) {
        return found.id;
      }
    }
  }

  // 2. 메시지 자체의 bypassedFromRoomId 확인
  if (m.bypassedFromRoomId && isValidChildRoomId(m.bypassedFromRoomId)) {
    return String(m.bypassedFromRoomId).trim();
  }

  // 3. steps 내 subagent_bypass / bypass 스텝 확인
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bStep) {
      const stepRid = bStep.roomId || bStep.bypassedFromRoomId;
      if (stepRid && isValidChildRoomId(stepRid)) {
        return String(stepRid).trim();
      }
    }
  }

  // 4. delegatedRooms 배열 확인 (단일 위임 방이거나 유효한 첫 번째 하위 방)
  const delRooms = Array.isArray(m.delegatedRooms) ? m.delegatedRooms : (Array.isArray(m.delegated_rooms) ? m.delegated_rooms : null);
  if (delRooms && delRooms.length > 0) {
    for (const d of delRooms) {
      if (d && d.roomId && isValidChildRoomId(d.roomId)) {
        return String(d.roomId).trim();
      }
    }
  }

  return null;
}

/**
 * 하위 에이전트 말풍선/헤더 클릭 시 안전하게 해당 채팅방으로 화면을 전환한다.
 * 텍스트 드래그(선택) 복사, 내부 버튼/링크/details 토글 클릭 시에는 방 이동을 방지한다.
 */
function handleSafeChildRoomNavigation(ev, targetRoomId) {
  if (!targetRoomId) return;

  // 1. 텍스트 드래그(선택) 중인 경우 방 이동 방지 (텍스트 복사 UX 보호)
  const selection = window.getSelection();
  if (selection && selection.toString().trim().length > 0) {
    return;
  }

  // 2. 내부 상호작용 요소 클릭 방지 (버튼, 링크, 입력창, details/summary 토글, msg-actions, 코드블록 등)
  const target = ev.target;
  if (!target) return;
  const isInteractive = Boolean(target.closest(
    'button, a, input, textarea, summary, details, .msg-actions, .steps, .bubble-expand-btn, pre, code'
  ));
  if (isInteractive) return;

  // 3. 브라우저 단축키/새 탭 키(Cmd, Ctrl, Shift) 클릭 방지
  if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;

  ev.preventDefault();
  ev.stopPropagation();

  // 하위 작업 카드는 마스터/상위 방 컨텍스트를 유지할 수 있도록 우선 우측 스레드 패널(openThreadPanel)에서 열람
  if (typeof openThreadPanel === 'function') {
    const subRoom = (typeof getRoomById === 'function') ? getRoomById(targetRoomId) : null;
    const subTitle = (subRoom && subRoom.title) || '';
    openThreadPanel(null, targetRoomId, subTitle);
    return;
  }

  if (typeof selectRoom === 'function') {
    selectRoom(targetRoomId);
  }
}

function buildQueueStatusTagDom(idx, orderNum) {
  const qTag = document.createElement('div');
  qTag.className = 'queue-status-tag';
  qTag.innerHTML = `
    <span class="queue-spinner"></span>
    <span>대기열 #${orderNum} · 답변 완료 후 순차 실행</span>
    <button type="button" class="queue-cancel-btn" onclick="cancelQueuedMessageByIndex(${idx})" title="대기열에서 취소">✕ 취소</button>
  `;
  return qTag;
}

function resolveDelegatedRoomInfo(raw) {
  if (!raw || typeof raw !== 'object') return null;
  let roomId = String(raw.roomId || '').trim();
  let title = String(raw.title || '').trim();
  let status = String(raw.status || 'done').toLowerCase();
  let reason = String(raw.reason || '').trim();

  // roomId가 room-xxx 형식인지 엄격 검증 (일반 텍스트/제목 문자열 오염 차단)
  const isValidRoomId = /^room-[a-zA-Z0-9_\-]+$/.test(roomId) || (typeof ORCHESTRATOR_ROOM_IDS !== 'undefined' && ORCHESTRATOR_ROOM_IDS.includes(roomId));

  let matchedRoom = null;
  if (isValidRoomId) {
    matchedRoom = getRoomById(roomId);
  } else {
    // 유효한 roomId가 아니면 title로 간주하고 roomId는 비움
    if (!title && roomId) title = roomId;
    roomId = '';
  }

  // roomId를 아직 못 찾았고 title이 있다면 chatRooms에서 제목 정확 일치 검색
  if (!matchedRoom && title && Array.isArray(chatRooms)) {
    const normTarget = title.trim().toLowerCase();
    matchedRoom = chatRooms.find(r => r && !ORCHESTRATOR_ROOM_IDS.includes(r.id) && (
      (r.title && r.title.trim().toLowerCase() === normTarget) ||
      (r.id && r.id === title)
    ));
    if (matchedRoom) {
      roomId = matchedRoom.id;
    }
  }

  if (matchedRoom) {
    if (!title || title === roomId) title = matchedRoom.title || roomId;
    if (!roomId) roomId = matchedRoom.id;
  }

  if (!roomId && !title) return null;
  if (roomId && ORCHESTRATOR_ROOM_IDS.includes(roomId)) return null;

  // 실시간 실행 상태(running/done/error) 판정
  if (roomId) {
    const live = roomLiveStates[roomId];
    const isLiveRunning = Boolean(live && live.isRunning);
    const isActiveInServer = Boolean(typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns) && serverStatus.activeRuns.some(r => r && r.roomId === roomId));
    if (isLiveRunning || isActiveInServer) {
      status = 'running';
      if (!reason || reason === '정상 완료') reason = (live && live.feed) || '백그라운드 실행 중...';
    } else if (status === 'running') {
      // 런타임/서버에서 실행 중이 아니면 완료(done)로 정상 복원
      status = 'done';
      if (!reason || reason === '백그라운드 실행 중' || reason === '백그라운드 실행 중...') {
        reason = '정상 완료';
      }
    }
  }

  if (!reason) {
    if (status === 'running') reason = '백그라운드 실행 중';
    else if (status === 'error') reason = '명령 또는 세션 오류';
    else reason = '정상 완료';
  }

  return {
    roomId: roomId, // 유효한 room ID가 없는 경우 빈 문자열 (절대 일반 한글 제목으로 채우지 않음)
    title: title || roomId,
    status: status,
    reason: reason,
    taskId: String(raw.taskId || '').trim() || undefined
  };
}

function extractDelegatedRoomsFromSteps(steps) {
  if (!Array.isArray(steps) || steps.length === 0) return [];
  const candidates = [];

  for (let i = 0; i < steps.length; i++) {
    const s = steps[i];
    if (!s || typeof s !== 'object') continue;

    if (s.kind === 'subagent_bypass' || s.tool === 'bypass') {
      const bRoomId = s.roomId || s.bypassedFromRoomId || '';
      const bTitle = s.title || '';
      const bTaskId = s.taskId || '';
      const bStatus = s.status || 'done';
      const bReason = s.reason || (bStatus === 'done' ? '정상 완료' : '오류');
      candidates.push({
        roomId: bRoomId,
        title: bTitle,
        taskId: bTaskId,
        status: bStatus,
        reason: bReason
      });
      continue;
    }

    const title = String(s.title || '');
    const detail = String(s.detail || '');
    const output = String(s.output || '');

    let nextResultText = '';
    for (let j = i + 1; j < Math.min(i + 3, steps.length); j++) {
      const nextS = steps[j];
      if (nextS && nextS.kind === 'tool_result') {
        nextResultText += '\n' + String(nextS.detail || nextS.output || '');
      }
    }
    const combined = `${title}\n${detail}\n${output}\n${nextResultText}`;

    const isSpawn = combined.includes('session-ctl spawn') || title.startsWith('session-ctl spawn');
    const isSend = combined.includes('session-ctl send') || title.startsWith('session-ctl send');
    if (!isSpawn && !isSend) continue;

    let extractedRoomId = '';
    let extractedTitle = '';

    // 패턴 1: [방제목] ((Room )?ID: room-...)
    const bracketMatch = combined.match(/\[([^\]]+)\]\s*\((?:Room\s+)?ID:\s*(room-[a-zA-Z0-9_\-]+)/i);
    if (bracketMatch) {
      extractedTitle = bracketMatch[1].trim();
      extractedRoomId = bracketMatch[2].trim();
    }

    // 패턴 2: Room ID: room-...
    if (!extractedRoomId) {
      const ridMatch = combined.match(/(?:Room\s+ID|roomId|room_id)["']?\s*[:=]\s*["']?(room-[a-zA-Z0-9_\-]+)/i);
      if (ridMatch) extractedRoomId = ridMatch[1].trim();
    }

    // 패턴 3: JSON 모드 {"roomId": "...", "title": "..."}
    if (!extractedTitle) {
      const jTitleMatch = combined.match(/"title"\s*:\s*"([^"]+)"/);
      if (jTitleMatch) extractedTitle = jTitleMatch[1].trim();
    }

    // 패턴 4: 명령어에서 title / target 추출
    if (isSpawn && !extractedTitle) {
      const spawnMatch = combined.match(/session-ctl\s+spawn\s+(?:--[a-zA-Z0-9_\-]+(?:\s+[^\s"'\-]+)?\s+)*(?:["']([^"']+)["']|(\S+))/);
      if (spawnMatch) extractedTitle = (spawnMatch[1] || spawnMatch[2] || '').trim();
      else if (title.includes(':') && title.includes('spawn')) extractedTitle = title.split(':', 2)[1].trim();
    }

    if (isSend) {
      const sendMatch = combined.match(/session-ctl\s+send\s+(?:--[a-zA-Z0-9_\-]+(?:\s+[^\s"'\-]+)?\s+)*(?:["']([^"']+)["']|(\S+))/);
      if (sendMatch) {
        const tgt = (sendMatch[1] || sendMatch[2] || '').trim();
        if (tgt.startsWith('room-')) {
          if (!extractedRoomId) extractedRoomId = tgt;
        } else if (!extractedTitle) {
          extractedTitle = tgt;
        }
      } else if (title.includes(':') && title.includes('send')) {
        const tgt = title.split(':', 2)[1].trim();
        if (tgt.startsWith('room-')) {
          if (!extractedRoomId) extractedRoomId = tgt;
        } else if (!extractedTitle) {
          extractedTitle = tgt;
        }
      }
    }

    // 도구 실행 자체(spawn/send 명령) 결과에서 에러 검사
    const resOutput = `${output}\n${nextResultText}`.trim();
    let cmdFailed = false;
    let cmdReason = '';

    if (s.status === 'error') {
      cmdFailed = true;
      cmdReason = String(s.error || s.detail || '도구 실행 실패');
    } else if (resOutput) {
      const codeMatch = resOutput.match(/Command exited with code\s+([1-9]\d*)/);
      if (codeMatch) {
        cmdFailed = true;
        const errOutMatch = resOutput.match(/Command output:\s*([\s\S]*)/);
        cmdReason = errOutMatch ? errOutMatch[1].trim().split('\n')[0] : `명령어 비정상 종료 (코드 ${codeMatch[1]})`;
      } else if (resOutput.includes('API 연결 실패') || resOutput.includes('세션 생성 실패') || resOutput.includes('세션 지시 실패')) {
        cmdFailed = true;
        cmdReason = resOutput.split('\n')[0].replace(/^⚠️\s*/, '');
      }
    }

    const initialStatus = cmdFailed ? 'error' : 'done';
    const initialReason = cmdFailed ? (cmdReason || '명령 실행 오류') : '정상 완료';

    const item = resolveDelegatedRoomInfo({
      roomId: extractedRoomId,
      title: extractedTitle,
      status: initialStatus,
      reason: initialReason
    });

    if (item && (item.roomId || item.title)) {
      candidates.push(item);
    }
  }

  // 중복 제거 및 동일 작업 병합 (동일 제목 또는 동일 roomId)
  const groups = [];
  candidates.forEach(cand => {
    const normTitle = (cand.title || '').trim().toLowerCase();
    let matchedGroup = null;
    for (let g of groups) {
      if (cand.roomId && g.roomId && cand.roomId === g.roomId) {
        matchedGroup = g;
        break;
      }
      if (normTitle && g.normTitle && normTitle === g.normTitle) {
        matchedGroup = g;
        break;
      }
    }

    if (matchedGroup) {
      if (!matchedGroup.roomId && cand.roomId) {
        matchedGroup.roomId = cand.roomId;
      }
      if (cand.status === 'running' || matchedGroup.status !== 'running') {
        if (cand.status === 'running' || cand.status === 'done') {
          matchedGroup.status = cand.status;
          matchedGroup.reason = cand.reason;
        }
      }
    } else {
      groups.push({
        roomId: cand.roomId || '',
        title: cand.title,
        normTitle: normTitle,
        status: cand.status,
        reason: cand.reason,
        taskId: cand.taskId || undefined
      });
    }
  });

  return groups.map(g => ({
    roomId: g.roomId,
    title: g.title,
    status: g.status,
    reason: g.reason,
    taskId: g.taskId
  }));
}

function extractDelegatedRoomsFromMessage(m) {
  if (!m || typeof m !== 'object') return [];
  if (Array.isArray(m.delegatedRooms) && m.delegatedRooms.length > 0) {
    return m.delegatedRooms.map(item => resolveDelegatedRoomInfo(item)).filter(Boolean);
  }
  if (Array.isArray(m.delegated_rooms) && m.delegated_rooms.length > 0) {
    return m.delegated_rooms.map(item => resolveDelegatedRoomInfo(item)).filter(Boolean);
  }
  return extractDelegatedRoomsFromSteps(m.steps);
}

function renderSubAgentChipBadgeHtml(status, reasonText = '') {
  if (status === 'running') {
    return `<span class="chip-badge status-running" title="${escapeHtml(reasonText || '백그라운드 실행 중...')}"><span class="chip-dot"></span>실행 중</span>`;
  } else if (status === 'error' || status === 'cancelled') {
    const defaultReason = status === 'cancelled' ? '취소됨' : '오류';
    const reason = reasonText || defaultReason;
    const shortReason = reason.length > 18 ? reason.slice(0, 18) + '…' : reason;
    const reasonSuffix = reason && reason !== '오류' && reason !== '오류 발생'
      ? ` · <span class="chip-badge-reason">${escapeHtml(shortReason)}</span>`
      : '';
    return `<span class="chip-badge status-error" title="오류 사유: ${escapeHtml(reason)}">${status === 'cancelled' ? '취소됨' : '오류'}${reasonSuffix}</span>`;
  } else {
    return `<span class="chip-badge status-done" title="${escapeHtml(reasonText || '정상 완료')}">완료</span>`;
  }
}

function updateSubAgentChipsStatus(roomId, newStatus, reasonText = '', roomTitle = '', taskId = '') {
  if (!roomId && !roomTitle && !taskId) return;
  const normStatus = (newStatus === 'running' || newStatus === 'error' || newStatus === 'cancelled')
    ? (newStatus === 'cancelled' ? 'error' : newStatus)
    : 'done';
  const statusLabel = normStatus === 'running' ? '실행 중' : (normStatus === 'error' ? '오류' : '완료');
  const finalReason = reasonText || (normStatus === 'running' ? '백그라운드 실행 중...' : (normStatus === 'error' ? '오류 발생' : '정상 완료'));

  // 1. DOM Fast-Path: 화면에 마운트되어 있는 모든 매칭 서브에이전트 칩 실시간 업데이트
  const matchedChips = new Set();
  if (roomId) {
    document.querySelectorAll(`.sub-agent-chip[data-room-id="${roomId}"]`).forEach(c => matchedChips.add(c));
  }
  if (taskId) {
    document.querySelectorAll(`.sub-agent-chip[data-task-id="${taskId}"]`).forEach(c => matchedChips.add(c));
  }
  if (roomTitle) {
    document.querySelectorAll(`.sub-agent-chip[data-title="${roomTitle}"]`).forEach(c => matchedChips.add(c));
  }

  matchedChips.forEach(chipBtn => {
    chipBtn.classList.remove('is-running', 'is-done', 'is-error');
    chipBtn.classList.add(`is-${normStatus}`);
    chipBtn.setAttribute('data-status', normStatus);
    if (roomId && !chipBtn.getAttribute('data-room-id')) {
      chipBtn.setAttribute('data-room-id', roomId);
    }
    if (taskId && !chipBtn.getAttribute('data-task-id')) {
      chipBtn.setAttribute('data-task-id', taskId);
    }

    const displayTitle = chipBtn.getAttribute('data-title') || roomTitle || roomId || '하위 에이전트';
    chipBtn.title = `[${displayTitle}] · 상태: ${statusLabel} (${finalReason})\n클릭 시 해당 채팅방으로 이동`;

    const badgeEl = chipBtn.querySelector('.chip-badge');
    const newBadgeHtml = renderSubAgentChipBadgeHtml(normStatus, finalReason);
    if (badgeEl) {
      badgeEl.outerHTML = newBadgeHtml;
    } else {
      const arrowEl = chipBtn.querySelector('.chip-arrow');
      if (arrowEl) {
        arrowEl.insertAdjacentHTML('beforebegin', newBadgeHtml);
      } else {
        chipBtn.insertAdjacentHTML('beforeend', newBadgeHtml);
      }
    }
  });

  // 1-B. DOM Fast-Path: 패턴 E 사전 예약 슬롯 카드(.msg-slot-placeholder)의 실시간 피드 및 상태 태그 갱신
  if (roomId) {
    document.querySelectorAll(`.msg-slot-placeholder[data-child-room-id="${roomId}"]`).forEach(slotCard => {
      const feedEl = slotCard.querySelector('.slot-live-feed-text');
      if (feedEl && finalReason) {
        feedEl.textContent = finalReason;
      }
      const parentCard = slotCard.closest('.nested-sub-agent-card, .sub-agent-slot-row');
      if (parentCard) {
        parentCard.classList.toggle('is-running-chat', normStatus === 'running');
        const turnContainerEl = parentCard.closest('.chat-turn-container');
        if (turnContainerEl) {
          const stillRunning = Boolean(turnContainerEl.querySelector('.is-running-chat'));
          turnContainerEl.classList.toggle('has-running-chat', stillRunning);
        }
      }
      const badgeEl = slotCard.querySelector('.slot-status-pill') || (parentCard ? parentCard.querySelector('.slot-status-pill') : null);
      if (badgeEl) {
        badgeEl.classList.remove('is-running', 'is-queued', 'is-done', 'is-error');
        badgeEl.classList.add(`is-${normStatus}`);
        const labelEl = badgeEl.querySelector('.slot-status-label');
        if (labelEl) labelEl.textContent = statusLabel;
      }
    });
  }

  // 2. State SSOT: 현재 열려 있는 방 및 chatRooms 내 메시지들의 delegated_rooms / delegatedRooms 상태 동기화
  let stateUpdated = false;
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (curRoom && Array.isArray(curRoom.messages)) {
    curRoom.messages.forEach(m => {
      if (!m || typeof m !== 'object') return;
      const dRooms = m.delegatedRooms || m.delegated_rooms;
      if (Array.isArray(dRooms)) {
        dRooms.forEach(item => {
          if (!item) return;
          const match = (roomId && item.roomId === roomId) ||
                        (taskId && item.taskId === taskId) ||
                        (roomTitle && item.title === roomTitle);
          if (match) {
            item.status = normStatus;
            item.reason = finalReason;
            if (roomId && !item.roomId) item.roomId = roomId;
            if (taskId && !item.taskId) item.taskId = taskId;
            stateUpdated = true;
          }
        });
      }
    });
  }

  if (stateUpdated && typeof saveChatRoomsToStorage === 'function') {
    saveChatRoomsToStorage();
  }
}

function buildDelegatedSubAgentChipsDom(delegatedRooms, parentRoomId = null) {
  if (!Array.isArray(delegatedRooms) || delegatedRooms.length === 0) return null;

  const pId = String(parentRoomId || currentRoomId || '').trim();
  let chipIcon = ICONS.spark;
  if (pId === EXPERT_VAULT_ROOM_ID) {
    chipIcon = ICONS.brain;
  } else if (pId === EXPERT_CODING_ROOM_ID) {
    chipIcon = ICONS.terminal;
  }

  const wrap = document.createElement('div');
  wrap.className = 'sub-agent-chips-wrap';

  const listEl = document.createElement('div');
  listEl.className = 'sub-agent-chips-list';

  // 렌더링 전 중복 검사 (동일 roomId 또는 동일 title 2중 방지)
  const seenKeys = new Set();
  const uniqueRooms = [];
  delegatedRooms.forEach(item => {
    if (!item) return;
    const key = item.roomId ? `id:${item.roomId}` : `title:${(item.title || '').trim().toLowerCase()}`;
    if (seenKeys.has(key)) return;
    seenKeys.add(key);
    uniqueRooms.push(item);
  });

  uniqueRooms.forEach(item => {
    if (!item || (!item.roomId && !item.title)) return;
    const chipBtn = document.createElement('button');
    chipBtn.type = 'button';
    chipBtn.className = `sub-agent-chip is-${item.status || 'done'}`;
    const statusLabel = item.status === 'running' ? '실행 중' : (item.status === 'error' ? '오류' : '완료');
    const reasonText = item.reason || statusLabel;
    const displayTitle = item.title || item.roomId;
    chipBtn.title = `[${displayTitle}] · 상태: ${statusLabel} (${reasonText})\n클릭 시 해당 채팅방으로 이동`;
    chipBtn.setAttribute('data-status', item.status || 'done');
    if (item.roomId) {
      chipBtn.setAttribute('data-room-id', item.roomId);
    }
    if (item.title) {
      chipBtn.setAttribute('data-title', item.title);
    }
    if (item.taskId) {
      chipBtn.setAttribute('data-task-id', item.taskId);
    }

    const badgeHtml = renderSubAgentChipBadgeHtml(item.status || 'done', reasonText);

    chipBtn.innerHTML = `
      <span class="chip-icon">${chipIcon}</span>
      <span class="chip-title">${escapeHtml(displayTitle)}</span>
      ${badgeHtml}
      <span class="chip-arrow">${ICONS.chevRight}</span>
    `;

    chipBtn.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (typeof openThreadPanel === 'function') {
        openThreadPanel(item.taskId || null, item.roomId || null, displayTitle);
      } else if (item.roomId && /^room-[a-zA-Z0-9_\-]+$/.test(item.roomId)) {
        selectRoom(item.roomId);
      } else if (item.title) {
        navigateToChatRoom(item.title);
      }
    });

    listEl.appendChild(chipBtn);
  });

  wrap.appendChild(listEl);
  return wrap;
}

function openSubSessionChip(targetIdOrTitle, displayTitle = '') {
  if (typeof openThreadPanel === 'function') {
    openThreadPanel(null, targetIdOrTitle, displayTitle);
    return;
  }
  if (typeof navigateToChatRoom === 'function') {
    navigateToChatRoom(targetIdOrTitle);
  }
}

function safeAvatarIcon(icon) {
  if (icon && typeof icon === 'string') return icon;
  return (typeof ICONS !== 'undefined' && (ICONS.spark || ICONS.chat)) || '';
}

/**
 * 말풍선 좌측 어시스턴트 발화자 표시 정보(역할/이름/아바타/뱃지)를 결정한다.
 * 마스터, 세컨브레인, 봇개발 전문가 및 하위 에이전트의 실제 역할/이름을 매핑한다.
 */
function getAssistantDisplayInfo(targetRoom = null, m = null) {
  const room = targetRoom || (m && m.roomId ? getRoomById(m.roomId) : getCurrentRoom());
  const rId = String((room && (room.id || room.roomId)) || currentRoomId || '').trim();

  // 1. 메시지 레벨에 명시적 에이전트 이름/역할이 있는 경우 최우선 존중
  let explicitName = String((m && (m.agentName || m.senderName || m.agentRole)) || '').trim();
  const hasBypassStep = Boolean(m && Array.isArray(m.steps) && m.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')));
  if (!explicitName && hasBypassStep) {
    const bypassStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bypassStep && bypassStep.agentName) {
      explicitName = String(bypassStep.agentName).trim();
    }
  }
  if (explicitName) {
    if (m && (m.channel === 'thread_bypass' || m.bypassedFromRoomId || hasBypassStep)) {
      const parenIdx = explicitName.indexOf(' (');
      if (parenIdx > 0 && explicitName.endsWith(')')) {
        explicitName = explicitName.slice(0, parenIdx).trim();
      }
    }
    return {
      name: explicitName,
      fullName: explicitName,
      role: 'custom',
      avatarCls: 'is-subtask',
      avatarIcon: (typeof ICONS !== 'undefined' && ICONS.spark) || '',
      roleBadgeHtml: ''
    };
  }

  // 2. 마스터 오케스트레이터 에이전트 (__core__)
  if (rId === CORE_ROOM_ID) {
    return {
      name: '마스터',
      fullName: '마스터 (Core Orchestrator)',
      role: 'master',
      avatarCls: 'is-master',
      avatarIcon: (typeof ICONS !== 'undefined' && ICONS.spark) || '',
      roleBadgeHtml: ''
    };
  }

  // 2.5 일반 대화 전문가 에이전트 (__expert_general__)
  if (rId === EXPERT_GENERAL_ROOM_ID) {
    return {
      name: '일반 대화',
      fullName: '일반 대화 어시스턴트',
      role: 'expert_general',
      avatarCls: 'is-general',
      avatarIcon: (typeof ICONS !== 'undefined' && (ICONS.bot || ICONS.chat || ICONS.spark)) || '',
      roleBadgeHtml: ''
    };
  }

  // 3. 세컨브레인 전문가 에이전트 (__expert_vault__)
  if (rId === EXPERT_VAULT_ROOM_ID) {
    return {
      name: '세컨브레인 전문가',
      fullName: '세컨브레인 전문가 (Obsidian Vault & Life Domains)',
      role: 'expert_vault',
      avatarCls: 'is-vault',
      avatarIcon: ICONS.brain,
      roleBadgeHtml: ''
    };
  }

  // 4. 봇개발 전문가 에이전트 (__expert_coding__)
  if (rId === EXPERT_CODING_ROOM_ID) {
    return {
      name: '봇개발 전문가',
      fullName: '봇개발 전문가 (oshyun-bot Coding & Tests)',
      role: 'expert_coding',
      avatarCls: 'is-coding',
      avatarIcon: ICONS.terminal,
      roleBadgeHtml: ''
    };
  }

  // 4-1. 등록된 전문 에이전트
  const customCfg = getAgentConfigById(rId);
  if (customCfg && !customCfg.builtin) {
    return {
      name: customCfg.name || rId,
      fullName: `${customCfg.name || rId}${customCfg.roleDescription ? ` (${customCfg.roleDescription})` : ''}`,
      role: 'expert_agent',
      avatarCls: 'is-subtask',
      avatarIcon: (!customCfg.emoji || customCfg.emoji === '🤖')
        ? (typeof getAgentMonolineIconSvg === 'function' ? getAgentMonolineIconSvg(customCfg.id) : `<span>🤖</span>`)
        : `<span>${escapeHtml(customCfg.emoji)}</span>`,
      roleBadgeHtml: ''
    };
  }

  // 5. 하위 세션 (마스터 / 전문가 / 커스텀 직속 하위 에이전트)
  const isSubtask = Boolean((room && isMasterSubtaskRoom(room)) || (room && room.parentAgentId) || (m && m.parentAgentId));
  if (isSubtask) {
    let pId = String((room && room.parentAgentId) || (m && m.parentAgentId) || '').trim();
    if (!pId && Array.isArray(latestMasterTasks)) {
      const t = latestMasterTasks.find(task => task && (task.roomId === rId || (room && task.roomId === room.id)));
      if (t && t.parentAgentId) pId = String(t.parentAgentId).trim();
    }
    if (!pId && latestMasterGraph && Array.isArray(latestMasterGraph.nodes)) {
      const node = latestMasterGraph.nodes.find(n => n && n.id === rId);
      if (node && node.parentAgentId) pId = String(node.parentAgentId).trim();
    }

    let workerName = '하위 일꾼';
    let avatarIcon = ICONS.spark;
    let avatarCls = 'is-subtask';

    const parentCustomCfg = getAgentConfigById(pId);
    if (pId === EXPERT_VAULT_ROOM_ID) {
      workerName = '세컨브레인 일꾼';
      avatarIcon = ICONS.brain;
      avatarCls = 'is-vault';
    } else if (pId === EXPERT_CODING_ROOM_ID) {
      workerName = '봇개발 일꾼';
      avatarIcon = ICONS.terminal;
      avatarCls = 'is-coding';
    } else if (pId === CORE_ROOM_ID) {
      workerName = '마스터 일꾼';
      avatarIcon = ICONS.spark;
      avatarCls = 'is-subtask';
    } else if (parentCustomCfg) {
      workerName = `${parentCustomCfg.name || pId} 일꾼`;
      avatarIcon = `<span>${escapeHtml(parentCustomCfg.emoji || '🤖')}</span>`;
      avatarCls = 'is-subtask';
    }

    // 연결된 원장 태스크 조회 (있으면 작업 제목 확인 - 마우스 hover 툴팁용)
    const linkedTask = Array.isArray(latestMasterTasks)
      ? latestMasterTasks.find(t => t && (t.roomId === rId || (room && t.roomId === room.id)))
      : null;

    const rawTitle = String(
      (linkedTask && linkedTask.title) ||
      (room && room.title) ||
      ''
    ).trim();

    const isGeneric = !rawTitle ||
      rawTitle === '새 대화' ||
      rawTitle === '새 세션' ||
      rawTitle === '에이전트 세션' ||
      rawTitle === rId;

    // fullName은 발화자명 마우스 오버 시 상세 툴팁으로 사용됨
    const fullTooltip = (!isGeneric && rawTitle) ? `${workerName} (${rawTitle})` : workerName;

    return {
      name: workerName,
      fullName: fullTooltip,
      role: 'subtask',
      avatarCls: avatarCls,
      avatarIcon: avatarIcon,
      roleBadgeHtml: ''
    };
  }

  // 6. 일반 대화방 (사용자 개별 대화)
  return {
    name: '에이전트',
    fullName: '에이전트',
    role: 'general',
    avatarCls: '',
    avatarIcon: ICONS.spark,
    roleBadgeHtml: ''
  };
}

function isSubAgentSlotMessage(m) {
  if (!m || typeof m !== 'object') return false;
  return Boolean(
    m.channel === 'thread_bypass' ||
    m.isSlotPlaceholder ||
    m.bypassedFromRoomId ||
    (Array.isArray(m.steps) && m.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
  );
}

function getSubAgentBypassSummaryText(m) {
  if (!m || typeof m !== 'object') return '';
  if (typeof m.summaryText === 'string' && m.summaryText.trim()) {
    return m.summaryText.trim();
  }
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bStep && typeof bStep.summaryText === 'string' && bStep.summaryText.trim()) {
      return bStep.summaryText.trim();
    }
  }
  return '';
}

function buildSubAgentDetailsToggle(m, rawText, { className, closedLabel, openLabel, onToggle }) {
  const details = document.createElement('details');
  details.className = className;
  const summaryEl = document.createElement('summary');
  const detailsBody = document.createElement('div');
  detailsBody.className = 'sub-agent-details-body';
  detailsBody.innerHTML = formatMarkdown(rawText);

  const isExpanded = Boolean(m && m._expanded);
  details.open = isExpanded;
  summaryEl.textContent = isExpanded ? openLabel : closedLabel;
  if (onToggle) onToggle(isExpanded);

  details.addEventListener('toggle', () => {
    const isOpen = details.open;
    if (m) m._expanded = isOpen;
    summaryEl.textContent = isOpen ? openLabel : closedLabel;
    if (onToggle) onToggle(isOpen);
  });

  details.appendChild(summaryEl);
  details.appendChild(detailsBody);
  return details;
}

function populateCollapsibleSubAgentMarkdownDom(mdEl, m, rawMarkdown) {
  const text = String(rawMarkdown || '').trim();
  const summaryText = getSubAgentBypassSummaryText(m);
  const bodyLines = text ? text.split(/\r?\n/).filter(l => l.trim().length > 0) : [];
  const origMetaLabel = `${bodyLines.length.toLocaleString()}줄 · ${text.length.toLocaleString()}자`;
  mdEl.innerHTML = '';
  mdEl.classList.remove('is-expanded');

  if (summaryText) {
    const summaryDiv = document.createElement('div');
    summaryDiv.className = 'sub-agent-summary';
    summaryDiv.innerHTML = formatMarkdown(summaryText);
    mdEl.appendChild(summaryDiv);

    if (text && text !== summaryText) {
      mdEl.appendChild(buildSubAgentDetailsToggle(m, text, {
        className: 'sub-agent-details sub-agent-original-details',
        closedLabel: `원문 보기 (${origMetaLabel}) ▾`,
        openLabel: '원문 접기 ▴',
      }));
    }
    return;
  }

  if (bodyLines.length > 4 || text.length > 260) {
    const previewText = bodyLines.slice(0, 4).join('\n');
    const shortPreview = previewText.length > 420 ? `${previewText.slice(0, 420)}…` : previewText;
    const previewDiv = document.createElement('div');
    previewDiv.className = 'sub-agent-preview';
    previewDiv.innerHTML = formatMarkdown(shortPreview);
    mdEl.appendChild(previewDiv);

    mdEl.appendChild(buildSubAgentDetailsToggle(m, text, {
      className: 'sub-agent-details',
      closedLabel: `전체 보고 보기 (${origMetaLabel}) ▾`,
      openLabel: '전체 보고 접기 ▴',
      onToggle: (isOpen) => {
        mdEl.classList.toggle('is-expanded', isOpen);
        previewDiv.style.display = isOpen ? 'none' : '';
      },
    }));
  } else {
    mdEl.innerHTML = formatMarkdown(text);
  }
}

// ─── 주입된 전체 프롬프트 (Raw Prompt) 아코디언 빌더 ───
function buildRawPromptDetailsDom(rawPromptText, msgIdx) {
  const details = document.createElement('details');
  details.className = 'raw-prompt-details';
  const charCount = typeof rawPromptText === 'string' ? rawPromptText.length : 0;
  const lineCount = typeof rawPromptText === 'string' ? rawPromptText.split('\n').length : 0;
  details.innerHTML = `
    <summary class="raw-prompt-summary">
      <span class="raw-prompt-icon">${ICONS.spark || '✨'}</span>
      <span class="raw-prompt-label">주입된 전체 프롬프트 (Raw Prompt)</span>
      <span class="raw-prompt-count">${charCount.toLocaleString()}자 · ${lineCount.toLocaleString()}줄</span>
      <button type="button" class="btn xs ghost raw-prompt-copy-btn" onclick="copyRawPromptByIndex(${msgIdx}, event)" title="전체 프롬프트 복사">복사</button>
    </summary>
    <div class="raw-prompt-content">
      <pre class="raw-prompt-pre"><code>${escapeHtml(rawPromptText || '')}</code></pre>
    </div>
  `;
  return details;
}

function copyRawPromptByIndex(idx, ev) {
  if (ev) {
    ev.preventDefault();
    ev.stopPropagation();
  }
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  const textToCopy = (m && m.rawPrompt) || '';
  if (!textToCopy) {
    if (typeof showToast === 'function') showToast('복사할 프롬프트 원문이 없습니다.', 'warn');
    return;
  }
  navigator.clipboard.writeText(textToCopy).then(() => {
    if (typeof showToast === 'function') showToast('주입된 전체 프롬프트(Raw Prompt)가 복사되었습니다.', 'success');
  }).catch(() => {
    const ta = document.createElement('textarea');
    ta.value = textToCopy;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    if (typeof showToast === 'function') showToast('주입된 전체 프롬프트(Raw Prompt)가 복사되었습니다.', 'success');
  });
}

function extractSlotMetadata(m) {
  const childRoomId = getChildAgentRoomId(m);
  const headEffort = m.effort || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.effort ? serverStatus.effort : '');
  const agentInfo = getAssistantDisplayInfo(getCurrentRoom(), m);

  let targetThreadRoomId = m.bypassedFromRoomId || '';
  let targetThreadTaskId = m.slotTaskId || null;
  let targetThreadTitle = m.subagentTitle || '';
  let bypassStepObj = null;
  if (Array.isArray(m.steps)) {
    const bStep = m.steps.find(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass'));
    if (bStep) {
      bypassStepObj = bStep;
      if (!targetThreadRoomId) targetThreadRoomId = bStep.roomId || bStep.bypassedFromRoomId || '';
      if (!targetThreadTaskId) targetThreadTaskId = bStep.taskId || null;
      if (!targetThreadTitle) targetThreadTitle = bStep.title || '';
    }
  }
  const isBypassOrSlot = Boolean(
    m.channel === 'thread_bypass' ||
    m.isSlotPlaceholder ||
    bypassStepObj ||
    m.bypassedFromRoomId
  );
  const slotOrderNum = (typeof m._slotOrder === 'number' && m._slotOrder > 0) ? m._slotOrder : 0;
  const subRoom = childRoomId ? getRoomById(childRoomId) : null;
  const subRoomTitle = (subRoom && subRoom.title) || (targetThreadTitle || childRoomId || '');
  const effectiveThreadRoomId = targetThreadRoomId || childRoomId || '';
  const effectiveThreadTitle = targetThreadTitle || subRoomTitle || agentInfo.name;

  const showHeaderThreadBtn = Boolean(effectiveThreadRoomId && (isBypassOrSlot || agentInfo.role !== 'master'));
  const threadBtnHtml = showHeaderThreadBtn
    ? `<button type="button" class="btn sm ghost btn-open-thread-inline" onclick="event.stopPropagation();openThreadPanel('${escapeHtml(targetThreadTaskId || '')}', '${escapeHtml(effectiveThreadRoomId)}', '${escapeHtml(effectiveThreadTitle)}')" title="우측 스레드 패널에서 실행 단계 및 로그 보기"><svg class="i" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg><span>스레드</span></button>`
    : '';

  let slotStatusPillHtml = '';
  let slotStatusText = '';
  let isSlotPending = false;
  let isErr = false;
  if (isBypassOrSlot) {
    let childLive = childRoomId && typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
    const hasServerActive = Boolean(typeof serverStatus !== 'undefined' && serverStatus && Array.isArray(serverStatus.activeRuns));
    const isChildServerRunning = hasServerActive && Boolean(childRoomId) && serverStatus.activeRuns.some(r => r && (r.roomId === childRoomId || r.id === childRoomId));
    let matchedTask = null;
    if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
      if (targetThreadTaskId) {
        matchedTask = latestMasterTasks.find(t => t && t.id === targetThreadTaskId) || null;
      }
      if (!matchedTask && childRoomId) {
        for (let ti = latestMasterTasks.length - 1; ti >= 0; ti--) {
          const t = latestMasterTasks[ti];
          if (t && t.roomId === childRoomId) {
            matchedTask = t;
            break;
          }
        }
      }
    }
    const taskSt = matchedTask ? String(matchedTask.status || '').toLowerCase() : '';
    const subRoomSt = subRoom ? String(subRoom.status || '').toLowerCase() : '';
    const isTaskTerminal = ['done', 'completed', 'failed', 'error', 'cancelled', 'stalled', 'superseded'].includes(taskSt);
    const isRoomTerminal = ['completed', 'failed', 'error', 'cancelled'].includes(subRoomSt);
    const rawCreated = Number(m.createdAt || 0);
    const createdMs = rawCreated > 0 ? (rawCreated < 1e12 ? rawCreated * 1000 : rawCreated) : 0;
    const isSlotAgedOut = hasServerActive && Boolean(childRoomId) && (!bypassStepObj || bypassStepObj.status !== 'queued') && createdMs > 0 && (Date.now() - createdMs > 10000);
    if (childLive && childLive.isRunning && !isChildServerRunning && (isTaskTerminal || isRoomTerminal)) {
      const keepOpt = typeof isOptimisticRunPending === 'function' && isOptimisticRunPending(childLive);
      if (!keepOpt) {
        if (typeof clearRoomLiveState === 'function') clearRoomLiveState(childRoomId, { markTerminal: true });
        else childLive.isRunning = false;
      }
    }
    const isChildLiveRunning = Boolean(childLive && childLive.isRunning);
    const isAuthoritativelyFinished = !isChildLiveRunning && !isChildServerRunning && (isTaskTerminal || isRoomTerminal || isSlotAgedOut);

    isSlotPending = !String(m.text || '').trim() && !isAuthoritativelyFinished && (
      Boolean(m.isSlotPlaceholder) ||
      (bypassStepObj && (bypassStepObj.isSlotPlaceholder || bypassStepObj.status === 'running' || bypassStepObj.status === 'queued')) ||
      isChildLiveRunning
    );
    isErr = Boolean(
      m.isError ||
      (bypassStepObj && (bypassStepObj.status === 'error' || bypassStepObj.status === 'failed' || bypassStepObj.status === 'cancelled' || bypassStepObj.status === 'lost')) ||
      ['failed', 'error', 'cancelled', 'stalled'].includes(taskSt) ||
      (!isChildLiveRunning && !isChildServerRunning && ['failed', 'error', 'cancelled'].includes(subRoomSt)) ||
      (typeof m.text === 'string' && (m.text.startsWith('⚠️') || m.text.startsWith('🛑')))
    );
    if (isSlotPending) {
      const isQ = bypassStepObj && bypassStepObj.status === 'queued' && !isChildLiveRunning;
      slotStatusText = isQ ? '대기 중' : '실행 중';
      slotStatusPillHtml = `<span class="model-tag slot-status-pill ${isQ ? 'is-queued' : 'is-running'}"><span class="slot-spin-dot"></span><span class="slot-status-label">${slotStatusText}</span></span>`;
    } else if (isErr) {
      slotStatusText = '중단/오류';
      slotStatusPillHtml = `<span class="model-tag slot-status-pill is-error"><span class="slot-status-label">중단/오류</span></span>`;
    } else {
      slotStatusText = '완료';
    }
  }

  const toolSteps = filterToolSteps(m.steps);
  let displayBody = (m.text || '').trim();
  if (displayBody === '(도구 실행 완료)' || displayBody === '(도구 실행이 완료되었습니다)') {
    displayBody = '';
  }
  const isErrorMsg = Boolean(m.isError || (typeof m.text === 'string' && (m.text.startsWith('⚠️') || m.text.startsWith('🛑'))));

  return {
    childRoomId,
    headEffort,
    agentInfo,
    targetThreadRoomId,
    targetThreadTaskId,
    targetThreadTitle,
    bypassStepObj,
    isBypassOrSlot,
    slotOrderNum,
    effectiveThreadRoomId,
    effectiveThreadTitle,
    threadBtnHtml,
    slotStatusPillHtml,
    slotStatusText,
    isSlotPending,
    isErr,
    toolSteps,
    displayBody,
    isErrorMsg
  };
}

function buildSlotStepsDetailsDom(toolSteps, targetRoomOrId = null) {
  if (!Array.isArray(toolSteps) || toolSteps.length === 0) return null;
  const devTarget = targetRoomOrId || (typeof getCurrentRoom === 'function' ? getCurrentRoom() : null);
  if (typeof isDevTaskRoom === 'function' && !isDevTaskRoom(devTarget)) return null;
  const thinkingCount = toolSteps.filter(s => s && s.kind === 'thinking').length;
  const toolCount = toolSteps.length - thinkingCount;
  let labelText = `${toolSteps.length} tools`;
  if (thinkingCount > 0 && toolCount === 0) {
    labelText = 'thinking';
  } else if (thinkingCount > 0 && toolCount > 0) {
    labelText = `thinking + ${toolCount} tools`;
  }
  const stepsIconSvg = (thinkingCount > 0 && toolCount === 0) ? (ICONS.brain || ICONS.spark) : ICONS.tool;
  const stepsDetails = document.createElement('details');
  stepsDetails.className = 'steps';
  stepsDetails.innerHTML = `
    <summary><span class="steps-icon">${stepsIconSvg}</span>${ICONS.chevRight}<span>${labelText}</span></summary>
    <div class="steps-list">${toolSteps.map(s => `<details class="step">${buildStepItemHtml(s, true)}</details>`).join('')}</div>
  `;
  return stepsDetails;
}

function buildSlotBodyDom(m, meta, isNested = false) {
  const { childRoomId, targetThreadTitle, bypassStepObj, isBypassOrSlot, isSlotPending, toolSteps, displayBody, isErrorMsg } = meta;

  if (displayBody && !isErrorMsg) {
    const md = document.createElement('div');
    md.className = 'md' + (isBypassOrSlot ? ' sub-agent-md' : '') + (childRoomId ? ' is-child-clickable' : '');
    if (childRoomId) {
      const subRoom = getRoomById(childRoomId);
      const subRoomTitle = (subRoom && subRoom.title) || (targetThreadTitle || childRoomId);
      md.setAttribute('title', `클릭 시 [${subRoomTitle}] 채팅방으로 이동`);
      if (isNested) {
        md.addEventListener('click', (ev) => handleSafeChildRoomNavigation(ev, childRoomId));
      }
    }
    if (isBypassOrSlot && !m.isHtml) {
      populateCollapsibleSubAgentMarkdownDom(md, m, displayBody);
    } else {
      md.innerHTML = m.isHtml ? displayBody : formatMarkdown(displayBody);
    }
    return md;
  }

  if (isErrorMsg) {
    const errCard = document.createElement('div');
    errCard.className = 'msg-error-card is-compact';
    let errCategory = '실행 오류';
    if (displayBody.includes('서버 재시작')) errCategory = '서버 재시작';
    else if (displayBody.includes('중단')) errCategory = '작업 중단';
    else if (displayBody.includes('기동 실패')) errCategory = '에이전트 기동 실패';
    else if (displayBody.includes('세션')) errCategory = '세션 만료/오류';
    else if (displayBody.includes('취소')) errCategory = '사용자 취소';

    const lastStep = toolSteps && toolSteps.length > 0 ? toolSteps[toolSteps.length - 1] : null;
    let stepDiag = '';
    if (lastStep) {
      stepDiag = `마지막 도구 단계: [${lastStep.tool || lastStep.kind || 'tool'}] ${lastStep.title || ''}\n상태: ${lastStep.status || 'unknown'}`;
      if (lastStep.detail) stepDiag += `\n상세: ${String(lastStep.detail).slice(0, 300)}`;
    }

    const catSubHtml = (errCategory && errCategory !== '작업 중단')
      ? `<span class="msg-error-cat">${escapeHtml(errCategory)}</span>`
      : '';
    errCard.innerHTML = `
      <details class="msg-error-details">
        <summary class="msg-error-summary">
          <span class="msg-error-dot"></span>
          <span class="msg-error-label">작업 중단</span>
          ${catSubHtml}
          <span class="msg-error-chev">${ICONS.chevDown || '▾'}</span>
        </summary>
        <div class="msg-error-body">
          <div class="msg-card-desc">${displayBody ? formatMarkdown(displayBody) : '작업 실행 중 예외가 발생하거나 비정상적으로 중단되었습니다.'}</div>
          <pre class="msg-error-diag">${escapeHtml([
            `• 원인 분류: ${errCategory}`,
            m.session_id || m.sessionId ? `• 세션 ID: ${m.session_id || m.sessionId}` : '',
            m.model ? `• 사용 모델: ${m.model}` : '',
            stepDiag ? `• ${stepDiag}` : '',
            `• 조치 안내: 네트워크/로그 확인 후 '다시 질문하기' 버튼을 누르거나 ➕ 새 대화로 시작해 보세요.`
          ].filter(Boolean).join('\n'))}</pre>
        </div>
      </details>
    `;
    return errCard;
  }

  if (!displayBody && isBypassOrSlot) {
    const childLive = childRoomId && typeof roomLiveStates !== 'undefined' ? roomLiveStates[childRoomId] : null;
    if (!isSlotPending) {
      const doneCard = document.createElement('div');
      doneCard.className = 'msg-slot-placeholder is-completed' + (childRoomId ? ' is-child-clickable' : '');
      if (childRoomId) {
        doneCard.setAttribute('data-child-room-id', childRoomId);
        doneCard.addEventListener('click', (ev) => {
          ev.stopPropagation();
          handleSafeChildRoomNavigation(ev, childRoomId);
        });
      }
      doneCard.innerHTML = `
        <div class="slot-placeholder-top">
          <span class="slot-live-feed-text">하위 작업이 완료되었습니다. 스레드에서 결과를 확인하세요.</span>
        </div>
      `;
      return doneCard;
    }
    const liveFeed = (childLive && childLive.isRunning && childLive.feed)
      ? childLive.feed
      : ((bypassStepObj && bypassStepObj.reason) || '하위 에이전트가 작업을 실행하고 있습니다…');
    const instPreview = (bypassStepObj && bypassStepObj.instructionPreview) ? String(bypassStepObj.instructionPreview).trim() : '';
    const isReusedSlot = Boolean(bypassStepObj && bypassStepObj.reused);
    const slotCard = document.createElement('div');
    slotCard.className = 'msg-slot-placeholder' + (childRoomId ? ' is-child-clickable' : '');
    if (childRoomId) {
      slotCard.setAttribute('data-child-room-id', childRoomId);
      slotCard.addEventListener('click', (ev) => {
        ev.stopPropagation();
        handleSafeChildRoomNavigation(ev, childRoomId);
      });
    }
    slotCard.innerHTML = `
      <div class="slot-placeholder-top">
        <span class="spinner sm"></span>
        <span class="slot-live-feed-text shimmer">${escapeHtml(liveFeed)}</span>
        ${isReusedSlot ? `<span class="slot-reused-tag" title="기존 하위 대화방 맥락을 이어받아 실행 중">기존 맥락 이어하기</span>` : ''}
      </div>
      ${instPreview ? `<div class="slot-instruction-preview">${escapeHtml(instPreview)}</div>` : ''}
      <div class="slot-skeleton-bars" aria-hidden="true">
        <div class="skeleton-shimmer skeleton-line" style="width: 88%; height: 12px;"></div>
        <div class="skeleton-shimmer skeleton-line" style="width: 62%; height: 12px;"></div>
      </div>
    `;
    return slotCard;
  }

  const emptyCard = document.createElement('div');
  emptyCard.className = 'msg-empty-card';
  const hasTools = toolSteps && toolSteps.length > 0;
  emptyCard.innerHTML = `
    <div class="msg-card-head">
      <span class="card-icon">⚠️</span>
      <span>${hasTools ? '답변 텍스트 미작성' : '응답 없음 (빈 응답)'}</span>
      <span class="card-badge">${hasTools ? '도구 실행만 완료됨' : '출력 누락'}</span>
    </div>
    <div class="msg-card-desc">
      ${hasTools
        ? '도구 실행은 모두 완료되었으나 모델이 최종 응답 텍스트를 작성하지 않고 종료했습니다. 위 도구 단계 카드를 펼쳐 실행 결과를 확인하실 수 있습니다.'
        : '모델 프로세스는 정상 종료되었으나 반환된 텍스트 응답이 비어 있습니다.'}
    </div>
    <details class="msg-card-details">
      <summary>🔍 원인 분석 및 재시도 안내</summary>
      <pre>${escapeHtml([
        `• 사유: ${hasTools ? '모델이 도구 호출 후 최종 응답을 출력하지 않고 종료됨' : '세션 응답 누락 또는 프로세스 조기 종료'}`,
        m.session_id || m.sessionId ? `• 세션 ID: ${m.session_id || m.sessionId}` : '',
        m.model ? `• 사용 모델: ${m.model}` : '',
        `• 해결 방법: 하단 '다시 질문하기'를 클릭해 재전송하거나, ➕ 새 대화를 생성하여 질문해 보세요.`
      ].filter(Boolean).join('\n'))}</pre>
    </details>
  `;
  return emptyCard;
}

function buildNestedSubAgentSlotDom(m, idx) {
  const meta = extractSlotMetadata(m);
  const {
    childRoomId, agentInfo, targetThreadTaskId, slotOrderNum,
    threadBtnHtml, slotStatusPillHtml, isSlotPending, isErr, toolSteps
  } = meta;

  const card = document.createElement('div');
  const statusCls = isSlotPending ? 'is-pending' : (isErr ? 'is-error' : 'is-done');
  card.className = `nested-sub-agent-card ${statusCls}`;
  if (isSlotPending) {
    card.classList.add('is-running-chat');
  }
  card.setAttribute('data-msg-idx', String(idx));
  if (childRoomId) {
    card.setAttribute('data-child-room-id', childRoomId);
  }
  if (slotOrderNum > 0) {
    card.setAttribute('data-slot-order', String(slotOrderNum));
  }
  if (targetThreadTaskId) {
    card.setAttribute('data-task-id', String(targetThreadTaskId));
  }

  const head = document.createElement('div');
  head.className = 'nested-sub-agent-head';
  head.innerHTML = `<span class="assistant-avatar ${agentInfo.avatarCls || ''}">${safeAvatarIcon(agentInfo.avatarIcon)}</span><span class="assistant-name" title="${escapeHtml(agentInfo.fullName)}">${escapeHtml(agentInfo.name)}</span>${slotStatusPillHtml}${buildMsgTimeHtml(m.createdAt)}${threadBtnHtml}`;
  card.appendChild(head);

  const curRoomForSteps = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const stepsDetails = buildSlotStepsDetailsDom(toolSteps, childRoomId || curRoomForSteps);
  if (stepsDetails) {
    card.appendChild(stepsDetails);
  }

  const bodyEl = buildSlotBodyDom(m, meta, true);
  if (bodyEl) {
    card.appendChild(bodyEl);
  }
  return card;
}

function isShortDelegationNoticeText(text) {
  const rawText = String(text || '').trim();
  if (!rawText) return false;
  const nonEmptyLines = rawText.split(/\r?\n/).filter(line => line.trim().length > 0).length;
  return rawText.length <= 160 && nonEmptyLines <= 2;
}

function isDelegationAckCandidate(m, meta) {
  if (!m || typeof m !== 'object' || !meta) return false;
  if (meta.isBypassOrSlot || isSubAgentReportMessage(m) || meta.isErrorMsg) return false;
  const role = meta.agentInfo && meta.agentInfo.role;
  const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  const isOrchSender = role === 'master' || Boolean(curRoom && typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(curRoom.id));
  if (!isOrchSender) return false;
  return isShortDelegationNoticeText(meta.displayBody || m.text || '');
}

function isMasterDelegationAckMessage(m, meta, hasLinkedSlot = false) {
  if (!isDelegationAckCandidate(m, meta)) return false;
  if (hasLinkedSlot) return true;
  if (m.turnType === 'delegation_ack') return true;
  if (Array.isArray(m.delegatedRooms) && m.delegatedRooms.length > 0) return true;
  if (Array.isArray(m.delegated_rooms) && m.delegated_rooms.length > 0) return true;
  if (typeof extractDelegatedRoomsFromSteps === 'function' && extractDelegatedRoomsFromSteps(m.steps).length > 0) return true;
  return false;
}

function attachNestedSlotToRow(targetRow, slotCardEl) {
  if (!targetRow || !slotCardEl) return;
  if (typeof targetRow.getAttribute === 'function' && targetRow.getAttribute('data-can-delegation-ack') === '1') {
    targetRow.classList.add('is-delegation-ack');
  }
  let dock = targetRow.querySelector('#live-sub-agent-dock');
  if (!dock) {
    let bubbleEl = targetRow.querySelector(':scope > .md');
    if (!bubbleEl) {
      bubbleEl = document.createElement('div');
      bubbleEl.className = 'md is-slot-host';
      const actionsEl = targetRow.querySelector(':scope > .msg-actions');
      if (actionsEl) {
        targetRow.insertBefore(bubbleEl, actionsEl);
      } else {
        targetRow.appendChild(bubbleEl);
      }
    }
    dock = bubbleEl.querySelector(':scope > .sub-agent-dock');
    if (!dock) {
      dock = document.createElement('div');
      dock.className = 'sub-agent-dock';
      bubbleEl.appendChild(dock);
    }
  }
  dock.appendChild(slotCardEl);
}

function buildMessageRowDom(m, idx, qOrder = 0) {
  if (m.isHtml && typeof m.text === 'string' && m.text.includes('welcome-box')) return null;
  const sender = m.sender || m.role || 'assistant';
  const isSubAgent = isSubAgentReportMessage(m);
  const isQueued = Boolean((sender === 'user' || isSubAgent) && m.queued);
  const row = document.createElement('div');
  row.className = 'msg ' + (isSubAgent ? 'assistant sub-agent' : sender)
    + (isQueued ? ' queued' : '')
    + (!isSubAgent && (m.isError || (typeof m.text === 'string' && m.text.startsWith('⚠️'))) ? ' error' : '');
  row.setAttribute('data-msg-idx', String(idx));
  if (m && m.id) {
    row.setAttribute('data-msg-id', String(m.id));
  }

  if (isSubAgent) {
    const parsed = parseSubAgentReport(m);
    const childRoomId = getChildAgentRoomId(m, parsed);
    if (parsed.statusKind === 'error') {
      row.classList.add('is-error');
    }
    const curRoomForSteps = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
    const isDevMsg = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(childRoomId || curRoomForSteps) : false;
    row.setAttribute('data-task-mode', isDevMsg ? 'dev' : 'non-dev');
    if (childRoomId) {
      row.setAttribute('data-child-room-id', childRoomId);
    }
    if (isDelegationAckCandidate(m, meta)) {
      row.setAttribute('data-can-delegation-ack', '1');
      if (isMasterDelegationAckMessage(m, meta, false)) {
        row.classList.add('is-delegation-ack');
      }
    }
    if (isQueued) {
      row.appendChild(buildQueueStatusTagDom(idx, qOrder || m.queuePos || 1));
    }

    const head = document.createElement('div');
    head.className = 'assistant-head';
    const avatarErrCls = parsed.statusKind === 'error' ? ' is-error' : '';
    const tagTitleAttr = parsed.badgeTitle ? ` title="${escapeHtml(parsed.badgeTitle)}"` : '';
    const matchedSubRoom = (childRoomId && getRoomById(childRoomId)) || (parsed.roomId ? getRoomById(parsed.roomId) : (parsed.roomTitle ? findChatRoom(parsed.roomTitle) : null));
    const navSubTarget = childRoomId || (matchedSubRoom && matchedSubRoom.id) || parsed.roomId || (matchedSubRoom ? matchedSubRoom.title : (findChatRoom(parsed.roomTitle) ? parsed.roomTitle : ''));
    const displaySubTitle = parsed.roomTitle || (matchedSubRoom && matchedSubRoom.title) || navSubTarget;
    const roomChipHtml = navSubTarget
      ? `<button type="button" class="sub-agent-room-btn" onclick="event.stopPropagation(); openSubSessionChip('${escapeHtml(navSubTarget)}', '${escapeHtml(displaySubTitle)}');" title="클릭 시 [${escapeHtml(displaySubTitle)}] 스레드 미리보기 열기">${escapeHtml(displaySubTitle)}<span class="child-nav-hint">↗</span></button>`
      : `<span style="font-weight:600;">${escapeHtml(parsed.roomTitle || '하위 에이전트')}</span>`;
    head.innerHTML = `<span class="assistant-avatar sub-agent-avatar${avatarErrCls}">${ICONS.spark}</span>${roomChipHtml}<span class="model-tag sub-agent-tag is-${parsed.statusKind}"${tagTitleAttr}>${escapeHtml(parsed.metaBadge)}</span>${buildMsgTimeHtml(m.createdAt)}`;
    row.appendChild(head);

    const md = document.createElement('div');
    md.className = 'md sub-agent-md';
    populateCollapsibleSubAgentMarkdownDom(md, m, parsed.bodyMarkdown);
    row.appendChild(md);

    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    actions.innerHTML = `
      <button class="icon-btn" onclick="copyMessageByIndex(${idx})" title="보고 복사">${ICONS.copy}</button>
      <button class="icon-btn" onclick="speakMessageByIndex(${idx})" title="음성으로 듣기">${ICONS.volume}</button>
      ${!isQueued ? `<button class="icon-btn danger" onclick="deleteMessageByIndex(${idx})" title="보고 삭제" aria-label="보고 삭제">${ICONS.trash}</button>` : ''}
    `;
    row.appendChild(actions);
  } else if (sender === 'user') {
    if (m.channel === 'orchestrator') {
      const curRoom = (m && m.roomId ? getRoomById(m.roomId) : getCurrentRoom());
      let pId = String((curRoom && curRoom.parentAgentId) || (m && m.parentAgentId) || '').trim();
      if (!pId && curRoom && Array.isArray(latestMasterTasks)) {
        const t = latestMasterTasks.find(task => task && task.roomId === curRoom.id);
        if (t && t.parentAgentId) pId = String(t.parentAgentId).trim();
      }
      let orchLabel = '마스터 에이전트 지시';
      let orchCls = '';
      const parentCfg = getAgentConfigById(pId);
      if (pId === EXPERT_CODING_ROOM_ID) {
        orchLabel = '봇개발 전문가 지시';
        orchCls = ' is-coding';
      } else if (pId === EXPERT_VAULT_ROOM_ID) {
        orchLabel = '세컨브레인 전문가 지시';
        orchCls = ' is-vault';
      } else if (parentCfg) {
        orchLabel = `${parentCfg.name || pId} 지시`;
      }
      const orchTag = document.createElement('div');
      orchTag.className = 'orch-msg-tag' + orchCls;
      orchTag.innerHTML = `<span>${escapeHtml(orchLabel)}</span>`;
      row.appendChild(orchTag);
    }
    if (isQueued) {
      row.appendChild(buildQueueStatusTagDom(idx, qOrder || m.queuePos || 1));
    }

    if (m.attachments && m.attachments.length > 0) {
      const attWrap = document.createElement('div');
      attWrap.className = 'msg-attachments';
      attWrap.innerHTML = m.attachments.map(att => {
        const fileUrl = att.url || (att.savedName ? `/api/attachments/${att.savedName}` : '');
        const isImg = (att.type && att.type.startsWith('image/')) || (fileUrl && fileUrl.match(/\.(png|jpe?g|gif|webp|bmp|svg)$/i));
        if (isImg && fileUrl) {
          return `
            <div class="msg-attachment-item" onclick="openImageLightbox('${escapeHtml(fileUrl)}', this)" title="${escapeHtml(att.name || '이미지')}">
              <img src="${escapeHtml(fileUrl)}" alt="${escapeHtml(att.name || '이미지')}" loading="lazy">
            </div>
          `;
        }
        return `
          <a class="msg-attachment-item" href="${escapeHtml(fileUrl)}" target="_blank" style="padding:8px 12px;font-size:13px;color:var(--accent);text-decoration:none;">
            📎 ${escapeHtml(att.name || '첨부파일')}
          </a>
        `;
      }).join('');
      row.appendChild(attWrap);
    }

    if (m.text || !(m.attachments && m.attachments.length > 0)) {
      const msgText = m.text || '';
      const lineCount = msgText ? msgText.split('\n').length : 0;
      const isLongBubble = msgText.length > 260 || lineCount > 6;
      const b = document.createElement('div');
      if (!isLongBubble) {
        b.className = 'bubble';
        b.textContent = msgText;
      } else {
        const expanded = Boolean(m._expanded);
        b.className = `bubble is-collapsible ${expanded ? 'is-expanded' : 'is-collapsed'}`;
        const bodyEl = document.createElement('div');
        bodyEl.className = 'bubble-text-body';
        bodyEl.textContent = msgText;
        const summaryLabel = `전체 보기 (${msgText.length.toLocaleString()}자 · ${lineCount.toLocaleString()}줄) ▾`;

        const topToggleBtn = document.createElement('button');
        topToggleBtn.type = 'button';
        topToggleBtn.className = 'bubble-expand-btn is-top';
        topToggleBtn.textContent = '접기 ▴';

        const bottomToggleBtn = document.createElement('button');
        bottomToggleBtn.type = 'button';
        bottomToggleBtn.className = 'bubble-expand-btn is-bottom';
        bottomToggleBtn.textContent = expanded ? '접기 ▴' : summaryLabel;

        const setBubbleExpanded = (nextExpanded) => {
          m._expanded = nextExpanded;
          b.classList.toggle('is-expanded', nextExpanded);
          b.classList.toggle('is-collapsed', !nextExpanded);
          bottomToggleBtn.textContent = nextExpanded ? '접기 ▴' : summaryLabel;
        };

        const onToggleClick = (ev) => {
          ev.stopPropagation();
          setBubbleExpanded(!m._expanded);
        };
        topToggleBtn.addEventListener('click', onToggleClick);
        bottomToggleBtn.addEventListener('click', onToggleClick);
        b.addEventListener('click', () => {
          if (!m._expanded) {
            setBubbleExpanded(true);
          }
        });

        b.appendChild(topToggleBtn);
        b.appendChild(bodyEl);
        b.appendChild(bottomToggleBtn);
      }
      row.appendChild(b);
    }

    if (typeof isShowRawPromptEnabled === 'function' && isShowRawPromptEnabled() && m.rawPrompt) {
      row.appendChild(buildRawPromptDetailsDom(m.rawPrompt, idx));
    }

    const uFooter = document.createElement('div');
    uFooter.className = 'msg-user-footer';
    const uActions = document.createElement('div');
    uActions.className = 'msg-actions';
    uActions.innerHTML = `
      <button class="icon-btn" onclick="copyMessageByIndex(${idx})" title="질문 복사">${ICONS.copy}</button>
      <button class="icon-btn" onclick="editMessageToInputByIndex(${idx})" title="입력창으로 가져와 수정">${ICONS.edit}</button>
      ${isQueued
        ? `<button class="icon-btn" onclick="cancelQueuedMessageByIndex(${idx})" title="대기 취소">${ICONS.close}</button>`
        : `<button class="icon-btn" onclick="retryMessageByIndex(${idx})" title="다시 질문하기">${ICONS.refresh}</button>
           <button class="icon-btn danger" onclick="deleteMessageByIndex(${idx})" title="질문 삭제" aria-label="질문 삭제">${ICONS.trash}</button>`}
    `;
    uFooter.appendChild(uActions);
    const uTimeHtml = buildMsgTimeHtml(m.createdAt);
    if (uTimeHtml) {
      uFooter.insertAdjacentHTML('beforeend', uTimeHtml);
    }
    row.appendChild(uFooter);
  } else {
    const meta = extractSlotMetadata(m);
    const {
      childRoomId, headEffort, agentInfo, targetThreadTaskId, isBypassOrSlot,
      slotOrderNum, threadBtnHtml, slotStatusPillHtml, slotStatusText, isSlotPending, toolSteps
    } = meta;

    const curRoomForSteps = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
    const isDevMsg = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(childRoomId || curRoomForSteps) : false;
    row.setAttribute('data-task-mode', isDevMsg ? 'dev' : 'non-dev');
    if (childRoomId) {
      row.setAttribute('data-child-room-id', childRoomId);
    }
    if (isDelegationAckCandidate(m, meta)) {
      row.setAttribute('data-can-delegation-ack', '1');
      if (isMasterDelegationAckMessage(m, meta, false)) {
        row.classList.add('is-delegation-ack');
      }
    }

    const head = document.createElement('div');
    head.className = 'assistant-head';
    if (isBypassOrSlot) {
      row.classList.add('sub-agent-slot-row');
      if (isSlotPending) {
        row.classList.add('is-running-chat');
      }
      if (slotOrderNum > 0) {
        row.setAttribute('data-slot-order', String(slotOrderNum));
      }
      if (targetThreadTaskId) {
        row.setAttribute('data-task-id', String(targetThreadTaskId));
      }
    }

    const headMetaParts = [];
    if (agentInfo.fullName) headMetaParts.push(agentInfo.fullName);
    if (slotOrderNum > 0) headMetaParts.push(`#${slotOrderNum}`);
    if (slotStatusText) headMetaParts.push(slotStatusText);
    if (m.model) headMetaParts.push(`${m.model}${headEffort ? ` (${headEffort})` : ''}`);
    const avatarMetaText = headMetaParts.join(' · ');
    const avatarTitleAttr = avatarMetaText ? ` title="${escapeHtml(avatarMetaText)}"` : '';
    const avatarClickAttr = avatarMetaText ? ` onclick="event.stopPropagation(); if (typeof showToast === 'function') showToast(this.getAttribute('title'), 'info');" style="cursor:pointer;"` : '';

    head.innerHTML = `<span class="assistant-avatar ${agentInfo.avatarCls || ''}"${avatarTitleAttr}${avatarClickAttr}>${safeAvatarIcon(agentInfo.avatarIcon)}</span><span class="assistant-name" title="${escapeHtml(agentInfo.fullName)}">${escapeHtml(agentInfo.name)}</span>${agentInfo.roleBadgeHtml}${slotStatusPillHtml}${buildMsgTimeHtml(m.createdAt)}${threadBtnHtml}`;
    row.appendChild(head);

    const stepsDetails = buildSlotStepsDetailsDom(toolSteps, childRoomId || curRoomForSteps);
    if (stepsDetails) {
      row.appendChild(stepsDetails);
    }

    const bodyEl = buildSlotBodyDom(m, meta, false);
    if (bodyEl) {
      row.appendChild(bodyEl);
    }

    // 메시지 하단에 별도로 표시되던 하위 채팅 영역 제거 (본문 내 채팅 링크 칩으로 상태 통합)

    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    const metaParts = [];
    if (m.model) {
      const effortVal = m.effort || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.effort ? serverStatus.effort : '');
      metaParts.push(effortVal ? `${m.model} (${effortVal})` : m.model);
    }
    if (m.elapsedSeconds) metaParts.push(`${m.elapsedSeconds}s`);
    actions.innerHTML = `
      <button class="icon-btn" onclick="copyMessageByIndex(${idx})" title="답변 복사">${ICONS.copy}</button>
      <button class="icon-btn" onclick="speakMessageByIndex(${idx})" title="음성으로 듣기">${ICONS.volume}</button>
      <button class="icon-btn" onclick="retryMessageByIndex(${idx})" title="다시 생성">${ICONS.refresh}</button>
      <button class="icon-btn" onclick="replyToMessageByIndex(${idx})" title="이 대화에 이어서 답장" aria-label="이어서 답장"><svg class="i" viewBox="0 0 24 24"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg></button>
      <button class="icon-btn danger" onclick="deleteMessageByIndex(${idx})" title="답변 삭제" aria-label="답변 삭제">${ICONS.trash}</button>
      ${metaParts.length ? `<span class="msg-meta">${escapeHtml(metaParts.join(' · '))}</span>` : ''}
    `;
    row.appendChild(actions);
  }

  return row;
}

function replyToMessageByIndex(idx) {
  const room = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  if (!m) return;
  const msgEl = document.querySelector(`.msg[data-msg-idx="${idx}"]`);
  const turnEl = msgEl ? msgEl.closest('.chat-turn-container') : null;
  const turnId = turnEl ? turnEl.getAttribute('data-turn-id') : '';
  const gid = (m.groupId || m.group_id) || (turnEl ? turnEl.getAttribute('data-group-id') : '') || turnId;
  const preview = (turnEl ? turnEl.getAttribute('data-turn-preview') : '') || String(m.text || '').trim();
  if (gid && typeof setReplyContext === 'function') {
    setReplyContext(gid, preview, turnId);
  }
}

// ─── 턴 아코디언 컨테이너 상태 관리 ───
window._roomTurnCollapsedMap = window._roomTurnCollapsedMap || {};
window._roomTurnLastSeenAtMap = window._roomTurnLastSeenAtMap || {};

const TURN_AUTO_COLLAPSE_MS = 60 * 60 * 1000;

function isTurnCollapsed(roomId, turnId, lastCreatedAt = null) {
  if (!roomId || !turnId) return false;
  const key = `${roomId}__${turnId}`;
  const lastMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(lastCreatedAt)
    : Number(lastCreatedAt);
  const isRecent = (lastMs > 0 && (Date.now() - lastMs) < TURN_AUTO_COLLAPSE_MS);
  const prevSeenMs = window._roomTurnLastSeenAtMap[key] || 0;

  if (lastMs > 0 && lastMs > prevSeenMs) {
    window._roomTurnLastSeenAtMap[key] = lastMs;
    // 최근(30분 이내) 새 메시지가 인입/병합되어 lastCreatedAt이 갱신된 경우에만 과거 접힘 캐시를 펼침으로 리셋
    if (prevSeenMs > 0 && isRecent && window._roomTurnCollapsedMap[key] === true) {
      window._roomTurnCollapsedMap[key] = false;
      return false;
    }
  }

  if (Object.prototype.hasOwnProperty.call(window._roomTurnCollapsedMap, key)) {
    return Boolean(window._roomTurnCollapsedMap[key]);
  }
  if (lastMs > 0 && (Date.now() - lastMs) >= TURN_AUTO_COLLAPSE_MS) {
    return true;
  }
  return false;
}

function setTurnCollapsed(roomId, turnId, collapsed) {
  if (!roomId || !turnId) return;
  const key = `${roomId}__${turnId}`;
  window._roomTurnCollapsedMap[key] = Boolean(collapsed);
}

function toggleTurnAccordion(roomId, turnId, options = {}) {
  if (!roomId || !turnId) return;
  const turnEl = document.getElementById(`turn-${turnId}`);
  const lastTs = turnEl ? turnEl.getAttribute('data-last-created-at') : null;
  const next = !isTurnCollapsed(roomId, turnId, lastTs);
  setTurnCollapsed(roomId, turnId, next);
  if (turnEl) {
    turnEl.classList.toggle('is-collapsed', next);
    const summary = turnEl.querySelector('.turn-collapsed-summary');
    if (summary) {
      summary.style.display = next ? 'flex' : 'none';
    }
    const btn = turnEl.querySelector('.btn-turn-accordion-toggle');
    if (btn) {
      btn.setAttribute('aria-expanded', String(!next));
      btn.setAttribute('aria-label', next ? '대화 펼치기' : '대화 접기');
      const chevIcon = next ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
      btn.innerHTML = chevIcon;
      if (document.activeElement === btn && !btn.matches(':focus-visible')) {
        btn.blur();
      }
    }
    if (next && options && options.scrollToHeader) {
      const container = document.getElementById('messages-container');
      const containerTop = container ? container.getBoundingClientRect().top : 0;
      if (turnEl.getBoundingClientRect().top < containerTop) {
        turnEl.scrollIntoView({ block: 'start', behavior: 'auto' });
      }
    }
    if (!next && turnEl.getAttribute('data-lazy-unloaded') === '1') {
      const containerId = turnEl.getAttribute('data-container-id') || turnEl.getAttribute('data-group-id');
      if (containerId && typeof loadContainerMessagesFromServer === 'function') {
        const body = turnEl.querySelector('.turn-body');
        if (body && !body.querySelector('.turn-lazy-loading')) {
          body.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
        }
        if (window._lazyContainerFailedMap) {
          delete window._lazyContainerFailedMap[`${roomId}__${containerId}`];
        }
        loadContainerMessagesFromServer(roomId, containerId);
      }
    }
  }
}

function toggleAllTurnsInCurrentRoom(collapseAll) {
  const room = getCurrentRoom();
  if (!room) return;
  if (!collapseAll && Array.isArray(room.lazyContainers)) {
    const hasUnloaded = room.lazyContainers.some(
      c => c && c.containerId && !(room.loadedContainerIds && room.loadedContainerIds.has(c.containerId))
    );
    if (hasUnloaded && typeof loadChatHistoryFromServer === 'function') {
      loadChatHistoryFromServer(room.id, room.sessionId, { forceFull: true }).then(() => {
        const cur = getCurrentRoom();
        if (cur && cur.id === room.id) {
          const el = document.getElementById('messages-container');
          if (el) {
            el.querySelectorAll('.chat-turn-container').forEach(turnEl => {
              const tid = turnEl.getAttribute('data-turn-id');
              if (tid) setTurnCollapsed(cur.id, tid, false);
            });
            renderMessagesForCurrentRoom(false);
          }
        }
      });
      return;
    }
  }
  const container = document.getElementById('messages-container');
  if (!container) return;
  const turnEls = container.querySelectorAll('.chat-turn-container');
  turnEls.forEach(turnEl => {
    const turnId = turnEl.getAttribute('data-turn-id');
    if (!turnId) return;
    setTurnCollapsed(room.id, turnId, collapseAll);
    turnEl.classList.toggle('is-collapsed', collapseAll);
    const summary = turnEl.querySelector('.turn-collapsed-summary');
    if (summary) {
      summary.style.display = collapseAll ? 'flex' : 'none';
    }
    const btn = turnEl.querySelector('.btn-turn-accordion-toggle');
    if (btn) {
      btn.setAttribute('aria-expanded', String(!collapseAll));
      btn.setAttribute('aria-label', collapseAll ? '대화 펼치기' : '대화 접기');
      const chevIcon = collapseAll ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
      btn.innerHTML = chevIcon;
    }
  });
}

function shouldStartNewTurnGroup(prevTurn, currentEntry, entryIdx) {
  if (!prevTurn) return true;
  const currM = currentEntry && currentEntry.m;
  if (!currM) return false;

  const role = currM.sender || currM.role || 'assistant';
  const isUser = (role === 'user');
  const currGroupId = currM.containerId || currM.groupId || currM.group_id || null;
  const prevGroupId = prevTurn.containerId || prevTurn.groupId || null;

  // Assistant / Sub-agent 메시지도 명시적 containerId/groupId 가 다르면 반드시 새 턴으로 분리한다.
  if (!isUser) {
    if (currGroupId && prevGroupId && currGroupId !== prevGroupId) {
      return true;
    }
    if (currGroupId && !prevGroupId) {
      const prevHasAssistant = Array.isArray(prevTurn.entries) && prevTurn.entries.some(e => {
        const r = e && e.m ? (e.m.sender || e.m.role || '') : '';
        return Boolean(r && r !== 'user');
      });
      const prevIsPersisted = Array.isArray(prevTurn.entries) && prevTurn.entries.some(e => e && e.m && typeof e.m.id === 'number');
      if (prevHasAssistant || prevIsPersisted) {
        return true;
      }
    }
    return false;
  }

  // 1. 통합 containerId / groupId 비교 (지연 병합: null 인 유저 발화는 독립 대기 컨테이너로 분리)
  if (!currGroupId && !prevGroupId) {
    return true;
  }
  if (Boolean(currGroupId) !== Boolean(prevGroupId)) {
    return true;
  }
  if (currGroupId && prevGroupId) {
    return currGroupId !== prevGroupId;
  }

  // 2. 명시적 신규 세션 플래그
  if (currM.newSession || currM.isNewSession) {
    return true;
  }

  // 3. 정기 스케줄 실행 요청이나 시스템 이벤트는 별도 독립 턴 카드로 분리
  const text = String(currM.text || '').trim();
  if (text.startsWith('[정기 스케줄 실행 요청]') || text.startsWith('[System Event]')) {
    return true;
  }

  // 4. 이전 턴의 첫 질문이 정기 스케줄 요청이었던 경우, 이후 사용자 질문은 새 카드로 시작
  const prevFirstUserText = prevTurn.userEntry && prevTurn.userEntry.m ? String(prevTurn.userEntry.m.text || '').trim() : '';
  if (prevFirstUserText.startsWith('[정기 스케줄 실행 요청]')) {
    return true;
  }

  // 5. 세션 ID 불일치 검증
  const prevSessionId = prevTurn.sessionId;
  const currSessionId = currM.sessionId || currM.session_id;
  if (prevSessionId && currSessionId && prevSessionId !== currSessionId) {
    return true;
  }

  // 6. 유휴 시간(Inactivity Window) 검증
  // 직전 턴의 마지막 메시지 생성 시각과 현재 유저 메시지 시각 사이의 간격이 20분(1200초)을 초과하면 새 주제로 분리
  const prevTimeMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(prevTurn.lastCreatedAt || prevTurn.createdAt)
    : (prevTurn.lastCreatedAt || prevTurn.createdAt);
  const currTimeMs = typeof parseTimestampMs === 'function'
    ? parseTimestampMs(currM.createdAt)
    : (currM.createdAt || Date.now());
  const INACTIVITY_WINDOW_MS = 20 * 60 * 1000;
  if (prevTimeMs && currTimeMs && (currTimeMs - prevTimeMs) > INACTIVITY_WINDOW_MS) {
    return true;
  }

  // 위 분리 조건에 해당하지 않는 동일 세션 내 연속 발화는 동일 턴 컨테이너에 누적 병합
  return false;
}

function isAiReanchoredMessage(m) {
  return Boolean(
    m &&
    m.classificationMeta &&
    m.classificationMeta.source === 'ai' &&
    m.classificationMeta.optimisticGroupId &&
    m.classificationMeta.finalGroupId !== m.classificationMeta.optimisticGroupId
  );
}

function groupEntriesIntoTurns(activeEntries) {
  const turns = [];
  const turnByKey = new Map();
  let currentTurn = null;

  activeEntries.forEach((entry, idx) => {
    const { m } = entry;
    if (!m) return;
    const role = m.sender || m.role || 'assistant';
    const isUser = (role === 'user');
    const gid = m.containerId || m.groupId || m.group_id || null;
    const existingByGid = (gid && turnByKey.has(gid)) ? turnByKey.get(gid) : null;

    if (existingByGid) {
      currentTurn = existingByGid;
      currentTurn.entries.push(entry);
      if (isUser) {
        currentTurn.userEntries.push(entry);
        if (!currentTurn.userEntry) currentTurn.userEntry = entry;
      }
      if (isSubAgentSlotMessage(m)) currentTurn.subAgentSlots.push(entry);
      if (m.isError) currentTurn.hasError = true;
      if (m.containerTitle || m.turnTitle) {
        currentTurn.turnTitle = m.containerTitle || m.turnTitle;
        currentTurn.containerTitle = currentTurn.turnTitle;
      }
      if (isAiReanchoredMessage(m)) {
        currentTurn.isAiReanchored = true;
      }
      if (m.sessionId || m.session_id) currentTurn.sessionId = m.sessionId || m.session_id;
      if (!currentTurn.groupId && gid) {
        currentTurn.groupId = gid;
        currentTurn.containerId = gid;
        currentTurn.isPendingContainer = false;
        turnByKey.set(gid, currentTurn);
      }
      const prevMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(currentTurn.lastCreatedAt || currentTurn.createdAt)
        : (Number(currentTurn.lastCreatedAt || currentTurn.createdAt) || 0);
      const entryMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(m.createdAt)
        : (Number(m.createdAt) || Date.now());
      currentTurn.lastCreatedAt = Math.max(prevMs, entryMs);
      currentTurn.lastActivityAt = currentTurn.lastCreatedAt;
      return;
    }

    const shouldStartNew = shouldStartNewTurnGroup(currentTurn, entry, idx);

    if (shouldStartNew || !currentTurn) {
      const turnId = gid
        ? `turn_g_${gid}`
        : (isUser
          ? (m.id ? `turn_u_${m.id}` : `turn_u_${idx}`)
          : (m.id ? `turn_a_${m.id}` : `turn_init_${idx}`));

      currentTurn = {
        turnId,
        groupId: gid || null,
        containerId: gid || null,
        isPendingContainer: !gid,
        turnTitle: m.containerTitle || m.turnTitle || null,
        containerTitle: m.containerTitle || m.turnTitle || null,
        isAiReanchored: isAiReanchoredMessage(m),
        sessionId: m.sessionId || m.session_id || null,
        userEntry: isUser ? entry : null,
        userEntries: isUser ? [entry] : [],
        entries: [entry],
        subAgentSlots: isSubAgentSlotMessage(m) ? [entry] : [],
        hasError: Boolean(m.isError),
        createdAt: m.createdAt || Date.now(),
        lastCreatedAt: m.createdAt || Date.now(),
        lastActivityAt: m.createdAt || Date.now()
      };
      turns.push(currentTurn);
      turnByKey.set(turnId, currentTurn);
      if (gid) turnByKey.set(gid, currentTurn);
    } else {
      currentTurn.entries.push(entry);
      if (isUser) {
        currentTurn.userEntries.push(entry);
        if (!currentTurn.userEntry) {
          currentTurn.userEntry = entry;
        }
      }
      if (isSubAgentSlotMessage(m)) {
        currentTurn.subAgentSlots.push(entry);
      }
      if (m.isError) {
        currentTurn.hasError = true;
      }
      if (!currentTurn.turnTitle && (m.containerTitle || m.turnTitle)) {
        currentTurn.turnTitle = m.containerTitle || m.turnTitle;
        currentTurn.containerTitle = currentTurn.turnTitle;
      }
      if (isAiReanchoredMessage(m)) {
        currentTurn.isAiReanchored = true;
      }
      if (m.sessionId || m.session_id) {
        currentTurn.sessionId = m.sessionId || m.session_id;
      }
      if (gid && !currentTurn.groupId && !currentTurn.containerId) {
        currentTurn.groupId = gid;
        currentTurn.containerId = gid;
        currentTurn.isPendingContainer = false;
        turnByKey.set(gid, currentTurn);
      }
      const prevMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(currentTurn.lastCreatedAt || currentTurn.createdAt)
        : (Number(currentTurn.lastCreatedAt || currentTurn.createdAt) || 0);
      const entryMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(m.createdAt)
        : (Number(m.createdAt) || Date.now());
      currentTurn.lastCreatedAt = Math.max(prevMs, entryMs);
      currentTurn.lastActivityAt = currentTurn.lastCreatedAt;
    }
  });

  const mergedTurns = mergeTurnsByChildRoom(turns);
  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  mergedTurns.sort((a, b) => toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt));
  return mergedTurns;
}

// 동일 하위 방(child room)에 대한 연속 지시/보고는 신규 컨테이너를 만들지 않고
// 해당 방을 처음 다룬 기존 턴 컨테이너의 타임라인으로 병합한다.
function getTurnChildRoomIds(turn) {
  const ids = new Set();
  turn.subAgentSlots.forEach(({ m }) => {
    const rid = getChildAgentRoomId(m);
    if (rid) ids.add(rid);
  });
  return ids;
}

function mergeTurnsByChildRoom(turns) {
  const merged = [];
  const roomOwner = new Map(); // childRoomId -> 병합 대상 턴
  turns.forEach(turn => {
    const ids = getTurnChildRoomIds(turn);
    const turnCid = turn.containerId || turn.groupId || null;
    let target = null;
    if (ids.size > 0 && turn.userEntry) {
      for (const rid of ids) {
        if (!roomOwner.has(rid)) { target = null; break; }
        const owner = roomOwner.get(rid);
        const ownerCid = owner ? (owner.containerId || owner.groupId || null) : null;
        if (turnCid && ownerCid && turnCid !== ownerCid) { target = null; break; }
        if (target && target !== owner) { target = null; break; }
        target = owner;
      }
    }
    if (target) {
      target.entries.push(...turn.entries);
      if (turn.userEntries) {
        target.userEntries = target.userEntries || [];
        target.userEntries.push(...turn.userEntries);
      }
      target.subAgentSlots.push(...turn.subAgentSlots);
      target.hasError = target.hasError || turn.hasError;
      target.mergedCount = (target.mergedCount || 1) + 1;
      const targetLastMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(target.lastCreatedAt || target.createdAt)
        : (Number(target.lastCreatedAt || target.createdAt) || 0);
      const turnLastMs = typeof parseTimestampMs === 'function'
        ? parseTimestampMs(turn.lastCreatedAt || turn.createdAt)
        : (Number(turn.lastCreatedAt || turn.createdAt) || 0);
      target.lastCreatedAt = Math.max(targetLastMs, turnLastMs);
      target.lastActivityAt = target.lastCreatedAt;
      return;
    }
    merged.push(turn);
    ids.forEach(rid => { if (!roomOwner.has(rid)) roomOwner.set(rid, turn); });
  });
  return merged;
}

function buildLiveRowDom(liveState, room, queuedEntries) {
  const prevDetails = document.getElementById('live-steps-details');
  const wasStepsOpen = prevDetails ? prevDetails.hasAttribute('open') : false;
  const openStepIndices = new Set();
  const prevStepEls = document.querySelectorAll('#live-steps-list > details.step');
  prevStepEls.forEach((el, idx) => {
    if (el.hasAttribute('open')) openStepIndices.add(idx);
  });
  const liveRow = document.createElement('div');
  liveRow.className = 'msg assistant live-generating';
  liveRow.classList.add('is-running-chat');
  const isDevTask = typeof isDevTaskRoom === 'function' ? isDevTaskRoom(room) : false;
  if (typeof liveRow.setAttribute === 'function') {
    liveRow.setAttribute('data-task-mode', isDevTask ? 'dev' : 'non-dev');
  }
  if (!isDevTask) {
    liveRow.classList.add('is-non-dev-live');
  }
  const stepsArr = filterToolSteps(liveState.steps);
  const queueBadgeHtml = `<span class="live-queue-badge" id="live-queue-badge" style="display:none"></span>`;
  const liveEffort = liveState.effort || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.effort ? serverStatus.effort : '');
  const liveModelName = liveState.model || (typeof serverStatus !== 'undefined' && serverStatus && serverStatus.model) || '';
  const liveTagText = liveModelName ? `${liveModelName}${liveEffort ? ` (${liveEffort})` : ''}` : '';
  const modelBadgeHtml = liveTagText ? `<span class="model-tag">${escapeHtml(liveTagText)}</span>` : '';
  const elapsedSec = liveState.startedAt ? Math.max(0, Math.floor((Date.now() - liveState.startedAt) / 1000)) : 0;
  const elapsedText = elapsedSec >= 1 ? `${elapsedSec}s` : '';
  const streamHtml = liveState.streamText ? formatMarkdown(liveState.streamText) : '';
  const hasStream = Boolean(streamHtml);
  const displayFeed = isDevTask
    ? (liveState.feed || '생각하는 중…')
    : (typeof getSimpleLoadingFeed === 'function' ? getSimpleLoadingFeed(liveState.feed, hasStream) : '답변을 준비하고 있어요…');
  const liveAgentInfo = getAssistantDisplayInfo(room, null);
  liveRow.innerHTML = `
    <div class="assistant-head">
      <span class="assistant-avatar ${liveAgentInfo.avatarCls || ''}">${safeAvatarIcon(liveAgentInfo.avatarIcon)}</span>
      <span class="assistant-name" title="${escapeHtml(liveAgentInfo.fullName)}">${escapeHtml(liveAgentInfo.name)}</span>
      ${liveAgentInfo.roleBadgeHtml}
      ${modelBadgeHtml}
      ${queueBadgeHtml}
      ${buildMsgTimeHtml(liveState.startedAt)}
      <button type="button" class="btn sm ghost btn-live-abort" onclick="handleAbortButtonClick(event, '${escapeHtml(room.id)}')" title="응답 생성 중단" aria-label="응답 생성 중단">${ICONS.stop}<span>중단</span></button>
    </div>
    <details class="steps" id="live-steps-details" ${wasStepsOpen && isDevTask ? 'open' : ''} ${isDevTask && stepsArr.length > 0 ? '' : 'style="display:none"'}>
      <summary><span class="steps-icon">${ICONS.tool}</span>${ICONS.chevRight}<span id="live-steps-count">${formatLiveStepsSummaryLabel(stepsArr)}</span></summary>
      <div class="steps-list" id="live-steps-list">${stepsArr.map((s, sIdx) => `<details class="step" ${openStepIndices.has(sIdx) ? 'open' : ''}>${buildStepItemHtml(s, false)}</details>`).join('')}</div>
    </details>
    <div class="live-bubble-shell">
      <div class="md live-stream-md${hasStream ? ' is-streaming' : ''}" id="live-stream-md" ${hasStream ? '' : 'style="display:none"'}>${streamHtml}</div>
      <div class="thinking-line" id="live-thinking-line" ${hasStream ? 'style="display:none"' : ''}>
        ${isDevTask ? '<span class="spinner"></span>' : '<span class="non-dev-dots" aria-hidden="true"><span></span><span></span><span></span></span>'}
        <span class="feed shimmer" id="live-feed-text">${escapeHtml(displayFeed)}</span>
        <span class="live-elapsed" id="live-elapsed-timer">${isDevTask ? (elapsedSec >= 1800 ? `${elapsedText} ⚠️` : elapsedText) : ''}</span>
      </div>
      <div class="sub-agent-dock" id="live-sub-agent-dock"></div>
    </div>
    ${elapsedSec >= 1800 ? `
      <div class="timeout-warning-banner" style="margin-top:8px;padding:8px 12px;border-radius:8px;background:var(--danger-soft);border:1px solid rgba(229,72,77,0.28);color:var(--danger);font-size:13px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <span>⚠️ 30분 이상 경과되었습니다. 프로세스가 중단되었거나 비정상 종료되었을 수 있습니다.</span>
        <button type="button" class="btn-abort-inline" style="padding:4px 8px;border-radius:6px;background:var(--danger);color:#fff;border:none;cursor:pointer;font-size:12px;" onclick="handleAbortButtonClick(event, '${escapeHtml(room.id)}')">중단하기</button>
      </div>
    ` : ''}
  `;
  return liveRow;
}

function renderMessagesSkeleton() {
  return `
    <div class="thread chat-skeleton-thread" id="chat-loading-skeleton" aria-hidden="true">
      <div class="msg assistant skeleton-msg">
        <div class="assistant-head">
          <div class="skeleton-shimmer skeleton-avatar"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 75px; height: 14px;"></div>
        </div>
        <div class="skeleton-bubble skeleton-bot">
          <div class="skeleton-shimmer skeleton-line" style="width: 92%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 80%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 48%; height: 15px;"></div>
        </div>
      </div>
      <div class="msg user skeleton-msg">
        <div class="skeleton-shimmer skeleton-user-bubble" style="width: 200px; height: 38px;"></div>
      </div>
      <div class="msg assistant skeleton-msg">
        <div class="assistant-head">
          <div class="skeleton-shimmer skeleton-avatar"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 95px; height: 14px;"></div>
        </div>
        <div class="skeleton-bubble skeleton-bot">
          <div class="skeleton-shimmer skeleton-line" style="width: 98%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 86%; height: 15px;"></div>
          <div class="skeleton-shimmer skeleton-line" style="width: 65%; height: 15px;"></div>
        </div>
      </div>
    </div>
  `;
}

function renderMessagesForCurrentRoom(forceScroll = false) {
  const container = document.getElementById('messages-container');
  let room = getCurrentRoom();
  if (!container) return;
  if (!room) {
    if ((currentRoomId && /^room-[a-zA-Z0-9_\-]+$/.test(currentRoomId)) || (typeof isInitialRoomsLoading !== 'undefined' && isInitialRoomsLoading)) {
      if (!container.querySelector('.chat-skeleton-thread')) container.innerHTML = renderMessagesSkeleton();
      return;
    }
    if (typeof ensureCoreRoom === 'function') ensureCoreRoom();
    room = getCurrentRoom() || (Array.isArray(chatRooms) && chatRooms[0]);
    if (room) {
      currentRoomId = room.id;
    } else {
      if (typeof hideInitialSkeletons === 'function') hideInitialSkeletons();
      container.innerHTML = `
        <div class="empty-state">
          <div class="empty-logo">${ICONS.spark}</div>
          <h2>새 대화</h2>
          <p>옵시디언 볼트의 노트·일정·할 일을 읽고 답변합니다</p>
        </div>
      `;
      return;
    }
  }

  const msgs = room.messages || [];
  const liveState = ensureRoomLiveState(room.id);
  const isHistoryPending = !room.historyLoaded && !room.userCreatedEmpty && (
    (typeof room.messageCount === 'number' && room.messageCount > 0) ||
    (typeof isInitialRoomsLoading !== 'undefined' && isInitialRoomsLoading)
  );
  const hasLazyContainers = Array.isArray(room.lazyContainers) && room.lazyContainers.length > 0;
  if (isHistoryPending && msgs.length === 0 && !hasLazyContainers && !liveState.isRunning) {
    if (typeof isInitialRoomsLoading !== 'undefined' && !isInitialRoomsLoading && typeof isAppInitialized !== 'undefined' && isAppInitialized) {
      room.historyLoaded = true;
    } else {
      if (!container.querySelector('.chat-skeleton-thread')) container.innerHTML = renderMessagesSkeleton();
      updateScrollBottomButton();
      return;
    }
  }

  if (msgs.length === 0 && !hasLazyContainers && !liveState.isRunning) {
    _renderEmptyRoomView(container, room);
    return;
  }

  const thread = document.createElement('div');
  thread.className = 'thread';
  const { activeEntries, queuedEntries } = _collectActiveAndQueuedEntries(msgs, liveState);

  let lastDateKey = '';
  const appendDateDividerIfNeeded = (ts) => {
    const dk = getMessageDateKey(ts);
    if (dk && dk !== lastDateKey) {
      lastDateKey = dk;
      const label = formatDateDividerLabel(ts);
      if (label) {
        const div = document.createElement('div');
        div.className = 'chat-date-divider';
        div.innerHTML = `<span>${escapeHtml(label)}</span>`;
        thread.appendChild(div);
      }
    }
  };

  const turns = groupEntriesIntoTurns(activeEntries);
  _mergeLazyContainersIntoTurns(turns, room);
  if (turns.length >= 2) {
    thread.appendChild(_buildTurnsGlobalBar(turns.length));
  }

  turns.forEach((turn, turnIdx) => {
    appendDateDividerIfNeeded(turn.createdAt);
    thread.appendChild(_buildTurnContainerDom(turn, turnIdx, turns.length, room, liveState, queuedEntries));
  });

  if (turns.length === 0 && liveState.isRunning) {
    appendDateDividerIfNeeded(liveState.startedAt || Date.now());
    thread.appendChild(_buildInitialLiveTurnDom(liveState, room, queuedEntries));
  }

  if (queuedEntries.length > 0) {
    const divider = document.createElement('div');
    divider.className = 'queue-divider';
    thread.appendChild(divider);
    queuedEntries.forEach(({ m, idx }, qIdx) => {
      const row = buildMessageRowDom(m, idx, qIdx + 1);
      if (row) thread.appendChild(row);
    });
  }

  initMessagesScrollListeners();
  const prevScrollTop = container.scrollTop;
  const wasPinned = isAutoScrollPinned;

  container.innerHTML = '';
  container.appendChild(thread);
  _applyPendingContainerMergeAnimation(container, room);

  if (forceScroll || wasPinned) {
    scrollToBottomIfNear(forceScroll);
  } else {
    isProgrammaticScroll = true;
    container.scrollTop = prevScrollTop;
    _lastScrollTop = container.scrollTop;
    updateScrollBottomButton();
  }

  if (typeof updateAllInlineChatChips === 'function') {
    updateAllInlineChatChips();
  }
}


function _renderEmptyRoomView(container, room) {
  const isCore = room.id === CORE_ROOM_ID;
  const isVault = room.id === EXPERT_VAULT_ROOM_ID;
  const isCoding = room.id === EXPERT_CODING_ROOM_ID;
  const items = isCore ? CORE_ORCHESTRATOR_SUGGESTIONS : DEFAULT_SUGGESTIONS.slice(0, 4);
  const cards = items.map((it, idx) => `
    <button class="suggestion" onclick="onSuggestionClick(${idx})">
      <div class="s-tag">${escapeHtml(it.tag || '추천')}</div>
      <div class="s-title">${escapeHtml(it.title)}</div>
    </button>
  `).join('');
  let emptyTitle = '무엇을 도와드릴까요?';
  let emptyDesc = '옵시디언 볼트의 노트·일정·할 일을 읽고 답변합니다';
  const roomAgentCfg = getAgentConfigById(room.id);
  if (isCore) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '마스터 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || '모든 채팅방(AGY 세션)의 대화를 열람·요약하고 특정 세션에 작업을 지시하거나 새 세션을 생성합니다';
  } else if (isVault) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '세컨브레인 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || 'Obsidian 볼트 지식·5대 도메인(건강, 할일, 식재료, 금융, 차량) 동기화를 전담합니다';
  } else if (isCoding) {
    emptyTitle = (roomAgentCfg && roomAgentCfg.name) || '봇개발 에이전트';
    emptyDesc = (roomAgentCfg && roomAgentCfg.roleDescription) || 'oshyun-bot 소스코드 개발·단위 테스트·토큰버닝·리팩토링을 전담합니다';
  } else if (roomAgentCfg) {
    emptyTitle = `${roomAgentCfg.emoji || '🤖'} ${roomAgentCfg.name || room.id}`;
    emptyDesc = roomAgentCfg.roleDescription || '사용자 정의 전문 에이전트입니다';
  }
  container.innerHTML = `
    <div class="empty-state ${isCore ? 'is-master-empty' : ''}">
      <div class="empty-logo">${ICONS.spark}</div>
      ${isCore ? '<div class="empty-master-pill">👑 통합 오케스트레이터 허브</div>' : ''}
      <h2>${escapeHtml(emptyTitle)}</h2>
      <p>${escapeHtml(emptyDesc)}</p>
      <div class="suggestions">${cards}</div>
    </div>
  `;
  updateScrollBottomButton();
}

function _collectActiveAndQueuedEntries(msgs, liveState) {
  const activeEntries = [];
  const queuedEntries = [];
  msgs.forEach((m, idx) => {
    if (!m) return;
    const sender = m.sender || m.role || 'assistant';
    if ((sender === 'user' || isSubAgentReportMessage(m)) && m.queued) {
      queuedEntries.push({ m, idx });
    } else {
      activeEntries.push({ m, idx });
    }
  });

  // 실행 중일 때 중복 빈 플레이스홀더만 제거 (이미 답변 본문이 커밋된 어시스턴트 메시지 및 사전 예약 하위 슬롯은 절대 제거하지 않음)
  if (liveState.isRunning && activeEntries.length > 0) {
    const liveAsstIdx = liveState.asstMsgId
      ? activeEntries.findIndex(({ m }) => m && (m.sender === 'assistant' || m.role === 'assistant') && m.id === liveState.asstMsgId)
      : -1;
    if (liveAsstIdx !== -1) {
      const candidateM = activeEntries[liveAsstIdx].m;
      if (!String(candidateM.text || '').trim() && !isSubAgentSlotMessage(candidateM)) {
        activeEntries.splice(liveAsstIdx, 1);
      }
    } else {
      const lastEntry = activeEntries[activeEntries.length - 1];
      const lastM = lastEntry.m;
      const lastSender = lastM.sender || lastM.role || '';
      if (lastSender === 'assistant' && !String(lastM.text || '').trim() && !isSubAgentSlotMessage(lastM)) {
        activeEntries.pop();
      }
    }
  }

  let currentTurnSlotSeq = 0;
  activeEntries.forEach(({ m }) => {
    if (!m || typeof m !== 'object') return;
    const role = m.sender || m.role || 'assistant';
    if (role === 'user') {
      currentTurnSlotSeq = 0;
      return;
    }
    if (isSubAgentSlotMessage(m)) {
      currentTurnSlotSeq += 1;
      m._slotOrder = currentTurnSlotSeq;
    }
  });
  return { activeEntries, queuedEntries };
}

function _mergeLazyContainersIntoTurns(turns, room) {
  if (!Array.isArray(room.lazyContainers) || room.lazyContainers.length === 0) return;
  const presentCids = new Set();
  turns.forEach(t => {
    if (t.containerId) presentCids.add(t.containerId);
    if (t.groupId) presentCids.add(t.groupId);
  });
  const loadedSet = room.loadedContainerIds instanceof Set ? room.loadedContainerIds : null;
  const fetchingMap = (typeof window !== 'undefined' && window._lazyContainerFetchingMap) ? window._lazyContainerFetchingMap : {};
  room.lazyContainers.forEach(lc => {
    if (!lc || !lc.containerId) return;
    if (presentCids.has(lc.containerId)) return;
    if (loadedSet && loadedSet.has(lc.containerId)) return;
    turns.push({
      turnId: `turn_g_${lc.containerId}`,
      groupId: lc.containerId,
      containerId: lc.containerId,
      isPendingContainer: false,
      isLazyUnloaded: true,
      isLazyLoading: Boolean(fetchingMap[`${room.id}__${lc.containerId}`]),
      turnTitle: lc.turnTitle || lc.containerTitle || null,
      containerTitle: lc.containerTitle || lc.turnTitle || null,
      isAiReanchored: Boolean(lc.isAiReanchored),
      sessionId: null,
      userEntry: null,
      userEntries: [],
      userCount: Number(lc.userCount) || 0,
      entries: [],
      subAgentSlots: [],
      subAgentCount: Number(lc.subAgentCount) || 0,
      previewText: lc.previewText || '',
      responseSummary: lc.responseSummary || '',
      hasError: false,
      createdAt: lc.createdAt || Date.now(),
      lastCreatedAt: lc.lastCreatedAt || lc.lastActivityAt || lc.createdAt || Date.now(),
      lastActivityAt: lc.lastActivityAt || lc.lastCreatedAt || lc.createdAt || Date.now()
    });
  });
  const toMs = (ts) => (typeof parseTimestampMs === 'function' ? parseTimestampMs(ts) : Number(ts)) || 0;
  turns.sort((a, b) => toMs(a.lastCreatedAt || a.createdAt) - toMs(b.lastCreatedAt || b.createdAt));
}

function _buildTurnsGlobalBar(turnsCount) {
  const globalBar = document.createElement('div');
  globalBar.className = 'turns-global-bar';
  globalBar.innerHTML = `
    <div class="turns-global-meta">
      <span class="turns-global-dot"></span>
      <span class="turns-global-count">대화 세트 ${turnsCount}개</span>
    </div>
    <div class="turns-global-actions">
      <button type="button" class="btn sm ghost btn-turns-ctrl" onclick="toggleAllTurnsInCurrentRoom(true)" title="모든 대화 세트 접기">
        ${ICONS.chevDown || '▼'}<span>모두 접기</span>
      </button>
      <button type="button" class="btn sm ghost btn-turns-ctrl" onclick="toggleAllTurnsInCurrentRoom(false)" title="모든 대화 세트 펼치기">
        ${ICONS.chevUp || '▲'}<span>모두 펼치기</span>
      </button>
    </div>
  `;
  return globalBar;
}

function _buildTurnContainerDom(turn, turnIdx, totalTurns, room, liveState, queuedEntries) {
  const isLastTurn = (turnIdx === totalTurns - 1);
  const turnId = turn.turnId;
  let isCollapsed = isTurnCollapsed(room.id, turnId, turn.lastCreatedAt);
  const replyTargetGid = liveState && liveState.replyGroupId ? liveState.replyGroupId : null;
  const isTargetReplyNow = Boolean(replyTargetGid && (turn.groupId === replyTargetGid || turn.turnId === replyTargetGid));
  if (isLastTurn || isTargetReplyNow) {
    isCollapsed = false;
    setTurnCollapsed(room.id, turnId, false);
  }

  const turnContainer = document.createElement('div');
  turnContainer.className = 'chat-turn-container'
    + (isCollapsed ? ' is-collapsed' : '')
    + (turn.isPendingContainer ? ' is-pending-container' : '');
  turnContainer.id = `turn-${turnId}`;
  turnContainer.setAttribute('data-turn-id', turnId);
  const lastActivityTs = turn.lastActivityAt || turn.lastCreatedAt || turn.createdAt;
  if (lastActivityTs) {
    turnContainer.setAttribute('data-last-created-at', String(lastActivityTs));
    turnContainer.setAttribute('data-last-activity-at', String(lastActivityTs));
  }
  const resolvedCidAttr = turn.containerId || turn.groupId || turnId;
  turnContainer.setAttribute('data-group-id', resolvedCidAttr);
  turnContainer.setAttribute('data-container-id', resolvedCidAttr);
  if (turn.isLazyUnloaded) {
    turnContainer.setAttribute('data-lazy-unloaded', '1');
  }

  const userMsgText = turn.userEntry && turn.userEntry.m ? String(turn.userEntry.m.text || '').trim() : '';
  let primaryUserText = userMsgText;
  if (turn.userEntries && turn.userEntries.length > 1) {
    const latestUserEntry = turn.userEntries[turn.userEntries.length - 1];
    const latestUserText = latestUserEntry && latestUserEntry.m ? String(latestUserEntry.m.text || '').trim() : '';
    if (latestUserText && (primaryUserText.startsWith('[정기 스케줄 실행 요청]') || primaryUserText.startsWith('[System Event]'))) {
      primaryUserText = latestUserText;
    }
  }
  const fallbackPreview = primaryUserText
    ? (primaryUserText.length > 45 ? primaryUserText.slice(0, 45) + '…' : primaryUserText)
    : (turn.previewText || (turnIdx === 0 ? '시작 대화' : `대화 #${turnIdx + 1}`));
  const savedTitle = turn.turnTitle || (room.turnTitles && turn.groupId ? room.turnTitles[turn.groupId] : null);
  const userPreview = savedTitle || fallbackPreview;
  turnContainer.setAttribute('data-turn-preview', userPreview);

  const queryCount = turn.isLazyUnloaded
    ? (turn.userCount || 0)
    : (turn.userEntries ? turn.userEntries.length : (turn.userEntry ? 1 : 0));
  const queryCountBadgeHtml = queryCount > 1
    ? `<span class="turn-query-count-badge" title="이 대화 세트의 연속 질문 ${queryCount}건">대화 ${queryCount}건</span>`
    : '';
  const aiReanchoredBadgeHtml = turn.isAiReanchored
    ? `<span class="turn-ai-badge" title="AI가 대화 주제를 판별해 동일 컨테이너로 연결했습니다">주제연결</span>`
    : '';
  const pendingBadgeHtml = turn.isPendingContainer
    ? `<span class="turn-pending-badge" title="백그라운드에서 대화 주제를 분류 중입니다">분류 중…</span>`
    : '';

  const subAgentCount = turn.isLazyUnloaded ? (turn.subAgentCount || 0) : turn.subAgentSlots.length;
  const turnStatusBadgeHtml = (isLastTurn && liveState.isRunning)
    ? `<span class="turn-live-badge"><span class="slot-spin-dot"></span><span>답변 생성 중</span></span>`
    : '';

  let responseSummary = turn.isLazyUnloaded ? (turn.responseSummary || '') : '';
  if (!responseSummary) {
    for (let i = turn.entries.length - 1; i >= 0; i--) {
      const em = turn.entries[i].m;
      if (em && (em.sender === 'assistant' || em.role === 'assistant') && em.text) {
        const clean = String(em.text).replace(/^[#\s\-*`>]+/gm, '').trim();
        if (clean && !clean.startsWith('(')) {
          responseSummary = clean.length > 70 ? clean.slice(0, 70) + '…' : clean;
          break;
        }
      }
    }
  }
  if (!responseSummary && subAgentCount > 0) {
    responseSummary = `${subAgentCount}건의 하위 작업 보고 완료`;
  } else if (!responseSummary) {
    responseSummary = '응답 완료';
  }

  const headerBar = document.createElement('div');
  headerBar.className = 'turn-header-bar';
  headerBar.setAttribute('onclick', `toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')`);
  headerBar.setAttribute('title', '클릭하여 질문-응답-하위 보고 세트 접기/펼치기');
  const chevIcon = isCollapsed ? (ICONS.chevDown || '▼') : (ICONS.chevUp || '▲');
  const lastActivityTimeHtml = (typeof buildTurnActivityTimeHtml === 'function' && lastActivityTs)
    ? buildTurnActivityTimeHtml(lastActivityTs)
    : '';
  const canDeleteTurn = !(isLastTurn && liveState.isRunning);
  const turnDeleteBtnHtml = canDeleteTurn
    ? `<button type="button" class="icon-btn btn-turn-delete" aria-label="대화 세트 삭제" title="이 대화 세트 삭제" onclick="event.stopPropagation(); deleteTurnContainer('${escapeHtml(room.id)}', '${escapeHtml(turnId)}', '${escapeHtml(turn.groupId || '')}')">${ICONS.trash}</button>`
    : '';
  headerBar.innerHTML = `
    <div class="turn-header-left">
      <span class="turn-query-preview">${escapeHtml(userPreview)}</span>
      ${queryCountBadgeHtml}
      ${aiReanchoredBadgeHtml}
      ${pendingBadgeHtml}
    </div>
    <div class="turn-header-right">
      ${turnStatusBadgeHtml}
      ${lastActivityTimeHtml}
      ${turnDeleteBtnHtml}
      <button type="button" class="btn sm ghost btn-turn-accordion-toggle" aria-expanded="${!isCollapsed}" aria-label="${isCollapsed ? '대화 펼치기' : '대화 접기'}" onclick="event.stopPropagation(); toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')">
        ${chevIcon}
      </button>
    </div>
  `;

  const collapsedSummary = document.createElement('div');
  collapsedSummary.className = 'turn-collapsed-summary';
  collapsedSummary.style.display = isCollapsed ? 'flex' : 'none';
  collapsedSummary.setAttribute('onclick', `toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}')`);
  collapsedSummary.innerHTML = `
    <div class="turn-summary-content">
      <span class="turn-summary-pill">${queryCount > 1 ? `최종 응답 (대화 ${queryCount}건)` : '답변 요약'}</span>
      <span class="turn-summary-text">${escapeHtml(responseSummary)}</span>
    </div>
  `;

  const turnBody = document.createElement('div');
  turnBody.className = 'turn-body';

  const shouldMountLiveHere = liveState.isRunning && (isTargetReplyNow || (!replyTargetGid && isLastTurn));
  const liveAsstId = (liveState && liveState.asstMsgId !== undefined && liveState.asstMsgId !== null && liveState.asstMsgId !== '')
    ? Number(liveState.asstMsgId)
    : null;
  let liveInsertBeforeNode = null;
  let hasRunningChat = false;
  let lastParentAssistantRow = null;
  const liveNestedSlots = [];

  if (turn.isLazyUnloaded) {
    const cid = turn.containerId || turn.groupId;
    const fetchKey = (cid && room && room.id) ? `${room.id}__${cid}` : '';
    const failedMap = (typeof window !== 'undefined' && window._lazyContainerFailedMap) ? window._lazyContainerFailedMap : {};
    if (turn.isLazyLoading) {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
    } else if (fetchKey && failedMap[fetchKey]) {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오지 못했습니다. 접었다가 다시 펼쳐 주세요.</div>';
    } else if (!isCollapsed && cid && typeof loadContainerMessagesFromServer === 'function') {
      turnBody.innerHTML = '<div class="turn-lazy-loading">대화 내용을 불러오는 중…</div>';
      setTimeout(() => {
        loadContainerMessagesFromServer(room.id, cid);
      }, 0);
    }
  } else {
    let lastUserEntryIdx = -1;
    for (let i = turn.entries.length - 1; i >= 0; i--) {
      const em = turn.entries[i] && turn.entries[i].m;
      const eRole = em ? (em.sender || em.role || 'assistant') : 'assistant';
      if (eRole === 'user') {
        lastUserEntryIdx = i;
        break;
      }
    }
    turn.entries.forEach(({ m, idx }, entryIdx) => {
      if (isSubAgentSlotMessage(m)) {
        const entryId = (m && m.id !== undefined && m.id !== null && m.id !== '') ? Number(m.id) : null;
        const isAfterLastUser = (lastUserEntryIdx === -1) || (entryIdx > lastUserEntryIdx);
        let attachToLive = false;
        if (shouldMountLiveHere && isAfterLastUser) {
          if (Number.isFinite(liveAsstId) && liveAsstId > 0 && Number.isFinite(entryId) && entryId > 0) {
            attachToLive = entryId > liveAsstId;
          } else {
            attachToLive = !lastParentAssistantRow;
          }
        }
        if (attachToLive) {
          liveNestedSlots.push({ m, idx });
          return;
        }
        if (lastParentAssistantRow) {
          const nestedCard = buildNestedSubAgentSlotDom(m, idx);
          if (nestedCard.classList.contains('is-running-chat')) hasRunningChat = true;
          attachNestedSlotToRow(lastParentAssistantRow, nestedCard);
          return;
        }
      }

      const row = buildMessageRowDom(m, idx, 0);
      if (!row) return;
      if (row.classList.contains('is-running-chat')) hasRunningChat = true;
      const senderRole = m ? (m.sender || m.role || 'assistant') : 'assistant';
      if (senderRole === 'assistant' && !isSubAgentReportMessage(m) && !isSubAgentSlotMessage(m)) {
        lastParentAssistantRow = row;
      } else if (senderRole === 'user') {
        lastParentAssistantRow = null;
      }
      if (
        shouldMountLiveHere &&
        !liveInsertBeforeNode &&
        Number.isFinite(liveAsstId) &&
        liveAsstId > 0 &&
        m && m.id !== undefined && m.id !== null && m.id !== ''
      ) {
        const entryId = Number(m.id);
        if (Number.isFinite(entryId) && entryId > liveAsstId) {
          liveInsertBeforeNode = row;
        }
      }
      turnBody.appendChild(row);
    });
  }

  if (shouldMountLiveHere) {
    const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
    if (liveRow) {
      hasRunningChat = true;
      liveNestedSlots.forEach(({ m, idx }) => {
        const nestedCard = buildNestedSubAgentSlotDom(m, idx);
        if (nestedCard.classList.contains('is-running-chat')) hasRunningChat = true;
        attachNestedSlotToRow(liveRow, nestedCard);
      });
      if (liveInsertBeforeNode && liveInsertBeforeNode.parentNode === turnBody) {
        turnBody.insertBefore(liveRow, liveInsertBeforeNode);
      } else {
        turnBody.appendChild(liveRow);
      }
    }
  }

  if (hasRunningChat) {
    turnContainer.classList.add('has-running-chat');
    const headerRight = headerBar.querySelector('.turn-header-right');
    if (headerRight && !headerRight.querySelector('.turn-live-badge')) {
      headerRight.insertAdjacentHTML(
        'afterbegin',
        '<span class="turn-live-badge"><span class="slot-spin-dot"></span><span>실행 중</span></span>'
      );
    }
  }

  const footerBar = document.createElement('div');
  footerBar.className = 'turn-footer-bar';
  footerBar.innerHTML = `
    <button type="button" class="btn-turn-collapse-bottom" aria-label="대화 접기" onclick="event.stopPropagation(); toggleTurnAccordion('${escapeHtml(room.id)}', '${escapeHtml(turnId)}', { scrollToHeader: true })">
      <span>대화 접기</span>
      <span class="turn-footer-chev" aria-hidden="true">▴</span>
    </button>
  `;

  turnContainer.appendChild(headerBar);
  turnContainer.appendChild(collapsedSummary);
  turnContainer.appendChild(turnBody);
  turnContainer.appendChild(footerBar);
  return turnContainer;
}

function _buildInitialLiveTurnDom(liveState, room, queuedEntries) {
  const liveTurnContainer = document.createElement('div');
  liveTurnContainer.className = 'chat-turn-container';
  liveTurnContainer.id = 'turn-live-initial';
  const headerBar = document.createElement('div');
  headerBar.className = 'turn-header-bar';
  const liveActivityTimeHtml = (typeof buildTurnActivityTimeHtml === 'function')
    ? buildTurnActivityTimeHtml(liveState.startedAt || Date.now())
    : '';
  headerBar.innerHTML = `
    <div class="turn-header-left">
      <span class="turn-seq-badge">#1</span>
      <span class="turn-query-preview">질문 처리 중…</span>
    </div>
    <div class="turn-header-right">
      <span class="turn-live-badge"><span class="slot-spin-dot"></span><span>답변 생성 중</span></span>
      ${liveActivityTimeHtml}
    </div>
  `;
  const turnBody = document.createElement('div');
  turnBody.className = 'turn-body';
  const liveRow = buildLiveRowDom(liveState, room, queuedEntries);
  if (liveRow) turnBody.appendChild(liveRow);
  liveTurnContainer.appendChild(headerBar);
  liveTurnContainer.appendChild(turnBody);
  return liveTurnContainer;
}

function _applyPendingContainerMergeAnimation(container, room) {
  if (typeof window === 'undefined' || !window._pendingContainerMergeAnim) return;
  const anim = window._pendingContainerMergeAnim;
  window._pendingContainerMergeAnim = null;
  if (!anim || anim.roomId !== room.id || !anim.containerId) return;
  const targetEl = container.querySelector(`.chat-turn-container[data-container-id="${anim.containerId}"]`);
  if (!targetEl) return;

  if (!anim.isMerge) {
    targetEl.classList.add('is-container-settled');
    setTimeout(() => targetEl.classList.remove('is-container-settled'), 850);
    return;
  }

  targetEl.classList.add('is-merging-container');
  setTimeout(() => targetEl.classList.remove('is-merging-container'), 1100);
  const msgIds = Array.isArray(anim.msgIds) ? anim.msgIds : [];
  let targetRows = msgIds.length > 0
    ? msgIds.map(mid => targetEl.querySelector(`.msg[data-msg-id="${mid}"]`)).filter(Boolean)
    : [];
  if (targetRows.length === 0) {
    const allRows = targetEl.querySelectorAll('.turn-body > .msg');
    if (allRows.length > 0) targetRows = [allRows[allRows.length - 1]];
  }
  targetRows.forEach(rowEl => {
    rowEl.classList.add('is-merging-msg');
    if (typeof anim.firstTop === 'number' && !isNaN(anim.firstTop)) {
      const newTop = rowEl.getBoundingClientRect().top;
      const deltaY = Math.max(-360, Math.min(360, anim.firstTop - newTop));
      if (Math.abs(deltaY) > 4) {
        rowEl.style.transform = `translateY(${deltaY}px)`;
        rowEl.style.opacity = '0.72';
        void rowEl.offsetHeight;
        requestAnimationFrame(() => {
          rowEl.style.transition = 'transform 0.42s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.32s ease';
          rowEl.style.transform = '';
          rowEl.style.opacity = '';
        });
      }
    }
    setTimeout(() => {
      rowEl.style.transition = '';
      rowEl.style.transform = '';
      rowEl.style.opacity = '';
      rowEl.classList.remove('is-merging-msg');
    }, 950);
  });
}
function cancelQueuedMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const targetMsg = room.messages[idx];
  if (!targetMsg || !targetMsg.queued) return;

  let queueIndex = 0;
  for (let i = 0; i < idx; i++) {
    if (room.messages[i] && room.messages[i].queued) queueIndex++;
  }

  const removedText = targetMsg.text || '';
  const clientMsgId = targetMsg.clientMsgId || null;
  const userMsgId = targetMsg.id || null;
  room.messages.splice(idx, 1);

  const liveState = ensureRoomLiveState(room.id);
  liveState.queueCount = renumberQueuedMessages(room);

  saveChatRoomsToStorage();
  renderMessagesForCurrentRoom();
  renderRoomList();
  updateComposerStatusBar();
  updateSendButtonState();

  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({
        type: 'cancel_queued',
        roomId: room.id,
        clientMsgId: clientMsgId,
        userMsgId: userMsgId,
        text: removedText,
        queueIndex: queueIndex
      }));
    } catch (_) {}
  }
  showToast('대기열에서 질문을 취소했습니다.');
}

function cancelAllQueuedMessages(roomId = currentRoomId) {
  const room = getRoomById(roomId) || getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const hadQueued = getQueuedMessagesCount(room);
  if (hadQueued === 0) return;

  room.messages = room.messages.filter(m => !(m && m.queued));
  const liveState = ensureRoomLiveState(room.id);
  liveState.queueCount = 0;

  saveChatRoomsToStorage();
  renderMessagesForCurrentRoom();
  renderRoomList();
  updateComposerStatusBar();
  updateSendButtonState();

  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({
        type: 'cancel_queued',
        roomId: room.id,
        all: true
      }));
    } catch (_) {}
  }
  showToast(`대기열 질문 ${hadQueued}건을 취소했습니다.`);
}

function onSuggestionClick(idx) {
  const items = currentRoomId === CORE_ROOM_ID
    ? CORE_ORCHESTRATOR_SUGGESTIONS
    : DEFAULT_SUGGESTIONS;
  const item = items[idx];
  if (item && item.prompt) sendUserMessage(item.prompt, false);
}

function copyMessageText(text) {
  if (!text) return;
  const cleanText = String(text).trim();
  if (!cleanText) return;

  const notifySuccess = () => {
    showToast('메시지가 복사되었습니다');
    triggerHaptic(20);
  };

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cleanText)
      .then(notifySuccess)
      .catch(() => {
        fallbackCopyMessageText(cleanText);
        notifySuccess();
      });
  } else {
    fallbackCopyMessageText(cleanText);
    notifySuccess();
  }
}

function fallbackCopyMessageText(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  ta.style.top = '-9999px';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {
    document.execCommand('copy');
  } catch (_) {}
  document.body.removeChild(ta);
}

function copyMessageByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (m && m.text) copyMessageText(m.text);
}

function speakMessageByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (m && m.text) playTts(m.text);
}

function editMessageToInputByIndex(idx) {
  const room = getCurrentRoom();
  const m = room && room.messages && room.messages[idx];
  if (!m || !m.text) return;
  const input = document.getElementById('chat-input');
  if (input) {
    setChatInputText(m.text);
    onChatInput();
    try { input.focus({ preventScroll: true }); } catch (_) { input.focus(); }
    showToast('입력창으로 내용을 가져왔습니다.');
  }
}

function retryMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  let targetPrompt = '';
  const m = room.messages[idx];
  if (!m) return;
  if ((m.sender || m.role) === 'user') {
    targetPrompt = m.text || '';
  } else {
    for (let i = idx - 1; i >= 0; i--) {
      const prev = room.messages[i];
      if (prev && (prev.sender || prev.role) === 'user' && prev.text) {
        targetPrompt = prev.text;
        break;
      }
    }
  }
  if (targetPrompt) sendUserMessage(targetPrompt, false, { skipFocus: true });
}

// ─── 메시지/턴 삭제 UI 및 컨텍스트 동기화 ───
function applyMessageDeletedLocal(data) {
  if (!data || !data.roomId) return;
  const room = getRoomById(data.roomId);
  if (!room) return;

  const delIdSet = new Set(
    (Array.isArray(data.deletedIds) ? data.deletedIds : [])
      .map(id => Number(id))
      .filter(n => Number.isFinite(n) && n > 0)
  );
  const emptiedGids = new Set(
    (Array.isArray(data.emptiedGroupIds) ? data.emptiedGroupIds : [])
      .map(g => String(g || '').trim())
      .filter(Boolean)
  );
  if (data.groupId) emptiedGids.add(String(data.groupId).trim());

  if (Array.isArray(room.messages)) {
    room.messages = room.messages.filter(m => {
      if (!m) return false;
      const mId = Number(m.id);
      if (Number.isFinite(mId) && delIdSet.has(mId)) return false;
      if (data.groupId) {
        const mCid = String(m.containerId || m.groupId || m.group_id || '').trim();
        if (mCid && mCid === String(data.groupId).trim()) return false;
      }
      return true;
    });
  }

  if (Array.isArray(room.lazyContainers) && emptiedGids.size > 0) {
    room.lazyContainers = room.lazyContainers.filter(
      c => c && !emptiedGids.has(String(c.containerId || c.groupId || '').trim())
    );
  }
  if (room.turnTitles && emptiedGids.size > 0) {
    emptiedGids.forEach(g => { delete room.turnTitles[g]; });
  }
  if (room.loadedContainerIds instanceof Set && emptiedGids.size > 0) {
    emptiedGids.forEach(g => room.loadedContainerIds.delete(g));
  }

  if (typeof data.remainingCount === 'number') {
    room.messageCount = data.remainingCount;
  } else if (Array.isArray(room.messages)) {
    room.messageCount = room.messages.length;
  }
  if (data.preview !== undefined) room.preview = data.preview || '';
  if (data.lastMessageAt !== undefined) room.lastMessageAt = data.lastMessageAt;
  if (data.sessionReset) {
    room.sessionId = null;
    room.isNewSession = (Array.isArray(room.messages) ? room.messages.length === 0 : true);
    if (room.activeGroupId && emptiedGids.has(String(room.activeGroupId))) {
      room.activeGroupId = null;
    }
  }

  room._mutatedSeq = (room._mutatedSeq || 0) + 1;
  saveChatRoomsToStorage(true);
  renderRoomList();
  if (room.id === currentRoomId) {
    renderMessagesForCurrentRoom(false);
    if (typeof updateSessionBar === 'function') updateSessionBar();
    if (typeof updateRoomConfigBar === 'function') updateRoomConfigBar();
  }
  if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === room.id && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
  }
}

function _buildSessionResetExtraHtml(room) {
  const hasActiveSession = Boolean(
    room && (room.sessionId || (typeof isOrchestratorAgentRoomId === 'function' && isOrchestratorAgentRoomId(room.id)))
  );
  if (!hasActiveSession) return '';
  return `
    <div class="delete-session-warn-box">
      <div class="delete-session-warn-title">⚠️ AI 세션 컨텍스트 오염 방지 안내</div>
      <div class="delete-session-warn-desc">
        메시지를 삭제해도 기존 AI 세션이 유지되면 모델이 이전 답변 맥락을 계속 기억할 수 있습니다.
      </div>
      <label class="delete-session-reset-label">
        <input type="checkbox" id="confirm-reset-session-chk" checked>
        <span>연관된 AI 세션도 함께 초기화 (다음 질문부터 새 세션으로 전환)</span>
      </label>
    </div>
  `;
}

function _confirmAndDeleteRoomMessages({ room, title, desc, messageId = null, messageIds = null, groupId = null, fallbackLocalRemove = null }) {
  if (!room) return;
  const live = roomLiveStates[room.id];
  if (live && live.isRunning) {
    showToast('실행 중인 응답은 먼저 중단한 뒤 삭제해 주세요.', 'warning');
    return;
  }

  const extraHtml = _buildSessionResetExtraHtml(room);
  openConfirmModal(
    title,
    desc,
    '삭제',
    async () => {
      const resetChk = document.getElementById('confirm-reset-session-chk');
      const resetSession = resetChk ? Boolean(resetChk.checked) : true;

      const hasServerTarget = Boolean(
        (typeof messageId === 'number' && messageId > 0)
        || (Array.isArray(messageIds) && messageIds.length > 0)
        || (groupId && String(groupId).trim())
      );
      if (!hasServerTarget) {
        if (typeof fallbackLocalRemove === 'function') fallbackLocalRemove();
        showToast('메시지를 삭제했습니다.');
        return;
      }

      try {
        const res = await fetch('/api/chat/message/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            roomId: room.id,
            messageId: messageId || undefined,
            messageIds: (Array.isArray(messageIds) && messageIds.length > 0) ? messageIds : undefined,
            groupId: groupId || undefined,
            resetSession: resetSession,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          showToast(data.error || '메시지 삭제에 실패했습니다.', 'error');
          return;
        }
        applyMessageDeletedLocal(data);
        if (data.sessionReset) {
          showToast('삭제 완료 · AI 세션 컨텍스트도 함께 초기화되었습니다.');
        } else if (data.sessionPollutionWarning) {
          showToast(data.sessionPollutionWarning, 'warning');
        } else {
          showToast(data.deletedCount > 1 ? `메시지 ${data.deletedCount}건을 삭제했습니다.` : '메시지를 삭제했습니다.');
        }
      } catch (err) {
        showToast('메시지 삭제 중 오류가 발생했습니다.', 'error');
      }
    },
    extraHtml
  );
}

function deleteMessageByIndex(idx) {
  const room = getCurrentRoom();
  if (!room || !Array.isArray(room.messages)) return;
  const m = room.messages[idx];
  if (!m) return;
  if (m.queued) {
    cancelQueuedMessageByIndex(idx);
    return;
  }
  const numId = Number(m.id);
  const validId = Number.isFinite(numId) && numId > 0 ? numId : null;
  const preview = String(m.text || '').trim().replace(/\s+/g, ' ').slice(0, 48);
  const desc = preview
    ? `'${preview}${String(m.text || '').trim().length > 48 ? '…' : ''}' 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?`
    : '이 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?';

  _confirmAndDeleteRoomMessages({
    room,
    title: '메시지 삭제',
    desc,
    messageId: validId,
    fallbackLocalRemove: () => {
      room.messages.splice(idx, 1);
      room.messageCount = room.messages.length;
      saveChatRoomsToStorage(true);
      renderMessagesForCurrentRoom(false);
      renderRoomList();
    },
  });
}

function deleteTurnContainer(roomId, turnId, groupId = '') {
  const room = getRoomById(roomId) || getCurrentRoom();
  if (!room) return;
  const cleanGid = String(groupId || '').trim();
  const realGroupId = (cleanGid && !cleanGid.startsWith('turn_u_') && !cleanGid.startsWith('turn_a_') && !cleanGid.startsWith('turn_init_'))
    ? cleanGid
    : '';

  const turnEl = document.getElementById(`turn-${turnId}`);
  const turnPreview = (turnEl && turnEl.getAttribute('data-turn-preview')) || '이 대화 세트';
  let turnMsgIds = [];
  let turnIndices = [];
  if (!realGroupId && Array.isArray(room.messages)) {
    const activeEntries = [];
    room.messages.forEach((m, idx) => {
      if (m && !m.queued) activeEntries.push({ m, idx });
    });
    const turns = groupEntriesIntoTurns(activeEntries);
    const targetTurn = turns.find(t => t && t.turnId === turnId);
    if (targetTurn && Array.isArray(targetTurn.entries)) {
      turnMsgIds = targetTurn.entries
        .map(e => Number(e && e.m && e.m.id))
        .filter(n => Number.isFinite(n) && n > 0);
      turnIndices = targetTurn.entries
        .map(e => e.idx)
        .filter(i => typeof i === 'number' && i >= 0)
        .sort((a, b) => b - a);
    }
  }

  _confirmAndDeleteRoomMessages({
    room,
    title: '대화 세트 삭제',
    desc: `'${turnPreview}' 대화 세트의 모든 메시지와 연관 메모리·작업 원장 기록을 삭제하시겠습니까?`,
    messageIds: turnMsgIds.length > 0 ? turnMsgIds : null,
    groupId: realGroupId || null,
    fallbackLocalRemove: turnIndices.length > 0 ? () => {
      turnIndices.forEach(i => room.messages.splice(i, 1));
      room.messageCount = room.messages.length;
      saveChatRoomsToStorage(true);
      renderMessagesForCurrentRoom(false);
      renderRoomList();
    } : null,
  });
}

// ─── 메시지 말풍선 롱프레스 (브라우저 기본 텍스트 선택 및 개별 복사 버튼 사용) ───
function bindMessageLongPressEvents() {
  // 브라우저 기본 텍스트 선택(Native Text Selection) 동작을 보존하고
  // 메시지 카드별 복사 버튼이 별도로 제공되므로 롱프레스 가로채기 동작은 수행하지 않음.
}
