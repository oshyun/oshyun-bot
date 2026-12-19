// ─── 상태 및 설정 ───
function applyStatusPayload(data) {
  if (!data) return;
  serverStatus = data;

  if (Array.isArray(data.activeRuns) && typeof roomLiveStates !== 'undefined' && roomLiveStates) {
    const activeIds = new Set(data.activeRuns.map(r => r && (r.roomId || r.id)).filter(Boolean));
    let clearedAnyRunning = false;
    Object.keys(roomLiveStates).forEach(rid => {
      const ls = roomLiveStates[rid];
      if (ls && ls.isRunning && !activeIds.has(rid)) {
        const startedMs = Number(ls.startedAt || 0);
        if (!startedMs || (Date.now() - startedMs > 10000)) {
          ls.isRunning = false;
          ls.feed = '';
          clearedAnyRunning = true;
        }
      }
    });
    if (clearedAnyRunning && typeof renderMessagesForCurrentRoom === 'function') {
      const curRoom = typeof getCurrentRoom === 'function' ? getCurrentRoom() : null;
      if (curRoom && Array.isArray(curRoom.messages) && curRoom.messages.some(m => m && m.isSlotPlaceholder)) {
        renderMessagesForCurrentRoom();
      }
    }
  }

  if (Array.isArray(data.agents) && typeof syncAgentConfigsState === 'function') {
    syncAgentConfigsState(data.agents, data.orchestratorRoomIds);
  }

  const agentNameEl = document.getElementById('avatar-agent-name');
  if (agentNameEl) {
    agentNameEl.innerText = data.engineLabel || 'AGY';
  }

  const selModel = document.getElementById('select-model');
  if (selModel && Array.isArray(data.availableModels)) {
    selModel.innerHTML = data.availableModels.map(m =>
      `<option value="${escapeHtml(m.id)}" ${m.id === data.model ? 'selected' : ''}>${escapeHtml(m.label)}</option>`
    ).join('');
  }

  const selEffort = document.getElementById('select-effort');
  if (selEffort) {
    if (Array.isArray(data.supportedEfforts) && data.supportedEfforts.length > 0) {
      selEffort.disabled = false;
      selEffort.innerHTML = data.supportedEfforts.map(eff => {
        const labels = { low: 'Low · 빠른 응답', medium: 'Medium · 균형', high: 'High · 심층 추론', max: 'Max · 최대 추론' };
        return `<option value="${escapeHtml(eff)}" ${eff === (data.effort || 'medium') ? 'selected' : ''}>${labels[eff] || eff}</option>`;
      }).join('');
    } else if (Array.isArray(data.supportedEfforts) && data.supportedEfforts.length === 0) {
      selEffort.innerHTML = `<option value="">미지원 (기본값)</option>`;
      selEffort.disabled = true;
    } else if (data.effort) {
      selEffort.disabled = false;
      selEffort.value = data.effort;
    }
  }

  const selTts = document.getElementById('select-tts-voice');
  let savedVoice = null;
  try { savedVoice = localStorage.getItem(STORAGE_KEY_TTS_VOICE); } catch (_) {}
  const targetVoice = savedVoice || data.ttsVoice || data.defaultTtsVoice;
  if (selTts && Array.isArray(data.ttsVoices)) {
    selTts.innerHTML = data.ttsVoices.map(v =>
      `<option value="${escapeHtml(v.id)}" ${v.id === targetVoice ? 'selected' : ''}>${escapeHtml(v.label)}</option>`
    ).join('');
  }

  updateTtsUi();
  updateMobileAutofocusUi();
  if (typeof updateShowRawPromptUi === 'function') {
    updateShowRawPromptUi();
  }
  updateUiFontSizeUi();
  updateFontSizeUi();
  if (typeof updatePtrThresholdUi === 'function') {
    updatePtrThresholdUi();
  }
  if (typeof renderTopbarSettingsManager === 'function') {
    renderTopbarSettingsManager();
  }

  const clientIpEl = document.getElementById('client-ip-display');
  if (clientIpEl && data.clientIp) clientIpEl.innerText = data.clientIp;
  const clientMacEl = document.getElementById('client-mac-display');
  if (clientMacEl && data.clientMac) clientMacEl.innerText = data.clientMac;
  const clientDescEl = document.getElementById('client-ip-desc');
  if (clientDescEl && data.ipDescription) clientDescEl.innerText = data.ipDescription;
  const loopbackNotice = document.getElementById('nat-loopback-notice');
  if (loopbackNotice) loopbackNotice.style.display = data.ipType === 'nat_loopback' ? 'block' : 'none';

  if (Array.isArray(data.activeRuns)) {
    applyActiveRunsSnapshot(data.activeRuns, true);
  }
  if ('usage' in data) {
    updateAvatarUsageBadge(data.usage);
  }
  updateRoomConfigBar();
}

