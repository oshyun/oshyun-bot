// ─── 주입된 전체 프롬프트 (Raw Prompt) 표시 설정 ───
function isShowRawPromptEnabled() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_SHOW_RAW_PROMPT);
    if (saved !== null) return saved === 'true';
  } catch (_) {}
  return false;
}

function setShowRawPromptEnabled(enabled) {
  try {
    localStorage.setItem(STORAGE_KEY_SHOW_RAW_PROMPT, enabled ? 'true' : 'false');
  } catch (_) {}
  updateShowRawPromptUi();
}

function updateShowRawPromptUi() {
  const selectEl = document.getElementById('select-show-raw-prompt');
  if (selectEl) selectEl.value = isShowRawPromptEnabled() ? 'true' : 'false';
}

function onShowRawPromptChange() {
  const selectEl = document.getElementById('select-show-raw-prompt');
  if (selectEl) {
    const enabled = selectEl.value === 'true';
    setShowRawPromptEnabled(enabled);
    showToast(enabled ? '주입된 전체 프롬프트(Raw Prompt)가 표시됩니다.' : '주입된 전체 프롬프트(Raw Prompt)가 숨김 처리되었습니다.');
    if (typeof renderMessagesForCurrentRoom === 'function') {
      renderMessagesForCurrentRoom();
    }
  }
}

// ─── UI 전체 & 채팅방 본문 폰트 사이즈 설정 ───
const UI_FONT_SIZE_MIN = 9;
const UI_FONT_SIZE_MAX = 18;
const UI_FONT_SIZE_DEFAULT = 14;
const FONT_SIZE_MIN = 9;
const FONT_SIZE_MAX = 22;
const FONT_SIZE_DEFAULT = 15;
const LEGACY_FONT_SIZE_MAP = {
  small: 13.5,
  normal: 15,
  large: 16.5,
  xlarge: 18
};

function normalizeRangeFontSize(val, min, max, defVal, legacyMap = null) {
  if (legacyMap && typeof val === 'string' && Object.prototype.hasOwnProperty.call(legacyMap, val)) {
    return legacyMap[val];
  }
  const parsed = parseFloat(val);
  if (isNaN(parsed)) return defVal;
  const clamped = Math.min(max, Math.max(min, parsed));
  return Math.round(clamped * 2) / 2;
}

function normalizeUiFontSize(val) {
  return normalizeRangeFontSize(val, UI_FONT_SIZE_MIN, UI_FONT_SIZE_MAX, UI_FONT_SIZE_DEFAULT);
}

function normalizeFontSize(val) {
  return normalizeRangeFontSize(val, FONT_SIZE_MIN, FONT_SIZE_MAX, FONT_SIZE_DEFAULT, LEGACY_FONT_SIZE_MAP);
}

function formatFontSize(size) {
  const parsed = parseFloat(size);
  const val = isNaN(parsed) ? FONT_SIZE_DEFAULT : parsed;
  return Number.isInteger(val) ? `${val}px` : `${val.toFixed(1)}px`;
}

function updateFontResetAllBtnState(uiVal, chatVal) {
  const uiCur = uiVal !== undefined ? normalizeUiFontSize(uiVal) : getUiFontSize();
  const chatCur = chatVal !== undefined ? normalizeFontSize(chatVal) : getFontSize();
  const allBtn = document.getElementById('btn-all-font-size-reset');
  if (allBtn) allBtn.disabled = (uiCur === UI_FONT_SIZE_DEFAULT && chatCur === FONT_SIZE_DEFAULT);
}

function getUiFontSize() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_UI_FONT_SIZE);
    if (saved !== null && saved !== '') {
      return normalizeUiFontSize(saved);
    }
  } catch (_) {}
  return UI_FONT_SIZE_DEFAULT;
}

