"""web_stream_watch — stream-json 파싱·실시간 tail·백그라운드 job 감시 모듈.

stream-json 한 줄에서 Thinking/도구 실행 이벤트를 추출하고
(_format_tool_step_info, extract_stream_events_from_line),
출력 파일과 AGY transcript 를 tail 하며 실시간 브로드캐스트·DB 증분 커밋을 수행하고
(_run_stream_tail_loop), 기동 시 살아있는 백그라운드 job 을 재부착 감시해
완료 시 결과를 배달한다(_watch_and_finish_web_job).
파서를 tail 루프가 소비하므로 같은 모듈로 묶는다.
web_runtime_state 의 mutable 전역을 참조만 하고 절대 재바인딩하지 않는다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
import re
import time
from typing import Any

import bot.core.chat_db as chat_db
from bot.engine.agent_engine import detached_pid_alive, get_effort, get_engine, get_model, kill_job, schedule_agy_quota_refresh_debounced, update_last_activity, watch_agent
from bot.core.bot_logger import logger
from bot.core.paths import get_agy_transcript_path
import bot.master.master_tasks as master_tasks
from bot.engine.stream_parser import _EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, extract_agy_transcript_final_response
from bot.web.jobs import _is_task_rec_aborted, compute_remaining_timeout as _compute_remaining_timeout, is_user_cancelled_reply_text, remove_job_files as _remove_job_files
from bot.web.speech import clean_text_for_speech

from bot.web.agent_reporting import _finalize_orchestrator_completion, finalize_cancelled_watch_turn, record_orchestrator_memory_if_needed
from bot.web.runtime_state import _get_mod_attr, _is_orchestrator_room_id, _room_live_feeds, _room_live_snapshots, _room_session_ids, _sync_global_session_if_needed, broadcast_ws_json, clear_room_live_runtime, consume_job_cancel_reason, filter_dev_steps, format_simple_loading_feed, is_dev_task_room, poke_master_supervisor, resolve_progress_feed, is_shutting_down



def _format_tool_step_info(tool_name: str, tool_input: dict) -> dict[str, str]:
    """도구 이름과 입력 파라미터를 원래 영어 도구명 기반의 요약 타이틀 및 상세 문자열로 변환한다.

    반환: {"title": 요약 타이틀, "detail": 상세 문자열}
    """
    summary_title = tool_name
    detail_lines: list[str] = []
    file_path = str(
        tool_input.get("file_path")
        or tool_input.get("path")
        or tool_input.get("Path")
        or tool_input.get("AbsolutePath")
        or tool_input.get("TargetFile")
        or ""
    ).strip()
    base_name = os.path.basename(file_path.rstrip("/")) if file_path else tool_name

    if tool_name in ("Read", "read_file", "view_file"):
        summary_title = f"{tool_name}: {base_name}"
        if file_path:
            detail_lines.append(f"경로: {file_path}")
        if "start_line" in tool_input or "StartLine" in tool_input:
            start_l = tool_input.get("start_line") or tool_input.get("StartLine")
            end_l = tool_input.get("end_line") or tool_input.get("EndLine")
            detail_lines.append(f"범위: {start_l}~{end_l}행")
    elif tool_name in ("Bash", "run_command"):
        cmd = str(
            tool_input.get("command")
            or tool_input.get("CommandLine")
            or tool_input.get("cmd")
            or ""
        ).strip()
        grep_match = re.search(r'grep\s+(?:-[a-zA-Z]+\s+)*["\']([^"\']+)["\']', cmd)
        sctl_match = re.search(r'session-ctl\s+(list|read|send|spawn)(?:\s+(.*))?', cmd)
        if sctl_match:
            sub_cmd = sctl_match.group(1)
            sub_rest = (sctl_match.group(2) or "").strip()
            if sub_cmd == "list":
                summary_title = "session-ctl list: all"
            elif sub_cmd == "read":
                arg_m = re.match(r'^["\']?([^"\'\s]+)["\']?', sub_rest)
                target_label = arg_m.group(1) if arg_m else sub_rest[:30]
                summary_title = f"session-ctl read: {target_label}"
            elif sub_cmd == "send":
                arg_m = re.match(r'^["\']([^"\']+)["\']|^(\S+)', sub_rest)
                target_label = (arg_m.group(1) or arg_m.group(2)) if arg_m else sub_rest[:24]
                summary_title = f"session-ctl send: {target_label}"
            elif sub_cmd == "spawn":
                arg_m = re.match(r'^["\']([^"\']+)["\']|^(\S+)', sub_rest)
                target_label = (arg_m.group(1) or arg_m.group(2)) if arg_m else sub_rest[:24]
                summary_title = f"session-ctl spawn: {target_label}"
        elif grep_match:
            summary_title = f'{tool_name}: "{grep_match.group(1)[:40]}"'
        else:
            summary_title = f"{tool_name}: {cmd[:60]}" if cmd else tool_name
        if cmd:
            detail_lines.append(f"$ {cmd}")
    elif tool_name in ("Edit", "edit_file", "replace_file_content", "multi_replace_file_content"):
        summary_title = f"{tool_name}: {base_name}"
        if file_path:
            detail_lines.append(f"파일: {file_path}")
    elif tool_name in ("Write", "write_file", "write_to_file", "create_file"):
        summary_title = f"{tool_name}: {base_name}"
        if file_path:
            detail_lines.append(f"파일: {file_path}")
    elif tool_name in ("GrepSearch", "grep_search"):
        pattern = (
            tool_input.get("query")
            or tool_input.get("Query")
            or tool_input.get("pattern")
            or tool_input.get("Pattern")
            or ""
        )
        summary_title = f'{tool_name}: "{pattern}"' if pattern else tool_name
        if pattern:
            detail_lines.append(f"검색어: {pattern}")
    elif tool_name in ("find_by_name", "Glob"):
        pattern = tool_input.get("Pattern") or tool_input.get("pattern") or ""
        summary_title = f"{tool_name}: {pattern}" if pattern else tool_name
        if pattern:
            detail_lines.append(f"패턴: {pattern}")
    elif tool_name in ("list_dir",):
        dir_path = (
            tool_input.get("DirectoryPath")
            or tool_input.get("path")
            or tool_input.get("Path")
            or ""
        )
        base_dir = os.path.basename(str(dir_path).rstrip("/")) if dir_path else "."
        summary_title = f"{tool_name}: {base_dir}"
        if dir_path:
            detail_lines.append(f"경로: {dir_path}")
    elif tool_name in ("search_web", "WebSearch"):
        query = tool_input.get("query") or tool_input.get("Query") or ""
        summary_title = f'{tool_name}: "{query}"' if query else tool_name
        if query:
            detail_lines.append(f"검색어: {query}")
    else:
        summary_title = f"{tool_name}: {base_name}" if (base_name and base_name != tool_name) else tool_name
        for k, v in tool_input.items():
            detail_lines.append(f"{k}: {v}")

    detail_str = (
        "\n".join(detail_lines)
        if detail_lines
        else (json.dumps(tool_input, ensure_ascii=False, indent=2) if tool_input else "")
    )
    return {"title": summary_title, "detail": detail_str}

def extract_stream_events_from_line(raw_line: str) -> list[dict]:
    """stream-json 단일 라인에서 실시간 Thinking 및 Tool 상세 실행 내역을 구조화해 추출한다."""
    try:
        ev = json.loads(raw_line)
    except json.JSONDecodeError:
        return []

    extracted: list[dict] = []

    # 1. assistant 블록 (thinking, tool_use)
    if ev.get("type") == "assistant":
        for block in ev.get("message", {}).get("content", []):
            block_type = block.get("type")
            if block_type == "thinking":
                thinking_text = (block.get("thinking") or "").strip()
                if thinking_text:
                    extracted.append({
                        "kind": "thinking",
                        "title": "thinking",
                        "detail": thinking_text,
                    })
            elif block_type == "tool_use":
                tool_name = block.get("name", "tool")
                tool_input = block.get("input") or {}
                step_info = _format_tool_step_info(tool_name, tool_input)
                extracted.append({
                    "kind": "tool_call",
                    "tool": tool_name,
                    "title": step_info["title"],
                    "detail": step_info["detail"],
                    "status": "running",
                })

    # 2. user/tool_result 블록 (도구 실행 결과 및 볼트 내용)
    elif ev.get("type") == "user":
        for item in ev.get("message", {}).get("content", []):
            if item.get("type") == "tool_result":
                res_content = str(item.get("content") or "").strip()
                if res_content:
                    line_count = len(res_content.splitlines())
                    preview = (
                        res_content[:500] + ("…" if len(res_content) > 500 else "")
                    )
                    extracted.append({
                        "kind": "tool_result",
                        "title": f"tool_result ({line_count} lines)",
                        "detail": preview,
                    })

    # 3. AGY step_update
    elif ev.get("event") == "step_update":
        su = ev.get("step_update", {})
        step_type = su.get("step_type")
        state = su.get("state")
        if step_type == "tool" and state == "ACTIVE":
            tool_name = su.get("tool_name") or "tool"
            params = (su.get("tool_info") or {}).get("parameters") or {}
            step_info = _format_tool_step_info(tool_name, params)
            step_item = {
                "kind": "tool_call",
                "tool": tool_name,
                "title": step_info["title"],
                "detail": step_info["detail"],
                "status": "running",
            }
            if su.get("step_index") is not None:
                step_item["stepIndex"] = su.get("step_index")
            extracted.append(step_item)
        elif step_type == "thought":
            thought_text = su.get("text") or su.get("thought") or ""
            if thought_text.strip():
                extracted.append({
                    "kind": "thinking",
                    "title": "thinking",
                    "detail": thought_text.strip(),
                })

    return extracted

def _read_new_complete_lines(
    file_path: str | None,
    offset: int,
    read_buffer: bytes,
) -> tuple[list[str], int, bytes, bool]:
    """파일의 offset 이후 신규 바이트를 읽어 개행 단위로 완결된 줄 목록만 반환한다.

    쓰기 도중 잘린 마지막 줄·멀티바이트 UTF-8 경계는 read_buffer 에 보존하고,
    파일이 잘리거나 재생성(size < offset)된 경우 오프셋과 버퍼를 초기화한다.
    """
    if not file_path or not os.path.exists(file_path):
        return [], offset, read_buffer, False
    try:
        with open(file_path, "rb") as stream_file:
            file_size = os.fstat(stream_file.fileno()).st_size
            if file_size < offset:
                offset = 0
                read_buffer = b""
            stream_file.seek(offset)
            new_bytes = stream_file.read()
            offset += len(new_bytes)
    except OSError as read_err:
        logger.debug("[stream_watch] 스트림 파일 읽기 경고 (%s): %s", file_path, read_err)
        return [], offset, read_buffer, False

    if not new_bytes:
        return [], offset, read_buffer, False

    read_buffer += new_bytes
    parts = read_buffer.split(b"\n")
    read_buffer = parts.pop()
    lines: list[str] = []
    for raw_part in parts:
        text_line = raw_part.decode("utf-8", "replace").strip()
        if text_line:
            lines.append(text_line)
    return lines, offset, read_buffer, True


def _prescan_agy_transcript(conv_id: str | None, seen_step_indices: set[int]) -> int:
    """AGY transcript.jsonl 의 기존 완결 줄 step_index 를 기록하고 완결 바이트 오프셋을 반환한다."""
    t_path = get_agy_transcript_path(conv_id)
    if not t_path or not os.path.exists(t_path):
        return 0
    complete_offset = 0
    try:
        with open(t_path, "rb") as pre_tf:
            for raw_line in pre_tf:
                if not raw_line.endswith(b"\n"):
                    break
                complete_offset += len(raw_line)
                try:
                    p_obj = json.loads(raw_line.decode("utf-8", "replace"))
                    if isinstance(p_obj, dict) and "step_index" in p_obj:
                        seen_step_indices.add(p_obj["step_index"])
                except (json.JSONDecodeError, ValueError, TypeError):
                    continue
        return complete_offset
    except OSError as scan_err:
        logger.debug("[stream_watch] AGY transcript 선행 스캔 경고 (%s): %s", t_path, scan_err)
        return 0


async def stop_stream_tail(
    stop_ev: asyncio.Event | None,
    t_task: asyncio.Task[Any] | None,
) -> None:
    """실행 중인 스트림 tail 루프 태스크를 안전하게 중단·정리한다."""
    if stop_ev is not None:
        stop_ev.set()
    if t_task is not None:
        t_task.cancel()
        try:
            await t_task
        except asyncio.CancelledError:
            pass
        except Exception as stop_err:
            logger.debug("[stream_watch] 스트림 tail 종료 정리 경고: %s", stop_err)


@dataclass
class _TailContext:
    """단일 스트림 tail 루프가 이벤트 적용·DB 증분 커밋·하트비트 간에 공유하는 컨텍스트."""

    dev_task: bool
    room_key: str
    room_id: str | None
    job_id: str
    asst_msg_id: int | None
    start_timestamp: float
    collected_steps: list[dict]
    live_snapshot: dict[str, Any]
    current_broadcast: Any
    current_chat_db: Any
    active_task_id: str | None = None
    seen_step_indices: set[int] = field(default_factory=set)
    reset_stream_on_next: bool = False
    last_step_count: int = 0
    last_stream_len: int = 0
    last_db_commit_ts: float = 0.0
    last_progress_heartbeat_ts: float = 0.0

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if self.active_task_id and "taskId" not in payload:
            payload["taskId"] = self.active_task_id
        await self.current_broadcast(payload)


def _touch_live_activity(ctx: _TailContext) -> None:
    """실제 진행 이벤트(스트리밍·도구 호출/결과·thinking·트랜스크립트 변화) 시각을 스냅샷에 기록한다."""
    ctx.live_snapshot["lastActivityTime"] = time.time()


async def _apply_extracted_stream_events(ctx: _TailContext, text_line: str) -> None:
    """stream-json 단일 줄에서 추출된 tool_call/thinking/tool_result 이벤트를 상태와 WS에 반영한다."""
    for step_item in extract_stream_events_from_line(text_line):
        kind = step_item.get("kind")
        if kind == "tool_call":
            _touch_live_activity(ctx)
            step_item["elapsedSeconds"] = int(time.time() - ctx.start_timestamp)
            ctx.collected_steps.append(step_item)
            if ctx.dev_task:
                feed_txt = step_item.get("title") or "도구 실행 중…"
                _room_live_feeds[ctx.room_key] = feed_txt
                ctx.live_snapshot["feed"] = feed_txt
                await ctx.broadcast({
                    "type": "agent_step",
                    "jobId": ctx.job_id,
                    "roomId": ctx.room_id,
                    "step": step_item,
                    "elapsedSeconds": step_item["elapsedSeconds"],
                })
        elif kind == "thinking":
            if not ctx.dev_task:
                continue
            detail_txt = step_item.get("detail") or ""
            if ctx.collected_steps and ctx.collected_steps[-1].get("kind") == "thinking":
                if ctx.collected_steps[-1].get("detail") == detail_txt:
                    continue
                _touch_live_activity(ctx)
                ctx.collected_steps[-1]["detail"] = detail_txt
                await ctx.broadcast({
                    "type": "agent_step_update",
                    "jobId": ctx.job_id,
                    "roomId": ctx.room_id,
                    "stepIndex": len(ctx.collected_steps) - 1,
                    "step": ctx.collected_steps[-1],
                })
                continue
            _touch_live_activity(ctx)
            step_item["elapsedSeconds"] = int(time.time() - ctx.start_timestamp)
            step_item["status"] = "done"
            ctx.collected_steps.append(step_item)
            feed_txt = step_item.get("title") or "thinking"
            _room_live_feeds[ctx.room_key] = feed_txt
            ctx.live_snapshot["feed"] = feed_txt
            await ctx.broadcast({
                "type": "agent_step",
                "jobId": ctx.job_id,
                "roomId": ctx.room_id,
                "step": step_item,
                "elapsedSeconds": step_item["elapsedSeconds"],
            })
        elif kind == "tool_result" and ctx.collected_steps:
            _touch_live_activity(ctx)
            last_idx = len(ctx.collected_steps) - 1
            last_step = ctx.collected_steps[last_idx]
            last_step["status"] = "done"
            res_detail = step_item.get("detail") or ""
            if res_detail:
                last_step["detail"] = (
                    (last_step.get("detail") or "") + f"\n결과: {res_detail[:300]}"
                ).strip()
            if ctx.dev_task:
                await ctx.broadcast({
                    "type": "agent_step_update",
                    "jobId": ctx.job_id,
                    "roomId": ctx.room_id,
                    "stepIndex": last_idx,
                    "step": last_step,
                })


async def _apply_step_update_event(ctx: _TailContext, ev_obj: dict[str, Any]) -> bool:
    """AGY step_update(도구 종료·응답 델타) 이벤트를 적용하고 delta 브로드캐스트 여부를 반환한다."""
    if ev_obj.get("event") != "step_update":
        return False

    su = ev_obj.get("step_update") or {}
    st = su.get("step_type")
    state = su.get("state")
    if st in ("tool", "thought") and (ctx.live_snapshot.get("streamText") or "").strip():
        ctx.reset_stream_on_next = True

    if st == "tool" and state in ("DONE", "ERROR") and ctx.collected_steps:
        _touch_live_activity(ctx)
        s_idx = su.get("step_index")
        target_i = len(ctx.collected_steps) - 1
        if s_idx is not None:
            for idx_c in range(len(ctx.collected_steps) - 1, -1, -1):
                if ctx.collected_steps[idx_c].get("stepIndex") == s_idx:
                    target_i = idx_c
                    break
        target_step = ctx.collected_steps[target_i]
        target_step["status"] = "error" if state == "ERROR" else "done"
        dur = su.get("duration_seconds")
        if dur is not None:
            try:
                dur_f = float(dur)
                target_step["durationSeconds"] = round(dur_f, 2)
                target_step["elapsedSeconds"] = f"{dur_f:.2f}" if dur_f < 1 else f"{dur_f:.1f}"
            except (ValueError, TypeError):
                pass
        t_info = su.get("tool_info") or {}
        out_str = str(t_info.get("output") or "").strip()
        if out_str:
            line_c = len(out_str.splitlines())
            p_view = out_str[:500] + ("…" if len(out_str) > 500 else "")
            target_step["detail"] = (
                (target_step.get("detail") or "") + f"\n결과 ({line_c}줄): {p_view}"
            ).strip()
        if ctx.dev_task:
            await ctx.broadcast({
                "type": "agent_step_update",
                "jobId": ctx.job_id,
                "roomId": ctx.room_id,
                "stepIndex": target_i,
                "step": target_step,
            })
        return False

    if st == "agent_response" and state in ("ACTIVE", "DONE"):
        delta = su.get("text_delta") or ""
        if delta:
            _touch_live_activity(ctx)
            _room_live_feeds[ctx.room_key] = "답변 작성 중…"
            ctx.live_snapshot["feed"] = "답변 작성 중…"
            if ctx.reset_stream_on_next:
                if delta.strip():
                    ctx.live_snapshot["streamText"] = delta
                    ctx.reset_stream_on_next = False
                    await ctx.broadcast({
                        "type": "stream_chunk",
                        "jobId": ctx.job_id,
                        "roomId": ctx.room_id,
                        "text": delta,
                        "isCumulative": True,
                    })
            else:
                ctx.live_snapshot["streamText"] = (ctx.live_snapshot.get("streamText") or "") + delta
                await ctx.broadcast({
                    "type": "stream_delta",
                    "jobId": ctx.job_id,
                    "roomId": ctx.room_id,
                    "delta": delta,
                })
            return True
    return False


async def _process_transcript_line(ctx: _TailContext, t_line: str) -> None:
    """AGY transcript.jsonl 단일 완결 줄에서 PLANNER_RESPONSE/thinking 이벤트를 반영한다."""
    try:
        t_obj = json.loads(t_line)
    except (json.JSONDecodeError, ValueError):
        return
    if not isinstance(t_obj, dict):
        return

    s_idx = t_obj.get("step_index")
    if s_idx is not None and s_idx in ctx.seen_step_indices:
        return
    if s_idx is not None:
        ctx.seen_step_indices.add(s_idx)

    # 새 사용자 입력(USER_INPUT) 감지 시 이전 턴 스트림 텍스트 즉시 초기화
    if t_obj.get("type") == "USER_INPUT":
        _touch_live_activity(ctx)
        ctx.live_snapshot["streamText"] = ""

    if t_obj.get("source") == "MODEL" and t_obj.get("type") == "PLANNER_RESPONSE":
        c_txt = t_obj.get("content") or ""
        if isinstance(c_txt, str) and c_txt.strip() and "<SYSTEM_MESSAGE>" not in c_txt:
            _touch_live_activity(ctx)
            prev_stream = (ctx.live_snapshot.get("streamText") or "").strip()
            ctx.live_snapshot["streamText"] = c_txt
            _room_live_feeds[ctx.room_key] = "답변 작성 중…"
            # out_file의 text_delta 스트리밍이 전혀 없었던 경우(비동기 지연 등)에만 transcript 최종 텍스트로 보완 브로드캐스트
            if not prev_stream:
                await ctx.broadcast({
                    "type": "stream_chunk",
                    "jobId": ctx.job_id,
                    "roomId": ctx.room_id,
                    "text": c_txt,
                    "isCumulative": True,
                })

    if ctx.dev_task and t_obj.get("source") == "MODEL":
        thinking_str = str(t_obj.get("thinking") or "")
        if thinking_str.strip():
            _touch_live_activity(ctx)
            t_step = {
                "kind": "thinking",
                "title": "thinking",
                "detail": thinking_str.strip(),
                "status": "done",
                "elapsedSeconds": int(time.time() - ctx.start_timestamp),
            }
            ctx.collected_steps.append(t_step)
            _room_live_feeds[ctx.room_key] = "thinking"
            ctx.live_snapshot["feed"] = "thinking"
            await ctx.broadcast({
                "type": "agent_step",
                "jobId": ctx.job_id,
                "roomId": ctx.room_id,
                "step": t_step,
                "elapsedSeconds": t_step["elapsedSeconds"],
            })


def _flush_incremental_db_commit(ctx: _TailContext) -> None:
    """누적 스텝 변화 또는 1초 이상 스트림 변동 시 DB 메시지에 증분 커밋한다."""
    now_ts = time.time()
    cur_step_cnt = len(ctx.collected_steps)
    cur_txt_len = len(ctx.live_snapshot.get("streamText") or "")
    if (cur_step_cnt == ctx.last_step_count) and not (cur_txt_len != ctx.last_stream_len and now_ts - ctx.last_db_commit_ts >= 1.0):
        return
    if ctx.asst_msg_id and ctx.current_chat_db:
        try:
            ctx.current_chat_db.update_message(
                ctx.asst_msg_id,
                text=ctx.live_snapshot.get("streamText") or "",
                steps=filter_dev_steps(ctx.collected_steps, is_dev_task=ctx.dev_task),
                update_preview=False,
            )
        except Exception as db_err:
            logger.debug("[stream_watch] 증분 DB 커밋 경고 (msg_id=%s): %s", ctx.asst_msg_id, db_err)
    ctx.last_step_count = cur_step_cnt
    ctx.last_stream_len = cur_txt_len
    ctx.last_db_commit_ts = now_ts


async def _maybe_broadcast_waiting_heartbeat(ctx: _TailContext) -> None:
    """답변 생성 전 대기 구간에서 매초 경과 피드를 브로드캐스트하여 체감 지연을 해소한다."""
    now_ts = time.time()
    if now_ts - ctx.last_progress_heartbeat_ts < 1.0:
        return
    ctx.last_progress_heartbeat_ts = now_ts
    if (ctx.live_snapshot.get("streamText") or "").strip():
        return
    elapsed = int(now_ts - ctx.start_timestamp)
    if elapsed < 1:
        return
    feed_txt = f"생각하는 중… ({elapsed}s)" if ctx.dev_task else format_simple_loading_feed(None, is_streaming=False)
    _room_live_feeds[ctx.room_key] = feed_txt
    ctx.live_snapshot["feed"] = feed_txt
    try:
        await ctx.broadcast({
            "type": "progress",
            "jobId": ctx.job_id,
            "roomId": ctx.room_id,
            "feed": feed_txt,
            "text": feed_txt,
            "elapsedSeconds": elapsed,
            "stepCount": len(ctx.collected_steps) if ctx.dev_task else 0,
        })
    except Exception as hb_err:
        logger.debug("[stream_watch] 대기 하트비트 브로드캐스트 경고 (room=%s): %s", ctx.room_key, hb_err)


async def _run_stream_tail_loop(
    *,
    out_file_path: str,
    tail_stop_event: asyncio.Event,
    room_key: str,
    room_id: str | None,
    job_id: str,
    asst_msg_id: int | None,
    start_timestamp: float,
    collected_steps: list[dict],
    live_snapshot: dict[str, Any],
    agy_conv_id: str | None,
    current_broadcast: Any,
    current_chat_db: Any,
    initial_offset: int = 0,
    is_dev_task: bool | None = None,
) -> None:
    """out_file_path 및 AGY transcript.jsonl 을 tail 하며 실시간 이벤트 브로드캐스트 및 DB 증분 커밋을 수행한다."""
    now_init = time.time()
    ctx = _TailContext(
        dev_task=is_dev_task if is_dev_task is not None else is_dev_task_room(room_id or room_key),
        room_key=room_key,
        room_id=room_id,
        job_id=job_id,
        asst_msg_id=asst_msg_id,
        start_timestamp=start_timestamp,
        collected_steps=collected_steps,
        live_snapshot=live_snapshot,
        current_broadcast=current_broadcast,
        current_chat_db=current_chat_db,
        active_task_id=live_snapshot.get("taskId") or None,
        last_step_count=len(collected_steps),
        last_stream_len=len(live_snapshot.get("streamText") or ""),
        last_db_commit_ts=now_init,
        last_progress_heartbeat_ts=now_init,
    )
    agy_transcript_offset = _prescan_agy_transcript(agy_conv_id, ctx.seen_step_indices) if agy_conv_id else 0
    transcript_read_buffer = b""
    offset = max(0, int(initial_offset))
    read_buffer = b""
    last_activity_ts = now_init

    while not tail_stop_event.is_set():
        had_data = False
        new_out_lines, offset, read_buffer, had_out_bytes = _read_new_complete_lines(
            out_file_path, offset, read_buffer
        )
        if had_out_bytes:
            had_data = True
            last_activity_ts = time.time()
            for text_line in new_out_lines:
                try:
                    await _apply_extracted_stream_events(ctx, text_line)
                    try:
                        ev_obj = json.loads(text_line)
                    except json.JSONDecodeError:
                        ev_obj = None
                    if isinstance(ev_obj, dict):
                        c_id = ev_obj.get("conversation_id") or (ev_obj.get("step_update") or {}).get("conversation_id")
                        if c_id and not agy_conv_id:
                            agy_conv_id = c_id
                            agy_transcript_offset = _prescan_agy_transcript(agy_conv_id, ctx.seen_step_indices)
                            transcript_read_buffer = b""
                        if await _apply_step_update_event(ctx, ev_obj):
                            had_data = True
                            last_activity_ts = time.time()
                except asyncio.CancelledError:
                    raise
                except Exception as line_err:
                    logger.debug("[stream_watch] out_file 단일 라인 처리 경고 (job=%s): %s", job_id, line_err)
            _flush_incremental_db_commit(ctx)

        if agy_conv_id:
            t_path = get_agy_transcript_path(agy_conv_id)
            new_t_lines, agy_transcript_offset, transcript_read_buffer, had_t_bytes = _read_new_complete_lines(
                t_path, agy_transcript_offset, transcript_read_buffer
            )
            if had_t_bytes:
                had_data = True
                last_activity_ts = time.time()
                for t_line in new_t_lines:
                    try:
                        await _process_transcript_line(ctx, t_line)
                    except asyncio.CancelledError:
                        raise
                    except Exception as t_err:
                        logger.debug("[stream_watch] transcript 단일 라인 처리 경고 (job=%s): %s", job_id, t_err)

        await _maybe_broadcast_waiting_heartbeat(ctx)

        # 활성 스트리밍 중이거나 최근 0.5초 이내에 데이터가 유입되었으면 초고속(20ms), 유휴 시 80ms
        poll_delay = 0.02 if (had_data or (time.time() - last_activity_ts < 0.5)) else 0.08
        await asyncio.sleep(poll_delay)


def _resolve_reattached_reply_text(
    agent_output: dict[str, Any],
    live_snapshot: dict[str, Any],
    resolved_session_id: str | None,
    steps: list[dict],
) -> str:
    """재부착 감시 종료 결과에서 스트림·transcript 폴백을 거쳐 최종 응답 텍스트를 결정한다."""
    reply_text = str(agent_output.get("result") or "").strip()
    if not reply_text or reply_text in (
        _EMPTY_OUTPUT_TEXT,
        _NO_RESULT_TEXT,
        "(결과 없음)",
        "(빈 출력)",
        "⚠️ 작업이 중단되었습니다.",
        "(작업이 완료되었습니다)",
    ):
        curr_stream = (live_snapshot.get("streamText") or "").strip()
        if curr_stream:
            reply_text = curr_stream
        elif resolved_session_id:
            t_resp = extract_agy_transcript_final_response(resolved_session_id)
            if t_resp:
                reply_text = t_resp

    if not reply_text or reply_text in (_EMPTY_OUTPUT_TEXT, _NO_RESULT_TEXT, "(결과 없음)", "(빈 출력)"):
        return "(작업이 완료되었습니다)" if steps else "⚠️ 작업이 중단되었습니다."
    if agent_output.get("interrupted") and not extract_agy_transcript_final_response(resolved_session_id):
        return f"{reply_text}\n\n⚠️ 작업이 중단되었습니다."
    return reply_text


def _persist_reattached_message(
    *,
    current_chat_db: Any,
    msg_id: int | None,
    room_id: str,
    reply_text: str,
    filtered_steps: list[dict],
    job_model: str | None,
    job_effort: str | None,
    cost: Any,
    resolved_session_id: str | None,
    group_id: str | None,
    completed_at: float,
    reattach_channel: str,
    update_room_metadata_fn: Any,
) -> None:
    """재부착 완료 메시지를 DB와 방 메타데이터에 영속화한다."""
    if not msg_id:
        return
    try:
        current_chat_db.update_message(
            msg_id,
            text=reply_text,
            steps=filtered_steps,
            model=job_model,
            effort=job_effort,
            cost=cost,
            session_id=resolved_session_id,
            group_id=group_id,
            created_at=completed_at,
            update_preview=True,
        )
        update_room_metadata_fn(
            room_id,
            preview=reply_text[:60],
            delta_msgs=1,
            session_id=resolved_session_id,
            channel=reattach_channel,
        )
    except Exception as db_err:
        logger.warning("[web_jobs] 재부착 DB 갱신 경고 (msg_id=%s): %s", msg_id, db_err)


def _build_reattach_result_payload(
    *,
    job_id: str,
    msg_id: int | None,
    rec: dict[str, Any],
    room_id: str,
    reply_text: str,
    filtered_steps: list[dict],
    resolved_session_id: str | None,
    job_model: str | None,
    job_effort: str | None,
    agent_output: dict[str, Any],
    started_at: float,
    completed_at: float,
    reattach_channel: str,
    reattach_turn_type: str,
    reattach_notify_level: str,
    reattach_silent: bool,
    reattach_delegated: list[dict],
) -> dict[str, Any]:
    """재부착 완료 시 웹소켓 클라이언트에 전달할 result 페이로드를 구성한다."""
    payload: dict[str, Any] = {
        "type": "result",
        "jobId": job_id,
        "msgId": msg_id,
        "userMsgId": rec.get("user_msg_id"),
        "clientMsgId": rec.get("client_msg_id"),
        "roomId": room_id,
        "text": reply_text,
        "result": reply_text,
        "speechText": clean_text_for_speech(reply_text),
        "steps": filtered_steps,
        "sessionId": resolved_session_id,
        "groupId": rec.get("group_id"),
        "model": job_model,
        "effort": job_effort,
        "engine": get_engine(),
        "cost": agent_output.get("cost"),
        "elapsedSeconds": int(time.time() - started_at),
        "createdAt": completed_at,
        "voiceMode": bool(rec.get("voice_mode", False)),
        "channel": reattach_channel,
        "interrupted": bool(agent_output.get("interrupted")),
        "turnType": reattach_turn_type,
        "notifyLevel": reattach_notify_level,
        "silentNotification": reattach_silent,
    }
    if reattach_delegated:
        payload["delegatedRooms"] = reattach_delegated
    return payload


async def _watch_and_finish_web_job(
    job_id: str,
    rec: dict,
    steps: list[dict],
    initial_offset: int = 0,
) -> None:
    """기동 시 아직 살아있는 백그라운드 에이전트 작업을 계속 감시하고 완료 시 결과를 배달한다."""
    room_id = rec.get("room_id") or "__default__"
    msg_id = rec.get("msg_id")
    out_file = rec.get("out_file")
    err_file = rec.get("err_file")
    pid = rec.get("pid")
    started_at = rec.get("started_at") or time.time()
    session_id = rec.get("session_id")
    session_namespace = rec.get("session_namespace", "")
    task_id = rec.get("task_id")
    task_rec = master_tasks.get_task(task_id) if task_id else None
    if task_rec and _is_task_rec_aborted(task_rec):
        logger.info("[web_jobs] 기동 시 복구 대상 작업이 이미 취소/중단됨 — 재실행 차단: %s (task=%s)", job_id, task_id)
        if pid and detached_pid_alive(pid):
            kill_job_fn = _get_mod_attr("kill_job", kill_job)
            kill_job_fn(pid)
        _remove_web_job(job_id)
        _remove_job_files(out_file, err_file)
        return
    is_orchestrator = _is_orchestrator_room_id(room_id)
    is_dev_task = is_dev_task_room(room_id)

    current_watch_agent = _get_mod_attr("watch_agent", watch_agent)
    current_chat_db = _get_mod_attr("chat_db", chat_db)
    current_broadcast = _get_mod_attr("broadcast_ws_json", broadcast_ws_json)
    from bot.web.rooms import _load_hidden_rooms, _update_room_metadata

    live_snapshot = _room_live_snapshots.get(room_id) or {"streamText": ""}
    tail_stop_event = asyncio.Event()
    tail_task = asyncio.create_task(
        _run_stream_tail_loop(
            out_file_path=out_file or "",
            tail_stop_event=tail_stop_event,
            room_key=room_id,
            room_id=room_id,
            job_id=job_id,
            asst_msg_id=msg_id,
            start_timestamp=started_at,
            collected_steps=steps,
            live_snapshot=live_snapshot,
            agy_conv_id=session_id,
            current_broadcast=current_broadcast,
            current_chat_db=current_chat_db,
            initial_offset=initial_offset,
            is_dev_task=is_dev_task,
        )
    )

    async def _on_progress_callback(feed_text: str) -> None:
        now_ts = time.time()
        elapsed_seconds = int(now_ts - started_at)
        clean_feed = resolve_progress_feed(
            feed_text,
            steps,
            is_dev_task=is_dev_task,
            default_feed="실행 중 (재부착됨)…",
        )
        visible_step_count = len(steps) if is_dev_task else 0
        _room_live_feeds[room_id] = clean_feed
        if room_id in _room_live_snapshots:
            _room_live_snapshots[room_id]["feed"] = clean_feed
            _room_live_snapshots[room_id]["lastActivityTime"] = now_ts
        try:
            await current_broadcast({
                "type": "progress",
                "jobId": job_id,
                "roomId": room_id,
                "feed": clean_feed,
                "text": clean_feed,
                "elapsedSeconds": elapsed_seconds,
                "stepCount": visible_step_count,
            })
        except Exception as bcast_err:
            logger.debug("[web_jobs] 재부착 진행상황 브로드캐스트 경고 (job=%s): %s", job_id, bcast_err)
        if task_id:
            try:
                master_tasks.update_task(
                    task_id,
                    feed=clean_feed[:200],
                    stepCount=visible_step_count,
                    lastActivityAt=now_ts,
                )
            except Exception as task_err:
                logger.debug("[web_jobs] 재부착 태스크 원장 갱신 경고 (task=%s): %s", task_id, task_err)
        poke_master_supervisor()

    should_cleanup_job = True
    try:
        agent_output = await current_watch_agent(
            out_file,
            pid=pid,
            start_ts=started_at,
            timeout=_compute_remaining_timeout(started_at, int(os.getenv("AGENT_TIMEOUT", "0") or 0)),
            on_progress=_on_progress_callback,
            err_file=err_file,
            session_id=session_id,
        )
        resolved_session_id = agent_output.get("session_id") or session_id
        if resolved_session_id:
            _sync_global_session_if_needed(room_id, session_id, resolved_session_id, session_namespace)
            _room_session_ids[room_id] = resolved_session_id

        reply_text = _resolve_reattached_reply_text(agent_output, live_snapshot, resolved_session_id, steps)
        hidden = _load_hidden_rooms()
        is_room_deleted = (
            not is_orchestrator
            and (room_id in hidden or (resolved_session_id and resolved_session_id in hidden))
        )
        reattach_channel = rec.get("channel", "web")
        job_model = agent_output.get("model") or rec.get("model") or get_model()
        job_effort = rec.get("effort") or get_effort()
        completed_at = time.time()
        filtered_steps = filter_dev_steps(steps, is_dev_task=is_dev_task)
        if not is_room_deleted:
            _persist_reattached_message(
                current_chat_db=current_chat_db,
                msg_id=msg_id,
                room_id=room_id,
                reply_text=reply_text,
                filtered_steps=filtered_steps,
                job_model=job_model,
                job_effort=job_effort,
                cost=agent_output.get("cost"),
                resolved_session_id=resolved_session_id,
                group_id=rec.get("group_id"),
                completed_at=completed_at,
                reattach_channel=reattach_channel,
                update_room_metadata_fn=_update_room_metadata,
            )

        is_user_cancelled_reply = is_user_cancelled_reply_text(reply_text)
        is_success = bool(
            reply_text
            and not agent_output.get("interrupted")
            and not is_user_cancelled_reply
            and reply_text not in ("⚠️ 작업이 중단되었습니다.", "⚠️ 서버 재시작으로 답변이 중단되었습니다.")
        )
        final_status = "cancelled" if is_user_cancelled_reply else ("done" if is_success else "failed")

        # 완료 보고·status 브로드캐스트 전에 런타임 스냅샷/PID/감시 태스크를 먼저 정리해
        # build_active_runs_payload()가 완료된 방을 실행 중으로 잘못 포함하지 않도록 보장한다.
        clear_room_live_runtime(room_id, job_id=job_id, pid=pid)
        if current_chat_db and hasattr(current_chat_db, "update_room_status"):
            try:
                final_watch_st = "completed" if is_success else "failed"
                current_chat_db.update_room_status(room_id, final_watch_st, active_job_id=None, run_updated_at=completed_at)
            except Exception as st_err:
                logger.debug("[web_jobs] 재부착 방 상태 DB 갱신 경고 (room=%s): %s", room_id, st_err)
        _remove_web_job(job_id)
        _remove_job_files(out_file, err_file)
        should_cleanup_job = False

        await _finalize_orchestrator_completion(
            room_id=room_id,
            task_id=task_id,
            channel=reattach_channel,
            is_orchestrator=is_orchestrator,
            is_success=is_success,
            result_text=reply_text,
            status=final_status,
            resolved_session_id=resolved_session_id,
            elapsed_seconds=int(time.time() - started_at),
            error_text=None if is_success else (reply_text or "작업 중단됨"),
            model=job_model,
            effort=job_effort,
            user_text=rec.get("user_text") or "",
            asst_msg_id=msg_id,
        )
        from bot.web.orchestrator import classify_turn_notification, extract_delegated_subagents
        reattach_turn_type, reattach_notify_level, reattach_silent, reattach_delegated = classify_turn_notification(
            reattach_channel,
            steps,
            reply_text or "",
            chat_db_module=current_chat_db,
            extract_fn=extract_delegated_subagents,
        )

        if is_orchestrator:
            record_orchestrator_memory_if_needed(
                room_id=room_id,
                user_text=rec.get("user_text") or "",
                reply_text=reply_text,
                channel=reattach_channel,
                task_id=task_id,
                resolved_session_id=resolved_session_id,
                delegated_rooms=reattach_delegated,
            )

        poke_master_supervisor()

        reattach_payload = _build_reattach_result_payload(
            job_id=job_id,
            msg_id=msg_id,
            rec=rec,
            room_id=room_id,
            reply_text=reply_text,
            filtered_steps=filtered_steps,
            resolved_session_id=resolved_session_id,
            job_model=job_model,
            job_effort=job_effort,
            agent_output=agent_output,
            started_at=started_at,
            completed_at=completed_at,
            reattach_channel=reattach_channel,
            reattach_turn_type=reattach_turn_type,
            reattach_notify_level=reattach_notify_level,
            reattach_silent=reattach_silent,
            reattach_delegated=reattach_delegated,
        )
        try:
            await current_broadcast(reattach_payload)
            build_status_fn = _get_mod_attr("build_status_payload", None)
            if build_status_fn:
                await current_broadcast(build_status_fn())
        except Exception as bcast_err:
            logger.debug("[web_jobs] 재부착 완료 브로드캐스트 경고 (job=%s): %s", job_id, bcast_err)
        try:
            schedule_agy_quota_refresh_debounced()
        except Exception as quota_err:
            logger.debug("[web_jobs] 재부착 쿼터 갱신 예약 경고 (job=%s): %s", job_id, quota_err)

        try:
            from bot.web.idle_compact import record_room_activity
            record_room_activity(room_id, ts=completed_at)
        except Exception as act_err:
            logger.debug("[web_jobs] 유휴 컴팩트 활동 기록 경고 (room=%s): %s", room_id, act_err)
        if resolved_session_id:
            try:
                current_update_last_activity = _get_mod_attr("update_last_activity", update_last_activity)
                current_update_last_activity(ns=session_namespace)
            except Exception as sess_err:
                logger.debug("[web_jobs] 세션 활동시각 갱신 경고 (ns=%s): %s", session_namespace, sess_err)

        logger.info("[web_jobs] 백그라운드 재부착 완료: %s (room=%s, msg_id=%s, task=%s)", job_id, room_id, msg_id, task_id)
    except asyncio.CancelledError:
        cancel_reason = consume_job_cancel_reason(job_id, room_key=room_id)
        is_steer_interrupt = (cancel_reason == "steer") and not is_shutting_down()
        is_user_cancel = (cancel_reason == "user_cancel") and not is_shutting_down()
        if is_steer_interrupt or is_user_cancel:
            await finalize_cancelled_watch_turn(
                room_id=room_id,
                room_key=room_id,
                job_id=job_id,
                msg_id=msg_id,
                user_msg_id=rec.get("user_msg_id"),
                task_id=task_id,
                channel=rec.get("channel", "web"),
                is_orchestrator=is_orchestrator,
                is_steer_interrupt=is_steer_interrupt,
                stream_text=live_snapshot.get("streamText") or "",
                steps=filter_dev_steps(steps, is_dev_task=is_dev_task),
                model=rec.get("model") or get_model(),
                effort=rec.get("effort") or get_effort(),
                on_complete=None,
                current_broadcast=current_broadcast,
                current_chat_db=current_chat_db,
                remove_job_fn=_remove_web_job,
                temp_paths=(out_file, err_file),
            )
            should_cleanup_job = False
        elif cancel_reason == "zombie_reaped":
            should_cleanup_job = False
            logger.info("[web_jobs] 좀비 리퍼 회수로 재부착 감시 종료: %s (room=%s, pid=%s)", job_id, room_id, pid)
        else:
            # 서버 종료/재시작으로 인한 취소 — 다음 기동 시 다시 재부착할 수 있도록 job/출력 파일 보존
            should_cleanup_job = False
            logger.info("[web_jobs] 서버 종료 감지 — 재부착 작업 보존(detach): %s (room=%s, pid=%s)", job_id, room_id, pid)
            if task_id:
                try:
                    master_tasks.update_task(task_id, feed="서버 재시작 중 (백그라운드 유지)…")
                except Exception as task_err:
                    logger.debug("[web_jobs] 재시작 detach 태스크 갱신 경고 (task=%s): %s", task_id, task_err)
        raise
    except Exception as exc:
        logger.error("[web_jobs] 백그라운드 재부착 중 에러 (%s): %s", job_id, exc)
    finally:
        await stop_stream_tail(tail_stop_event, tail_task)
        clear_room_live_runtime(room_id, job_id=job_id, pid=pid)
        if should_cleanup_job:
            _remove_web_job(job_id)
            _remove_job_files(out_file, err_file)

def _remove_web_job(job_id: str) -> None:
    """web_job 레코드 제거는 영속화 모듈(web_job_recovery)로 위임한다(순환 import 회피 지연 임포트)."""
    from bot.web.job_recovery import _remove_web_job as _remove

    _remove(job_id)


