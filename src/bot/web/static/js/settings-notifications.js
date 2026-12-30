const STORAGE_KEY_NOTIFICATION_MODE = 'oshyun_notification_mode'; // 'background' | 'always' | 'off'
const STORAGE_KEY_NOTIFICATION_SOUND = 'oshyun_notification_sound'; // 'true' | 'false'
let hasAutoPromptedNotification = false;

function isAndroidNativeApp() {
  try {
    return Boolean(
      window.OshyunAndroid &&
      typeof window.OshyunAndroid.isNativeApp === 'function' &&
      window.OshyunAndroid.isNativeApp()
    );
  } catch (_) {
    return false;
  }
}

function _applyAndroidNativeBodyClass() {
  if (isAndroidNativeApp() && document.body) {
    document.body.classList.add('android-native');
  }
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', _applyAndroidNativeBodyClass);
} else {
  _applyAndroidNativeBodyClass();
}

window.OshyunNativeBridge = {
  openRoom(roomId) {
    const cleanId = String(roomId || '').trim();
    if (typeof blurChatInput === 'function') blurChatInput();
    if (cleanId && typeof selectRoom === 'function') {
      selectRoom(cleanId, { suppressFocus: true });
    }
  },
  blurChatInput() {
    if (typeof blurChatInput === 'function') {
      blurChatInput();
    }
  },
  syncFcmStatus() {
    if (typeof updateNotificationUi === 'function') {
      updateNotificationUi();
    }
  },
  handleBackPress() {
    // 1. 이미지 라이트박스 및 말풍선 텍스트 선택 시트/컨텍스트 메뉴
    if (typeof isImageLightboxOpen === 'function' && isImageLightboxOpen()) {
      if (typeof closeImageLightbox === 'function') closeImageLightbox();
      return true;
    }
    if (document.querySelector('.msg-select-overlay')) {
      if (typeof closeMessageSelectSheet === 'function') {
        closeMessageSelectSheet();
      } else {
        document.querySelectorAll('.msg-select-overlay').forEach((el) => el.remove());
      }
      return true;
    }
    if (document.querySelector('.msg-context-menu, .msg-context-backdrop')) {
      if (typeof closeMessageContextMenu === 'function') {
        closeMessageContextMenu();
      } else {
        document.querySelectorAll('.msg-context-menu, .msg-context-backdrop').forEach((el) => el.remove());
      }
      return true;
    }
    // 2. 열려 있는 모달
    const promptsModal = document.getElementById('modal-prompts-center');
    if (promptsModal && promptsModal.classList.contains('open')) {
      if (typeof closePromptsCenterModal === 'function') closePromptsCenterModal();
      else promptsModal.classList.remove('open');
      return true;
    }
    const openModalOverlays = document.querySelectorAll('.modal-overlay');
    for (const overlay of openModalOverlays) {
      if (overlay.style.display === 'flex' || overlay.classList.contains('open')) {
        overlay.classList.remove('open');
        overlay.style.display = 'none';
        return true;
      }
    }
    const openBackdrop = document.querySelector('.modal-backdrop.open, .auto-modal-backdrop');
    if (openBackdrop) {
      openBackdrop.click();
      return true;
    }
    // 3. 슬라이드 패널 및 드로어
    const noteViewer = document.getElementById('note-viewer-panel');
    if (noteViewer && noteViewer.classList.contains('open')) {
      if (typeof closeNoteViewer === 'function') closeNoteViewer();
      return true;
    }
    const threadPanel = document.getElementById('thread-slide-panel');
    if (threadPanel && threadPanel.classList.contains('open')) {
      if (typeof closeThreadPanel === 'function') closeThreadPanel();
      return true;
    }
    const masterSidebar = document.getElementById('master-sidebar');
    if (masterSidebar && masterSidebar.classList.contains('open')) {
      if (typeof toggleMasterSidebar === 'function') toggleMasterSidebar(false);
      return true;
    }
    const roomSidebar = document.getElementById('room-sidebar');
    if (roomSidebar && roomSidebar.classList.contains('open')) {
      if (typeof closeRoomDrawer === 'function') closeRoomDrawer();
      return true;
    }
    // 4. 채팅 외 뷰(볼트/자동화/설정)에서 채팅으로 복귀
    if (typeof currentView !== 'undefined' && currentView !== 'chat' && typeof switchView === 'function') {
      switchView('chat');
      return true;
    }
    return false;
  },
  receiveSharedText(text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    if (typeof currentView !== 'undefined' && currentView !== 'chat' && typeof switchView === 'function') {
      switchView('chat');
    }
    const prev = (typeof getChatInputText === 'function')
      ? String(getChatInputText() || '').trim()
      : String((document.getElementById('chat-input')?.value || document.getElementById('chat-input')?.textContent || '')).trim();
    const next = prev ? `${prev}\n${clean}` : clean;
    if (typeof setChatInputText === 'function') {
      setChatInputText(next);
    } else {
      const inputEl = document.getElementById('chat-input');
      if (inputEl) inputEl.textContent = next;
    }
    if (typeof onChatInput === 'function') onChatInput();
    if (typeof focusChatInput === 'function') focusChatInput();
    if (typeof showToast === 'function') showToast('공유된 텍스트를 입력창에 불러왔습니다.');
  },
  receiveSharedFiles(filesJson, source = 'share') {
    try {
      const list = typeof filesJson === 'string' ? JSON.parse(filesJson) : filesJson;
      if (!Array.isArray(list) || list.length === 0) return;
      const files = [];
      for (const item of list) {
        if (!item || !item.base64) continue;
        const binStr = atob(item.base64);
        const bytes = new Uint8Array(binStr.length);
        for (let i = 0; i < binStr.length; i++) {
          bytes[i] = binStr.charCodeAt(i);
        }
        const blob = new Blob([bytes], { type: item.mimeType || 'application/octet-stream' });
        files.push(new File([blob], item.name || `shared_${Date.now()}`, { type: blob.type }));
      }
      if (files.length > 0) {
        if (typeof currentView !== 'undefined' && currentView !== 'chat' && typeof switchView === 'function') {
          switchView('chat');
        }
        if (typeof addAttachmentFiles === 'function') {
          addAttachmentFiles(files);
        }
        if (typeof triggerHaptic === 'function') triggerHaptic('confirm');
        if (typeof showToast === 'function') {
          const msg = source === 'clipboard'
            ? `클립보드 이미지 ${files.length}개를 첨부했습니다.`
            : `공유된 파일 ${files.length}개를 첨부했습니다.`;
          showToast(msg);
        }
      }
    } catch (err) {
      console.warn('[AndroidBridge] 공유 파일 처리 실패:', err);
    }
  },
  onNativeSpeechResult(text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    if (typeof insertChatInputTextAtCursor === 'function') {
      insertChatInputTextAtCursor(clean, { spaceWhenAppending: true });
    } else {
      const prev = (typeof getChatInputText === 'function')
        ? String(getChatInputText() || '').trim()
        : String((document.getElementById('chat-input')?.value || document.getElementById('chat-input')?.textContent || '')).trim();
      const next = prev ? `${prev} ${clean}` : clean;
      if (typeof setChatInputText === 'function') {
        setChatInputText(next);
      } else {
        const inputEl = document.getElementById('chat-input');
        if (inputEl) inputEl.textContent = next;
      }
    }
    if (typeof onChatInput === 'function') onChatInput();
    if (typeof triggerHaptic === 'function') triggerHaptic('confirm');
    if (typeof showToast === 'function') showToast('음성 입력이 반영되었습니다.');
  },
  startVoiceShortcut() {
    if (typeof blurChatInput === 'function') blurChatInput();
    if (typeof currentRoomId !== 'undefined' && currentRoomId !== '__core__' && typeof selectRoom === 'function') {
      selectRoom('__core__', { historyMode: 'replace', suppressFocus: true });
    }
    if (typeof currentView !== 'undefined' && currentView !== 'chat' && typeof switchView === 'function') {
      switchView('chat');
    }
    setTimeout(() => {
      if (typeof isVoiceRecording !== 'undefined' && isVoiceRecording) return;
      if (typeof tryStartVoice === 'function') tryStartVoice(false);
    }, 150);
  },
  onImeChanged(isOpen) {
    this.imeOpen = Boolean(isOpen);
    document.body?.classList.toggle('kb-open', this.imeOpen);
    if (isOpen && typeof currentView !== 'undefined' && currentView === 'chat' && typeof scrollToBottomIfNear === 'function') {
      setTimeout(() => scrollToBottomIfNear(), 60);
    }
  },
  onNativeRefresh() {
    const isOffline = (typeof navigator !== 'undefined' && navigator.onLine === false) ||
      (typeof socket !== 'undefined' && socket && socket.readyState !== WebSocket.OPEN);
    if (isOffline) {
      if (typeof connectWs === 'function') connectWs();
      if (typeof syncRoomsWithServer === 'function') syncRoomsWithServer().catch(() => {});
      if (typeof showToast === 'function') showToast('서버에 다시 연결하는 중입니다…');
      return true;
    }
    return false;
  }
};