function applyUiFontSize(size) {
  const normalized = normalizeUiFontSize(size);
  document.documentElement.style.setProperty('--ui-font-size', `${normalized}px`);
  document.documentElement.style.setProperty('--ui-scale', String(normalized / UI_FONT_SIZE_DEFAULT));
  document.documentElement.style.setProperty('--body-font-size', `${normalized}px`);
}

function updateUiFontSizeUi(size) {
  const current = size !== undefined ? normalizeUiFontSize(size) : getUiFontSize();
  const rangeEl = document.getElementById('range-ui-font-size');
  if (rangeEl) rangeEl.value = String(current);
  const valueEl = document.getElementById('ui-font-size-value');
  if (valueEl) valueEl.textContent = formatFontSize(current);
  const resetEl = document.getElementById('btn-ui-font-size-reset');
  if (resetEl) resetEl.disabled = (current === UI_FONT_SIZE_DEFAULT);
  updateFontResetAllBtnState(current, undefined);
}

function setUiFontSize(size, persist = true) {
  const normalized = normalizeUiFontSize(size);
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEY_UI_FONT_SIZE, String(normalized));
    } catch (_) {}
  }
  applyUiFontSize(normalized);
  updateUiFontSizeUi(normalized);
}

function onUiFontSizeInput(val) {
  setUiFontSize(val, true);
}

function onUiFontSizeChange(val) {
  const rangeEl = document.getElementById('range-ui-font-size');
  const targetVal = val !== undefined ? val : (rangeEl ? rangeEl.value : UI_FONT_SIZE_DEFAULT);
  const normalized = normalizeUiFontSize(targetVal);
  setUiFontSize(normalized, true);
  showToast(`UI 전체 크기가 ${formatFontSize(normalized)}(으)로 설정되었습니다.`);
}

function resetUiFontSize() {
  setUiFontSize(UI_FONT_SIZE_DEFAULT, true);
  showToast(`UI 전체 크기가 기본값(${formatFontSize(UI_FONT_SIZE_DEFAULT)})으로 초기화되었습니다.`);
}

function getFontSize() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_FONT_SIZE);
    if (saved !== null && saved !== '') {
      const normalized = normalizeFontSize(saved);
      if (Object.prototype.hasOwnProperty.call(LEGACY_FONT_SIZE_MAP, saved)) {
        localStorage.setItem(STORAGE_KEY_FONT_SIZE, String(normalized));
      }
      return normalized;
    }
  } catch (_) {}
  return FONT_SIZE_DEFAULT;
}

function applyFontSize(size) {
  const normalized = normalizeFontSize(size);
  document.documentElement.style.setProperty('--chat-font-size', `${normalized}px`);
  document.documentElement.removeAttribute('data-font-size');
}

function setFontSize(size, persist = true) {
  const normalized = normalizeFontSize(size);
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEY_FONT_SIZE, String(normalized));
    } catch (_) {}
  }
  applyFontSize(normalized);
  updateFontSizeUi(normalized);
}

function updateFontSizeUi(size) {
  const current = size !== undefined ? normalizeFontSize(size) : getFontSize();
  const rangeEl = document.getElementById('range-font-size');
  if (rangeEl) rangeEl.value = String(current);
  const valueEl = document.getElementById('font-size-value');
  if (valueEl) valueEl.textContent = formatFontSize(current);
  const resetEl = document.getElementById('btn-font-size-reset');
  if (resetEl) resetEl.disabled = (current === FONT_SIZE_DEFAULT);
  const drawerValue = document.getElementById('drawer-font-value');
  if (drawerValue) {
    drawerValue.textContent = formatFontSize(current);
    document.getElementById('drawer-font-down').disabled = current <= FONT_SIZE_MIN;
    document.getElementById('drawer-font-up').disabled = current >= FONT_SIZE_MAX;
  }
  updateFontResetAllBtnState(undefined, current);
}

function onFontSizeInput(val) {
  setFontSize(val, true);
}