async function loadStatusAndSettings() {
  try {
    const fetchFn = typeof fetchWithTimeout === 'function' ? fetchWithTimeout : fetch;
    const res = await fetchFn('/api/status', {}, 2500);
    applyStatusPayload(await res.json());
  } catch (_) {}
}

async function saveSettings() {
  const ttsVoice = document.getElementById('select-tts-voice')?.value || '';
  const ttsMode = getTtsMode();
  if (ttsVoice) {
    try { localStorage.setItem(STORAGE_KEY_TTS_VOICE, ttsVoice); } catch (_) {}
  }
  const payload = {
    engine: 'agy',
    model: document.getElementById('select-model')?.value,
    effort: document.getElementById('select-effort')?.value,
    ttsVoice,
    ttsMode
  };
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.ok) {
      showToast('설정이 저장되었습니다.');
      loadStatusAndSettings();
    }
  } catch (_) {}
}

// ─── 브라우저 / 시스템 알림 (Notification API & Service Worker) ───
const STORAGE_KEY_NOTIFICATION_MODE = 'oshyun_notification_mode'; // 'background' | 'always' | 'off'
const STORAGE_KEY_NOTIFICATION_SOUND = 'oshyun_notification_sound'; // 'true' | 'false'
let hasAutoPromptedNotification = false;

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