function openAndroidNotificationChannel(channelId) {
  if (!isAndroidNativeApp()) return;
  try {
    if (typeof window.OshyunAndroid.openChannelSettings === 'function') {
      window.OshyunAndroid.openChannelSettings(String(channelId || ''));
    }
  } catch (err) {
    console.warn('[AndroidBridge] 채널 설정 열기 실패:', err);
  }
}

function sendAndroidTestNotification(channelId) {
  if (!isAndroidNativeApp()) return;
  try {
    const currentRoom = (typeof getRoomById === 'function') ? getRoomById(currentRoomId) : null;
    const roomTitle = currentRoom ? currentRoom.title : '테스트 대화방';
    const roomId = currentRoomId || '__core__';
    if (typeof window.OshyunAndroid.sendTestLocalNotification === 'function') {
      window.OshyunAndroid.sendTestLocalNotification(
        `[${roomTitle}] 알림 테스트`,
        '인라인 답장 및 채널별 소리·진동 설정을 확인해 보세요.',
        roomId,
        String(channelId || 'oshyun_chat')
      );
      showToast('안드로이드 네이티브 테스트 알림을 발송했습니다.');
    }
  } catch (err) {
    showToast('테스트 알림 발송 중 오류: ' + (err.message || String(err)));
  }
}

