// ─── 대화방 이력 지연 로딩·페이지네이션·삭제 확인 모달 (rooms-sync.js에서 분리) ───
const _historyFetchSeq = {};
const FLAT_HISTORY_PAGE_SIZE = 50;
window._lazyContainerFetchingMap = window._lazyContainerFetchingMap || {};
window._lazyContainerFailedMap = window._lazyContainerFailedMap || {};
window._olderHistoryFetchingMap = window._olderHistoryFetchingMap || {};

function sortMessagesByServerId(messages) {
  if (!Array.isArray(messages)) return [];
  return messages.sort((a, b) => {
    const aHasId = typeof a.id === 'number';
    const bHasId = typeof b.id === 'number';
    if (aHasId && bHasId) return a.id - b.id;
    if (aHasId) return -1;
    if (bHasId) return 1;
    return 0;
  });
}

function markRoomAndTasksReadOptimistic(roomId) {
  if (!roomId) return;
  const room = typeof getRoomById === 'function' ? getRoomById(roomId) : null;
  if (room) room.unread = false;

  if (typeof latestMasterTasks !== 'undefined' && Array.isArray(latestMasterTasks)) {
    const tasksToReview = latestMasterTasks.filter(t => t && (t.roomId === roomId || t.id === roomId) && !t.reviewed);
    tasksToReview.forEach(t => {
      t.reviewed = true;
      t.reviewedAt = Date.now() / 1000;
      if (t.id) {
        fetch('/api/orchestrator/task/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ taskId: t.id, reviewed: true }),
        }).catch(err => console.warn('태스크 검토 서버 동기화 실패:', err));
      }
    });
    if (tasksToReview.length > 0 && typeof updateMasterTopbarBadge === 'function') {
      updateMasterTopbarBadge();
    }
  }
  fetch('/api/orchestrator/room/mark-read', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ roomId }),
  }).catch(err => console.warn('대화방 읽음 처리 서버 동기화 실패:', err));
}

