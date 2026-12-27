// ─── 세션 중단 및 음성 입력 (Web Speech API & TTS) ───
async function abortCurrentSession(roomId = currentRoomId) {
  const targetRoomId = String(roomId || currentRoomId || '').trim() || currentRoomId;
  const isCurrentTarget = (targetRoomId === currentRoomId);

  if (isCurrentTarget) {
    resetVoiceBuffers();
    hasDispatchedSpeech = true;
    stopVoiceRecording(true);
    const inputEl = document.getElementById('chat-input');
    if (inputEl) { isImeComposing = false; onChatInput(); }

    if (currentAudio) {
      try { currentAudio.pause(); } catch (_) {}
      currentAudio = null;
    }
  }

  let sentViaWs = false;
  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(JSON.stringify({ type: 'cancel', roomId: targetRoomId, terminateSession: false }));
      sentViaWs = true;
    } catch (_) {
      sentViaWs = false;
    }
  }

  const targetRoom = getRoomById(targetRoomId) || (isCurrentTarget ? getCurrentRoom() : null);
  if (targetRoom && Array.isArray(targetRoom.messages)) {
    targetRoom.messages = targetRoom.messages.filter(m => !(m && m.queued));
    saveChatRoomsToStorage();
  }

  if (typeof clearRoomLiveState === 'function') {
    clearRoomLiveState(targetRoomId, { markTerminal: true });
  } else if (roomLiveStates[targetRoomId]) {
    Object.assign(roomLiveStates[targetRoomId], { isRunning: false, jobId: '', asstMsgId: null, replyGroupId: null, feed: '', steps: [], streamText: '', startedAt: 0, queueCount: 0, optimisticPendingAt: 0 });
  }
  syncLiveElapsedTimer();

  if (isCurrentTarget) {
    setAgentAvatarStatus('idle', '대기 중');
    setOrbState('idle', '중단됨');
    renderMessagesForCurrentRoom();
    updateSendButtonState();
  }
  if (typeof currentThreadRoomId !== 'undefined' && currentThreadRoomId === targetRoomId && typeof renderThreadPanelBody === 'function') {
    renderThreadPanelBody();
  }
  renderRoomList();
  showToast('생성을 중단했습니다.');

  if (!sentViaWs) {
    try {
      await fetch('/api/chat/room/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ roomId: targetRoomId, terminateSession: false }),
      });
      if (targetRoom && typeof loadChatHistoryFromServer === 'function') {
        loadChatHistoryFromServer(targetRoom.id, targetRoom.sessionId || null).catch(() => {});
      }
    } catch (_) {}
  }
}

function handleAbortButtonClick(event, targetRoomId = currentRoomId) {
  if (event && typeof event.stopPropagation === 'function') {
    event.stopPropagation();
  }
  if (event && typeof event.preventDefault === 'function') {
    event.preventDefault();
  }
  abortCurrentSession(targetRoomId || currentRoomId);
}

function tryStartVoice(silentFailure = false) {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) {
    if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp() && typeof window.OshyunAndroid.startNativeSpeechInput === 'function') {
      if (typeof captureChatInputSelection === 'function') captureChatInputSelection();
      try { window.OshyunAndroid.startNativeSpeechInput(); } catch (_) {}
      return;
    }
    if (!silentFailure) showToast('이 브라우저는 웹 음성 인식을 지원하지 않습니다. 키보드 받아쓰기를 이용해 주세요.');
    return;
  }
  startVoiceRecording(SpeechRecognition, silentFailure);
}

let sttSilenceTimer = null;
let sttRestartTimer = null;
let sttRestartAttempt = 0;
let isUpdatingChatInputFromVoice = false;
let lastVoiceAppliedText = '';
let voiceInsertPrefix = '';
let voiceInsertSuffix = '';
let _syncVoiceSessionOffset = null;