function requestAndroidNotificationPermission() {
  if (!isAndroidNativeApp()) return;
  try {
    if (typeof window.OshyunAndroid.requestNotificationPermission === 'function') {
      window.OshyunAndroid.requestNotificationPermission();
    }
  } catch (err) {
    console.warn('[AndroidBridge] 권한 요청 실패:', err);
  }
}

function syncAndroidGenerationState(data, targetRoom) {
  if (!isAndroidNativeApp() || !data || !targetRoom) return;
  if (typeof window.OshyunAndroid.onGenerationStateChanged !== 'function') return;
  if (targetRoom.isOrchestratorChild || targetRoom.parentAgentId) return;

  const roomId = String(targetRoom.id || '').trim();
  const title = String(targetRoom.title || 'Second Bot').trim() || 'Second Bot';
  const evType = data.type;
  try {
    if (evType === 'started') {
      window.OshyunAndroid.onGenerationStateChanged(roomId, title, '응답 생성 중…', true);
    } else if (evType === 'progress') {
      const feed = String(data.feed || data.text || '응답 생성 중…').trim();
      window.OshyunAndroid.onGenerationStateChanged(roomId, title, feed, true);
    } else if (evType === 'result' || evType === 'error' || evType === 'cancelled') {
      window.OshyunAndroid.onGenerationStateChanged(roomId, title, '', false);
    }
  } catch (_) {}
}

function sendAndroidTestProgressNotification() {
  if (!isAndroidNativeApp()) return;
  try {
    const currentRoom = (typeof getRoomById === 'function') ? getRoomById(currentRoomId) : null;
    const roomTitle = currentRoom ? currentRoom.title : '테스트 대화방';
    const roomId = currentRoomId || '__core__';
    if (typeof window.OshyunAndroid.sendTestProgressNotification === 'function') {
      window.OshyunAndroid.sendTestProgressNotification(roomId, roomTitle);
      showToast('응답 생성 중 테스트 알림을 발송했습니다.');
    } else {
      sendAndroidTestNotification('oshyun_progress');
    }
  } catch (err) {
    showToast('진행 알림 테스트 중 오류: ' + (err.message || String(err)));
  }
}

function checkAndroidAppUpdate() {
  if (!isAndroidNativeApp()) return;
  try {
    if (typeof window.OshyunAndroid.checkForAppUpdate === 'function') {
      window.OshyunAndroid.checkForAppUpdate();
    } else {
      showToast('이 앱 버전에서는 인앱 업데이트 확인을 지원하지 않습니다.');
    }
  } catch (err) {
    showToast('업데이트 확인 중 오류: ' + (err.message || String(err)));
  }
}

function getNotificationMode() {
  try {
    const val = localStorage.getItem(STORAGE_KEY_NOTIFICATION_MODE);
    if (val === 'background' || val === 'always' || val === 'off') return val;
  } catch (_) {}
  return 'background';
}

function isNotificationSoundEnabled() {
  try {
    const val = localStorage.getItem(STORAGE_KEY_NOTIFICATION_SOUND);
    if (val !== null) return val === 'true';
  } catch (_) {}
  return true;
}

function _extractCleanNotificationName(rawName) {
  let name = String(rawName || '').trim();
  if (!name) return '';
  const parenIdx = name.indexOf(' (');
  if (parenIdx > 0 && name.endsWith(')')) {
    name = name.slice(0, parenIdx).trim();
  }
  return name;
}

function _formatA2uiBlockForNotification(block) {
  if (!block || typeof block !== 'object') return [];
  const comp = String(block.c || '').trim().toLowerCase();
  const data = block.d;
  if (!data || typeof data !== 'object' || comp === 'actions') return [];
  const lines = [];
  const title = String(data.title || '').trim();
  if (title) lines.push(title);

  if (comp === 'callout') {
    const msg = String(data.m || '').trim();
    if (msg) lines.push(msg);
  } else if (comp === 'accordion') {
    const content = String(data.content || '').trim();
    if (content) lines.push(content);
  } else if (comp === 'kv' || comp === 'metrics' || comp === 'steps') {
    if (Array.isArray(data.items)) {
      for (const item of data.items.slice(0, 5)) {
        if (!item || typeof item !== 'object') continue;
        const k = String(item.k || '').trim();
        const v = String(item.v || '').trim();
        const badge = String(item.badge || '').trim();
        if (k && v) {
          lines.push(`• ${badge ? `${k} (${badge})` : k}: ${v}`);
        } else if (k) {
          lines.push(`• ${k}${badge ? ` (${badge})` : ''}`);
        } else if (v) {
          lines.push(`• ${v}`);
        }
      }
    }
  }
  return lines;
}

