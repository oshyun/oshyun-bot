"""이미지 첨부 파일 선택기(Android WebView clipData/multiple & Web MIME fallback) 회귀 테스트."""

import os
import unittest


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestImageAttachChooser(unittest.TestCase):
    def test_android_file_chooser_handles_clipdata_and_multiple(self):
        main_kt = os.path.join(
            REPO_ROOT,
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
        with open(main_kt, "r", encoding="utf-8") as f:
            src = f.read()

        self.assertIn("private fun extractFileChooserUris(", src)
        self.assertIn("data?.clipData?.let", src)
        self.assertIn("Intent.EXTRA_ALLOW_MULTIPLE", src)
        self.assertIn("FileChooserParams.MODE_OPEN_MULTIPLE", src)
        self.assertIn("Intent.CATEGORY_OPENABLE", src)
        self.assertIn("extractFileChooserUris(result.resultCode, result.data, capturedFile, capturedUri)", src)

    def test_composer_image_preview_extension_fallback(self):
        composer_js = os.path.join(REPO_ROOT, "src", "bot", "web", "static", "js", "composer.js")
        with open(composer_js, "r", encoding="utf-8") as f:
            src = f.read()

        self.assertIn("const isImageFile = Boolean(", src)
        self.assertIn("file.type.startsWith('image/')", src)
        self.assertIn("heic|heif|svg", src)


if __name__ == "__main__":
    unittest.main()