const STT_RETRY_BACKOFF_MS = [200, 500, 1000, 2000, 3000];
const VOICE_CANCEL_SEND_TRIGGER_RE = /(?:^|[\s,.;:!?]+)(?:전송\s*취소(?:해\s*줘요?|해\s*주세요|합니다|할게(?:요)?|해|요)?)[.!?~。…\s]*$/;
const VOICE_SEND_TRIGGER_RE = /(?:^|[\s,.;:!?]+)(?:전송해\s*줘요?|전송해\s*주세요|전송합니다|전송할게(?:요)?|전송해|전송요|전송)[.!?~。…\s]*$/;
const VOICE_UNDO_TRIGGER_RE = /(?:^|[\s,.;:!?]+)(?:방금\s*(?:거|말|문장)\s*(?:지워\s*줘요?|삭제해?\s*줘요?|취소해?\s*줘요?|삭제|취소)|마지막\s*문장\s*(?:지워\s*줘요?|삭제|취소))[.!?~。…\s]*$/;
const VOICE_CLEAR_TRIGGER_RE = /(?:^|[\s,.;:!?]+)(?:다\s*지워\s*줘요?|전체\s*삭제|처음부터\s*다시|다시\s*말할게(?:요)?|비워\s*줘요?|초기화해?\s*줘요?|초기화|음성\s*취소|취소해\s*줘요?|취소)[.!?~。…\s]*$/;

function resolveVoiceBaseBuffer(committedBuffer, currentInputText, lastAppliedText) {
  const liveInput = String(currentInputText || '').trim();
  const lastApplied = String(lastAppliedText || '').trim();
  if (liveInput !== lastApplied) {
    return { base: liveInput, edited: true };
  }
  return { base: String(committedBuffer || '').trim(), edited: false };
}

function buildVoiceInputWithAnchors(prefix, spoken, suffix) {
  const pre = String(prefix || '');
  const mid = String(spoken || '');
  const suf = String(suffix || '');
  if (!mid) {
    return { text: `${pre}${suf}`, caret: pre.length };
  }
  // 커서가 맨 끝에 있고 기존 텍스트가 공백으로 끝나지 않을 때만 자연스러운 공백 삽입
  const isAppendingAtEnd = (!suf && pre.length > 0 && !/\s$/.test(pre) && !/^\s/.test(mid));
  const inserted = isAppendingAtEnd ? ` ${mid}` : mid;
  return {
    text: `${pre}${inserted}${suf}`,
    caret: pre.length + inserted.length,
  };
}

function applyVoiceInputText(text, caretOffset) {
  const nextText = String(text || '');
  isUpdatingChatInputFromVoice = true;
  try {
    if (typeof caretOffset === 'number' && typeof setChatInputTextAndCaret === 'function') {
      setChatInputTextAndCaret(nextText, caretOffset);
    } else {
      setChatInputText(nextText);
    }
    onChatInput();
    lastVoiceAppliedText = nextText;
  } finally {
    isUpdatingChatInputFromVoice = false;
  }
}

function setVoiceInsertAnchorsFromCurrentInput(fallbackText = '') {
  const sel = (typeof getChatInputSelectionOrLast === 'function')
    ? getChatInputSelectionOrLast(true)
    : null;
  const baseText = sel ? sel.text : String(fallbackText || getChatInputText().trim());
  voiceInsertPrefix = sel ? sel.text.slice(0, sel.start) : baseText;
  voiceInsertSuffix = sel ? sel.text.slice(sel.end) : '';
  voiceCommittedBuffer = '';
  currentSpeechTranscript = baseText;
  lastVoiceAppliedText = baseText;
}

function syncVoiceBufferFromManualEdit() {
  if (isUpdatingChatInputFromVoice || !isVoiceRecording) return false;
  const liveInput = getChatInputText();
  const resolved = resolveVoiceBaseBuffer(voiceCommittedBuffer, liveInput, lastVoiceAppliedText);
  if (!resolved.edited) return false;
  setVoiceInsertAnchorsFromCurrentInput(resolved.base);
  if (typeof _syncVoiceSessionOffset === 'function') {
    _syncVoiceSessionOffset();
  }
  return true;
}

function resetVoiceBuffers() {
  currentSpeechTranscript = '';
  lastVoiceAppliedText = '';
  voiceInsertPrefix = '';
  voiceInsertSuffix = '';
  if (typeof voiceCommittedBuffer !== 'undefined') voiceCommittedBuffer = '';
}

