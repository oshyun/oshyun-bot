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

const VOICE_SEND_TRIGGER_RE = /(?:^|[\s,.;:!?]+)(?:전송해\s*줘요?|전송해\s*주세요|전송합니다|전송할게(?:요)?|전송해|전송요|전송)[.!?~。…\s]*$/;

function resetVoiceBuffers() {
  currentSpeechTranscript = '';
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
  const match = raw.match(VOICE_SEND_TRIGGER_RE);
  if (!match) return { text: raw, triggered: false };
  const body = raw.slice(0, match.index).replace(/[\s,.;:!?]+$/, '').trim();
  return { text: body, triggered: true };
}

function isManualVoiceMode() {
  return (typeof getVoiceSendMode === 'function') ? getVoiceSendMode() === 'manual' : true;
}

function dispatchCurrentVoiceTranscript() {
  const raw = (currentSpeechTranscript.trim() || getChatInputText().trim());
  const parsed = stripVoiceSendTrigger(raw);
  hasDispatchedSpeech = true;
  resetVoiceBuffers();
  stopVoiceRecording(true);
  setChatInputText('');
  onChatInput();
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
      const existing = getChatInputText().trim();
      voiceCommittedBuffer = existing;
      currentSpeechTranscript = existing;
      hasDispatchedSpeech = false;
    }

    const manualMode = isManualVoiceMode();
    let sessionFinalText = '';
    let sessionLatestText = '';
    let fatalSpeechError = false;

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
      let finalText = '';
      let interimText = '';
      let lastIsFinal = false;
      for (let i = 0; i < e.results.length; ++i) {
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
      const combined = joinVoiceSegments(voiceCommittedBuffer, sessionLatestText);

      if (combined) {
        currentSpeechTranscript = combined;
        setChatInputText(combined);
        onChatInput();
      }

      if (manualMode) {
        if (lastIsFinal && combined) {
          const parsed = stripVoiceSendTrigger(combined);
          if (parsed.triggered) {
            if (parsed.text) {
              hasDispatchedSpeech = true;
              resetVoiceBuffers();
              stopVoiceRecording(true);
              setChatInputText('');
              onChatInput();
              sendUserMessage(parsed.text, true);
              return;
            }
            // 본문 없이 '전송'만 말한 경우 트리거 단어만 비우고 계속 대기
            resetVoiceBuffers();
            setChatInputText('');
            onChatInput();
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
      if (hasDispatchedSpeech || !isVoiceRecording || fatalSpeechError) {
        return;
      }
      // 브라우저 침묵/발화 길이 제한으로 세션이 끊긴 경우 버퍼를 보존하고 연속 재시작
      const committed = joinVoiceSegments(voiceCommittedBuffer, sessionFinalText || sessionLatestText);
      voiceCommittedBuffer = committed;
      currentSpeechTranscript = committed;
      if (committed) {
        setChatInputText(committed);
        onChatInput();
      }
      sttRestartTimer = setTimeout(() => {
        sttRestartTimer = null;
        if (isVoiceRecording && !hasDispatchedSpeech) {
          startVoiceRecording(SpeechCtor, true, true);
        }
      }, 120);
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
      }
      // 'no-speech' / 'aborted' / 'network' 등은 onend에서 버퍼 유지 후 재시작
    };

    rec.start();
  } catch (e) {
    stopVoiceRecording(true);
    if (!silentFailure) showToast('마이크 시작 실패');
  }
}

function stopVoiceRecording(discardHandlers = false) {
  clearVoiceTimers();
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
