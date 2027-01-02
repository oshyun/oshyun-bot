# oshyun-bot 개발자 상세 가이드 (온디맨드 참조)

> 이 문서는 루트 `AGENTS.md`의 정적 아키텍처·셋업·환경변수 레퍼런스를 분리한 온디맨드 문서다. 매 턴 자동 로드되지 않으며 필요 시 열람한다.

## 패키지 구조 (`src/bot/`, PYTHONPATH=src)

- **`bot.core/`** (공통 기반, 타 패키지 역의존 금지):
  - `paths.py`: 운영 산출물 경로(`DATA_DIR`, `logs/`, `state/`).
  - `env_compat.py`: 레거시 env 키 ↔ 도메인__키 하위호환 동기화.
  - `json_store.py`: JSON 상태 원자적 저장/로드.
  - `bot_logger.py`: 공통 로깅(`data/logs`).
  - `chat_db.py`: 통합 SQLite 대화 DB(`data/state/chat.db`, WAL 모드).
  - `agent_configs.py`: 에이전트 설정 중앙 레지스트리.
  - `child_error_report.py`, `cron.py`, `schedules.py`.
- **`bot.engine/`** (`agy` 단일 실행 계열, core 만 의존):
  - `agent_engine.py`: `agy` 호출 래퍼(`run_agent` / `spawn_agent` / `watch_agent`, `detached_pid_alive` / `kill_job`).
  - `agy_wrapper.py`, `engine_drivers.py`, `engine_sandbox.py` + `sandbox.sb`, `engine_settings.py`, `stream_parser.py`, `usage_pricing.py`.
- **`bot.master/`**: `master_supervisor.py`, `master_memory.py`, `master_tasks.py`.
- **`bot.scheduler/`**: `scheduler.py`(cron 다이제스트 + 토큰 버닝 감시), `burn_runner.py`(통합 Facade → `burn_state.py`, `burn_quota.py`, `burn_deploy.py`, `burn_exec.py`, `burn_drain.py`).
- **`bot.google/`**: `google_auth.py`, `gmail_manager.py`, `gcal_manager.py`.
- **`bot.web/`**: `server.py`(진입점 `python -m bot.web.server`), `runtime_state.py`, `orchestrator.py`, `execution.py`(레거시 테스트 mock facade), `rooms.py`, `ws.py`, `speech.py`, `automation.py`, `google.py`, `vault.py`, `jobs.py`, `job_recovery.py`, `stream_watch.py`, `turn_execution.py`, `room_queue.py`, `agent_reporting.py`, `auth.py`, `static/`(빌드 없는 순수 HTML/CSS/JS).
- **`bot/instructions/`**: 역할별 시스템 프롬프트 허브.

## 다른 PC에서 이어서 작업하기 (Clone & Setup)

```bash
git clone https://github.com/oshyun/oshyun-bot.git
cd oshyun-bot
cp .env.defaults .env   # AGENT__WORKDIR(볼트 절대 경로), WEB__TOKEN(로그인용 비밀 토큰) 설정

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

PYTHONPATH=src .venv/bin/python3 -m unittest discover -s tests
./scripts/start.sh
./scripts/status.sh
```
- 운영 접속 주소: **`https://oshyun.duckdns.org:58392`** (`WEB__PORT=58392`, HTTPS/TLS 활성화).

## 실시간 음성 비서 & 세컨브레인 웹 앱 아키텍처

- **대화방 목록 & 세션 격리**: 왼쪽 사이드바에서 에이전트별로 방을 필터링하고 대화방을 고정할 수 있다. 새 방의 첫 메시지는 `newSession: true`로 전송한다. 오른쪽 패널에서 메모리와 하위 작업 스레드를 확인한다.
- **실시간 Thinking/도구 스트리밍 (`/ws`)**: `started`, `agent_step`, `progress`, `result`, `cancelled`.
- **세컨브레인 볼트 매니저 (`/api/vault/*`)**: `GET /api/vault/tree`, `GET /api/vault/file?path=...`, `POST /api/vault/file`, `POST /api/vault/create`, `GET /api/vault/recent`.
- **엔진/모델 정책**: `agy` 단일 엔진 체계(기본 `gemini-helium`, Medium effort).
- **분리 실행/재부착**: 분리 실행한 작업의 출력은 `data/jobs/<id>.jsonl`에, 작업 정보는 `data/state/web_jobs.json`에 기록한다. 웹 서버가 재시작하면 `job_recovery._recover_web_jobs()`가 실행 중인 작업에 다시 연결하고 대기열을 복원한다.
- **정기 작업(다이제스트)**: `data/state/schedules.json`을 매분 읽어 실행하며 추가/삭제 시 재시작 불필요.

## 주요 .env 키 (`도메인__키=값`, 레거시 키 호환)

- `AGENT__`: `AGENT__WORKDIR`, `AGENT__CODEDIR`, `AGENT__MODEL`, `AGENT__TIMEOUT`, `AGENT__EXTRA_ARGS`, `AGENT__SANDBOX`, `AGENT__SYSTEM_PROMPT`
- `CALENDAR__`: `CALENDAR__ICAL_URL`, `CALENDAR__NOTE_PATH`
- `WEB__`: `WEB__ENABLED`, `WEB__HOST`, `WEB__PORT`, `WEB__AUTH_REQUIRED`, `WEB__TOKEN`
- `DUCKDNS__`: `DUCKDNS__DOMAIN`, `DUCKDNS__TOKEN`
- `SYSTEM__`: `SYSTEM__DATA_DIR` 또는 `DATA_DIR`(운영 산출물 분리 경로, 기본 `<루트>/data`)

## 운영 데이터(`data/`, gitignore)

- `logs/`: `web-server.log`/`.pid`/`.err.log`, `cal-sync.log`/`.pid`/`.err.log`, `session_log.jsonl`
- `state/`: `chat.db`, `bot_settings.json`, `schedules.json`, `web_jobs.json`, `web_pending_turns.json`, `burn_todo.json`, `burn_state.json`, `agent_configs.json`, `agent_instructions/`
- `jobs/`: 분리 실행 `agy` stream-json `<id>.jsonl`
- `attached_files/`: 웹 첨부 파일
