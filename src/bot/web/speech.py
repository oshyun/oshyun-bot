"""web_speech — 웹/음성 비서 TTS 발화 정제 및 edge-tts 음성 합성 모듈."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import sys
from typing import Sequence
from aiohttp import web
import edge_tts

from bot.core.bot_logger import logger
from bot.web.runtime_state import _is_test_double

AVAILABLE_TTS_VOICES: tuple[dict[str, str], ...] = (
    {"id": "ko-KR-SunHiNeural", "label": "선희 (여성 · 자연스러운 한국어)"},
    {"id": "ko-KR-InJoonNeural", "label": "인준 (남성 · 차분한 한국어)"},
    {"id": "ko-KR-HyunsuMultilingualNeural", "label": "현수 (남성 · 다국어)"},
)
VALID_TTS_VOICE_IDS: frozenset[str] = frozenset(
    voice_item["id"] for voice_item in AVAILABLE_TTS_VOICES
)
DEFAULT_TTS_VOICE = "ko-KR-SunHiNeural"
VALID_TTS_MODES = frozenset({"voice_only", "always", "off"})
DEFAULT_TTS_MODE = "off"

_current_tts_voice = os.getenv("WEB_TTS_VOICE", DEFAULT_TTS_VOICE)
if _current_tts_voice not in VALID_TTS_VOICE_IDS:
    _current_tts_voice = DEFAULT_TTS_VOICE

_current_tts_mode = os.getenv("WEB_TTS_MODE", DEFAULT_TTS_MODE)
if _current_tts_mode not in VALID_TTS_MODES:
    _current_tts_mode = DEFAULT_TTS_MODE

VOICE_MODE_PROMPT_SUFFIX = (
    "\n\n[음성 대화 모드 지침: 사용자가 실시간 음성으로 대화 중이다. "
    "볼트 조회·수정은 평소처럼 정확히 수행하되, 답변은 귀로 듣기 편하도록 핵심 위주로 "
    "자연스러운 구어체 2~4문장 이내로 간결하게 말하라. 표나 긴 코드 블록은 피하라.]"
)


def _get_mod_val(attr_name: str, fallback: any) -> any:
    """심볼 값을 소유 모듈(자기 자신) 우선으로 조회한다.

    런타임 갱신(web_server 가 web_speech 전역에 쓰는 TTS 보이스/모드)은
    자기 모듈 값이 항상 최신이므로 기본은 자기 모듈 전역을 읽는다. 다만
    테스트가 bot.web.server 사본에 mock 을 놓는 경우(기존 patch 관례)를
    존중해 server 사본이 테스트 더블이면 그것을 우선한다 — _get_mod_attr 의
    소유 모듈 우선 + 더블 단락회로 정책과 동일한 방향.
    """
    mod = sys.modules.get("bot.web.server")
    server_val = getattr(mod, attr_name, None) if mod is not None else None
    if server_val is not None and _is_test_double(server_val):
        return server_val
    own_val = vars(sys.modules[__name__]).get(attr_name)
    if own_val is not None:
        return own_val
    return fallback


def _summarize_a2ui_for_speech(raw_json: str) -> str:
    """A2UI JSON 블록에서 TTS로 읽을 핵심 요약 텍스트를 추출한다."""
    try:
        parsed = json.loads(raw_json.strip())
    except Exception:
        return " 화면의 요약 카드를 참고해 주세요. "
    nodes = parsed if isinstance(parsed, list) else (
        parsed.get("components") if isinstance(parsed, dict) and isinstance(parsed.get("components"), list) else [parsed]
    )
    parts: list[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        c = str(node.get("c") or node.get("type") or "").lower().strip()
        d = node.get("d") if isinstance(node.get("d"), dict) else node
        if c in ("callout", "banner"):
            msg = d.get("m") or d.get("message") or d.get("text") or ""
            if msg:
                parts.append(str(msg))
        elif c in ("steps", "steplist", "checklist", "metrics", "metricgrid", "kv", "keyvalue"):
            title = d.get("title") or ""
            if title:
                parts.append(str(title))
            items = d.get("items") or []
            for item in items[:5]:
                if isinstance(item, dict):
                    k = item.get("k") or item.get("title") or item.get("name") or item.get("label") or ""
                    v = item.get("v") or item.get("value") or item.get("desc") or ""
                    if k and v:
                        parts.append(f"{k}: {v}")
                    elif k:
                        parts.append(str(k))
        elif c in ("accordion", "details"):
            title = d.get("title") or ""
            if title:
                parts.append(str(title))
    return (" " + ". ".join(parts) + ". ") if parts else " 화면의 요약 카드를 참고해 주세요. "


def clean_text_for_speech(markdown_text: str) -> str:
    """마크다운·위키링크·URL·코드펜스를 제거해 TTS가 자연스럽게 읽을 수 있는 평문으로 변환한다."""
    if not markdown_text:
        return ""

    cleaned = markdown_text
    cleaned = re.sub(
        r"```a2ui\s*\n([\s\S]*?)```",
        lambda m: _summarize_a2ui_for_speech(m.group(1)),
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"```[\s\S]*?```",
        " 코드 블록은 화면을 참고해 주세요. ",
        cleaned,
    )
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    # 마크다운 링크 파싱 (라벨 및 URL 내부 괄호 균형 보존)
    cleaned_chars: list[str] = []
    i = 0
    while i < len(cleaned):
        if cleaned[i] == "[":
            label_start = i + 1
            bracket_depth = 1
            label_end = -1
            for j in range(label_start, len(cleaned)):
                if cleaned[j] == "\\":
                    continue
                if cleaned[j] == "[":
                    bracket_depth += 1
                elif cleaned[j] == "]":
                    bracket_depth -= 1
                    if bracket_depth == 0:
                        label_end = j
                        break
            if label_end != -1 and label_end + 1 < len(cleaned) and cleaned[label_end + 1] == "(":
                url_start = label_end + 2
                paren_depth = 1
                url_end = -1
                for k in range(url_start, len(cleaned)):
                    if cleaned[k] == "\\":
                        continue
                    if cleaned[k] == "(":
                        paren_depth += 1
                    elif cleaned[k] == ")":
                        paren_depth -= 1
                        if paren_depth == 0:
                            url_end = k
                            break
                if url_end != -1:
                    label = cleaned[label_start:label_end]
                    label = re.sub(r"^link:\s*", "", label, flags=re.I)
                    cleaned_chars.append(label)
                    i = url_end + 1
                    continue
        cleaned_chars.append(cleaned[i])
        i += 1
    cleaned = "".join(cleaned_chars)
    cleaned = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", cleaned)
    cleaned = re.sub(r"\[\[([^\]]+)\]\]", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = re.sub(r"(?m)^#{1,6}\s*", "", cleaned)
    cleaned = re.sub(r"[*_~>|]", " ", cleaned)
    cleaned = re.sub(
        r"[✅🔴⚠️📌⏳🔄🆕💬🎙️🌐📊📅🔒⛔❓•]",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def deduplicate_speech_text(text: str) -> str:
    """STT에서 흔히 발생하는 연속 단어/구문 반복 버그를 제거한다.
    예: '오늘 날씨 오늘 날씨 어때' -> '오늘 날씨 어때'
        '안녕 안녕 안녕하세요' -> '안녕하세요'
        '테스트 테스트' -> '테스트'
    """
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    words = cleaned.split(" ")

    for length in range(4, 0, -1):
        if len(words) < length * 2:
            continue
        new_words: list[str] = []
        i = 0
        while i < len(words):
            if i + length * 2 <= len(words):
                p1 = " ".join(words[i : i + length]).lower()
                p2 = " ".join(words[i + length : i + length * 2]).lower()
                if p1 == p2:
                    new_words.extend(words[i : i + length])
                    i += length * 2
                    while (
                        i + length <= len(words)
                        and " ".join(words[i : i + length]).lower() == p1
                    ):
                        i += length
                    continue
            new_words.append(words[i])
            i += 1
        words = new_words

    return " ".join(words).strip()


@dataclass(frozen=True)
class DomainTermRule:
    """음성 인식(STT) 도메인 고유명사·오인식 용어 보정 규칙."""

    wrong: str
    correct: str
    domain: str
    context_any: tuple[str, ...] = ()
    exclude_any: tuple[str, ...] = ()


_SKINCARE_CONTEXT: tuple[str, ...] = (
    "스킨",
    "케어",
    "피부",
    "세럼",
    "크림",
    "앰플",
    "로션",
    "에센스",
    "선크림",
    "바르",
    "바른",
    "발라",
    "발랐",
    "도포",
    "루틴",
    "레티놀",
    "트레티노인",
    "보습",
    "장벽",
    "각질",
    "주름",
    "농도",
    "자극",
    "비타민",
)
_SKINCARE_RETINA_EXCLUDES: tuple[str, ...] = (
    "디스플레이",
    "맥북",
    "아이폰",
    "아이패드",
    "애플",
    "해상도",
    "화면",
    "모니터",
    "픽셀",
    "망막",
    "안과",
)
_DEV_CONTEXT: tuple[str, ...] = (
    "리포",
    "저장소",
    "코드",
    "개발",
    "서버",
    "워크트리",
    "브랜치",
    "머지",
    "커밋",
    "테스트",
    "배포",
    "푸시",
    "깃",
)

DOMAIN_TERM_CORRECTIONS: tuple[DomainTermRule, ...] = (
    # 스킨케어
    DomainTermRule(
        "레티나",
        "레티날",
        "skincare",
        context_any=_SKINCARE_CONTEXT,
        exclude_any=_SKINCARE_RETINA_EXCLUDES,
    ),
    DomainTermRule("나이아신 아마이드", "나이아신아마이드", "skincare"),
    DomainTermRule("나야신아마이드", "나이아신아마이드", "skincare"),
    DomainTermRule("히알루론 산", "히알루론산", "skincare"),
    DomainTermRule("히아루론산", "히알루론산", "skincare"),
    DomainTermRule("히알루론즈", "히알루론산", "skincare"),
    DomainTermRule("세라마이드즈", "세라마이드", "skincare"),
    DomainTermRule("트레티노잉", "트레티노인", "skincare"),
    DomainTermRule("벤조일 퍼옥사이드", "벤조일퍼옥사이드", "skincare"),
    DomainTermRule("살리실 산", "살리실산", "skincare"),
    DomainTermRule("글리콜 산", "글리콜산", "skincare"),
    # 건강·영양·의약
    DomainTermRule("항히스타민즈", "항히스타민제", "health"),
    DomainTermRule("항히스타민 제", "항히스타민제", "health"),
    DomainTermRule("오메가 쓰리", "오메가3", "health"),
    DomainTermRule("마그네슘 글리시 네이트", "마그네슘 글리시네이트", "health"),
    DomainTermRule("멜라토닌즈", "멜라토닌", "health"),
    DomainTermRule("이부프로팬", "이부프로펜", "health"),
    DomainTermRule("아세트아미노팬", "아세트아미노펜", "health"),
    DomainTermRule("프로바이오틱스즈", "프로바이오틱스", "health"),
    DomainTermRule("테아닌즈", "테아닌", "health"),
    DomainTermRule("콜레칼시페놀", "콜레칼시페롤", "health"),
    DomainTermRule("이노시톨즈", "이노시톨", "health"),
    # 봇·개발
    DomainTermRule("옵시디언트", "옵시디언", "dev"),
    DomainTermRule("옵시디안", "옵시디언", "dev"),
    DomainTermRule("에이투유아이", "A2UI", "dev"),
    DomainTermRule("에이 투 유아이", "A2UI", "dev"),
    DomainTermRule("웹소켓트", "웹소켓", "dev"),
    DomainTermRule("워크트 리", "워크트리", "dev"),
    DomainTermRule("에이지와이", "agy", "dev"),
    DomainTermRule("파스트API", "FastAPI", "dev"),
    DomainTermRule("오션 봇", "oshyun-bot", "dev", context_any=_DEV_CONTEXT),
    DomainTermRule("오션봇", "oshyun-bot", "dev", context_any=_DEV_CONTEXT),
)

_KO_PARTICLE_TAIL = (
    r"(?:은|는|이|가|을|를|의|에|에서|에게|로|으로|도|만|과|와|랑|이랑|"
    r"이나|나|부터|까지|처럼|보다|마다|조차|마저|밖에|뿐|인지|인데|인가|"
    r"이고|이며|이야|야|요|죠|네|다|지|들|용|류|계|제|형|법|화|시|중|후|전)"
)


def _compile_domain_rule(rule: DomainTermRule) -> tuple[re.Pattern[str], DomainTermRule]:
    pattern = re.compile(
        rf"(?<![가-힣A-Za-z0-9_])"
        rf"{re.escape(rule.wrong)}"
        rf"(?=$|[^가-힣A-Za-z0-9_]|{_KO_PARTICLE_TAIL}(?![가-힣A-Za-z0-9_]))",
        flags=re.IGNORECASE,
    )
    return pattern, rule


_COMPILED_DOMAIN_TERM_RULES: tuple[tuple[re.Pattern[str], DomainTermRule], ...] = tuple(
    _compile_domain_rule(rule)
    for rule in sorted(DOMAIN_TERM_CORRECTIONS, key=lambda r: len(r.wrong), reverse=True)
)


def correct_speech_domain_terms(
    text: str,
    rules: Sequence[DomainTermRule] | None = None,
) -> str:
    """STT 텍스트의 도메인 고유명사·자주 오인식되는 용어를 안전하게 보정한다.

    한국어 단어 경계·조사 꼬리 조건을 적용하며, 중의적 용어는 context_any/exclude_any
    맥락 조건을 만족할 때만 치환해 일반 일상 단어가 잘못 바뀌지 않도록 보호한다.
    """
    if not text:
        return ""
    compiled_rules = (
        _COMPILED_DOMAIN_TERM_RULES
        if rules is None
        else tuple(
            _compile_domain_rule(rule)
            for rule in sorted(rules, key=lambda r: len(r.wrong), reverse=True)
        )
    )
    corrected = str(text)
    lowered_src = corrected.lower()
    for pattern, rule in compiled_rules:
        if rule.exclude_any and any(kw.lower() in lowered_src for kw in rule.exclude_any):
            continue
        if rule.context_any and not any(kw.lower() in lowered_src for kw in rule.context_any):
            continue
        updated, count = pattern.subn(rule.correct, corrected)
        if count:
            corrected = updated
            lowered_src = corrected.lower()
    return corrected


_VOICE_CANCEL_SEND_TRIGGER_RE = re.compile(
    r"(?:^|[\s,.;:!?]+)"
    r"(?:전송\s*취소(?:해\s*줘요?|해\s*주세요|합니다|할게(?:요)?|해|요)?)"
    r"[.!?~。…\s]*$"
)

# 이미 종결 문장부호가 있으면 건드리지 않는다(마침표 `.`만 의문문 판별 시 `?`로 치환 검토).
_KEEP_TRAILING_PUNCT_RE = re.compile(r"[?!~…]+$|\.{2,}$")

# 명령·요청·평서 종결어미는 의문문 보정에서 최우선 제외한다.
_NON_QUESTION_ENDING_RE = re.compile(
    r"(?:"
    r"해\s*줘요?|해\s*주세요|주세요|줘요?|줘|해라|하세요|하십시오|"
    r"알려\s*줘요?|보여\s*줘요?|저장해\s*줘요?|정리해\s*줘요?|찾아\s*줘요?|"
    r"만들어\s*줘요?|고쳐\s*줘요?|수정해\s*줘요?|삭제해\s*줘요?|추가해\s*줘요?|"
    r"등록해\s*줘요?|확인해\s*줘요?|조회해\s*줘요?|실행해\s*줘요?|보내\s*줘요?|"
    r"하지\s*마|말아\s*줘요?|그만해|멈춰|하자|합시다|"
    r"할게요?|할께요?|갈게요?|볼게요?|먹을게요?|"
    r"습니다|읍니다|ㅂ니다|입니다|했다|었다|았다|였다|된다|한다|이다|"
    r"같아요?|같다|모르겠어요?|고마워요?|감사해요?|미안해요?|죄송해요?|"
    r"알았어요?|알겠어요?|이해했어요?|반영했어요?|완료했어요?|끝났어요?|됐어요?"
    r")$"
)

# 명백한 의문문 종결어미 (문장 자체만으로 질문 의도가 뚜렷한 경우).
_STRONG_QUESTION_ENDING_RE = re.compile(
    r"(?:"
    r"(?:나요|은가요|는가요|인가요|신가요|"
    r"습니까|입니까|옵니까|됩니까|있습니까|없습니까|합니까|십니까|"
    r"인가|건가|런가|던가|은가|는가|인지|은지|는지|거니|거냐|냐|냐고)|"
    r"(?:었니|았니|였니|겠니|하니|되니|맞니|있니|없니|좋니|같니|크니|작니|"
    r"보니|오니|가니|주니|먹니|자니|나니|라니|다니|더니|이니|잖니)|"
    r"(?:뭐야|뭐예요|뭔가요|뭔데|뭐지|뭐죠|무엇인가요|언제야|어디야|누구야|왜야|얼마야|"
    r"진짜야|정말이야|사실이야|몇\s*(?:시|개|번|명|일|월|년|원|살)(?:야|이야)?|"
    r"어때|어때요|어떠니|어떠냐|어떡해|어떡해요)"
    r")$"
)

_RIEUL_BATCHIM_QUESTION_TAIL_RE = re.compile(r"([가-힣])(?:까요?|래요?)$")


def _ends_with_rieul_question(body: str) -> bool:
    """받침 ㄹ 뒤의 ~까/~까요/~래/~래요(예: 올까, 어떨까요, 갈래) 의문 어미를 판별한다."""
    match = _RIEUL_BATCHIM_QUESTION_TAIL_RE.search(body)
    if not match:
        return False
    code = ord(match.group(1))
    return 0xAC00 <= code <= 0xD7A3 and (code - 0xAC00) % 28 == 8

# 구어체 반말/존댓말에서 질문으로 자주 쓰이는 약한 종결어미(1인칭 평서형 가드 적용).
_SOFT_QUESTION_ENDING_RE = re.compile(
    r"(?:"
    r"맞아|맞아요|있어|있어요|없어|없어요|돼|돼요|안\s*돼|안\s*돼요|"
    r"가능해|가능해요|괜찮을까|괜찮을까요|괜찮나요"
    r")$"
)

# 허가형 질문(~도 돼 / ~도 될까)은 1인칭 주어 가드보다 우선한다.
_PERMISSION_QUESTION_RE = re.compile(r"(?:아|어|여|해|도)\s*도\s*(?:돼|돼요|될까|될까요|되나|되나요|괜찮아|괜찮아요)$")

# 의문사/질문 부사가 포함된 경우 허용할 추가 구어체 종결어미.
_WH_WORD_RE = re.compile(
    r"(?<![가-힣])(?:누구|언제|어디|어떻게|어떡|왜|무슨|뭐|무엇|얼마|몇|어떤|어느|혹시|설마)"
)
_WH_CONTEXT_ENDING_RE = re.compile(r"(?:야|이야|거야|예요|이에요|가요|나요|지|죠|어|아|해|나|와|가|돼|돼요|있어|없어|맞아)$")

_FIRST_PERSON_SUBJECT_RE = re.compile(r"^(?:나|나는|난|내가|저|저는|전|제가)\s+")


def ensure_speech_question_mark(text: str) -> str:
    """STT 텍스트가 한국어 의문문 어미/말투로 끝나면 문장 끝에 물음표(?)를 보정한다.

    명령·요청·평서 종결어미와 1인칭 평서문 오탐을 차단하며, 이미 ?, !, ~, …로
    끝나는 문장은 그대로 유지한다. 마침표(.)로 끝나는 명백한 의문문은 ?로 교체한다.
    """
    raw = str(text or "").strip()
    if not raw or _KEEP_TRAILING_PUNCT_RE.search(raw):
        return raw

    has_trailing_period = raw.endswith(".")
    body = raw.rstrip(".").strip()
    if not body:
        return raw

    if _NON_QUESTION_ENDING_RE.search(body):
        return raw

    is_question = (
        bool(_STRONG_QUESTION_ENDING_RE.search(body))
        or _ends_with_rieul_question(body)
        or bool(_PERMISSION_QUESTION_RE.search(body))
        or bool(_WH_WORD_RE.search(body) and _WH_CONTEXT_ENDING_RE.search(body))
        or bool(_SOFT_QUESTION_ENDING_RE.search(body) and not _FIRST_PERSON_SUBJECT_RE.search(body))
    )

    if not is_question:
        return raw
    return f"{body}?" if has_trailing_period else f"{raw}?"


_VOICE_SEND_TRIGGER_RE = re.compile(
    r"(?:^|[\s,.;:!?]+)"
    r"(?:전송해\s*줘요?|전송해\s*주세요|전송합니다|전송할게(?:요)?|전송해|전송요|전송)"
    r"[.!?~。…\s]*$"
)


def strip_voice_send_trigger(text: str) -> tuple[str, bool]:
    """음성 입력 끝부분의 전송 트리거 키워드('전송', '전송해줘' 등)를 제거한다.

    '전송 취소'/'전송취소'가 끝에 있으면 오발송 방지를 위해 빈 본문과 triggered=False를 반환한다.

    Returns:
        (트리거가 제거된 본문 문자열, 트리거 감지 여부)
    """
    raw = str(text or "").strip()
    if not raw:
        return "", False
    if _VOICE_CANCEL_SEND_TRIGGER_RE.search(raw):
        return "", False
    match = _VOICE_SEND_TRIGGER_RE.search(raw)
    if not match:
        return raw, False
    body = re.sub(r"[\s,.;:!?]+$", "", raw[: match.start()]).strip()
    return body, True


async def synthesize_edge_tts_mp3(
    speech_text: str,
    voice_id: str = DEFAULT_TTS_VOICE,
    speech_rate: str = "+0%",
) -> bytes:
    """edge-tts를 사용해 한국어 신경망 음성 MP3 바이트를 생성한다."""
    selected_voice = voice_id if voice_id in VALID_TTS_VOICE_IDS else DEFAULT_TTS_VOICE
    communicator = edge_tts.Communicate(
        speech_text,
        voice=selected_voice,
        rate=speech_rate,
    )
    audio_chunks: list[bytes] = []
    async for stream_chunk in communicator.stream():
        if stream_chunk.get("type") == "audio" and stream_chunk.get("data"):
            audio_chunks.append(stream_chunk["data"])
    return b"".join(audio_chunks)


async def handle_tts(request: web.Request) -> web.Response:
    """GET/POST /api/tts — 텍스트를 자연스러운 신경망 한국어 음성(MP3)으로 변환해 반환한다."""
    curr_voice = _get_mod_val("_current_tts_voice", DEFAULT_TTS_VOICE)
    if request.method == "POST":
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "유효하지 않은 JSON 요청입니다."}, status=400)
        raw_text = str(payload.get("text") or "").strip()
        voice_id = str(payload.get("voice") or curr_voice).strip()
        speech_rate = str(payload.get("rate") or "+0%").strip()
    else:
        raw_text = str(request.query.get("text") or "").strip()
        voice_id = str(request.query.get("voice") or curr_voice).strip()
        speech_rate = str(request.query.get("rate") or "+0%").strip()

    clean_fn = _get_mod_val("clean_text_for_speech", clean_text_for_speech)
    speech_text = clean_fn(raw_text)
    if not speech_text:
        return web.json_response({"error": "읽을 텍스트가 비어 있습니다."}, status=400)

    if len(speech_text) > 1500:
        speech_text = speech_text[:1500] + " 이하 내용은 화면을 참고해 주세요."

    synth_fn = _get_mod_val("synthesize_edge_tts_mp3", synthesize_edge_tts_mp3)
    try:
        mp3_bytes = await synth_fn(
            speech_text,
            voice_id=voice_id,
            speech_rate=speech_rate,
        )
    except Exception as exc:
        logger.warning("[voice-web] edge-tts 합성 실패: %s", exc)
        return web.json_response({"error": f"TTS 합성 실패: {exc}"}, status=502)

    return web.Response(
        body=mp3_bytes,
        content_type="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )
