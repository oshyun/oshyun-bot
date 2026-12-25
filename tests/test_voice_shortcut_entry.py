"""갤럭시 One UI 측면 버튼 두 번 누르기 및 음성 모드 바로가기 진입점 검증 테스트."""

import json
import os
import unittest
import xml.etree.ElementTree as ET

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_RES = os.path.join(ROOT_DIR, "android", "app", "src", "main", "res")
ANDROID_MANIFEST = os.path.join(ROOT_DIR, "android", "app", "src", "main", "AndroidManifest.xml")
ANDROID_JAVA = os.path.join(ROOT_DIR, "android", "app", "src", "main", "java", "app", "oshyun", "secondbrain")
WEB_STATIC = os.path.join(ROOT_DIR, "src", "bot", "web", "static")

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


class TestVoiceShortcutEntry(unittest.TestCase):
    def test_android_manifest_has_voice_launcher_alias_and_main_intact(self):
        tree = ET.parse(ANDROID_MANIFEST)
        root = tree.getroot()
        app = root.find("application")
        self.assertIsNotNone(app)

        activities = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity")}
        self.assertIn(".MainActivity", activities)
        main_act = activities[".MainActivity"]

        # MainActivity 기존 MAIN/LAUNCHER 및 oshyun://voice 딥링크 확인
        has_main_launcher = False
        has_oshyun_voice_deeplink = False
        for inf in main_act.findall("intent-filter"):
            actions = {a.get(f"{ANDROID_NS}name") for a in inf.findall("action")}
            cats = {c.get(f"{ANDROID_NS}name") for c in inf.findall("category")}
            if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in cats:
                has_main_launcher = True
            if "android.intent.action.VIEW" in actions:
                for d in inf.findall("data"):
                    if d.get(f"{ANDROID_NS}scheme") == "oshyun" and d.get(f"{ANDROID_NS}host") == "voice":
                        has_oshyun_voice_deeplink = True

        self.assertTrue(has_main_launcher, "MainActivity MAIN/LAUNCHER intent-filter가 유지되어야 함")
        self.assertTrue(has_oshyun_voice_deeplink, "oshyun://voice 딥링크 intent-filter가 있어야 함")

        # VoiceLauncherAlias 검증 (One UI 측면 버튼 두 번 누르기 '앱 열기' 목록 노출 필수 조건)
        aliases = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity-alias")}
        self.assertIn(".VoiceLauncherAlias", aliases)
        alias = aliases[".VoiceLauncherAlias"]
        self.assertEqual(alias.get(f"{ANDROID_NS}targetActivity"), ".MainActivity")
        self.assertEqual(alias.get(f"{ANDROID_NS}exported"), "true")
        self.assertEqual(alias.get(f"{ANDROID_NS}enabled"), "true")
        self.assertEqual(alias.get(f"{ANDROID_NS}label"), "@string/voice_launcher_name")
        self.assertEqual(alias.get(f"{ANDROID_NS}icon"), "@mipmap/ic_launcher_voice")

        alias_has_launcher = False
        for inf in alias.findall("intent-filter"):
            actions = {a.get(f"{ANDROID_NS}name") for a in inf.findall("action")}
            cats = {c.get(f"{ANDROID_NS}name") for c in inf.findall("category")}
            if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in cats:
                alias_has_launcher = True
        self.assertTrue(alias_has_launcher, "VoiceLauncherAlias에 MAIN/LAUNCHER intent-filter가 있어야 함")

    def test_android_voice_launcher_resources_exist(self):
        strings_tree = ET.parse(os.path.join(ANDROID_RES, "values", "strings.xml"))
        strings = {el.get("name"): el.text for el in strings_tree.getroot().findall("string")}
        self.assertIn("voice_launcher_name", strings)
        self.assertTrue(bool((strings["voice_launcher_name"] or "").strip()))

        for rel in (
            os.path.join("drawable", "ic_launcher_voice_fg.xml"),
            os.path.join("mipmap-anydpi-v26", "ic_launcher_voice.xml"),
            os.path.join("mipmap-anydpi-v26", "ic_launcher_voice_round.xml"),
        ):
            full = os.path.join(ANDROID_RES, rel)
            self.assertTrue(os.path.isfile(full), f"리소스 파일 누락: {rel}")
            ET.parse(full)

    def test_android_kotlin_handles_voice_alias_and_deeplink(self):
        with open(os.path.join(ANDROID_JAVA, "WidgetIntents.kt"), encoding="utf-8") as f:
            widget_intents = f.read()
        with open(os.path.join(ANDROID_JAVA, "MainActivity.kt"), encoding="utf-8") as f:
            main_activity = f.read()

        self.assertIn("VOICE_LAUNCHER_ALIAS_SUFFIX", widget_intents)
        self.assertIn(".VoiceLauncherAlias", widget_intents)
        self.assertIn("isVoiceLaunchIntent", widget_intents)
        self.assertIn("oshyun", widget_intents)
        self.assertIn("WidgetIntents.isVoiceLaunchIntent(intent)", main_activity)

    def test_pwa_manifest_and_web_launch_queue_support_voice(self):
        with open(os.path.join(WEB_STATIC, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)

        urls = [s.get("url") for s in manifest.get("shortcuts", [])]
        self.assertIn("/?voice=1", urls)

        with open(os.path.join(WEB_STATIC, "js", "init.js"), encoding="utf-8") as f:
            init_js = f.read()
        with open(os.path.join(WEB_STATIC, "js", "settings-notifications.js"), encoding="utf-8") as f:
            bridge_js = f.read()

        self.assertIn("triggerVoiceFromUrlIfRequested", init_js)
        self.assertIn("startVoiceShortcut()", bridge_js)
        self.assertIn("isVoiceRecording", bridge_js)


if __name__ == "__main__":
    unittest.main()
