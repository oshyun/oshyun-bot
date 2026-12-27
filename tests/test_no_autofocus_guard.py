"""앱 진입·위젯·복귀 시 키보드 자동 팝업 방지(비포커스) 공통 가드 검증 테스트."""

import os
import unittest
import xml.etree.ElementTree as ET

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_MANIFEST = os.path.join(ROOT_DIR, "android", "app", "src", "main", "AndroidManifest.xml")
MAIN_ACTIVITY = os.path.join(
    ROOT_DIR,
    "android",
    "app",
    "src",
    "main",
    "java",
    "app",
    "oshyun",
    "secondbrain",
    "MainActivity.kt",
)
JS_DIR = os.path.join(ROOT_DIR, "src", "bot", "web", "static", "js")
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


class TestNoAutofocusGuard(unittest.TestCase):
    def test_manifest_sets_state_always_hidden(self):
        tree = ET.parse(ANDROID_MANIFEST)
        app = tree.getroot().find("application")
        self.assertIsNotNone(app)
        activities = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity")}
        main_act = activities[".MainActivity"]
        soft_input = main_act.get(f"{ANDROID_NS}windowSoftInputMode")
        self.assertEqual(soft_input, "stateAlwaysHidden|adjustResize")

    def test_main_activity_suppresses_keyboard_on_lifecycle_and_intents(self):
        code = _read(MAIN_ACTIVITY)
        self.assertIn("isFocusable = true", code)
        self.assertIn("isFocusableInTouchMode = true", code)
        self.assertIn("private fun suppressSoftKeyboard()", code)
        self.assertIn("webView.clearFocus()", code)
        self.assertIn("rootContainer.requestFocus()", code)
        self.assertIn("WindowInsetsCompat.Type.ime()", code)
        self.assertIn("hideSoftInputFromWindow", code)
        self.assertGreaterEqual(code.count("suppressSoftKeyboard()"), 4)
        self.assertIn("OshyunNativeBridge.blurChatInput", code)

    def test_web_focus_guard_and_bridge_blur(self):
        rooms_ui = _read(os.path.join(JS_DIR, "rooms-ui.js"))
        self.assertIn("function blurChatInput()", rooms_ui)
        self.assertIn("const suppressFocus = Boolean(options && options.suppressFocus);", rooms_ui)
        self.assertIn("isAndroidNativeApp()", rooms_ui)
        self.assertIn("focusChatInput({ suppressFocus })", rooms_ui)

        bridge = _read(os.path.join(JS_DIR, "settings-notifications.js"))
        self.assertIn("blurChatInput()", bridge)
        self.assertIn("selectRoom(cleanId, { suppressFocus: true })", bridge)
        self.assertIn("selectRoom('__core__', { historyMode: 'replace', suppressFocus: true })", bridge)

        init_js = _read(os.path.join(JS_DIR, "init.js"))
        self.assertIn("if (typeof blurChatInput === 'function') blurChatInput();", init_js)
        self.assertNotRegex(init_js, r"focusChatInput\(\);\s*tryStartVoice")

        rooms_sync = _read(os.path.join(JS_DIR, "rooms-sync.js"))
        self.assertIn("if (!alreadyLoaded) focusChatInput({ isInitialLoad: true });", rooms_sync)
        self.assertIn("focusChatInput({ isInitialLoad: true });", rooms_sync)

        rooms_history = _read(os.path.join(JS_DIR, "rooms-history.js"))
        self.assertIn("focusChatInput({ isInitialLoad: true });", rooms_history)

        master_memory = _read(os.path.join(JS_DIR, "master-memory.js"))
        self.assertIn("focusChatInput({ isInitialLoad: true });", master_memory)


if __name__ == "__main__":
    unittest.main()
