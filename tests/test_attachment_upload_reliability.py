"""첨부파일 업로드 안정성(프론트엔드 메모리 스냅샷·지수 백오프 재시도·텔레메트리 & Android 캐시 선복사) 검증 테스트."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSER_JS = ROOT / "src" / "bot" / "web" / "static" / "js" / "composer.js"
MAIN_ACTIVITY_KT = ROOT / "android" / "app" / "src" / "main" / "java" / "app" / "oshyun" / "secondbrain" / "MainActivity.kt"
FILE_PATHS_XML = ROOT / "android" / "app" / "src" / "main" / "res" / "xml" / "file_paths.xml"


class TestAttachmentUploadReliability(unittest.TestCase):
    def test_android_file_chooser_cache_copy_and_file_paths(self):
        xml_text = FILE_PATHS_XML.read_text(encoding="utf-8")
        self.assertIn('name="picked"', xml_text)
        self.assertIn('path="picked/"', xml_text)

        kt_text = MAIN_ACTIVITY_KT.read_text(encoding="utf-8")
        self.assertIn("copyFileChooserUrisToCache(", kt_text)
        self.assertIn("copySingleUriToPickedCache(", kt_text)
        self.assertIn("pruneOldCacheEntries(", kt_text)
        self.assertIn("Intent.FLAG_GRANT_READ_URI_PERMISSION", kt_text)
        self.assertIn('File(cacheDir, "picked")', kt_text)

    def test_frontend_composer_snapshot_retry_and_telemetry_behavior(self):
        js_text = COMPOSER_JS.read_text(encoding="utf-8")
        self.assertIn("function snapshotAttachmentFile(", js_text)
        self.assertIn("async function uploadSingleAttachmentWithRetry(", js_text)
        self.assertIn("ATTACHMENT_UPLOAD_TIMEOUT_MS", js_text)
        self.assertIn("ATTACHMENT_UPLOAD_MAX_ATTEMPTS", js_text)
        self.assertIn("ATTACHMENT_UPLOAD_FAILURE", js_text)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node 실행 파일이 없어 JS 동작 테스트를 건너뜁니다.")

        harness = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');

const reportedErrors = [];
const toasts = [];
let fetchPlan = [];
let fetchCalls = 0;

class MockFormData {
  constructor() { this.entries = []; }
  append(k, v, name) { this.entries.push({ k, v, name }); }
}

const sandbox = {
  console,
  setTimeout: (fn, _ms) => { fn(); return 1; },
  clearTimeout: () => {},
  Promise,
  Blob,
  File: typeof File !== 'undefined' ? File : class MockFile extends Blob {
    constructor(parts, name, opts = {}) { super(parts, opts); this.name = name; this.lastModified = opts.lastModified || Date.now(); }
  },
  FormData: MockFormData,
  AbortController,
  URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
  document: { getElementById: () => null },
  escapeHtml: (s) => String(s || ''),
  updateSendButtonState: () => {},
  focusChatInput: () => {},
  showToast: (m) => toasts.push(m),
  reportClientError: (type, err, extra) => reportedErrors.push({ type, msg: err && err.message ? err.message : String(err), extra }),
  fetch: async (_url, _opts) => {
    fetchCalls += 1;
    const step = fetchPlan.shift();
    if (!step) throw new TypeError('Failed to fetch');
    if (step.throwErr) throw step.throwErr;
    return {
      ok: step.status >= 200 && step.status < 300,
      status: step.status,
      text: async () => step.text || '',
      json: async () => step.json,
    };
  },
};

vm.createContext(sandbox);
vm.runInContext(code, sandbox);

(async () => {
  // 1) 두 파일 추가 시 즉시 메모리 스냅샷 완료 + 1차 Failed to fetch 후 재시도 성공 검증
  let readCount = 0;
  const makeFakeFile = (name, content) => ({
    name,
    size: content.length,
    type: 'image/jpeg',
    lastModified: 1700000000000,
    arrayBuffer: async () => {
      readCount += 1;
      return Uint8Array.from(Buffer.from(content)).buffer;
    },
  });

  sandbox.addAttachmentFiles([makeFakeFile('a.jpg', 'AAA'), makeFakeFile('b.jpg', 'BBBB')]);
  fetchPlan = [
    { throwErr: new TypeError('Failed to fetch') },
    { status: 200, json: { ok: true, files: [{ name: 'a.jpg', path: '/tmp/a.jpg', size: 3 }] } },
    { status: 503, text: 'busy' },
    { status: 200, json: { ok: true, files: [{ name: 'b.jpg', path: '/tmp/b.jpg', size: 4 }] } },
  ];
  const res1 = await sandbox.uploadPendingAttachments();

  // 2) 이미 업로드된 파일은 재호출 시 중복 업로드하지 않음
  const callsBeforeSecond = fetchCalls;
  const res2 = await sandbox.uploadPendingAttachments();

  // 3) 최종 실패 시 reportClientError('ATTACHMENT_UPLOAD_FAILURE') 호출 검증
  sandbox.clearComposerAttachments();
  sandbox.addAttachmentFiles([makeFakeFile('fail.jpg', 'ZZ')]);
  fetchPlan = [
    { throwErr: new TypeError('Failed to fetch') },
    { throwErr: new TypeError('Failed to fetch') },
    { throwErr: new TypeError('Failed to fetch') },
  ];
  let threw = false;
  try {
    await sandbox.uploadPendingAttachments();
  } catch (_e) {
    threw = true;
  }

  console.log(JSON.stringify({
    readCount,
    res1Count: res1.length,
    res2Count: res2.length,
    callsBeforeSecond,
    callsAfterSecond: fetchCalls,
    threw,
    reportedCount: reportedErrors.length,
    reportedType: reportedErrors[0] ? reportedErrors[0].type : null,
    reportedAttempts: reportedErrors[0] ? reportedErrors[0].extra.attempts : null,
    reportedSnapshotted: reportedErrors[0] ? reportedErrors[0].extra.snapshotted : null,
    retryToastSeen: toasts.some((t) => t.includes('재시도')),
  }));
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [node_bin, "-e", harness, str(COMPOSER_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"node stderr: {proc.stderr}\nstdout: {proc.stdout}")
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data["readCount"], 3)
        self.assertEqual(data["res1Count"], 2)
        self.assertEqual(data["res2Count"], 2)
        self.assertEqual(data["callsBeforeSecond"], 4)
        self.assertEqual(data["callsAfterSecond"], 7)  # 4 + 0(캐시 히트) + 3(실패 재시도)
        self.assertTrue(data["threw"])
        self.assertEqual(data["reportedCount"], 1)
        self.assertEqual(data["reportedType"], "ATTACHMENT_UPLOAD_FAILURE")
        self.assertEqual(data["reportedAttempts"], 3)
        self.assertTrue(data["reportedSnapshotted"])
        self.assertTrue(data["retryToastSeen"])


if __name__ == "__main__":
    unittest.main()
