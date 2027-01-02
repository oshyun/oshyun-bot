function buildUserReplyContextLabelDom(m, idx) {
  if (!m || typeof m !== 'object') return null;
  const meta = (m.replyMeta && typeof m.replyMeta === 'object')
    ? m.replyMeta
    : ((m.classificationMeta && typeof m.classificationMeta.replyMeta === 'object') ? m.classificationMeta.replyMeta : null);
  const targetGid = String((meta && meta.groupId) || m.replyToGroupId || '').trim();
  const childRoomId = String((meta && meta.childRoomId) || m.replyToChildRoomId || '').trim();
  const threadTitle = String((meta && meta.threadTitle) || m.replyToThreadTitle || '').trim();
  let preview = String((meta && meta.preview) || m.replyToPreview || threadTitle || '').replace(/\s+/g, ' ').trim();
  if (!targetGid && !childRoomId && !threadTitle && !preview) return null;

  let targetIdx = -1;
  if (targetGid && typeof getCurrentRoom === 'function') {
    const curRoom = getCurrentRoom();
    if (curRoom && Array.isArray(curRoom.messages)) {
      for (let i = Math.min(idx - 1, curRoom.messages.length - 1); i >= 0; i--) {
        const cm = curRoom.messages[i];
        if (!cm) continue;
        const cGid = String(cm.groupId || cm.group_id || cm.containerId || '').trim();
        if (cGid && cGid === targetGid) {
          targetIdx = i;
          if (!preview && (cm.sender || cm.role) === 'user') {
            preview = String(cm.text || '').replace(/\s+/g, ' ').trim();
          }
          break;
        }
      }
      if (!preview && targetIdx !== -1) {
        const cm = curRoom.messages[targetIdx];
        preview = String((cm && (cm.turnTitle || cm.containerTitle || cm.text)) || '').replace(/\s+/g, ' ').trim();
      }
    }
  }
  const cleanBase = (typeof summarizeReplyTargetText === 'function'
    ? summarizeReplyTargetText(preview, 36)
    : (preview.length > 36 ? preview.slice(0, 35).trim() + '…' : preview)) || '이전 대화';
  const labelText = cleanBase.endsWith('에 대한 후속 질문') ? cleanBase : `${cleanBase}에 대한 후속 질문`;

  const isClickable = targetIdx >= 0 && typeof jumpToMessageByIndex === 'function';
  const el = document.createElement(isClickable ? 'button' : 'div');
  el.className = 'user-reply-context-label' + (isClickable ? '' : ' is-static');
  if (isClickable) {
    el.type = 'button';
    el.title = '원본 대화로 이동';
    el.onclick = (ev) => {
      ev.stopPropagation();
      jumpToMessageByIndex(targetIdx);
    };
  }
  el.innerHTML = `<svg class="user-reply-icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="15 10 20 15 15 20"/><path d="M4 4v7a4 4 0 0 0 4 4h12"/></svg><span class="user-reply-text">${escapeHtml(labelText)}</span>`;
  return el;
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

  // 2. 마스터 에이전트 (__core__)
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
      avatarIcon: typeof getAgentMonolineIconSvg === 'function' ? getAgentMonolineIconSvg(customCfg.id) : ICONS.spark,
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
      avatarIcon = typeof getAgentMonolineIconSvg === 'function' ? getAgentMonolineIconSvg(parentCustomCfg.id) : ICONS.spark;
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
      ? `<button type="button" class="sub-agent-room-btn" data-sub-target="${escapeHtml(navSubTarget)}" data-sub-title="${escapeHtml(displaySubTitle)}" onclick="event.stopPropagation(); openSubSessionChip(this.dataset.subTarget, this.dataset.subTitle);" title="클릭 시 [${escapeHtml(displaySubTitle)}] 스레드 미리보기 열기">${escapeHtml(displaySubTitle)}<span class="child-nav-hint">↗</span></button>`
      : `<span style="font-weight:600;">${escapeHtml(parsed.roomTitle || '하위 에이전트')}</span>`;
    head.innerHTML = `<span class="assistant-avatar sub-agent-avatar${avatarErrCls}">${ICONS.spark}</span>${roomChipHtml}<span class="model-tag sub-agent-tag is-${parsed.statusKind}"${tagTitleAttr}>${escapeHtml(parsed.metaBadge)}</span>${buildMsgTimeHtml(m.createdAt)}`;
    row.appendChild(head);

    const md = document.createElement('div');
    md.className = 'md sub-agent-md';
    populateCollapsibleSubAgentMarkdownDom(md, m, parsed.bodyMarkdown);
    row.appendChild(md);

    const isCoreNow = typeof currentRoomId !== 'undefined' && typeof CORE_ROOM_ID !== 'undefined' && currentRoomId === CORE_ROOM_ID;
    if (isCoreNow && childRoomId && typeof buildThreadCardActionBarDom === 'function') {
      row.appendChild(buildThreadCardActionBarDom({
        childRoomId,
        taskId: parsed.taskId || '',
        title: displaySubTitle || parsed.roomTitle || '',
        groupId: m.groupId || m.group_id || m.containerId || '',
        msgIdx: idx,
        previewText: parsed.roomTitle || parsed.bodyMarkdown || '',
        showThreadBtn: true,
      }));
    }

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
    const userReplyLabel = buildUserReplyContextLabelDom(m, idx);
    if (userReplyLabel) {
      row.appendChild(userReplyLabel);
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
            <div class="msg-attachment-item" data-file-url="${escapeHtml(fileUrl)}" onclick="openImageLightbox(this.dataset.fileUrl, this)" title="${escapeHtml(att.name || '이미지')}">
              <img src="${escapeHtml(fileUrl)}" alt="${escapeHtml(att.name || '이미지')}" loading="lazy">
            </div>
          `;
        }
        return `
          <a class="msg-attachment-item" href="${escapeHtml(fileUrl)}" target="_blank" rel="noopener noreferrer" style="padding:8px 12px;font-size:13px;color:var(--accent);text-decoration:none;">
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
      const setBubbleText = (el, text) => {
        if (typeof linkifyUserBubbleText === 'function') {
          el.innerHTML = linkifyUserBubbleText(text);
        } else {
          el.textContent = text;
        }
      };
      if (!isLongBubble) {
        b.className = 'bubble';
        setBubbleText(b, msgText);
      } else {
        const expanded = Boolean(m._expanded);
        b.className = `bubble is-collapsible ${expanded ? 'is-expanded' : 'is-collapsed'}`;
        const bodyEl = document.createElement('div');
        bodyEl.className = 'bubble-text-body';
        setBubbleText(bodyEl, msgText);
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
        b.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest && ev.target.closest('a')) return;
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

    const isCoreNow = typeof currentRoomId !== 'undefined' && typeof CORE_ROOM_ID !== 'undefined' && currentRoomId === CORE_ROOM_ID;
    if (isCoreNow && meta.isBypassOrSlot && meta.effectiveThreadRoomId && typeof buildThreadCardActionBarDom === 'function') {
      row.appendChild(buildThreadCardActionBarDom({
        childRoomId: meta.effectiveThreadRoomId,
        taskId: meta.targetThreadTaskId || '',
        title: meta.effectiveThreadTitle || '',
        groupId: m.groupId || m.group_id || m.containerId || '',
        msgIdx: idx,
        previewText: meta.effectiveThreadTitle || meta.displayBody || '',
        showThreadBtn: false,
      }));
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
      <button class="icon-btn android-only-btn" onclick="shareMessageByIndex(${idx})" title="공유" aria-label="공유"><svg class="i" viewBox="0 0 24 24"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg></button>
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