function cleanNotificationText(raw) {
  if (!raw) return '답변이 완료되었습니다.';
  let text = String(raw);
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
  text = text.replace(/^[#>\-*+]\s+/gm, '');
  text = text.replace(/[*_~]{1,3}([^*_~]+)[*_~]{1,3}/g, '$1');
  text = text.replace(/<[^>]+>/g, '');
  text = text.replace(/\s+/g, ' ').trim();
  if (!text) return '답변이 완료되었습니다.';
  return text.length > 120 ? text.slice(0, 117) + '…' : text;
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

  const title = isMaster ? '마스터' : rawRoomTitle;
  let body = isError ? `[오류] ${cleanBody}` : cleanBody;
  if (isBypass || (opts && opts.turnType === 'delegation_result')) {
    let agentLabel = String((opts && opts.agentName) || '').trim();
    const parenIdx = agentLabel.indexOf(' (');
    if (parenIdx > 0 && agentLabel.endsWith(')')) {
      agentLabel = agentLabel.slice(0, parenIdx).trim();
    }
    if (!agentLabel) agentLabel = '하위 에이전트';
    body = `${isError ? `[${agentLabel} · 오류]` : `[${agentLabel}]`} ${cleanBody}`;
  }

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

  if (selMode) selMode.value = getNotificationMode();
  if (selSound) selSound.value = isNotificationSoundEnabled() ? 'true' : 'false';

  if (!('Notification' in window)) {
    if (permDesc) permDesc.innerHTML = '<span style="color:var(--text-3);">이 브라우저는 알림을 지원하지 않습니다.</span>';
    if (btnReq) btnReq.style.display = 'none';
    return;
  }

  const perm = Notification.permission;
  if (perm === 'granted') {
    if (permDesc) permDesc.innerHTML = '<span style="color:#2e9b3f; font-weight:600;">✓ 허용됨</span>';
    if (btnReq) btnReq.style.display = 'none';
  } else if (perm === 'denied') {
    if (permDesc) permDesc.innerHTML = '<span style="color:#e03131; font-weight:600;">✕ 차단됨</span> (브라우저 주소창 설정에서 해제 필요)';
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

// ─── 구글 서비스(OAuth2 / Gmail / Calendar) 연동 관리 ───
let cachedGoogleStatus = null;

async function loadGoogleAuthStatus() {
  const descEl = document.getElementById('google-auth-status-desc');
  const btnConnect = document.getElementById('btn-google-auth-connect');
  const btnReauth = document.getElementById('btn-google-auth-reauth');
  const btnDisconnect = document.getElementById('btn-google-auth-disconnect');
  const rowGmail = document.getElementById('row-gmail-sync');
  const gmailDescEl = document.getElementById('gmail-sync-status-desc');

  if (!descEl) return;

  try {
    const res = await fetch('/api/google/status');
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') return;

    cachedGoogleStatus = data;
    const acct = data.account || {};
    const gmail = data.gmail || {};

    if (acct.isAuthenticated) {
      const email = acct.email ? ` (${acct.email})` : '';
      if (acct.needsReauth) {
        descEl.innerHTML = `<span style="color:#f59e0b; font-weight:600;">🟠 권한 갱신 필요</span>${escapeHtml(email)} <span style="font-size:12px;color:var(--text-2);">(메일 관리/삭제 권한 필요)</span>`;
        if (btnConnect) btnConnect.style.display = 'none';
        if (btnReauth) btnReauth.style.display = 'inline-block';
        if (btnDisconnect) btnDisconnect.style.display = 'inline-block';
      } else {
        descEl.innerHTML = `<span style="color:var(--accent, #4ade80); font-weight:600;">🟢 연동됨</span>${escapeHtml(email)}`;
        if (btnConnect) btnConnect.style.display = 'none';
        if (btnReauth) btnReauth.style.display = 'none';
        if (btnDisconnect) btnDisconnect.style.display = 'inline-block';
      }
      if (rowGmail) rowGmail.style.display = 'flex';

      if (gmailDescEl) {
        if (gmail.lastSyncDisplay) {
          gmailDescEl.innerText = `최근 동기화: ${gmail.lastSyncDisplay} (메일 ${gmail.totalCount}건, 미열람 ${gmail.unreadCount}건)`;
        } else {
          gmailDescEl.innerText = '아직 동기화된 메일이 없습니다. [지금 메일 수신]을 눌러보세요.';
        }
      }
    } else {
      if (acct.hasCredentials) {
        descEl.innerHTML = `<span style="color:var(--text-3);">⚪ 미연동 (구글 계정 연동 버튼을 눌러 로그인하세요)</span>`;
      } else {
        descEl.innerHTML = `<span style="color:#f59e0b; font-weight:500;">🟡 클라이언트 설정 필요 (credentials.json 미등록)</span>`;
      }
      if (btnConnect) btnConnect.style.display = 'inline-block';
      if (btnReauth) btnReauth.style.display = 'none';
      if (btnDisconnect) btnDisconnect.style.display = 'none';
      if (rowGmail) rowGmail.style.display = 'none';
    }
  } catch (err) {
    console.error('Google 상태 로드 실패:', err);
  }
}

async function startGoogleAuth() {
  try {
    const res = await fetch('/api/google/auth/url');
    const data = await res.json();
    if (!res.ok || data.status !== 'ok') {
      showToast(data.error || '구글 인증 URL 생성에 실패했습니다.', 'error');
      // 자격증명이 없으면 고급 설정 열기
      toggleGoogleAdvancedSettings(true);
      return;
    }

    const popup = window.open(
      data.authUrl,
      'google_auth_window',
      'width=540,height=700,status=no,toolbar=no,menubar=no'
    );
    if (!popup || popup.closed || typeof popup.closed === 'undefined') {
      // 팝업 차단 시 직접 이동
      location.href = data.authUrl;
    } else {
      showToast('구글 로그인 창이 열렸습니다. 인증을 완료해주세요.');
    }
  } catch (err) {
    showToast(`인증 요청 실패: ${err.message}`, 'error');
  }
}

async function disconnectGoogleAuth() {
  if (!confirm('구글 서비스(Gmail/Calendar) 연동을 해제하시겠습니까?')) return;
  try {
    const res = await fetch('/api/google/disconnect', { method: 'POST' });
    const data = await res.json();
    if (data.ok || data.status === 'ok') {
      showToast('구글 계정 연동이 해제되었습니다.');
      loadGoogleAuthStatus();
    } else {
      showToast(data.error || '연동 해제에 실패했습니다.', 'error');
    }
  } catch (err) {
    showToast(`연동 해제 오류: ${err.message}`, 'error');
  }
}

async function syncGmailNow() {
  const btn = document.getElementById('btn-gmail-sync-now');
  if (btn) {
    btn.disabled = true;
    btn.innerText = '수신 중…';
  }
  try {
    const res = await fetch('/api/gmail/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: 'newer_than:7d', maxResults: 20 })
    });
    const data = await res.json();
    if (res.ok && data.status === 'ok') {
      const r = data.result || {};
      showToast(`📬 메일 ${r.totalCount || 0}건 수신 완료 (미열람 ${r.unreadCount || 0}건)`);
      loadGoogleAuthStatus();
    } else {
      showToast(data.error || '메일 수신에 실패했습니다.', 'error');
    }
  } catch (err) {
    showToast(`메일 동기화 오류: ${err.message}`, 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = '지금 메일 수신';
    }
  }
}

async function addGmailSchedulePreset() {
  try {
    const res = await fetch('/api/schedules/ensure-gmail', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cron: '0 8 * * *' })
    });
    const data = await res.json();
    if (res.ok && data.status === 'ok') {
      showToast(data.message || 'Gmail 정기 스케줄이 등록되었습니다.');
      if (typeof window.loadAutomationData === 'function') {
        window.loadAutomationData();
      }
    } else {
      showToast(data.error || '스케줄 등록에 실패했습니다.', 'error');
    }
  } catch (err) {
    showToast(`스케줄 등록 오류: ${err.message}`, 'error');
  }
}

