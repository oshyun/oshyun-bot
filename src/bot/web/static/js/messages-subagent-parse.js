// ─── 하위 에이전트 보고서 파싱·방 ID 추출·안전 네비게이션·위임 스텝 추출 ───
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
    : [CORE_ROOM_ID, '__expert_vault__', '__expert_coding__'];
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