async function loadChatHistoryFromServer(roomId, sessionId, options = {}) {
  const targetId = roomId || sessionId;
  if (!targetId) return;
  const reqSeq = (_historyFetchSeq[targetId] = (_historyFetchSeq[targetId] || 0) + 1);
  const reqStartedAt = Date.now();
  const useLazyHistory = !(options && options.forceFull);
  const isFlatMode = typeof FLAT_CHAT_TIMELINE_MODE !== 'undefined' && FLAT_CHAT_TIMELINE_MODE;
  const effectiveFlatPaged = useLazyHistory && isFlatMode;
  const effectiveLazy = useLazyHistory && !isFlatMode;
  try {
    const url = '/api/chat/history?roomId=' + encodeURIComponent(roomId || '') +
                '&sessionId=' + encodeURIComponent(sessionId || '') +
                (effectiveLazy ? '&lazy=1' : '') +
                (effectiveFlatPaged ? `&flat=1&limit=${FLAT_HISTORY_PAGE_SIZE}` : '');
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn(url, {}, 5000);
    const data = await res.json();
    if (_historyFetchSeq[targetId] !== reqSeq) return;
    let room = getRoomById(roomId) || getRoomById(sessionId);
    if (data.ok && Array.isArray(data.messages)) {
      if (!room && roomId) {
        room = {
          id: roomId,
          roomId: roomId,
          title: data.title || '하위 세션',
          preview: '',
          messageCount: data.messages.length,
          messages: [],
          updatedAt: Date.now()
        };
        chatRooms.push(room);
      }
      if (room) {
        const serverMsgs = data.messages.filter(m => m && typeof m === 'object');
        if (Array.isArray(room.messages) && room.messages.length > 0) {
          const prevExpandedMap = new Map();
          room.messages.forEach(oldM => {
            if (oldM && oldM._expanded && oldM.id) {
              prevExpandedMap.set(oldM.id, true);
            }
          });
          if (prevExpandedMap.size > 0) {
            serverMsgs.forEach(sm => {
              if (sm && sm.id && prevExpandedMap.has(sm.id)) {
                sm._expanded = true;
              }
            });
          }
        }
        const serverIds = new Set(serverMsgs.map(m => m.id).filter(id => id !== undefined && id !== null && id !== ''));
        let maxServerId = 0;
        for (const sid of serverIds) {
          if (typeof sid === 'number' && sid > maxServerId) maxServerId = sid;
        }
        const serverRecentTail = serverMsgs.slice(-12);
        const liveRunUserId = data.liveRun ? data.liveRun.userMsgId : null;
        const liveRunClientId = data.liveRun ? data.liveRun.clientMsgId : null;
        const liveQueuedClientIds = new Set(
          (data.liveRun && Array.isArray(data.liveRun.queuedMessages) ? data.liveRun.queuedMessages : [])
            .map(qm => qm && qm.clientMsgId)
            .filter(Boolean)
        );
        if (liveRunUserId && liveRunClientId) {
          const matchedServerMsg = serverMsgs.find(sm => sm && sm.id === liveRunUserId);
          if (matchedServerMsg && !matchedServerMsg.clientMsgId) {
            matchedServerMsg.clientMsgId = liveRunClientId;
          }
        }
        const nowMs = Date.now();
        const prevMsgs = Array.isArray(room.messages) ? room.messages : [];
        const localExtra = prevMsgs.filter(m => {
              if (!m || typeof m !== 'object') return false;
              const mHasId = (m.id !== undefined && m.id !== null && m.id !== '');
              if (mHasId) {
                return !serverIds.has(m.id) && typeof m.id === 'number' && m.id > maxServerId;
              }
              if (m.queued) {
                if (liveRunClientId && m.clientMsgId === liveRunClientId) return false;
                if (data.liveRun) {
                  if (m._localPendingAt && (nowMs - m._localPendingAt) < 3000) return true;
                  return Boolean(m.clientMsgId && liveQueuedClientIds.has(m.clientMsgId));
                }
                return Boolean(m._localPendingAt && (nowMs - m._localPendingAt) < 3000);
              }
              if (m.clientMsgId) {
                if (serverMsgs.some(sm => sm && (sm.clientMsgId === m.clientMsgId || (sm.id && sm.id === m.id)))) {
                  return false;
                }
                if (liveRunClientId && m.clientMsgId === liveRunClientId && liveRunUserId && serverIds.has(liveRunUserId)) {
                  return false;
                }
                const mRole = m.sender || m.role || 'user';
                const mText = String(m.text || '').trim();
                const alreadyInServerTail = serverRecentTail.some(sm => {
                  if (!sm || (sm.sender || sm.role || '') !== mRole) return false;
                  if (String(sm.text || '').trim() !== mText) return false;
                  if (sm.clientMsgId && m.clientMsgId && String(sm.clientMsgId) !== String(m.clientMsgId)) return false;
                  if (sm.id && prevMsgs.some(pm => pm && pm !== m && pm.id === sm.id)) return false;
                  return true;
                });
                return !alreadyInServerTail;
              }
              return false;
            });

        // 서버의 liveRun(SSOT)을 기준으로 클라이언트 liveState 를 선제 수렴시킨다.
        let reconciledHistoryLive = false;
        if (data.liveRun && data.liveRun.isRunning && !(data.liveRun.jobId && typeof isJobTerminal === 'function' && isJobTerminal(data.liveRun.jobId))) {
          applyActiveRunsSnapshot([data.liveRun], false);
        } else if ('liveRun' in data && !data.liveRun) {
          const staleLive = roomLiveStates[room.id] || (room.sessionId ? roomLiveStates[room.sessionId] : null);
          if (staleLive && staleLive.isRunning) {
            const asstCompletedInServer = Boolean(
              staleLive.asstMsgId &&
              serverMsgs.some(sm => sm && sm.id === staleLive.asstMsgId && String(sm.text || '').trim().length > 0)
            );
            const keepOptimistic = Boolean(
              !asstCompletedInServer &&
              typeof isOptimisticRunPending === 'function' &&
              isOptimisticRunPending(staleLive) &&
              Number(staleLive.optimisticPendingAt || 0) > reqStartedAt
            );
            if (!keepOptimistic) {
              if (typeof clearRoomLiveState === 'function') {
                clearRoomLiveState(room.id, { markTerminal: true });
                if (room.sessionId && room.sessionId !== room.id) clearRoomLiveState(room.sessionId, { markTerminal: true });
              } else {
                Object.assign(staleLive, { isRunning: false, jobId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 });
              }
              if (room.status === 'running') room.status = 'completed';
              reconciledHistoryLive = true;
            }
          }
        }

        // 현재 대화방이 실제로 실행 중인 경우에만, DB에 미리 생성된 빈(미완료) 어시스턴트 레코드가 liveRow와 중복되지 않도록 제외
        const curLiveState = roomLiveStates[room.id] || (room.sessionId ? roomLiveStates[room.sessionId] : null);
        if (curLiveState && curLiveState.isRunning && serverMsgs.length > 0) {
          const liveAsstIdx = curLiveState.asstMsgId
            ? serverMsgs.findIndex(sm => sm && (sm.sender === 'assistant' || sm.role === 'assistant') && sm.id === curLiveState.asstMsgId)
            : -1;
          if (liveAsstIdx !== -1) {
            const targetSm = serverMsgs[liveAsstIdx];
            const isSlot = Boolean(
              targetSm.channel === 'thread_bypass' ||
              targetSm.isSlotPlaceholder ||
              (Array.isArray(targetSm.steps) && targetSm.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
            );
            if (!String(targetSm.text || '').trim() && !isSlot) {
              serverMsgs.splice(liveAsstIdx, 1);
            }
          } else {
            const lastSm = serverMsgs[serverMsgs.length - 1];
            if (lastSm && (lastSm.sender === 'assistant' || lastSm.role === 'assistant')) {
              const isSlot = Boolean(
                lastSm.channel === 'thread_bypass' ||
                lastSm.isSlotPlaceholder ||
                (Array.isArray(lastSm.steps) && lastSm.steps.some(s => s && (s.kind === 'subagent_bypass' || s.tool === 'bypass')))
              );
              const isPlaceholder = !String(lastSm.text || '').trim() && !isSlot;
              if (isPlaceholder) {
                serverMsgs.pop();
              }
            }
          }
        }

        const prevLoadedIds = room.loadedContainerIds instanceof Set ? room.loadedContainerIds : new Set();
        const isLazyResp = Boolean(data.lazy && Array.isArray(data.containers));
        const isFlatPagedResp = Boolean(typeof data.hasMore === 'boolean');
        let preservedLazyMsgs = [];
        let preservedOlderMsgs = [];
        if (isLazyResp) {
          room.lazyContainers = data.containers;
          const nextLoadedSet = new Set();
          data.containers.forEach(c => {
            if (!c || !c.containerId) return;
            if (c.loaded || c.isExpandedDefault || prevLoadedIds.has(c.containerId)) {
              nextLoadedSet.add(c.containerId);
              c.loaded = true;
            }
          });
          room.loadedContainerIds = nextLoadedSet;
          if (Array.isArray(room.messages) && prevLoadedIds.size > 0) {
            preservedLazyMsgs = room.messages.filter(m => {
              if (!m || !m.id) return false;
              const mCid = m.containerId || m.groupId || m.group_id || null;
              return Boolean(mCid && prevLoadedIds.has(mCid) && !serverIds.has(m.id));
            });
          }
        } else {
          room.lazyContainers = null;
          room.loadedContainerIds = null;
        }

        if (isFlatPagedResp) {
          let minServerId = Infinity;
          for (const sid of serverIds) {
            if (typeof sid === 'number' && sid < minServerId) minServerId = sid;
          }
          if (Array.isArray(room.messages) && minServerId < Infinity) {
            preservedOlderMsgs = room.messages.filter(
              m => m && typeof m.id === 'number' && m.id < minServerId && !serverIds.has(m.id)
            );
          }
          if (preservedOlderMsgs.length > 0 && room.oldestMsgId && typeof room.oldestMsgId === 'number' && room.oldestMsgId < minServerId) {
            room.hasMoreHistory = Boolean(room.hasMoreHistory);
          } else {
            room.hasMoreHistory = Boolean(data.hasMore);
            room.oldestMsgId = data.nextBeforeId || (serverMsgs[0] && serverMsgs[0].id) || null;
          }
          room.totalMessageCount = typeof data.totalCount === 'number' ? data.totalCount : null;
        } else if (!isLazyResp) {
          room.hasMoreHistory = false;
          room.oldestMsgId = null;
          room.totalMessageCount = null;
        }

        const mergedMsgs = sortMessagesByServerId(
          deduplicateMessagesList([...preservedOlderMsgs, ...preservedLazyMsgs, ...serverMsgs, ...localExtra])
        );
        room.messages = mergedMsgs;
        if (isLazyResp) {
          room.messageCount = Math.max(room.messages.length, data.containers.reduce((acc, c) => acc + (Number(c.messageCount) || 0), 0));
        } else if (isFlatPagedResp && typeof room.totalMessageCount === 'number') {
          room.messageCount = Math.max(room.messages.length, room.totalMessageCount);
        } else {
          room.messageCount = room.messages.length;
        }
        room.historyLoaded = true;
        if (room.messages.length > 0) {
          const lastM = room.messages[room.messages.length - 1];
          if (lastM && lastM.createdAt) {
            room.lastMessageAt = lastM.createdAt;
          }
        } else {
          room.lastMessageAt = null;
        }
        if (data.messages.length > 0 || (isLazyResp && data.containers.length > 0)) room.isNewSession = false;
        if (sessionId) room.sessionId = sessionId;
        if (data.model !== undefined) room.model = data.model;
        if (data.effort !== undefined) room.effort = data.effort;
        if (data.workdir !== undefined) room.workdir = data.workdir;
        if (reconciledHistoryLive) {
          if (typeof syncLiveElapsedTimer === 'function') syncLiveElapsedTimer();
          if (typeof setAgentAvatarStatus === 'function' && !Object.values(roomLiveStates).some(s => s && s.isRunning)) {
            setAgentAvatarStatus('idle', '대기 중');
          }
          if (typeof updateComposerStatusBar === 'function') updateComposerStatusBar();
          if (typeof updateSendButtonState === 'function') updateSendButtonState();
          if (room.id === currentRoomId && typeof setOrbState === 'function' && !isVoiceRecording) {
            setOrbState('idle', '준비 완료');
          }
        }
        saveChatRoomsToStorage(true);
        if (room.id === currentRoomId) {
          renderMessagesForCurrentRoom(false);
          updateRoomConfigBar();
          focusChatInput({ isInitialLoad: true });
        }
        if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (room.id === currentThreadRoomId || room.sessionId === currentThreadRoomId)) {
          if (typeof renderThreadPanelBody === 'function') {
            renderThreadPanelBody();
          }
        }
        renderRoomList();
      }
    } else if (room && room.id === currentRoomId) {
      if (data && data.liveRun) {
        applyActiveRunsSnapshot([data.liveRun], false);
      }
      renderMessagesForCurrentRoom(false);
    }
  } catch (err) {
    const room = getRoomById(roomId) || getRoomById(sessionId);
    if (room) {
      room.historyLoadFailed = true;
    }
    if (room && room.id === currentRoomId) {
      renderMessagesForCurrentRoom(false);
      if (typeof showToast === 'function') {
        showToast('대화 이력을 불러오지 못했습니다. 방을 다시 선택해 재시도해 주세요.');
      }
    }
    if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId && (roomId === currentThreadRoomId || sessionId === currentThreadRoomId)) {
      if (typeof renderThreadPanelBody === 'function') {
        renderThreadPanelBody();
      }
    }
  }
}