function toggleGoogleAdvancedSettings(forceOpen) {
  const panel = document.getElementById('google-advanced-settings');
  const btn = document.getElementById('btn-toggle-google-adv');
  if (!panel) return;
  const shouldOpen = forceOpen !== undefined ? forceOpen : panel.style.display === 'none';
  panel.style.display = shouldOpen ? 'block' : 'none';
  if (btn) btn.innerText = shouldOpen ? '설정 닫기' : '설정 열기';
}

async function submitGoogleAuthCode() {
  const input = document.getElementById('input-google-auth-code');
  const code = (input?.value || '').trim();
  if (!code) {
    showToast('인증 코드를 입력해주세요.', 'error');
    return;
  }
  try {
    const res = await fetch('/api/google/auth/code', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code })
    });
    const data = await res.json();
    if (res.ok && data.status === 'ok') {
      showToast('구글 계정이 성공적으로 연동되었습니다.');
      if (input) input.value = '';
      toggleGoogleAdvancedSettings(false);
      loadGoogleAuthStatus();
    } else {
      showToast(data.error || '인증 처리에 실패했습니다.', 'error');
    }
  } catch (err) {
    showToast(`코드 등록 오류: ${err.message}`, 'error');
  }
}

async function saveGoogleCredentialsJson() {
  const textarea = document.getElementById('textarea-google-credentials');
  const val = (textarea?.value || '').trim();
  if (!val) {
    showToast('credentials JSON을 입력해주세요.', 'error');
    return;
  }
  try {
    let parsed;
    try {
      parsed = JSON.parse(val);
    } catch (_) {
      showToast('올바른 JSON 형식이 아닙니다.', 'error');
      return;
    }
    const res = await fetch('/api/google/credentials', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ credentials: parsed })
    });
    const data = await res.json();
    if (res.ok && data.status === 'ok') {
      showToast('구글 자격증명 파일이 성공적으로 저장되었습니다.');
      if (textarea) textarea.value = '';
      loadGoogleAuthStatus();
    } else {
      showToast(data.error || '자격증명 저장 실패', 'error');
    }
  } catch (err) {
    showToast(`저장 오류: ${err.message}`, 'error');
  }
}

// 팝업 창 등에서 전달되는 성공 메시지 리스너
window.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'google_auth_success') {
    showToast(`구글 연동 완료: ${event.data.email || '인증 성공'}`);
    loadGoogleAuthStatus();
  }
});

// ─── 상단 헤더(Topbar) 설정 화면 전용 상세 매니저 ───
let topbarDragSourceIndex = null;