function _extractFinalA2uiLinesForNotification(text) {
  const re = /```a2ui\s*([\s\S]*?)```/gi;
  const allBlocks = [];
  let match;
  while ((match = re.exec(text)) !== null) {
    const raw = String(match[1] || '').trim();
    if (typeof parseA2uiNodesAndFallbacks === 'function') {
      allBlocks.push(...parseA2uiNodesAndFallbacks(raw).nodes);
      continue;
    }
    try {
      const parsed = JSON.parse(raw);
      const items = Array.isArray(parsed) ? parsed : [parsed];
      for (const item of items) {
        if (item && typeof item === 'object') allBlocks.push(item);
      }
    } catch (_) {}
  }
  if (allBlocks.length === 0) return [];

  let lastCallout = [];
  let lastDetail = [];
  for (const block of allBlocks) {
    const comp = String(block.c || '').trim().toLowerCase();
    const lines = _formatA2uiBlockForNotification(block);
    if (lines.length === 0) continue;
    if (comp === 'callout') lastCallout = lines;
    else lastDetail = lines;
  }
  return lastCallout.length > 0 ? lastCallout.concat(lastDetail) : lastDetail;
}

function _finalizeNotificationLines(lines, maxLen) {
  const result = lines.slice(0, 5).join('\n').trim();
  if (!result) return '답변이 완료되었습니다.';
  return result.length > maxLen ? result.slice(0, maxLen - 1).trimEnd() + '…' : result;
}