async function loadContainerMessagesFromServer(roomId, containerId) {
  if (!roomId || !containerId) return false;
  const fetchKey = `${roomId}__${containerId}`;
  if (window._lazyContainerFetchingMap[fetchKey]) {
    return window._lazyContainerFetchingMap[fetchKey];
  }
  delete window._lazyContainerFailedMap[fetchKey];
  const markFailedAndRender = (targetRoomId) => {
    window._lazyContainerFailedMap[fetchKey] = true;
    delete window._lazyContainerFetchingMap[fetchKey];
    if (targetRoomId === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
      renderMessagesForCurrentRoom(false);
    }
    return false;
  };
  const promise = (async () => {
    try {
      const url = '/api/chat/container-messages?roomId=' + encodeURIComponent(roomId) +
                  '&containerId=' + encodeURIComponent(containerId);
      const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
      const res = await fetchFn(url, {}, 5000);
      if (!res || !res.ok) {
        return markFailedAndRender(roomId);
      }
      const data = await res.json();
      const room = getRoomById(roomId);
      if (!room || !data || !data.ok || !Array.isArray(data.messages)) {
        return markFailedAndRender(room ? room.id : roomId);
      }
      if (!(room.loadedContainerIds instanceof Set)) {
        room.loadedContainerIds = new Set();
      }
      room.loadedContainerIds.add(containerId);
      if (Array.isArray(room.lazyContainers)) {
        const lc = room.lazyContainers.find(c => c && c.containerId === containerId);
        if (lc) lc.loaded = true;
      }
      const existingMsgs = Array.isArray(room.messages) ? room.messages : [];
      const merged = sortMessagesByServerId(deduplicateMessagesList([...existingMsgs, ...data.messages]));
      room.messages = merged;
      saveChatRoomsToStorage(true);
      if (room.id === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
        renderMessagesForCurrentRoom(false);
      }
      return true;
    } catch (err) {
      return markFailedAndRender(roomId);
    } finally {
      delete window._lazyContainerFetchingMap[fetchKey];
    }
  })();
  window._lazyContainerFetchingMap[fetchKey] = promise;
  return promise;
}

