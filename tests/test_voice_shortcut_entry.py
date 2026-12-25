"""갤럭시 One UI 측면 버튼 두 번 누르기 및 음성 모드 바로가기(컴패니언 APK + 딥링크) 검증 테스트."""

import json
import os
import unittest
import xml.etree.ElementTree as ET

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_DIR = os.path.join(ROOT_DIR, "android")
ANDROID_MANIFEST = os.path.join(ANDROID_DIR, "app", "src", "main", "AndroidManifest.xml")
ANDROID_JAVA = os.path.join(ANDROID_DIR, "app", "src", "main", "java", "app", "oshyun", "secondbrain")
VOICE_MOD_DIR = os.path.join(ANDROID_DIR, "voice-shortcut")
VOICE_MANIFEST = os.path.join(VOICE_MOD_DIR, "src", "main", "AndroidManifest.xml")
VOICE_RES = os.path.join(VOICE_MOD_DIR, "src", "main", "res")
VOICE_JAVA = os.path.join(VOICE_MOD_DIR, "src", "main", "java", "app", "oshyun", "secondbrain", "voice")
WEB_STATIC = os.path.join(ROOT_DIR, "src", "bot", "web", "static")

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


class TestVoiceShortcutEntry(unittest.TestCase):
    def test_main_manifest_keeps_main_and_deeplink_without_duplicate_alias(self):
        tree = ET.parse(ANDROID_MANIFEST)
        root = tree.getroot()
        app = root.find("application")
        self.assertIsNotNone(app)

        activities = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity")}
        self.assertIn(".MainActivity", activities)
        main_act = activities[".MainActivity"]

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

        # 단일 앱 내장 음성 전용 LAUNCHER 진입점(.VoiceLauncherAlias) 유지 검증
        aliases = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity-alias")}
        self.assertIn(".VoiceLauncherAlias", aliases)
        alias = aliases[".VoiceLauncherAlias"]
        self.assertEqual(alias.get(f"{ANDROID_NS}targetActivity"), ".MainActivity")
        self.assertEqual(alias.get(f"{ANDROID_NS}exported"), "true")
        self.assertEqual(alias.get(f"{ANDROID_NS}enabled"), "true")
        self.assertEqual(alias.get(f"{ANDROID_NS}label"), "@string/voice_launcher_name")
        self.assertEqual(alias.get(f"{ANDROID_NS}icon"), "@mipmap/ic_launcher_voice")
        alias_has_launcher = any(
            "android.intent.action.MAIN" in {a.get(f"{ANDROID_NS}name") for a in inf.findall("action")}
            and "android.intent.category.LAUNCHER" in {c.get(f"{ANDROID_NS}name") for c in inf.findall("category")}
            for inf in alias.findall("intent-filter")
        )
        self.assertTrue(alias_has_launcher, "VoiceLauncherAlias에 MAIN/LAUNCHER intent-filter가 있어야 함")

    def test_companion_voice_module_has_unique_package_and_launcher(self):
        with open(os.path.join(ANDROID_DIR, "settings.gradle.kts"), encoding="utf-8") as f:
            settings = f.read()
        self.assertIn('include(":voice-shortcut")', settings)

        with open(os.path.join(VOICE_MOD_DIR, "build.gradle.kts"), encoding="utf-8") as f:
            gradle = f.read()
        self.assertIn('applicationId = "app.oshyun.secondbrain.voice"', gradle)

        tree = ET.parse(VOICE_MANIFEST)
        root = tree.getroot()
        queries = root.find("queries")
        self.assertIsNotNone(queries)
        pkgs = {p.get(f"{ANDROID_NS}name") for p in queries.findall("package")}
        self.assertIn("app.oshyun.secondbrain", pkgs)

        app = root.find("application")
        self.assertIsNotNone(app)
        activities = {el.get(f"{ANDROID_NS}name"): el for el in app.findall("activity")}
        self.assertIn(".VoiceLauncherActivity", activities)
        act = activities[".VoiceLauncherActivity"]
        self.assertEqual(act.get(f"{ANDROID_NS}exported"), "true")
        self.assertEqual(act.get(f"{ANDROID_NS}excludeFromRecents"), "true")
        self.assertEqual(act.get(f"{ANDROID_NS}noHistory"), "true")
        self.assertEqual(act.get(f"{ANDROID_NS}theme"), "@android:style/Theme.NoDisplay")

        has_launcher = any(
            "android.intent.action.MAIN" in {a.get(f"{ANDROID_NS}name") for a in inf.findall("action")}
            and "android.intent.category.LAUNCHER" in {c.get(f"{ANDROID_NS}name") for c in inf.findall("category")}
            for inf in act.findall("intent-filter")
        )
        self.assertTrue(has_launcher, "VoiceLauncherActivity에 MAIN/LAUNCHER intent-filter가 있어야 함")

        with open(os.path.join(VOICE_JAVA, "VoiceLauncherActivity.kt"), encoding="utf-8") as f:
            code = f.read()
        self.assertIn("oshyun://voice?room=__core__", code)
        self.assertIn("app.oshyun.secondbrain", code)

        for rel in (
            os.path.join("values", "strings.xml"),
            os.path.join("values", "colors.xml"),
            os.path.join("drawable", "ic_launcher_voice_fg.xml"),
            os.path.join("mipmap-anydpi-v26", "ic_launcher_voice.xml"),
            os.path.join("mipmap-anydpi-v26", "ic_launcher_voice_round.xml"),
        ):
            full = os.path.join(VOICE_RES, rel)
            self.assertTrue(os.path.isfile(full), f"리소스 파일 누락: {rel}")
            ET.parse(full)

    def test_android_kotlin_handles_voice_deeplink(self):
        with open(os.path.join(ANDROID_JAVA, "WidgetIntents.kt"), encoding="utf-8") as f:
            widget_intents = f.read()
        with open(os.path.join(ANDROID_JAVA, "MainActivity.kt"), encoding="utf-8") as f:
            main_activity = f.read()

        self.assertIn("isVoiceLaunchIntent", widget_intents)
        self.assertIn('MASTER_ROOM_ID = "__core__"', widget_intents)
        self.assertIn("if (isVoiceLaunchIntent(intent)) return MASTER_ROOM_ID", widget_intents)
        self.assertIn("oshyun", widget_intents)
        self.assertIn("WidgetIntents.isVoiceLaunchIntent(intent)", main_activity)

    def test_pwa_manifest_and_web_launch_queue_support_voice(self):
        with open(os.path.join(WEB_STATIC, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)

        urls = [s.get("url") for s in manifest.get("shortcuts", [])]
        self.assertIn("/?room=__core__&voice=1", urls)

        with open(os.path.join(WEB_STATIC, "js", "init.js"), encoding="utf-8") as f:
            init_js = f.read()
        with open(os.path.join(WEB_STATIC, "js", "settings-notifications.js"), encoding="utf-8") as f:
            bridge_js = f.read()

        self.assertIn("triggerVoiceFromUrlIfRequested", init_js)
        self.assertGreaterEqual(init_js.count("selectRoom('__core__'"), 2)
        self.assertIn("startVoiceShortcut()", bridge_js)
        self.assertIn("selectRoom('__core__'", bridge_js)
        self.assertIn("isVoiceRecording", bridge_js)


if __name__ == "__main__":
    unittest.main()