function releaseRecognition(discardHandlers = true) {
  if (!recognition) return;
  const rec = recognition;
  recognition = null;
  if (discardHandlers) {
    rec.onstart = null;
    rec.onresult = null;
    rec.onend = null;
    rec.onerror = null;
  }
  try { rec.stop(); } catch (_) {}
}

function clearVoiceTimers() {
  if (sttSilenceTimer) {
    clearTimeout(sttSilenceTimer);
    sttSilenceTimer = null;
  }
  if (sttRestartTimer) {
    clearTimeout(sttRestartTimer);
    sttRestartTimer = null;
  }
}

function normalizeOverlapToken(tok) {
  return String(tok || '').toLowerCase().replace(/[,.;:!?~"'()\[\]{}…·]/g, '').trim();
}

function mergeVoiceOverlap(base, incoming) {
  const left = String(base || '').replace(/\s+/g, ' ').trim();
  const right = String(incoming || '').replace(/\s+/g, ' ').trim();
  if (!left) return right;
  if (!right) return left;

  const leftWords = left.split(' ');
  const rightWords = right.split(' ');
  const maxWordOverlap = Math.min(leftWords.length, rightWords.length);

  for (let k = maxWordOverlap; k >= 1; k--) {
    let matched = true;
    for (let i = 0; i < k; i++) {
      const lTok = normalizeOverlapToken(leftWords[leftWords.length - k + i]);
      const rTok = normalizeOverlapToken(rightWords[i]);
      if (!lTok || !rTok || lTok !== rTok) {
        matched = false;
        break;
      }
    }
    if (matched) {
      const remainder = rightWords.slice(k).join(' ').trim();
      return remainder ? `${left} ${remainder}` : left;
    }
  }

  // 공백 없이 붙은 한국어 접두-접미 중복 보정 (최소 2글자 이상)
  const maxCharOverlap = Math.min(left.length, right.length);
  for (let len = maxCharOverlap; len >= 2; len--) {
    const lTail = left.slice(left.length - len);
    const rHead = right.slice(0, len);
    if (lTail === rHead && !/\s/.test(lTail)) {
      return left + right.slice(len);
    }
  }

  return `${left} ${right}`;
}

function joinVoiceSegments(...parts) {
  return parts.reduce((acc, part) => mergeVoiceOverlap(acc, part), '');
}

function stripVoiceSendTrigger(text) {
  const raw = String(text || '').trim();
  if (!raw) return { text: '', triggered: false };
  if (VOICE_CANCEL_SEND_TRIGGER_RE.test(raw)) {
    return { text: '', triggered: false, cancelled: true };
  }
  const match = raw.match(VOICE_SEND_TRIGGER_RE);
  if (!match) return { text: raw, triggered: false };
  const body = raw.slice(0, match.index).replace(/[\s,.;:!?]+$/, '').trim();
  return { text: body, triggered: true };
}

function detectVoiceEditCommand(text) {
  const raw = String(text || '').trim();
  if (!raw) return { action: null, text: '' };
  const cancelSendMatch = raw.match(VOICE_CANCEL_SEND_TRIGGER_RE);
  if (cancelSendMatch) {
    return {
      action: 'cancel_voice',
      text: raw.slice(0, cancelSendMatch.index).replace(/[\s,.;:!?]+$/, '').trim(),
    };
  }
  const undoMatch = raw.match(VOICE_UNDO_TRIGGER_RE);
  if (undoMatch) {
    return {
      action: 'undo',
      text: raw.slice(0, undoMatch.index).replace(/[\s,.;:!?]+$/, '').trim(),
    };
  }
  const clearMatch = raw.match(VOICE_CLEAR_TRIGGER_RE);
  if (clearMatch) {
    return {
      action: 'clear',
      text: raw.slice(0, clearMatch.index).replace(/[\s,.;:!?]+$/, '').trim(),
    };
  }
  return { action: null, text: raw };
}

function removeLastVoiceSegment(text) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  const parts = raw.split(/(?<=[.!?。…])\s+/).filter(Boolean);
  if (parts.length > 1) return parts.slice(0, -1).join(' ').trim();
  return '';
}

function isManualVoiceMode() {
  return (typeof getVoiceSendMode === 'function') ? getVoiceSendMode() === 'manual' : true;
}

function cancelVoiceInput() {
  hasDispatchedSpeech = true;
  resetVoiceBuffers();
  stopVoiceRecording(true);
  applyVoiceInputText('');
  showToast('음성 입력을 취소했습니다.');
}

function dispatchCurrentVoiceTranscript() {
  const inputEl = document.getElementById('chat-input');
  const raw = inputEl ? getChatInputText().trim() : (currentSpeechTranscript.trim() || getChatInputText().trim());
  const editCmd = detectVoiceEditCommand(raw);
  if (editCmd.action === 'cancel_voice') {
    cancelVoiceInput();
    return;
  }
  const parsed = stripVoiceSendTrigger(raw);
  hasDispatchedSpeech = true;
  resetVoiceBuffers();
  stopVoiceRecording(true);
  applyVoiceInputText('');
  if (parsed.text) {
    sendUserMessage(parsed.text, true);
  } else {
    showToast('전송할 내용이 없습니다.');
  }
}

function toggleVoiceRecording() {
  // 음성 녹음 토글 시 가상 키보드가 강제로 올라오지 않도록 포커스 강제 호출 제거
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) {
    if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp() && typeof window.OshyunAndroid.startNativeSpeechInput === 'function') {
      if (typeof captureChatInputSelection === 'function') captureChatInputSelection();
      try { window.OshyunAndroid.startNativeSpeechInput(); } catch (_) {}
      return;
    }
    showToast('키보드의 마이크(받아쓰기) 버튼을 눌러 말씀해 주세요.');
    return;
  }
  if (isVoiceRecording) {
    // 수동 중지 시에는 누적된 입력 텍스트를 유지해 사용자가 수정하거나 전송 버튼을 누를 수 있게 함
    stopVoiceRecording(true);
  } else {
    startVoiceRecording(SpeechRecognition, false, false);
  }
}