async function loadOlderFlatMessagesFromServer(roomId) {
  const room = getRoomById(roomId);
  if (!room || !room.hasMoreHistory || !room.oldestMsgId) return false;
  const fetchKey = String(room.id || roomId);
  if (window._olderHistoryFetchingMap[fetchKey]) {
    return window._olderHistoryFetchingMap[fetchKey];
  }
  const beforeId = room.oldestMsgId;
  room.isLoadingOlderHistory = true;
  if (room.id === currentRoomId) {
    const btn = document.querySelector('#messages-container .flat-load-more-btn');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '이전 대화 불러오는 중…';
    }
  }
  let succeeded = false;
  const promise = (async () => {
    try {
      const url = '/api/chat/history?roomId=' + encodeURIComponent(room.id) +
                  '&sessionId=' + encodeURIComponent(room.sessionId || '') +
                  `&flat=1&limit=${FLAT_HISTORY_PAGE_SIZE}&beforeId=${encodeURIComponent(String(beforeId))}`;
      const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
      const res = await fetchFn(url, {}, 5000);
      if (!res || !res.ok) return false;
      const data = await res.json();
      if (!data || !data.ok || !Array.isArray(data.messages)) return false;

      const olderMsgs = data.messages.filter(m => m && typeof m === 'object');
      const existingMsgs = Array.isArray(room.messages) ? room.messages : [];
      const merged = sortMessagesByServerId(deduplicateMessagesList([...olderMsgs, ...existingMsgs]));
      room.messages = merged;
      room.hasMoreHistory = Boolean(data.hasMore);
      room.oldestMsgId = data.nextBeforeId || (merged[0] && merged[0].id) || null;
      if (typeof data.totalCount === 'number') {
        room.totalMessageCount = data.totalCount;
        room.messageCount = Math.max(room.messages.length, data.totalCount);
      } else {
        room.messageCount = Math.max(room.messageCount || 0, room.messages.length);
      }
      room.isLoadingOlderHistory = false;
      succeeded = true;
      saveChatRoomsToStorage(true);
      if (room.id === currentRoomId && typeof renderMessagesForCurrentRoom === 'function') {
        renderMessagesForCurrentRoom(false, { preserveScrollForPrepend: true });
      }
      return true;
    } catch (_) {
      return false;
    } finally {
      room.isLoadingOlderHistory = false;
      delete window._olderHistoryFetchingMap[fetchKey];
      if (!succeeded && room.id === currentRoomId) {
        const btn = document.querySelector('#messages-container .flat-load-more-btn');
        if (btn) {
          btn.disabled = false;
          btn.textContent = '불러오기 실패 · 다시 시도';
        }
      }
    }
  })();
  window._olderHistoryFetchingMap[fetchKey] = promise;
  return promise;
}