function renderTopbarSettingsManager() {
  const container = document.getElementById('topbar-items-manager');
  if (!container) return;
  if (typeof getTopbarConfigList !== 'function') return;

  const config = getTopbarConfigList();
  container.innerHTML = '';

  const TOPBAR_ITEM_DESCS = {
    title: '대화방 제목 및 음성 상태 표시등',
    usage: '모바일 상단바 실시간 사용량 게이지',
    workdir: '현재 에이전트 작업 경로 표시 및 전환',
    model: '현재 방의 모델·추론 강도 설정',
    'agent-config': '에이전트 프롬프트·모델 상세 설정',
    shortcut: '홈 화면 바로가기 링크 생성',
    cli: '현재 방 세션 CLI 실행 명령 복사',
    memory: '에이전트 장기 기억 계층 열기',
  };

  config.forEach((item, index) => {
    const def = TOPBAR_ACTION_ITEMS.find(i => i.id === item.id) || { label: item.id, icon: '' };
    const descText = TOPBAR_ITEM_DESCS[item.id] || '';
    const row = document.createElement('div');
    row.className = 'topbar-item-row';
    row.draggable = true;
    row.dataset.index = String(index);
    row.dataset.id = item.id;

    row.innerHTML = `
      <div class="topbar-item-drag-handle" title="드래그하여 순서 변경" aria-label="드래그 핸들">
        <svg class="i" viewBox="0 0 24 24" style="width:14px;height:14px;"><line x1="4" y1="8" x2="20" y2="8"/><line x1="4" y1="16" x2="20" y2="16"/></svg>
      </div>
      <label class="topbar-item-check" for="topbar-settings-check-${item.id}">
        <input type="checkbox" id="topbar-settings-check-${item.id}" ${item.visible ? 'checked' : ''}>
        <div class="topbar-item-info">
          <span class="topbar-item-title">${escapeHtml(def.label)}</span>
          ${descText && descText !== def.label ? `<span class="topbar-item-desc">${escapeHtml(descText)}</span>` : ''}
        </div>
      </label>
      <div class="topbar-item-actions">
        <button type="button" class="topbar-item-btn" title="위로 이동" ${index === 0 ? 'disabled' : ''}>
          <svg class="i" viewBox="0 0 24 24"><polyline points="18 15 12 9 6 15"/></svg>
        </button>
        <button type="button" class="topbar-item-btn" title="아래로 이동" ${index === config.length - 1 ? 'disabled' : ''}>
          <svg class="i" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
      </div>
    `;

    const chk = row.querySelector(`#topbar-settings-check-${item.id}`);
    if (chk) {
      chk.addEventListener('change', (e) => {
        const cur = getTopbarConfigList();
        const target = cur.find(c => c.id === item.id);
        if (target) {
          target.visible = e.target.checked;
          saveTopbarVisibilityPreferences(cur);
          applyTopbarVisibility();
          renderTopbarSettingsManager();
          if (typeof renderTopbarCustomizerList === 'function') {
            renderTopbarCustomizerList();
          }
          showToast(`'${def.label}' 항목이 ${target.visible ? '표시' : '숨김'} 처리되었습니다.`);
        }
      });
    }

    const [btnUp, btnDown] = row.querySelectorAll('.topbar-item-btn');
    if (btnUp) {
      btnUp.addEventListener('click', () => moveTopbarItem(index, -1));
    }
    if (btnDown) {
      btnDown.addEventListener('click', () => moveTopbarItem(index, 1));
    }

    // 드래그 앤 드롭
    row.addEventListener('dragstart', (e) => {
      topbarDragSourceIndex = index;
      row.classList.add('dragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', String(index));
      }
    });

    row.addEventListener('dragend', () => {
      row.classList.remove('dragging');
      document.querySelectorAll('.topbar-item-row').forEach(el => el.classList.remove('drag-over'));
      topbarDragSourceIndex = null;
    });

    row.addEventListener('dragover', (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      row.classList.add('drag-over');
    });

    row.addEventListener('dragleave', () => {
      row.classList.remove('drag-over');
    });

    row.addEventListener('drop', (e) => {
      e.preventDefault();
      row.classList.remove('drag-over');
      if (topbarDragSourceIndex !== null && topbarDragSourceIndex !== index) {
        reorderTopbarItems(topbarDragSourceIndex, index);
      }
    });

    container.appendChild(row);
  });
}

// ─── 설정 화면 탭 전환 ───
const STORAGE_KEY_SETTINGS_TAB = 'oshyun_settings_tab';
const SETTINGS_VALID_TABS = ['general', 'agent', 'integrations', 'system'];

function switchSettingsTab(tabName) {
  const target = SETTINGS_VALID_TABS.includes(tabName) ? tabName : 'general';
  document.querySelectorAll('#settings-tabs-bar .settings-tab-btn').forEach(btn => {
    const active = btn.getAttribute('data-settings-tab') === target;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  document.querySelectorAll('#view-settings .settings-tab-panel').forEach(panel => {
    const active = panel.getAttribute('data-settings-tab') === target;
    panel.classList.toggle('active', active);
  });
  try {
    localStorage.setItem(STORAGE_KEY_SETTINGS_TAB, target);
  } catch (_) {}
}

function initSettingsTabs() {
  let saved = 'general';
  try {
    const raw = localStorage.getItem(STORAGE_KEY_SETTINGS_TAB);
    if (raw && SETTINGS_VALID_TABS.includes(raw)) saved = raw;
  } catch (_) {}
  switchSettingsTab(saved);
}