function startVoiceRecording(SpeechCtor, silentFailure = false, isRestart = false) {
  try {
    // 마이크를 새로 켤 때 재생 중인 TTS가 있으면 중지하여 하울링·에코 방지
    if (!isRestart && currentAudio) {
      try { currentAudio.pause(); } catch (_) {}
      currentAudio = null;
    }
    clearVoiceTimers();
    releaseRecognition(true);

    if (!isRestart) {
      setVoiceInsertAnchorsFromCurrentInput();
      hasDispatchedSpeech = false;
      sttRestartAttempt = 0;
    }

    const manualMode = isManualVoiceMode();
    let sessionFinalText = '';
    let sessionLatestText = '';
    let fatalSpeechError = false;
    let retryableErrorCode = '';
    let sessionResultOffset = 0;
    let lastResultLength = 0;

    _syncVoiceSessionOffset = () => {
      sessionResultOffset = lastResultLength;
      sessionFinalText = '';
      sessionLatestText = '';
    };

    const rec = new SpeechCtor();
    recognition = rec;
    rec.lang = 'ko-KR';
    rec.continuous = true;
    rec.interimResults = true;

    rec.onstart = () => {
      if (recognition !== rec) return;
      isVoiceRecording = true;
      document.getElementById('btn-mic')?.classList.add('active');
      const placeholder = manualMode
        ? '음성 누적 중… "전송" 말하기 또는 전송 버튼'
        : '듣고 있습니다… 말씀이 끝나면 자동 전송됩니다';
      setChatInputPlaceholder(placeholder);
      setOrbState('listening', manualMode ? '음성 누적 중…' : '듣고 있습니다…');
      if (typeof updateComposerStatusBar === 'function') {
        updateComposerStatusBar('listening');
      }
      if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp() && typeof window.OshyunAndroid.setKeepScreenOn === 'function') {
        try { window.OshyunAndroid.setKeepScreenOn(true); } catch (_) {}
      }
    };

    rec.onresult = (e) => {
      if (recognition !== rec || hasDispatchedSpeech || !isVoiceRecording) return;
      // oninput 이전에 onresult가 먼저 오거나 IME로 편집된 경우에도 현재 입력창 값을 SSOT로 동기화
      syncVoiceBufferFromManualEdit();
      lastResultLength = e.results.length;
      if (sessionResultOffset > e.results.length) {
        sessionResultOffset = 0;
      }
      let finalText = '';
      let interimText = '';
      let lastIsFinal = false;
      for (let i = sessionResultOffset; i < e.results.length; ++i) {
        const piece = e.results[i][0].transcript;
        if (e.results[i].isFinal) {
          finalText += piece;
          lastIsFinal = (i === e.results.length - 1);
        } else {
          interimText += piece;
          lastIsFinal = false;
        }
      }
      sessionFinalText = finalText.trim();
      sessionLatestText = joinVoiceSegments(finalText, interimText);
      if (!sessionLatestText) return;
      const spoken = joinVoiceSegments(voiceCommittedBuffer, sessionLatestText);
      const built = buildVoiceInputWithAnchors(voiceInsertPrefix, spoken, voiceInsertSuffix);

      if (spoken) {
        sttRestartAttempt = 0;
        currentSpeechTranscript = built.text;
        // 한국어 IME 조합 중에는 DOM을 덮어쓰지 않아 조합 깨짐과 커서 유실을 방지
        if (typeof isImeComposing === 'undefined' || !isImeComposing) {
          applyVoiceInputText(built.text, built.caret);
        }
      }

      if (manualMode) {
        if (lastIsFinal && spoken) {
          const editCmd = detectVoiceEditCommand(spoken);
          if (editCmd.action === 'cancel_voice') {
            cancelVoiceInput();
            return;
          }
          if (editCmd.action === 'clear') {
            resetVoiceBuffers();
            _syncVoiceSessionOffset();
            applyVoiceInputText('', 0);
            showToast('누적 내용을 비웠습니다. 다시 말씀해 주세요.');
            return;
          }
          if (editCmd.action === 'undo') {
            const sessionCmd = detectVoiceEditCommand(sessionFinalText);
            const nextBuffer = sessionCmd.action === 'undo' && !sessionCmd.text
              ? removeLastVoiceSegment(voiceCommittedBuffer)
              : voiceCommittedBuffer;
            voiceCommittedBuffer = nextBuffer;
            const undoneBuilt = buildVoiceInputWithAnchors(voiceInsertPrefix, nextBuffer, voiceInsertSuffix);
            currentSpeechTranscript = undoneBuilt.text;
            _syncVoiceSessionOffset();
            applyVoiceInputText(undoneBuilt.text, undoneBuilt.caret);
            showToast('방금 말한 내용을 지웠습니다.');
            return;
          }
          const parsed = stripVoiceSendTrigger(spoken);
          if (parsed.triggered) {
            const finalBuilt = buildVoiceInputWithAnchors(voiceInsertPrefix, parsed.text, voiceInsertSuffix);
            const finalText = finalBuilt.text.trim();
            if (finalText) {
              hasDispatchedSpeech = true;
              resetVoiceBuffers();
              stopVoiceRecording(true);
              applyVoiceInputText('', 0);
              sendUserMessage(finalText, true);
              return;
            }
            // 본문 없이 '전송'만 말한 경우 트리거 단어만 비우고 계속 대기
            resetVoiceBuffers();
            _syncVoiceSessionOffset();
            applyVoiceInputText('', 0);
            showToast('전송할 내용이 없습니다. 계속 말씀해 주세요.');
          }
        }
      } else {
        if (sttSilenceTimer) clearTimeout(sttSilenceTimer);
        const timeoutMs = (typeof getSttSilenceTimeout === 'function') ? getSttSilenceTimeout() : 3000;
        sttSilenceTimer = setTimeout(() => {
          if (!isVoiceRecording || hasDispatchedSpeech) return;
          dispatchCurrentVoiceTranscript();
        }, timeoutMs);
      }
    };

    rec.onend = () => {
      if (recognition !== rec) return;
      recognition = null;
      _syncVoiceSessionOffset = null;
      if (hasDispatchedSpeech || !isVoiceRecording || fatalSpeechError) {
        return;
      }
      // 브라우저 침묵/발화 길이 제한으로 세션이 끊긴 경우 버퍼를 보존하고 연속 재시작
      syncVoiceBufferFromManualEdit();
      const sessionTail = sessionFinalText || sessionLatestText;
      const committed = sessionTail
        ? joinVoiceSegments(voiceCommittedBuffer, sessionTail)
        : voiceCommittedBuffer;
      voiceCommittedBuffer = committed;
      const built = buildVoiceInputWithAnchors(voiceInsertPrefix, committed, voiceInsertSuffix);
      currentSpeechTranscript = built.text;
      if (sessionTail && (typeof isImeComposing === 'undefined' || !isImeComposing)) {
        applyVoiceInputText(built.text, built.caret);
      }
      let delayMs = 250;
      if (retryableErrorCode) {
        const idx = Math.min(sttRestartAttempt, STT_RETRY_BACKOFF_MS.length - 1);
        delayMs = STT_RETRY_BACKOFF_MS[idx];
        sttRestartAttempt += 1;
        setOrbState('listening', '재연결 중…');
        if (typeof updateComposerStatusBar === 'function') {
          updateComposerStatusBar('listening', '음성 인식 재연결 중…');
        }
      }
      sttRestartTimer = setTimeout(() => {
        sttRestartTimer = null;
        if (isVoiceRecording && !hasDispatchedSpeech) {
          startVoiceRecording(SpeechCtor, true, true);
        }
      }, delayMs);
    };

    rec.onerror = (e) => {
      if (recognition !== rec) return;
      const errCode = (e && e.error) ? e.error : '';
      if (errCode === 'not-allowed' || errCode === 'service-not-allowed' || errCode === 'audio-capture') {
        fatalSpeechError = true;
        stopVoiceRecording(true);
        if (errCode === 'not-allowed') {
          showToast('마이크 접근 권한이 필요합니다.');
        }
      } else if (errCode === 'network' || errCode === 'aborted') {
        retryableErrorCode = errCode;
      }
      // 'no-speech'는 일반 침묵이므로 백오프 없이 onend에서 버퍼 유지 후 재시작
    };

    rec.start();
  } catch (e) {
    stopVoiceRecording(true);
    if (!silentFailure) showToast('마이크 시작 실패');
  }
}