function openConfirmModal(title, desc, okLabel, onConfirm, extraHtml = '') {
  const modal = document.getElementById('modal-confirm');
  const titleEl = document.getElementById('modal-confirm-title');
  const descEl = document.getElementById('modal-confirm-desc');
  const extraEl = document.getElementById('modal-confirm-extra');
  const okBtn = document.getElementById('modal-confirm-ok');
  if (!modal || !okBtn) {
    if (confirm(desc)) onConfirm();
    return;
  }
  if (titleEl) titleEl.innerText = title || '확인';
  if (descEl) descEl.innerText = desc || '';
  if (extraEl) {
    extraEl.innerHTML = extraHtml || '';
    extraEl.style.display = extraHtml ? 'block' : 'none';
  }
  okBtn.innerText = okLabel || '확인';
  confirmModalCallback = onConfirm;
  okBtn.onclick = () => {
    const cb = confirmModalCallback;
    try {
      if (typeof cb === 'function') cb();
    } finally {
      closeConfirmModal();
    }
  };
  modal.style.display = 'flex';
  if (typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.open('modal-confirm', {
      close: (opts) => closeConfirmModal({ ...(opts || {}), fromManager: true }),
    });
  }
  setTimeout(() => {
    if (okBtn) okBtn.focus();
  }, 40);
}

