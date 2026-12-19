"""tests 패키지 초기화 — 단위 테스트 실행 시 운영 DATA_DIR 오염을 원천 차단한다."""

import atexit
import os
import shutil
import tempfile

if not os.environ.get("OSHYUN_TEST_DATA_DIR"):
    _test_data_dir = tempfile.mkdtemp(prefix="oshyun_bot_test_data_")
    os.environ["OSHYUN_TEST_DATA_DIR"] = _test_data_dir
    os.environ["DATA_DIR"] = _test_data_dir
    os.environ["SYSTEM__DATA_DIR"] = _test_data_dir
    atexit.register(shutil.rmtree, _test_data_dir, True)