function stopVoiceRecording(discardHandlers = false) {
  clearVoiceTimers();
  sttRestartAttempt = 0;
  _syncVoiceSessionOffset = null;
  isVoiceRecording = false;
  document.getElementById('btn-mic')?.classList.remove('active');
  setChatInputPlaceholder('무엇이든 물어보세요');
  if (typeof isAndroidNativeApp === 'function' && isAndroidNativeApp() && typeof window.OshyunAndroid.setKeepScreenOn === 'function') {
    try { window.OshyunAndroid.setKeepScreenOn(false); } catch (_) {}
  }
  releaseRecognition(discardHandlers);
  if (typeof updateComposerStatusBar === 'function') {
    updateComposerStatusBar();
  }
  const room = getCurrentRoom();
  const liveState = room ? roomLiveStates[room.id] : null;
  if (!liveState || !liveState.isRunning) {
    setOrbState('idle', '준비 완료');
  }
}

async function playTts(text, overrideVoice) {
  if (!text || !text.trim()) return;
  if (currentAudio) {
    try { currentAudio.pause(); } catch (_) {}
  }
  const restoreOrbAfterTts = () => {
    if (isVoiceRecording) {
      setOrbState('listening', isManualVoiceMode() ? '음성 누적 중…' : '듣고 있습니다…');
      return;
    }
    const curRoom = getCurrentRoom();
    const curLive = curRoom ? roomLiveStates[curRoom.id] : null;
    if (curLive && curLive.isRunning) {
      setOrbState('thinking', curLive.feed || '생각하는 중…');
    } else {
      setOrbState('idle', '준비 완료');
    }
  };
  try {
    setOrbState('speaking', '음성으로 답변 중…');
    const voiceSelect = document.getElementById('select-tts-voice');
    const selectedVoice = overrideVoice || (voiceSelect ? voiceSelect.value : '') || 'ko-KR-SunHiNeural';
    const res = await fetch('/api/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, voice: selectedVoice })
    });
    if (res.ok) {
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      currentAudio = new Audio(url);
      currentAudio.onended = restoreOrbAfterTts;
      currentAudio.onerror = restoreOrbAfterTts;
      currentAudio.play();
    } else {
      restoreOrbAfterTts();
    }
  } catch (_) {
    restoreOrbAfterTts();
  }
}