function closeConfirmModal(options = {}) {
  const opts = (options && typeof options === 'object') ? options : {};
  const modal = document.getElementById('modal-confirm');
  const extraEl = document.getElementById('modal-confirm-extra');
  if (extraEl) {
    extraEl.innerHTML = '';
    extraEl.style.display = 'none';
  }
  if (modal) modal.style.display = 'none';
  confirmModalCallback = null;
  if (!opts.fromManager && typeof OverlayHistoryManager !== 'undefined') {
    OverlayHistoryManager.close('modal-confirm', opts);
  }
}

async function deleteRoom(e, roomId) {
  if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
  if (!roomId || ORCHESTRATOR_ROOM_IDS.includes(roomId)) {
    showToast('전문가/마스터 에이전트 대화방은 삭제할 수 없습니다.');
    return;
  }
  const roomToDelete = chatRooms.find(r => r.id === roomId);
  const title = roomToDelete ? roomToDelete.title : '대화방';
  const isEmpty = !roomToDelete || ((!roomToDelete.messages || roomToDelete.messages.length === 0) && !(roomToDelete.messageCount > 0));
  if (!isEmpty) {
    openConfirmModal(
      '대화 삭제',
      `'${title}' 대화를 삭제하시겠습니까?`,
      '삭제',
      () => executeBatchDeleteRooms([roomId])
    );
    return;
  }
  await executeBatchDeleteRooms([roomId]);
}