function onFontSizeChange(val) {
  const rangeEl = document.getElementById('range-font-size');
  const targetVal = val !== undefined ? val : (rangeEl ? rangeEl.value : FONT_SIZE_DEFAULT);
  const normalized = normalizeFontSize(targetVal);
  setFontSize(normalized, true);
  showToast(`채팅방 본문 크기가 ${formatFontSize(normalized)}(으)로 설정되었습니다.`);
}

function resetFontSize() {
  setFontSize(FONT_SIZE_DEFAULT, true);
  showToast(`채팅방 본문 크기가 기본값(${formatFontSize(FONT_SIZE_DEFAULT)})으로 초기화되었습니다.`);
}

function resetAllFontSizes() {
  setUiFontSize(UI_FONT_SIZE_DEFAULT, true);
  setFontSize(FONT_SIZE_DEFAULT, true);
  showToast(`UI(${formatFontSize(UI_FONT_SIZE_DEFAULT)})와 채팅방 본문(${formatFontSize(FONT_SIZE_DEFAULT)}) 글자 크기가 모두 초기화되었습니다.`);
}

// ─── 당겨서 새로고침(Pull-to-Refresh) 임계 거리 설정 ───
const STORAGE_KEY_PTR_THRESHOLD = 'oshyun_ptr_threshold_px';
const PTR_THRESHOLD_MIN = 100;
const PTR_THRESHOLD_MAX = 540;
const PTR_THRESHOLD_DEFAULT = 160;

function normalizePtrThreshold(val) {
  const num = Number(val);
  if (!Number.isFinite(num)) return PTR_THRESHOLD_DEFAULT;
  const clamped = Math.min(PTR_THRESHOLD_MAX, Math.max(PTR_THRESHOLD_MIN, Math.round(num / 20) * 20));
  return clamped;
}

function getPtrTriggerThresholdPx() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY_PTR_THRESHOLD);
    if (saved !== null && saved !== '') {
      return normalizePtrThreshold(saved);
    }
  } catch (_) {}
  return PTR_THRESHOLD_DEFAULT;
}

function getPtrDeadzonePx(thresholdPx) {
  const t = thresholdPx !== undefined ? thresholdPx : getPtrTriggerThresholdPx();
  return Math.min(24, Math.max(12, Math.round(t * 0.1)));
}

function updatePtrThresholdUi(val) {
  const current = val !== undefined ? normalizePtrThreshold(val) : getPtrTriggerThresholdPx();
  const rangeEl = document.getElementById('range-ptr-threshold');
  if (rangeEl) rangeEl.value = String(current);
  const valueEl = document.getElementById('ptr-threshold-value');
  if (valueEl) valueEl.textContent = `${current}px`;
  const resetEl = document.getElementById('btn-ptr-threshold-reset');
  if (resetEl) resetEl.disabled = (current === PTR_THRESHOLD_DEFAULT);
}

function setPtrTriggerThresholdPx(val, persist = true) {
  const normalized = normalizePtrThreshold(val);
  if (persist) {
    try {
      localStorage.setItem(STORAGE_KEY_PTR_THRESHOLD, String(normalized));
    } catch (_) {}
  }
  updatePtrThresholdUi(normalized);
}

function onPtrThresholdInput(val) {
  setPtrTriggerThresholdPx(val, true);
}

function onPtrThresholdChange(val) {
  const rangeEl = document.getElementById('range-ptr-threshold');
  const targetVal = val !== undefined ? val : (rangeEl ? rangeEl.value : PTR_THRESHOLD_DEFAULT);
  const normalized = normalizePtrThreshold(targetVal);
  setPtrTriggerThresholdPx(normalized, true);
  showToast(`당겨서 새로고침 거리가 ${normalized}px로 설정되었습니다.`);
}

function resetPtrThreshold() {
  setPtrTriggerThresholdPx(PTR_THRESHOLD_DEFAULT, true);
  showToast(`당겨서 새로고침 거리가 기본값(${PTR_THRESHOLD_DEFAULT}px)으로 초기화되었습니다.`);
}