function cleanNotificationText(raw, maxLen = 180) {
  if (!raw) return '답변이 완료되었습니다.';
  let text = String(raw).replace(/\r\n?/g, '\n');

  // 최종 응답에 a2ui 블록이 있으면 앞선 중간 안내/착수 문구를 배제하고 핵심 요약만 사용
  const finalA2uiLines = _extractFinalA2uiLinesForNotification(text);
  if (finalA2uiLines.length > 0) {
    return _finalizeNotificationLines(finalA2uiLines, maxLen);
  }

  text = text.replace(/```a2ui\s*([\s\S]*?)```/gi, '');
  text = text.replace(/```[\s\S]*?```/g, ' [코드] ');
  text = text.replace(/`([^`]+)`/g, '$1');
  // 마크다운 링크 [label](url) 제거 (괄호 균형 지원)
  {
    let out = '';
    let i = 0;
    while (i < text.length) {
      if (text[i] === '[') {
        const labelStart = i + 1;
        let labelEnd = -1;
        let bracketDepth = 1;
        for (let j = labelStart; j < text.length; j++) {
          if (text[j] === '\\') { j++; continue; }
          if (text[j] === '[') bracketDepth++;
          else if (text[j] === ']') {
            bracketDepth--;
            if (bracketDepth === 0) {
              labelEnd = j;
              break;
            }
          }
        }
        if (labelEnd !== -1 && text[labelEnd + 1] === '(') {
          const urlStart = labelEnd + 2;
          let urlEnd = -1;
          let parenDepth = 1;
          for (let k = urlStart; k < text.length; k++) {
            if (text[k] === '\\') { k++; continue; }
            if (text[k] === '(') parenDepth++;
            else if (text[k] === ')') {
              parenDepth--;
              if (parenDepth === 0) {
                urlEnd = k;
                break;
              }
            }
          }
          if (urlEnd !== -1) {
            let label = text.slice(labelStart, labelEnd);
            label = label.replace(/^link:\s*/i, '');
            out += label;
            i = urlEnd + 1;
            continue;
          }
        }
      }
      out += text[i];
      i++;
    }
    text = out;
  }
  text = text.replace(/\[\[(?:[^|\]]*\|)?([^\]]+)\]\]/g, '$1');
  text = text.replace(/<[^>]+>/g, '');

  const tableSepRe = /^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/;
  const hrRe = /^\s*[-*_]{3,}\s*$/;
  const errHeaderRe = /^⚠️\s*(?:\*\*)?\[[^\]]+\](?:\*\*)?\s*하위 작업이 중단되었거나 오류가 발생했습니다\.?$/;
  const errFooterRe = /^👉\s*상단 칩을 클릭하여.*$/;
  const interimLineRe = /(?:백그라운드에서\s*실행\s*중|실행\s*중입니다\..*(?:완료되면|끝나면|이어서)|(?:완료되면|끝나면).*이어서\s*진행하겠습니다|^(?:전체|단위)?\s*테스트.*실행\s*중입니다\.?$|^잠시만\s*기다려|^확인\s*중입니다\.?$|^작업.*진행\s*중입니다\.?$)/;

  let cleanedLines = [];
  for (const rawLine of text.split('\n')) {
    let line = rawLine.trim();
    if (!line || hrRe.test(line) || tableSepRe.test(line) || errHeaderRe.test(line) || errFooterRe.test(line)) {
      continue;
    }
    if (line.includes('|') && (line.startsWith('|') || line.endsWith('|'))) {
      const cells = line.replace(/^\||\|$/g, '').split('|').map((c) => c.trim()).filter(Boolean);
      if (cells.length === 0) continue;
      line = cells.length === 2 ? `• ${cells[0]}: ${cells[1]}` : `• ${cells.join(' · ')}`;
    }
    line = line.replace(/^(?:#{1,6}|>)\s+/, '');
    line = line.replace(/^[-*+]\s+/, '• ');
    line = line.replace(/[*_~]{1,3}([^*_~]+)[*_~]{1,3}/g, '$1');
    line = line.replace(/[ \t]+/g, ' ').trim();
    if (line) cleanedLines.push(line);
  }

  const nonInterimLines = cleanedLines.filter((line) => !interimLineRe.test(line));
  if (nonInterimLines.length > 0) cleanedLines = nonInterimLines;

  return _finalizeNotificationLines(cleanedLines, maxLen);
}

function playNotificationChime() {
  if (!isNotificationSoundEnabled()) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;

    // 1st note (587.33 Hz - D5)
    const osc1 = ctx.createOscillator();
    const gain1 = ctx.createGain();
    osc1.type = 'sine';
    osc1.frequency.setValueAtTime(587.33, now);
    gain1.gain.setValueAtTime(0, now);
    gain1.gain.linearRampToValueAtTime(0.12, now + 0.02);
    gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.22);
    osc1.connect(gain1);
    gain1.connect(ctx.destination);
    osc1.start(now);
    osc1.stop(now + 0.22);

    // 2nd note (880 Hz - A5)
    const osc2 = ctx.createOscillator();
    const gain2 = ctx.createGain();
    osc2.type = 'sine';
    osc2.frequency.setValueAtTime(880, now + 0.1);
    gain2.gain.setValueAtTime(0, now + 0.1);
    gain2.gain.linearRampToValueAtTime(0.16, now + 0.12);
    gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.4);
    osc2.connect(gain2);
    gain2.connect(ctx.destination);
    osc2.start(now + 0.1);
    osc2.stop(now + 0.4);

    setTimeout(() => { ctx.close().catch(() => {}); }, 800);
  } catch (_) {}
}

async function triggerSystemNotification({ title, body, roomId, msgId }) {
  // Android 네이티브 래퍼 앱에서는 FCM/네이티브 알림이 담당하므로 브라우저 중복 알림을 억제
  if (isAndroidNativeApp()) return false;
  if (!('Notification' in window)) return false;
  if (Notification.permission !== 'granted') return false;

  const options = {
    body: body || '답변이 도착했습니다.',
    icon: '/icons/icon-192.png',
    badge: '/favicon.svg',
    tag: msgId ? `msg-${msgId}` : `room-${roomId || 'general'}`,
    renotify: true,
    data: {
      roomId: roomId || '',
      url: roomId ? `/?room=${encodeURIComponent(roomId)}` : '/'
    }
  };

  // 1. Service Worker 등록 확인 (PWA / 백그라운드 우선)
  try {
    if ('serviceWorker' in navigator) {
      const reg = await navigator.serviceWorker.ready;
      if (reg && typeof reg.showNotification === 'function') {
        await reg.showNotification(title, options);
        return true;
      }
    }
  } catch (err) {
    console.warn('[Notification] SW showNotification 실패, window.Notification 폴백:', err);
  }

  // 2. 일반 Notification API 폴백
  try {
    const notif = new Notification(title, options);
    notif.onclick = function () {
      try {
        window.focus();
        if (roomId && typeof selectRoom === 'function') {
          selectRoom(roomId);
        }
      } catch (_) {}
      notif.close();
    };
    return true;
  } catch (err) {
    console.warn('[Notification] Notification 인스턴스 생성 실패:', err);
    return false;
  }
}

function handleAgentResponseNotification(targetRoom, replyText, opts = {}) {
  const mode = getNotificationMode();
  if (mode === 'off') return;
  if (opts && opts.silent) return;
  // Android 네이티브 래퍼 앱에서는 백엔드 FCM data-only 푸시 + 네이티브 알림을 사용
  if (isAndroidNativeApp()) return;

  // 하위 에이전트 방 자체는 알림 침묵 (단, 부모 방으로 바이패스된 delegation_result는 부모 방 알림으로 정상 발송)
  const isBypass = Boolean(opts && opts.isBypass);
  if (!isBypass && targetRoom && (targetRoom.isOrchestratorChild || targetRoom.parentAgentId)) {
    return;
  }

  const isCurrentRoom = targetRoom && (targetRoom.id === currentRoomId);
  const isHidden = document.hidden || (document.visibilityState === 'hidden') || !document.hasFocus();

  // 'always'이거나, 'background' 상태(문서가 가려졌거나 포커스가 없거나 다른 대화방일 때)
  const shouldNotify = (mode === 'always') || (mode === 'background' && (isHidden || !isCurrentRoom));

  if (!shouldNotify) return;

  const rawRoomTitle = (targetRoom && targetRoom.title) ? String(targetRoom.title).trim() : '대화방';
  const isMaster = (targetRoom && targetRoom.id === '__core__') ||
    rawRoomTitle === '마스터' || rawRoomTitle === '마스터 에이전트' || rawRoomTitle === '마스터 오케스트레이터';
  const cleanBody = cleanNotificationText(replyText);
  const isError = Boolean(opts && opts.isError);

  const baseTitle = isMaster ? '마스터' : (_extractCleanNotificationName(rawRoomTitle) || rawRoomTitle);
  let title = baseTitle;
  if (isBypass || (opts && opts.turnType === 'delegation_result')) {
    const agentLabel = _extractCleanNotificationName(opts && opts.agentName);
    if (agentLabel && agentLabel !== '하위 에이전트') {
      if (agentLabel === baseTitle) {
        title = isError ? `${baseTitle} · 오류` : baseTitle;
      } else {
        title = isError ? `${baseTitle} · ${agentLabel} 오류` : `${baseTitle} · ${agentLabel}`;
      }
    } else {
      title = isError ? `${baseTitle} · 오류` : `${baseTitle} · 작업 완료`;
    }
  } else if (isError) {
    title = `${baseTitle} · 오류`;
  }
  const body = cleanBody;

  // 브라우저/기기 알림 발송
  triggerSystemNotification({
    title,
    body,
    roomId: targetRoom ? targetRoom.id : '',
    msgId: opts && opts.msgId ? opts.msgId : ''
  });

  // 알림음 재생
  playNotificationChime();
}

function urlBase64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
  const rawData = window.atob(base64);
  const outputArray = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; i++) {
    outputArray[i] = rawData.charCodeAt(i);
  }
  return outputArray;
}

let _pushSubscribeInFlight = null;

async function ensureWebPushSubscription() {
  if (_pushSubscribeInFlight) return _pushSubscribeInFlight;
  _pushSubscribeInFlight = (async () => {
    try {
      if (!('serviceWorker' in navigator) || !('PushManager' in window)) return false;
      if (!('Notification' in window) || Notification.permission !== 'granted') return false;
      if (getNotificationMode() === 'off') return false;

      const reg = await navigator.serviceWorker.ready;
      if (!reg || !reg.pushManager) return false;

      const res = await fetch('/api/push/vapid-public-key');
      if (!res.ok) return false;
      const keyData = await res.json();
      const publicKey = keyData && keyData.publicKey;
      if (!publicKey) return false;

      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(publicKey)
        });
      }
      if (!sub) return false;

      const subRes = await fetch('/api/push/subscribe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subscription: sub.toJSON() })
      });
      return subRes.ok;
    } catch (err) {
      console.warn('[WebPush] 구독 등록 실패:', err);
      return false;
    } finally {
      _pushSubscribeInFlight = null;
    }
  })();
  return _pushSubscribeInFlight;
}

async function unsubscribeWebPush() {
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) return;
    const reg = await navigator.serviceWorker.ready;
    if (!reg || !reg.pushManager) return;
    const sub = await reg.pushManager.getSubscription();
    if (!sub) return;
    const endpoint = sub.endpoint;
    await sub.unsubscribe().catch(() => {});
    await fetch('/api/push/unsubscribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint })
    }).catch(() => {});
  } catch (_) {}
}

function maybeRequestNotificationPermission() {
  if (isAndroidNativeApp()) {
    try {
      if (typeof window.OshyunAndroid.setNotificationMode === 'function') {
        window.OshyunAndroid.setNotificationMode(getNotificationMode());
      }
    } catch (_) {}
    return;
  }
  if (!('Notification' in window)) return;
  if (Notification.permission === 'granted') {
    ensureWebPushSubscription();
    return;
  }
  if (Notification.permission !== 'default') return;
  if (getNotificationMode() === 'off') return;
  if (hasAutoPromptedNotification) return;

  hasAutoPromptedNotification = true;
  try {
    Notification.requestPermission().then((perm) => {
      updateNotificationUi();
      if (perm === 'granted') ensureWebPushSubscription();
    }).catch(() => {});
  } catch (_) {}
}

async function requestNotificationPermissionManual() {
  if (!('Notification' in window)) {
    showToast('이 브라우저는 웹 알림(Notification API)을 지원하지 않습니다.');
    return;
  }
  try {
    const perm = await Notification.requestPermission();
    updateNotificationUi();
    if (perm === 'granted') {
      ensureWebPushSubscription();
      showToast('브라우저 알림 권한이 허용되었습니다.');
      triggerSystemNotification({
        title: '알림 설정 완료',
        body: '답변이 완료되면 이와 같이 브라우저/시스템 알림이 표시됩니다.',
        roomId: currentRoomId
      });
      playNotificationChime();
    } else if (perm === 'denied') {
      showToast('알림 권한이 차단되었습니다. 브라우저 사이트 설정에서 허용해 주세요.');
    }
  } catch (err) {
    showToast('알림 권한 요청 중 오류: ' + (err.message || String(err)));
  }
}

function testNotificationManual() {
  if (isAndroidNativeApp()) {
    sendAndroidTestNotification('oshyun_chat');
    return;
  }
  if (!('Notification' in window)) {
    showToast('이 브라우저는 웹 알림을 지원하지 않습니다.');
    return;
  }
  if (Notification.permission !== 'granted') {
    showToast('먼저 [권한 허용] 버튼을 눌러 알림을 허용해 주세요.');
    return;
  }
  const currentRoom = (typeof getRoomById === 'function') ? getRoomById(currentRoomId) : null;
  const roomTitle = currentRoom ? currentRoom.title : '테스트 대화방';
  triggerSystemNotification({
    title: `[${roomTitle}] 답변 완료 (테스트)`,
    body: '알림이 정상적으로 수신되었습니다. 에이전트 응답 시 이와 같이 안내됩니다.',
    roomId: currentRoomId
  });
  playNotificationChime();
  showToast('테스트 알림을 발송했습니다.');
}

function updateNotificationUi() {
  const permDesc = document.getElementById('notification-permission-desc');
  const btnReq = document.getElementById('btn-request-notification');
  const selMode = document.getElementById('select-notification-mode');
  const selSound = document.getElementById('select-notification-sound');
  const androidGroup = document.getElementById('android-notification-channels-group');
  const fcmStatusDesc = document.getElementById('android-fcm-status-desc');

  if (selMode) selMode.value = getNotificationMode();
  if (selSound) selSound.value = isNotificationSoundEnabled() ? 'true' : 'false';

  if (isAndroidNativeApp()) {
    if (androidGroup) androidGroup.style.display = '';
    let fcmReady = false;
    try {
      if (typeof window.OshyunAndroid.isFcmConfigured === 'function') {
        fcmReady = Boolean(window.OshyunAndroid.isFcmConfigured());
      }
      if (typeof window.OshyunAndroid.setNotificationMode === 'function') {
        window.OshyunAndroid.setNotificationMode(getNotificationMode());
      }
    } catch (_) {}
    if (permDesc) {
      permDesc.innerHTML = '<span style="color:var(--accent); font-weight:600;">✓ Android 네이티브 앱</span> (채널별 세부 설정 사용)';
    }
    if (btnReq) {
      btnReq.style.display = 'inline-flex';
      btnReq.innerText = '알림 권한';
      btnReq.onclick = requestAndroidNotificationPermission;
    }
    if (fcmStatusDesc) {
      fcmStatusDesc.innerHTML = fcmReady
        ? '<span style="color:var(--accent); font-weight:600;">✓ FCM 연동 활성</span> (앱 종료 시에도 백그라운드 알림 수신)'
        : '<span style="color:var(--text-2);">FCM 미설정</span> (google-services.json 추가 후 재빌드 시 자동 활성)';
    }
    const verDesc = document.getElementById('android-app-version-desc');
    if (verDesc) {
      try {
        const vName = (typeof window.OshyunAndroid.getAppVersionName === 'function')
          ? String(window.OshyunAndroid.getAppVersionName() || '')
          : '';
        const vCode = (typeof window.OshyunAndroid.getAppVersionCode === 'function')
          ? window.OshyunAndroid.getAppVersionCode()
          : '';
        verDesc.textContent = vName ? `현재 버전 v${vName} (build ${vCode})` : '버전 정보를 확인하려면 앱을 업데이트하세요.';
      } catch (_) {}
    }
    return;
  }

  if (androidGroup) androidGroup.style.display = 'none';

  if (!('Notification' in window)) {
    if (permDesc) permDesc.innerHTML = '<span style="color:var(--text-3);">이 브라우저는 알림을 지원하지 않습니다.</span>';
    if (btnReq) btnReq.style.display = 'none';
    return;
  }

  const perm = Notification.permission;
  if (perm === 'granted') {
    if (permDesc) permDesc.innerHTML = '<span style="color:var(--accent-text); font-weight:600;">✓ 허용됨</span>';
    if (btnReq) btnReq.style.display = 'none';
  } else if (perm === 'denied') {
    if (permDesc) permDesc.innerHTML = '<span style="color:var(--danger); font-weight:600;">✕ 차단됨</span> (브라우저 주소창 설정에서 해제 필요)';
    if (btnReq) {
      btnReq.style.display = 'inline-flex';
      btnReq.innerText = '재시도';
    }
  } else {
    if (permDesc) permDesc.innerHTML = '<span style="color:var(--text-2);">권한 요청 대기 중</span>';
    if (btnReq) {
      btnReq.style.display = 'inline-flex';
      btnReq.innerText = '권한 허용';
    }
  }
}

function onNotificationModeChange() {
  const sel = document.getElementById('select-notification-mode');
  if (!sel) return;
  try {
    localStorage.setItem(STORAGE_KEY_NOTIFICATION_MODE, sel.value);
  } catch (_) {}
  if (isAndroidNativeApp()) {
    try {
      if (typeof window.OshyunAndroid.setNotificationMode === 'function') {
        window.OshyunAndroid.setNotificationMode(sel.value);
      }
    } catch (_) {}
    showToast('안드로이드 알림 모드가 동기화되었습니다.');
    return;
  }
  if (sel.value === 'off') {
    unsubscribeWebPush();
    showToast('알림 모드가 저장되었습니다.');
  } else if ('Notification' in window && Notification.permission === 'default') {
    requestNotificationPermissionManual();
  } else {
    ensureWebPushSubscription();
    showToast('알림 모드가 저장되었습니다.');
  }
}

function onNotificationSoundChange() {
  const sel = document.getElementById('select-notification-sound');
  if (!sel) return;
  try {
    localStorage.setItem(STORAGE_KEY_NOTIFICATION_SOUND, sel.value);
  } catch (_) {}
  showToast('알림 효과음 설정이 저장되었습니다.');
}

// ─── PWA ───
let deferredPwaPrompt = null;
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').then((reg) => {
      if (reg) {
        // 안드로이드 PWA(standalone) 시작 시 서비스 워커 백그라운드 갱신 검사
        reg.update().catch(() => {});
        if (reg.waiting) {
          reg.waiting.postMessage({ type: 'SKIP_WAITING' });
        }
        ensureWebPushSubscription();
        reg.addEventListener('updatefound', () => {
          const newWorker = reg.installing;
          if (newWorker) {
            newWorker.addEventListener('statechange', () => {
              if (newWorker.state === 'installed' && navigator.serviceWorker.controller) {
                newWorker.postMessage({ type: 'SKIP_WAITING' });
              }
            });
          }
        });
      }
    }).catch(() => {});
  });

  let swRefreshing = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (!swRefreshing) {
      swRefreshing = true;
      if (typeof fetchAgyUsage === 'function') {
        fetchAgyUsage(true);
      }
    }
  });

  navigator.serviceWorker.addEventListener('message', (event) => {
    if (event.data && event.data.type === 'NAVIGATE_ROOM') {
      const targetId = event.data.roomId;
      if (targetId && typeof selectRoom === 'function') {
        selectRoom(targetId);
      }
    }
  });
}

function updatePwaUi() {
  const isStandalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
  const isSecure = window.isSecureContext || location.hostname === 'localhost' || location.hostname === '127.0.0.1';

  const installedEl = document.getElementById('pwa-status-installed');
  const installableEl = document.getElementById('pwa-status-installable');
  const iosEl = document.getElementById('pwa-status-ios');
  const insecureEl = document.getElementById('pwa-status-insecure');
  [installedEl, installableEl, iosEl, insecureEl].forEach(el => { if (el) el.style.display = 'none'; });

  if (isStandalone) { if (installedEl) installedEl.style.display = 'flex'; }
  else if (isIos) { if (iosEl) iosEl.style.display = 'block'; }
  else if (!isSecure) {
    if (insecureEl) insecureEl.style.display = 'block';
    if (installableEl) installableEl.style.display = 'flex';
  } else if (installableEl) {
    installableEl.style.display = 'flex';
  }
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredPwaPrompt = e;
  updatePwaUi();
});

window.addEventListener('appinstalled', () => {
  deferredPwaPrompt = null;
  updatePwaUi();
  showToast('앱이 설치되었습니다.');
});

async function triggerPwaInstall() {
  if (deferredPwaPrompt) {
    deferredPwaPrompt.prompt();
    await deferredPwaPrompt.userChoice;
    deferredPwaPrompt = null;
    updatePwaUi();
  } else {
    showToast('브라우저 주소창 오른쪽의 설치 아이콘이나 메뉴의 [앱 설치]를 선택해 주세요.');
  }
}