async function executeBatchDeleteRooms(targetRoomIds) {
  const idSet = new Set((targetRoomIds || []).map(x => String(x || '').trim()).filter(Boolean));
  for (const orchId of ORCHESTRATOR_ROOM_IDS) {
    idSet.delete(orchId);
  }
  if (idSet.size === 0) return;

  const roomsToDelete = chatRooms.filter(r => r && (idSet.has(String(r.id)) || (r.sessionId && idSet.has(String(r.sessionId)))));
  const allRoomIds = new Set(idSet);
  const allSessionIds = new Set();

  for (const r of roomsToDelete) {
    if (r.id) allRoomIds.add(String(r.id));
    if (r.sessionId) allSessionIds.add(String(r.sessionId));
    else if (r.id) allSessionIds.add(String(r.id));
  }
  for (const rawId of idSet) {
    allSessionIds.add(rawId);
  }

  for (const rid of allRoomIds) {
    const liveState = roomLiveStates[rid];
    if (liveState && liveState.isRunning && socket && socket.readyState === WebSocket.OPEN) {
      try { socket.send(JSON.stringify({ type: 'cancel', roomId: rid })); } catch (_) {}
    }
    delete roomLiveStates[rid];
    selectedRoomIds.delete(rid);
  }

  const roomIdsArr = Array.from(allRoomIds);
  const sessionIdsArr = Array.from(allSessionIds);

  const wasCurrentDeleted = allRoomIds.has(String(currentRoomId)) || allSessionIds.has(String(currentRoomId));
  const sidebarWasOpen = !!document.getElementById('room-sidebar')?.classList.contains('open');
  chatRooms = chatRooms.filter(r => {
    if (!r) return false;
    const rid = String(r.id || '');
    const sid = String(r.sessionId || '');
    return !allRoomIds.has(rid) && !allSessionIds.has(rid) && (!sid || (!allRoomIds.has(sid) && !allSessionIds.has(sid)));
  });
  saveChatRoomsToStorage();

  const deletedCount = Math.max(roomsToDelete.length, idSet.size);
  if (isRoomSelectionMode) {
    exitRoomSelectionMode();
  }

  if (wasCurrentDeleted) {
    ensureCoreRoom();
    selectRoom(CORE_ROOM_ID, { keepDrawerOpen: sidebarWasOpen, historyMode: 'replace' });
  } else {
    renderRoomList();
  }
  if (sidebarWasOpen) {
    openRoomDrawer();
  }
  triggerHaptic(18);
  showToast(deletedCount > 1 ? `${deletedCount}개의 대화가 삭제되었습니다.` : '대화가 삭제되었습니다.');

  try {
    await fetch('/api/session/batch-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        roomId: roomIdsArr[0] || '',
        sessionId: sessionIdsArr[0] || '',
        roomIds: roomIdsArr,
        sessionIds: sessionIdsArr
      })
    });
  } catch (_) {}
}

function setAgentAvatarStatus(state, snippet) {
  const dot = document.getElementById('avatar-status-dot');
  const snippetEl = document.getElementById('avatar-status-snippet');
  if (state === 'offline') {
    if (dot) dot.className = 'status-dot offline';
    if (snippetEl) snippetEl.innerText = snippet || '재연결 중…';
    return;
  }
  const activeBurnJob = (typeof getActiveBurnJob === 'function') ? getActiveBurnJob() : null;
  const runningCount = Object.values(roomLiveStates).filter(s => s && s.isRunning).length + (activeBurnJob ? 1 : 0);
  if (runningCount > 0) {
    if (dot) dot.className = 'status-dot working';
    if (snippetEl) {
      snippetEl.innerText = activeBurnJob && runningCount === 1
        ? '토큰 버닝 실행 중'
        : `${runningCount}개 세션 실행 중`;
    }
  } else {
    if (dot) dot.className = 'status-dot idle';
    if (snippetEl) snippetEl.innerText = '대기 중';
  }
}

