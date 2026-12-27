"""OTA 자동 배포 지침 및 정합성 검증 가드 단위 테스트."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

from bot.core.agent_defaults import EXPERT_CODING_ROOM_ID, _builtin_defaults

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CHECK_OTA_SCRIPT = REPO_ROOT / "scripts" / "check_ota_sync.sh"


class TestOtaAutoDeployGuard(unittest.TestCase):
    def test_coding_child_template_includes_ota_rule(self) -> None:
        defaults = _builtin_defaults()
        tpl = defaults[EXPERT_CODING_ROOM_ID]["childPromptTemplate"]
        self.assertIn("publish_apk.sh", tpl)
        self.assertIn("check_ota_sync.sh", tpl)
        self.assertIn("steer", tpl)

    def test_check_ota_sync_ok_and_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            releases = root / "releases"
            releases.mkdir(parents=True)
            vfile = root / "version.properties"
            vfile.write_text("VERSION_CODE=16\nVERSION_NAME=1.7.1\n", encoding="utf-8")
            apk = releases / "second-bot-v1.7.1-c16.apk"
            apk.write_bytes(b"PK\x03\x04dummy-apk")
            latest = releases / "latest.json"
            latest.write_text(
                json.dumps(
                    {
                        "versionCode": 16,
                        "versionName": "1.7.1",
                        "filename": apk.name,
                        "publishedAt": time.time(),
                    }
                ),
                encoding="utf-8",
            )
            env = {
                **os.environ,
                "DATA_DIR": str(root),
                "OTA_VERSION_FILE": str(vfile),
            }
            ok = subprocess.run(
                ["bash", str(CHECK_OTA_SCRIPT), "--no-git"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("OK: v1.7.1 (c16)", ok.stdout)

            # 버전 불일치 감지
            vfile.write_text("VERSION_CODE=17\nVERSION_NAME=1.7.2\n", encoding="utf-8")
            bad = subprocess.run(
                ["bash", str(CHECK_OTA_SCRIPT), "--no-git"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("버전 불일치", bad.stderr)


if __name__ == "__main__":
    unittest.main()
