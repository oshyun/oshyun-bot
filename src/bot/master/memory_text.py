"""memory_text — 4계층 메모리 상수, 텍스트 정제·요약·포맷팅 및 내부 시스템 잡음 판별."""

from __future__ import annotations

import json
import re
import time
from typing import Any

CURRENT_VERSION = 6
AUTO_SUMMARY_MAX_CHARS = 180
AUTO_SUMMARY_TITLE_CHARS = 44
AUTO_SUMMARY_KINDS: frozenset[str] = frozenset({"dispatch", "notify", "task_event", "turn", "child_followup"})

MEMORY_CATEGORIES: tuple[str, ...] = (
    "fact",
    "preference",
    "rule",
    "decision",
    "qa",
    "interest",
    "task",
)
CATEGORY_LABELS: dict[str, str] = {
    "fact": "사실",
    "preference": "선호",
    "rule": "규칙",
    "decision": "결정",
    "qa": "Q&A",
    "interest": "관심사",
    "task": "작업",
}

TIERS: tuple[str, ...] = ("hot", "warm", "cold", "freeze")
NEXT_TIER: dict[str, str | None] = {
    "hot": "warm",
    "warm": "cold",
    "cold": "freeze",
    "freeze": None,
}
PREV_TIER: dict[str, str | None] = {
    "hot": None,
    "warm": "hot",
    "cold": "warm",
    "freeze": "cold",
}
TIER_LABELS: dict[str, str] = {
    "hot": "HOT · 활성",
    "warm": "WARM · 최근",
    "cold": "COLD · 압축",
    "freeze": "FREEZE · 동결",
}

AGENT_LABELS: dict[str, str] = {
    "master": "마스터 에이전트",
    "general": "일반 대화 에이전트",
    "second_brain": "세컨브레인 에이전트",
    "bot_dev": "봇개발 에이전트",
}
AGENT_DOMAIN_TAGS: dict[str, str] = {
    "master": "[마스터]",
    "general": "[일반대화]",
    "second_brain": "[세컨브레인]",
    "bot_dev": "[봇개발]",
}
_AGENT_ALIASES: dict[str, str] = {
    "": "master",
    "master": "master",
    "__core__": "master",
    "core": "master",
    "general": "general",
    "__expert_general__": "general",
    "expert_general": "general",
    "second_brain": "second_brain",
    "__expert_vault__": "second_brain",
    "expert_vault": "second_brain",
    "vault": "second_brain",
    "bot_dev": "bot_dev",
    "__expert_coding__": "bot_dev",
    "expert_coding": "bot_dev",
    "coding": "bot_dev",
}


def _to_custom_scope(raw_slug: str) -> str | None:
    slug = re.sub(r"[^a-z0-9_\-]", "", str(raw_slug or "")).strip("_-")
    return f"custom_{slug}" if slug else None


def normalize_agent_id(agent_id: str | None = None) -> str:
    """에이전트 식별자(또는 룸 ID)를 정규 메모리 스코프('master', 'second_brain', 'bot_dev', 또는 'custom_<slug>')로 변환한다."""
    raw = str(agent_id or "").strip().lower()
    if raw in _AGENT_ALIASES:
        return _AGENT_ALIASES[raw]
    for prefix, suffix in (("__custom_", "__"), ("expert_custom_", ""), ("custom_", "")):
        if raw.startswith(prefix) and (not suffix or raw.endswith(suffix)):
            inner = raw[len(prefix) : len(raw) - len(suffix) if suffix else None]
            scope = _to_custom_scope(inner)
            if scope:
                return scope
    try:
        import bot.core.agent_configs as agent_configs
        cfg = agent_configs.get_agent_config(raw)
        if cfg and cfg.get("memoryScope"):
            scope = str(cfg["memoryScope"]).strip().lower()
            if scope.startswith("expert_custom_"):
                return _to_custom_scope(scope[14:]) or scope
            return scope
    except Exception:
        pass
    raise ValueError(f"지원하지 않는 에이전트 메모리 식별자입니다: {agent_id}")


# ── 텍스트 정제 및 요약 추출 정규식 ───────────────────────────────────────
_RE_A2UI_FENCE = re.compile(r"```a2ui\s*([\s\S]*?)```", re.IGNORECASE)
_RE_FENCED_CODE = re.compile(r"```[\s\S]*?```")
_RE_BROKEN_A2UI_FRAGMENT = re.compile(
    r'"(?:tags|c|d|style|checkable|payload|lbl|badge|p|t)"\s*:\s*(?:\[[^\]]*\]|"[^"]*"|true|false|\d+)[,\s·]*'
)
_RE_TRUNCATED_TOPIC_FRAGMENT = re.compile(r"^(?:매일|매주|매월)\s+(?:오|아|저|점|새)?$")
_RE_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_RE_MD_LINK = re.compile(r"\[(?:link:)?([^\]]+)\]\([^)]+\)")
_RE_WIKI_ALIAS = re.compile(r"\[\[([^\]|]+)\|([^\]]+)\]\]")
_RE_WIKI_LINK = re.compile(r"\[\[([^\]]+)\]\]")
_RE_HTML_TAG = re.compile(r"<[^>]+>")
_RE_URL = re.compile(r"https?://\S+")
_RE_LONG_ABS_PATH = re.compile(r"(?:/Users|/tmp|/var)/[^\s,)\]'\"`]+/([^\s,)\]'\"`/]+)")
_RE_MD_HEADING = re.compile(r"(?:^|\s)#{1,6}(?=\s)")
_RE_MD_RULE = re.compile(r"(?:^|\s)[-=─━]{3,}(?=\s|$)")
_RE_MD_QUOTE = re.compile(r"(?m)^[ \t]*>[ \t]*")
_RE_MD_BOLD = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~")
_RE_MD_ITALIC_STAR = re.compile(r"(?<!\S)\*([^*\n]+)\*(?!\S)")
_RE_EMOJI_DECOR = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF]+")
_RE_REPEATED_NON_DIGIT = re.compile(r"([^\d\s])\1{11,}")
_RE_DEDUP_STRIP = re.compile(r"[\s·.,:;!?]+")

_RE_TASK_ID = re.compile(r"\b(mt-[0-9a-f]{6,12}|task_[0-9a-zA-Z_]+)\b")
_RE_ROOM_ID = re.compile(r"\b(room-\d+-[0-9a-f]+)\b")

_RE_DISPATCH_HEADER = re.compile(
    r"^\[(?:디스패치|위임|진행중):([^\|\]]+?)(?:\|[^|\]]+)*\]\s*(.+?)\s*\(([^)]+)\)\s*(?:—|-|:)\s*(.*)$",
    re.DOTALL,
)
_RE_DISPATCH_TAG_PREFIX = re.compile(r"^\[(?:(?:디스패치|위임):([^\]]+)|진행중(?:\|([^\]]*))?)\]\s*")
_RE_NOTIFY_HEADER = re.compile(
    r"^\[(?:(성공|실패)\s*보고\s*[·|]\s*([^\]|]+)(?:\|([^\]|]+))?|(완료|실패|보고:[^\|\]]+)(?:\|([^\]|]+))*)\]\s*(.*)$",
    re.DOTALL,
)
_RE_TASK_EVENT_HEADER = re.compile(
    r"^\[([A-Z_]+):([^\|\]\s]+)(?:\|([^\]]+))?\]\s*(.*)$",
    re.DOTALL,
)

_DISPATCH_CUT_MARKERS = (
    "[세부 지시]",
    "[요청 작업]",
    "[세부 수정",
    "[원본 데이터 파일 경로]",
    "[첨부 이미지 경로]",
    "[첨부 파일 경로]",
    "[참고:",
    "■ 조치 지침",
    "※ 마스터 지침",
)

_RE_UI_CHROME_START = re.compile(
    r"(?:네이버페이\s*수입\s*지출\s*뒤로가기|현재\s*\d+월\s*날짜\s*선택하기|날짜\s*선택하기\s*이전\s*달\s*보기|결제수단\s*선택\s*전체\s*카드)"
)

_RE_DELEGATION_REPLY = re.compile(
    r"(?:하위\s*에이전트\(([^)]+)\)\s*에게\s*(.+?)\s*(?:작업을\s*)?(?:비동기로\s*)?(?:위임|전달|재지시)했습니다\.?|"
    r"(.+?)\s*작업을\s*하위\s*에이전트(?:\(([^)]+)\))?에게\s*(?:비동기로\s*)?(?:위임|전달|재지시)했습니다\.?)"
)
_RE_NATURAL_DELEGATION_REPLY = re.compile(
    r"(?:"
    r"(.+?)\s*(?:하위\s*작업|세션\s*작업)(?:을|를)?\s*(?:기존\s*.+?\s*작업방(?:에|에서)\s*)?(?:이어서\s*)?(?:시작함|시작했(?:습니다|다)?|위임함|위임했(?:습니다|다)?|요청함|요청했(?:습니다|다)?)(?:\s*[^.\n]*?(?:연결됨|연결된다))?\.?"
    r"|(.+?)\s*작업방(?:에|에서)\s*(.+?)\s*(?:을|를)?\s*(?:지시함|지시했(?:습니다|다)?|요청함|요청했(?:습니다|다)?|위임함|위임했(?:습니다|다)?|시작함|시작했(?:습니다|다)?)\.?"
    r")"
)
_RE_TRIVIAL_CHAT_USER = re.compile(
    r"^(?:안녕|안녕하세요|하이|ㅎㅇ|ㅇㅇ|응|네|넵|예|고마워|고맙습니다|감사합니다|감사|확인|좋아|좋아요|알겠어|알겠습니다|오키|ok|수고|수고했어|수고하세요)[.!?\s~]*$",
    re.IGNORECASE,
)
_TRIVIAL_ACK_REPLIES: frozenset[str] = frozenset({
    "완료", "확인", "네", "넵", "예", "알겠습니다", "오키", "ok", "완료했습니다", "확인했습니다",
})
_RE_AGENT_PROGRESS_MENTION = re.compile(
    r"(?:[가-힣A-Za-z0-9_]+\s+)?(?:에이전트|전문가|하위\s*(?:작업|세션|워커|방))(?:에서|에게|가|은|는|를|로)?"
)
_RE_AGENT_PROGRESS_SEGMENT = re.compile(
    r"(?:에이전트|전문가|하위\s*(?:작업|세션|워커|방))(?:에서|에게|가|은|는|를|로)?\s*"
    r"[^.\n]{0,70}?"
    r"(?:확인|검토|조사|점검|분석|수정|개선|처리|작성|추가|기록|반영|정리|진행|실행|대기|준비|조율|수행|파악|검증|제거|삭제|변경|적용|배포|재시작|구현|해결|탐색|교체|연결|추출)"
    r"(?:\s*(?:및|후|·)\s*[가-힣]+)*\s*"
    r"(?:중입니다|중이다|중|시작했습니다|시작했다|시작함|위임했습니다|위임했다|위임함|요청했습니다|요청했다|요청함|전달했습니다|전달했다)\.?$"
)
_RE_DELEGATION_PROMISE_SEGMENT = re.compile(
    r"^(?:완료되는\s*대로|결과가\s*(?:도착|완료)하는\s*대로|확인되는\s*대로)\s*[^.\n]{0,50}(?:보고|브리핑|안내|전달|알려)드리겠습니다\.?$"
)
_RE_SCHEDULE_LEAD_FILLER = re.compile(
    r"^(?:매일|매주|매월|정기\s*스케줄|오전|오후|아침|저녁)\s*[^.\n]{0,35}(?:에\s*따라|스케줄로|기준으로)?\s*$"
)

_RE_TABLE_SEP_LINE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+(?:\s*:?-{2,}:?\s*)?\|?\s*$")
_RE_INLINE_TABLE_SEP = re.compile(r"\|\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?")
_RE_GENERIC_TABLE_HDR = re.compile(
    r"^\s*(?:항목|구분|종류|분류)\s*[:/|]\s*(?:상세\s*내용|내용|값|설명|비고|상태)\s*$"
)
_RE_INLINE_GENERIC_HDR = re.compile(
    r"\|\s*(?:항목|구분|종류)\s*\|\s*(?:상세\s*내용|내용|값|설명|비고)\s*\|"
)

_RE_LOW_SIGNAL_SEGMENT = re.compile(
    r"^(?:"
    r"(?:발생\s*상황\s*요약|원인\s*분석|원인|요약|조치\s*결과|적용된\s*안전장치|주요\s*변경\s*내역|"
    r"대상\s*방|작업\s*ID|상태|결론|핵심\s*요약|화면\s*증상|분석\s*결과|참고\s*사항)(?:\s*[:：]?\s*)?"
    r"|.*(?:정밀\s*분석한\s*결과입니다|조사\s*결과를\s*브리핑드립니다|조치\s*결과를\s*보고드립니다|"
    r"완료\s*보고\s*확인했습니다|요약입니다|브리핑드립니다|보고드립니다)\.?"
    r"|.*(?:해\s*드릴까요|드릴까요|진행할까요|알려드릴까요|반영할까요)\??"
    r"|(?:왜\s+이렇게|무엇이\s+바뀌었는가|어떻게\s+동작하는가)[^?]{0,40}\?"
    r"|.*AGENTS\.md\s*워크트리\s*규칙에\s*따라\s*작업을\s*완료하고.*반영했습니다\.?"
    r"|.*gemini-consult(?:로|를)?\s*[^\n]{0,60}(?:검증\s*중입니다|자문을\s*실행했으며.*)"
    r"|.*완료되는\s*대로\s*[^\n]{0,40}(?:하겠습니다|드리겠습니다|제작하겠습니다)\.?"
    r"|.*참고로\s*검증\s*중입니다\.?"
    r")$"
)

_BOILERPLATE_FILLERS = (
    re.compile(r"현재\s*날짜\([^)]*\)\s*기준으로\s*"),
    re.compile(r"oshyun-bot\s*리포지토리(?:\([^)]*\))?의\s*AGENTS\.md\s*워크트리\s*규칙을\s*준수하여[,:\s]*"),
    re.compile(r"oshyun-bot\s*리포지토리(?:\([^)]*\))?의\s*AGENTS\.md\s*워크트리\s*규칙에\s*따라\s*"),
    re.compile(r"(?:먼저\s*)?첨부\s*이미지를\s*read_file로\s*확인한\s*뒤[,:\s]*"),
    re.compile(r"첨부해주신\s*스크린샷(?:\([^)]*\))?(?:과\s*[^\n.]*?)?(?:을|를)\s*(?:분석하여\s*|정밀\s*분석한\s*결과입니다\.?\s*)"),
    re.compile(r"첨부해주신\s*스크린샷과\s*[^\n.]*?정밀\s*분석한\s*결과입니다\.?\s*"),
    re.compile(r"하위\s*에이전트\([^)]+\)의\s*조사\s*결과를\s*브리핑드립니다\.?\s*"),
    re.compile(r"방금\s*턴이\s*빈\s*응답으로\s*종료되었습니다\.?[·\s]*(?:다시\s*한\s*번\s*)?"),
    re.compile(r"(?:웹\s*서버\s*재시작으로\s*인해\s*)?이전\s*턴이\s*(?:보고\s*전에\s*|웹\s*서버\s*재시작으로\s*)?중단(?:\([^)]*\))?되었습니다\.?[·\s]*(?:(?:이어서|다시)\s*(?:작업을\s*진행해\s*주세요[:：\s]*)?)?"),
    re.compile(r"^(?:이어서|다시)\s*(?:한\s*번\s*)?작업을\s*(?:진행해|재개해)\s*주세요[:：\s]*"),
    re.compile(r"원인\s*분석이\s*매우\s*정확합니다!?\s*(?:이제\s*)?"),
    re.compile(r"(?:네,\s*)?(?:정확합니다|말씀하신\s*대로(?:\s*확인해\s*보니)?|지적해주신\s*대로)[!.,:\s]*"),
    re.compile(r"조치\s*결과를\s*보고드립니다\.?\s*"),
    re.compile(r"완료\s*보고가\s*도착하는\s*대로\s*(?:정리해서\s*)?브리핑\s*드리겠습니다\.?"),
    re.compile(r"(?:단위\s*테스트\s*)?검증\s*후\s*main에\s*merge\s*및\s*웹\s*서버(?:\([^)]*\))?에\s*반영한\s*뒤\s*결과를\s*보고해\s*주세요\.?"),
    re.compile(r"단위\s*테스트\s*검증\s*후\s*main에\s*merge\s*및\s*웹\s*서버[^\n·]*"),
    re.compile(r"지금\s*바로\s*실행해\s*주세요\.?"),
    re.compile(r"지금\s*바로\s*실행해주세요\.?"),
    re.compile(r"※\s*마스터\s*지침:.*$", re.DOTALL),
    re.compile(r"•\s*산출물\s*포인터.*?(?=(?:•\s*마스터\s*개입|$))", re.DOTALL),
    re.compile(r"•\s*마스터\s*개입\s*필요\s*여부:.*$"),
)

_PRIORITY_KEYWORDS = (
    "완료", "수정", "구현", "해결", "원인", "실패", "중단", "오류", "에러",
    "검증", "정산", "동기화", "위임", "승인", "합계", "수입", "지출", "실수지",
    "혜택", "기간", "금액", "개선", "추가", "삭제", "병합", "통과", "할인",
    "적립", "확정", "반영", "원", "건", "%", ".py", ".html", ".md",
)

_RE_MEMORY_TAG_PREFIX = re.compile(r"^\[(?:보고|위임|완료응답|정기점검|[A-Z_]+):[^\]]+\]\s*")

_RE_VALUABLE_USER_RULE = re.compile(
    r"(?:^\[(?:규칙|선호|지시|원칙)\]|작업\s*방식을?\s*개선|지양하며|지양하고|지양하|원칙으로\s*삼|항상\s+[^\s]+하|"
    r"앞으로\s+[^\s]+하|영구\s*삭제하고|남발을\s*지양)"
)
_RE_VALUABLE_VAULT_DOMAIN = re.compile(
    r"(?:가계부|네이버페이|수입[·/\s]*지출|실수지|정산|차계부|주유|자동차(?:보험)?|마일리지\s*특약|주행거리|"
    r"진료|병원|처방|의약품|약\s*복용|실손보험?|건강검진|카드\s*(?:혜택|보유|할인|실적)|할인카드|"
    r"연저펀|연금저축|주식|배당|계좌|식재료|레시피|캘린더|볼트\s*(?:동기화|확인|반영|기록)|개인/금융)"
)
_RE_ACTIVE_TASK_HINT = re.compile(
    r"(?:진행\s*중|미완결|후속\s*검증\s*필요|확인\s*필요|대기\s*중(?!.*패스)|보류\s*중)"
)
_RE_META_SCHEDULER_NOISE = re.compile(
    r"(?:토큰\s*버닝.*(?:패스|미달|스킵|생략)|주간\s*리셋까지.*남아.*발동\s*기준|"
    r"(?:4계층\s*)?메모리\s*리밸런싱.*(?:삭제|재배치|정제|완료)|memory-rebalance\s*스킬|"
    r"정기\s*점검.*이상\s*없음)"
)
_RE_DEV_CODE_SIGNAL = re.compile(
    r"(?:(?<![A-Za-z0-9_])[a-zA-Z0-9_]+\.(?:py|html|js|ts|css|sb)(?![A-Za-z0-9_])|SKILL\.md|"
    r"\b(?:ReferenceError|TypeError|SyntaxError|ValueError|KeyError|AttributeError)\b|"
    r"\b(?:session-ctl|chat_db|web_execution|web_orchestrator|master_memory|agy_wrapper|burn_runner|bot\.(?:core|engine|master|scheduler|google|web)\.[a-z_]+)\b|"
    r"\b[a-zA-Z_][a-zA-Z0-9_]{2,}\(\)|\btest_[a-zA-Z0-9_]+\b|"
    r"단위\s*테스트|테스트\s*통과|전수\s*통과|정적\s*자산\s*테스트|단언문|passed|"
    r"버그\s*수정|렌더링\s*(?:실패|수정)|함수\s*수정|로직\s*(?:수정|검증)|방어\s*로직|안전장치\s*적용|"
    r"유실\s*원인|재부착\s*구조|유사\s*(?:방|대화방)\s*매칭|TF-IDF|유사도\s*임계값|내부\s*리셋|"
    r"워크트리|main\s*(?:에\s*)?(?:merge|병합)|restart\.sh|workdir|"
    r"웹\s*UI|칩\s*UI|모달\s*(?:카드|드래그)|드래그\s*앤\s*드롭|슬라이더|닫기\s*버튼|팝오버|뱃지|배지|"
    r"스킬\s*(?:신설|개편|화)|자동화\s*(?:탭|통합\s*탭)|토큰\s*버닝\s*탭|토큰\s*보호\s*단계|"
    r"스케줄러\s*(?:개편|전환)|schedule_trigger|하위\s*에이전트\s*(?:점검|칩)|"
    r"\[done\]\s*일괄\s*표기|4계층\s*메모리\s*(?:요약\s*저장|모달))"
)
_RE_DEV_ACTION_OR_STATE = re.compile(
    r"(?:완료|수정|개편|통과|배포|적용|구현|해결|규명|개선|간소화|전환|검증|위임함|위임\]|마이그레이션|리팩토링|추가|제거)"
)

_RE_PROMPT_TAG = re.compile(
    r"^\[(?:"
    r"진행중(?:\|[^\]]*)?"
    r"|완료(?:\|[^\]]*)?"
    r"|실패(?:\|[^\]]*)?"
    r"|보고:([^\]|]+)(?:\|[^\]]*)?"
    r"|완료응답(?:\|[^\]]*)?"
    r"|위임:[^\]|]+(?:\|[^\]]*)?"
    r"|정기점검"
    r"|[A-Z_]+:([^\]|]+)(?:\|[^\]]*)?"
    r")\]\s*"
)
_RE_PROMPT_NOISE_ID = re.compile(
    r"\(\s*(?:room-\d+-[0-9a-f]+|mt-[0-9a-f]{6,12})\s*\)"
    r"|\b(?:room-\d+-[0-9a-f]+|mt-[0-9a-f]{6,12})\b"
)


def _now() -> float:
    return time.time()


def _clip_text(text: Any, limit: int) -> str:
    """개행·중복 공백을 단일 공백으로 정규화하고 지정 길이 이내로 클리핑한다."""
    s = " ".join(str(text or "").split())
    if limit <= 0 or not s:
        return ""
    if len(s) <= limit:
        return s
    if limit == 1:
        return s[:1]
    return s[: limit - 1] + "…"


def _smart_clip(text: str, limit: int) -> str:
    """단어/구분자 경계를 가급적 유지하면서 지정 길이 이내로 절단한다."""
    s = " ".join(str(text or "").split())
    if limit <= 0 or not s:
        return ""
    if len(s) <= limit:
        return s
    if limit <= 2:
        return _clip_text(s, limit)
    cut = s[: limit - 1]
    min_pos = max(1, int((limit - 1) * 0.7))
    for sep in (" · ", ", ", " ", "·"):
        pos = cut.rfind(sep)
        if pos >= min_pos:
            return cut[:pos].rstrip(" ·,;:-…—") + "…"
    return cut.rstrip(" ·,;:-…—") + "…"


def _clean_markdown_tables(text: str) -> str:
    """마크다운 표(| ... |) 및 정렬 구분선(| :--- |)을 평문 키-값 요약으로 변환한다."""
    protected_tag = ""
    work = text
    m_tag = _RE_MEMORY_TAG_PREFIX.match(work)
    if m_tag:
        protected_tag = m_tag.group(0)
        work = work[m_tag.end() :]

    work = _RE_INLINE_TABLE_SEP.sub("\n", work)
    work = _RE_INLINE_GENERIC_HDR.sub("\n", work)
    work = re.sub(r"\|\s*\|", "\n|", work)

    out_lines: list[str] = []
    for raw_line in work.splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        if _RE_TABLE_SEP_LINE.match(ln):
            continue
        if ln.startswith("|") or (ln.count("|") >= 2):
            cells = [c.strip() for c in ln.strip("|").split("|")]
            cells = [c for c in cells if c and not re.fullmatch(r"[:\-\s]+", c)]
            if not cells:
                continue
            joined_row = " / ".join(cells)
            if len(cells) == 2 and _RE_GENERIC_TABLE_HDR.match(f"{cells[0]}: {cells[1]}"):
                continue
            if _RE_GENERIC_TABLE_HDR.match(joined_row):
                continue
            out_lines.append(f"{cells[0]}: {cells[1]}" if len(cells) == 2 else " / ".join(cells))
            continue
        out_lines.append(raw_line)

    res = "\n".join(out_lines)
    res = re.sub(r"\s*\|\s*", ": ", res)
    return f"{protected_tag}{res}" if protected_tag else res


def _extract_a2ui_text(match: re.Match[str]) -> str:
    """```` ```a2ui ```` JSON 블록에서 사람이 읽을 수 있는 핵심 텍스트(제목·본문·요약)만 추출한다."""
    raw_json = (match.group(1) or "").strip()
    if not raw_json:
        return " "
    try:
        parsed = json.loads(raw_json)
    except Exception:
        # 잘린/깨진 JSON인 경우 "m": "..." 또는 "title": "..." 값만 건져낸다.
        found: list[str] = []
        for m_val in re.finditer(r'"(?:title|m)"\s*:\s*"([^"]{3,160})"', raw_json):
            found.append(m_val.group(1).strip())
        return (" · ".join(found[:2]) + " ") if found else " "

    blocks = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    parts: list[str] = []
    for blk in blocks:
        if not isinstance(blk, dict):
            continue
        comp = str(blk.get("c") or "").strip().lower()
        data = blk.get("d") if isinstance(blk.get("d"), dict) else {}
        if comp in ("actions", "accordion"):
            continue
        title = str(data.get("title") or "").strip()
        if title:
            parts.append(title)
        if comp == "callout":
            msg = str(data.get("m") or "").strip()
            if msg:
                parts.append(msg)
        elif comp in ("kv", "metrics", "steps"):
            items = data.get("items") if isinstance(data.get("items"), list) else []
            item_bits: list[str] = []
            for it in items[:2]:
                if not isinstance(it, dict):
                    continue
                k = str(it.get("k") or "").strip()
                v = str(it.get("v") or "").strip()
                if k and v:
                    item_bits.append(f"{k}: {v}")
                elif k:
                    item_bits.append(k)
            if item_bits:
                parts.append(" · ".join(item_bits))
    return (" · ".join(parts[:3]) + " ") if parts else " "


def clean_memory_markdown(text: Any) -> str:
    """마크다운 장식·코드펜스·표·링크·장황한 절대경로·장식용 이모지를 걷어낸다."""
    s = str(text or "").strip()
    if not s:
        return ""

    s = _RE_A2UI_FENCE.sub(_extract_a2ui_text, s)
    s = _RE_FENCED_CODE.sub(" ", s)
    if '"tags":' in s or '"m":' in s:
        s = _RE_BROKEN_A2UI_FRAGMENT.sub("", s)
        s = re.sub(r'"(?:m|title)"\s*:\s*"([^"]*)"', r"\1", s)
        s = re.sub(r'"(?:m|title)"\s*:\s*"', "", s)
        s = re.sub(r'[{}\[\]]+', " ", s)
    s = _RE_INLINE_CODE.sub(r"\1", s)
    s = _RE_MD_LINK.sub(r"\1", s)
    s = _RE_WIKI_ALIAS.sub(r"\2", s)
    s = _RE_WIKI_LINK.sub(r"\1", s)
    s = _RE_HTML_TAG.sub(" ", s)
    s = _RE_LONG_ABS_PATH.sub(r"\1", s)
    s = _RE_URL.sub("", s)
    s = _RE_MD_BOLD.sub(lambda m: next((g for g in m.groups() if g is not None), ""), s)
    s = _RE_MD_ITALIC_STAR.sub(r"\1", s)
    s = s.replace("**", "").replace("~~", "")
    s = _clean_markdown_tables(s)
    s = _RE_MD_RULE.sub(" ", s)
    s = _RE_MD_HEADING.sub(" ", s)
    s = _RE_MD_QUOTE.sub("", s)
    s = _RE_EMOJI_DECOR.sub(" ", s)
    s = _RE_REPEATED_NON_DIGIT.sub(lambda m: f"{m.group(1)}×{len(m.group(0))}", s)
    return s


def _strip_ui_paste_noise(text: str) -> str:
    """웹 화면(네이버페이 등) 복붙 시 따라붙는 내비게이션 크롬 노이즈를 제거한다."""
    s = str(text or "").strip()
    if not s:
        return ""
    m = _RE_UI_CHROME_START.search(s)
    if not m:
        return s
    head = s[: m.start()].strip(" -·:,")
    tail_chunk = s[m.start() :]
    month_m = re.search(r"현재\s*(\d{1,2}월)", tail_chunk)
    month_str = month_m.group(1) if month_m else ""
    if head:
        if month_str and month_str not in head:
            return f"{head} ({month_str})"
        return head
    if month_str:
        return f"네이버페이 {month_str} 내역"
    return "네이버페이 내역"


def _strip_report_template(text: str) -> tuple[str, str, str, str]:
    """`[하위 작업 완료 보고]` 템플릿에서 (room_title, room_id, task_id, 본문)을 추출한다."""
    s = str(text or "").strip()
    if not s:
        return "", "", "", ""

    room_title = ""
    room_id = ""
    task_id = ""

    header_m = re.search(r"^\[하위 작업 (?:완료|중단/오류) 보고\]\s*(?:\[([^\]]+)\])?", s)
    if header_m and header_m.group(1):
        room_title = header_m.group(1).strip()

    rid_m = re.search(r"Room ID:\s*([A-Za-z0-9_-]+)", s)
    if rid_m:
        room_id = rid_m.group(1).strip()
    if not room_id:
        m2 = _RE_ROOM_ID.search(s)
        if m2:
            room_id = m2.group(1)

    tid_matches = _RE_TASK_ID.findall(s)
    if tid_matches:
        task_id = max(tid_matches, key=len)
    if not task_id:
        tid_m = re.search(r"작업 ID:\s*([A-Za-z0-9_-]+)", s)
        if tid_m:
            task_id = tid_m.group(1).strip()

    body = s
    summary_split = re.split(r"•\s*(?:하위 에이전트 응답 요약|내용)\s*:\s*", s, maxsplit=1)
    if len(summary_split) == 2:
        body = summary_split[1]
    else:
        cleaned_lines: list[str] = []
        for raw_line in s.splitlines():
            ln = raw_line.strip()
            if not ln:
                continue
            if ln.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
                continue
            if re.match(r"^[•\-]?\s*(?:대상 방|작업 ID|상태)\s*:", ln):
                continue
            cleaned_lines.append(ln)
        body = "\n".join(cleaned_lines)

    body = re.sub(r"※\s*마스터\s*지침:.*$", "", body, flags=re.DOTALL).strip()
    return room_title, room_id, task_id, body


def _strip_boilerplate(text: str, *, kind: str = "note") -> str:
    """상투어·원문 지시문·템플릿 안내 문구를 걷어낸다."""
    s = str(text or "").strip()
    if not s:
        return ""

    for pat in _BOILERPLATE_FILLERS:
        s = pat.sub("", s)

    if kind == "dispatch":
        bug_m = re.search(r"\[버그\s*내용[^\]]*\]\s*[-•]?\s*(?:내용|증상)\s*:\s*(.+?)(?=\n|\[요청|첨부|$)", s, re.DOTALL)
        if bug_m and len(bug_m.group(1).strip()) >= 8:
            s = bug_m.group(1).strip()
        else:
            add_req_m = re.match(r"^추가\s*요청\s*\(([^)]+)\)\s*[:：]\s*(.*)$", s, re.DOTALL)
            if add_req_m:
                topic = add_req_m.group(1).strip()
                rest = re.sub(r"사용자가\s+.+?전달했습니다\.?\s*", "", add_req_m.group(2)).strip()
                s = f"{topic} — {rest}" if rest else topic

            quoted_req_m = re.match(
                r"^(?:사용자가\s+(?:추가로\s+)?(?:다음과\s*같이\s*)?)?['\"]([^'\"]{8,180})['\"](?:라고|이라고)?\s*(?:요청|지시|문의)했습니다[.:：\s]*(.*)$",
                s,
                re.DOTALL,
            )
            if not quoted_req_m:
                quoted_req_m = re.match(
                    r"^사용자가\s+(?:추가로\s+)?(?:다음과\s*같이\s*)?(?:요청|지시|개선을\s*요청)했습니다[:：\s]*['\"]([^'\"]{8,180})['\"](.*)$",
                    s,
                    re.DOTALL,
                )
            if quoted_req_m:
                quoted_core = quoted_req_m.group(1).strip()
                after_q = quoted_req_m.group(2).strip(" ·.:")
                after_q = re.sub(r"^(?:다음\s*(?:작업을\s*수행하세요|순서로[^:：]*)[.:：\s]*)", "", after_q).strip()
                if not after_q or re.match(r"^(?:1[.)]|①|\d+\))", after_q):
                    s = quoted_core
                else:
                    s = f"{quoted_core} · {after_q}"

            path_sec_m = re.search(r"\[[^\]]*파일\s*경로\]", s)
            if path_sec_m and path_sec_m.start() >= 10:
                s = s[: path_sec_m.start()].strip()
            for marker in _DISPATCH_CUT_MARKERS:
                idx = s.find(marker)
                if idx >= 14:
                    s = s[:idx].strip()
            s = re.sub(r"(?:다음\s*(?:작업을\s*수행하세요|순서로\s*(?:빠르게\s*)?(?:조사해\s*)?요약해주세요))\s*[:：]?\s*", "", s)
            num_m = re.search(r"(?:\s|^)(?:1[.)]|①)\s+", s)
            if num_m and num_m.start() >= 18:
                s = s[: num_m.start()].strip()

        s = re.sub(r"^(?:추가\s*요청(?:\s*\([^)]+\))?|사용자\s*추가\s*지시)\s*[:：]\s*", "", s)
        s = re.sub(r"사용자가\s+.+?(?:추가로\s*전달하며|제보했습니다\.?|전달했습니다\.?|요청했습니다\.?)\s*", "", s)
        s = re.sub(r"방금\s*전달된\s*추가\s*지시\(([^)]+)\)를\s*", r"\1 ", s)
        s = re.sub(r"^(?:1[.)]|①)\s+", "", s)
        s = re.sub(r"(?:을|를)\s*(?:웹\s*검색으로\s*)?(조사|정리|분석|작성|수정|구현|검증|파악|실행)해\s*주세요\.?", r" \1", s)
        s = re.sub(r"(?:해\s*주세요|해주세요)\.?$", "", s).strip()

    elif kind == "notify":
        if s.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
            _, _, _, s = _strip_report_template(s)
        s = re.sub(r"^\[System Event\][^\n]*\n?", "", s)
        s = re.sub(r"(?m)^•\s*(?:판정\(Verdict\)|핵심 요약)\s*:\s*", "", s)
        s = re.sub(r"요청하신\s+", "", s)
        s = re.sub(r"작업을\s*완료하여\s*main\s*브랜치에\s*병합하고\s*웹\s*서버에\s*(?:배포·?)?반영했습니다\.?", "완료·배포", s)
        s = re.sub(r"작업을\s*완료하고\s*웹\s*서버에\s*(?:성공적으로\s*)?반영했습니다\.?", "완료·반영", s)

    elif kind == "turn":
        del_m = _RE_DELEGATION_REPLY.search(s)
        if del_m:
            prefix_part = s[: del_m.start()].strip()
            raw_desc = del_m.group(2) if del_m.group(1) is not None else del_m.group(3)
            task_desc = clean_memory_markdown(raw_desc or "").strip()
            task_desc = re.sub(r"^(?:비동기로|작업을)\s*", "", task_desc).strip()
            if not task_desc or task_desc in ("비동기로", "작업을"):
                after_del = s[del_m.end() :]
                after_del = re.sub(r"^.*?위임\s*내용\s*", "", after_del).strip(" -·:")
                task_desc = clean_memory_markdown(after_del)[:70] or "작업 위임"
            if len(clean_memory_markdown(prefix_part)) < 25:
                s = f"위임: {task_desc}"
            else:
                s = f"{prefix_part} (위임: {task_desc})"
        else:
            for marker in ("### 📌 위임 내용", "위임 내용"):
                idx = s.find(marker)
                if idx >= 15:
                    s = s[:idx].strip()
        s = re.sub(r"요청하신\s+", "", s)
        s = re.sub(r"완료\s*보고\s*확인했습니다\.?\s*", "", s)
        s = re.sub(r"확인해\s*보니\s*", "", s)

    return s.strip()


def _norm_plain(text: str) -> str:
    return _RE_DEDUP_STRIP.sub("", text).lower()


def _norm_dedup_key(kind: str, text: str) -> str:
    s = str(text or "").strip()
    short_tag, body = _compact_prompt_tag(s)
    if short_tag:
        body_clean = _RE_PROMPT_NOISE_ID.sub("", body)
        key_src = f"{short_tag} {body_clean}".strip()
    else:
        key_src = _RE_PROMPT_NOISE_ID.sub("", s)
    return f"{kind}::{_norm_plain(key_src)}"


def _split_meaningful_segments(text: str) -> list[str]:
    """줄바꿈/불릿/문장 경계를 기준으로 중복 없는 의미 단편 목록을 만든다."""
    if not text:
        return []
    raw_parts = re.split(r"[\n]+|\s+·\s+|(?<=[.!?다])\s+(?=[가-힣A-Za-z0-9•\-])", text)
    segments: list[str] = []
    seen_norm: set[str] = set()
    for part in raw_parts:
        seg = re.sub(r"^[\s•\-*·\d.)①②③④]+(?=\s)", "", part).strip(" ·|-:;")
        seg = re.sub(r"^[•\-*]\s*", "", seg).strip()
        seg = " ".join(seg.split())
        if not seg or len(seg) < 2:
            continue
        if re.fullmatch(r"[\d.\-:;/\s]+", seg):
            continue
        norm = _norm_plain(seg)
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        segments.append(seg)
    return segments


def _condense_segments(text: str, max_chars: int) -> str:
    """핵심 결론·수치·동사 위주로 문장을 압축 결합한다."""
    if max_chars <= 0:
        return ""
    md_cleaned = clean_memory_markdown(text)
    segs = _split_meaningful_segments(md_cleaned)
    if not segs:
        flat = " ".join(line.strip() for line in md_cleaned.splitlines() if line.strip())
        return _smart_clip(flat, max_chars)

    high_signal = [
        seg
        for seg in segs
        if not _RE_LOW_SIGNAL_SEGMENT.match(seg) and not _is_delegation_status_segment(seg)
    ]
    candidates = high_signal if high_signal else segs

    if len(candidates) == 1:
        return _smart_clip(candidates[0], max_chars)

    def _score_seg(idx_seg: tuple[int, str]) -> tuple[int, int]:
        idx, seg = idx_seg
        score = 0
        if _RE_LOW_SIGNAL_SEGMENT.match(seg) or _is_delegation_status_segment(seg):
            score -= 10
        if re.search(r"\d", seg):
            score += 3
        if any(kw in seg for kw in _PRIORITY_KEYWORDS):
            score += 2
        if re.search(r"[A-Za-z_][A-Za-z0-9_]*\(\)|\.(?:py|html|md|json|sh)\b", seg):
            score += 2
        if 6 <= len(seg) <= 65:
            score += 1
        return (-score, idx)

    ranked = sorted(enumerate(candidates), key=_score_seg)
    anchor_idx, anchor_seg = ranked[0]
    if anchor_idx != 0:
        first_score = -_score_seg((0, candidates[0]))[0]
        anchor_score = -_score_seg((anchor_idx, anchor_seg))[0]
        if first_score >= anchor_score - 1 and first_score > 0:
            anchor_idx, anchor_seg = 0, candidates[0]

    selected: list[str] = [anchor_seg]
    used_len = len(anchor_seg)

    for idx, seg in ranked:
        if idx == anchor_idx:
            continue
        if used_len >= max_chars - 10:
            break
        if seg in " ".join(selected):
            continue
        sep = " · "
        if used_len + len(sep) + len(seg) <= max_chars:
            selected.append(seg)
            used_len += len(sep) + len(seg)
        elif used_len < max_chars * 0.65:
            avail = max_chars - used_len - len(sep)
            if avail >= 18:
                selected.append(_smart_clip(seg, avail))
            break

    joined = " · ".join(selected)
    return _smart_clip(joined, max_chars)


def summarize_user_query(user_text: str, *, max_chars: int = 60) -> str:
    """사용자 질문에서 UI 복붙 노이즈와 서식을 제거하고 핵심 의도만 추출한다."""
    s = str(user_text or "").strip()
    if not s:
        return ""
    if s.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
        r_title, _, t_id, _ = _strip_report_template(s)
        tag = t_id or r_title or "하위작업"
        return _smart_clip(f"보고({tag})", max_chars)
    if s.startswith("[마스터 에이전트 정기 점검"):
        return "정기점검"

    s = _strip_ui_paste_noise(s)
    s = clean_memory_markdown(s)
    first_line = next((ln.strip() for ln in s.splitlines() if ln.strip()), s)
    return _smart_clip(first_line, max_chars)


def summarize_memory_title(
    title: str,
    *,
    kind: str = "note",
    room_id: str = "",
    task_id: str = "",
    max_chars: int = AUTO_SUMMARY_TITLE_CHARS,
) -> str:
    """메모리 항목 제목에서 보고 템플릿/UI 복붙 잡음을 제거해 짧게 정제한다."""
    raw = str(title or "").strip()
    if not raw:
        if task_id:
            return f"작업:{task_id}"[:max_chars]
        return ""

    if kind == "note":
        return _clip_text(raw, 60)

    if raw.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
        r_title, _, t_id, _ = _strip_report_template(raw)
        if t_id or task_id:
            return _smart_clip(f"보고: {t_id or task_id}", max_chars)
        if r_title:
            return _smart_clip(r_title, max_chars)
        if room_id:
            return _smart_clip(f"보고: {room_id}", max_chars)

    cleaned = _strip_ui_paste_noise(raw)
    cleaned = clean_memory_markdown(cleaned)
    cleaned = " ".join(cleaned.split())
    return _smart_clip(cleaned or raw, max_chars)


def _format_id_tag(prefix: str, *parts: str) -> str:
    clean_parts = [str(p).strip() for p in parts if str(p or "").strip()]
    if clean_parts:
        return f"[{prefix}|{'|'.join(clean_parts)}]"
    return f"[{prefix}]"


def _is_delegation_status_segment(seg: str) -> bool:
    """단일 문장/단편이 실질 결과 없는 단순 위임·진행중 안내인지 판별한다."""
    s = clean_memory_markdown(seg).strip()
    if not s:
        return True
    if _RE_DELEGATION_REPLY.search(s) or _RE_NATURAL_DELEGATION_REPLY.search(s) or _RE_DELEGATION_PROMISE_SEGMENT.match(s):
        return True
    if _RE_AGENT_PROGRESS_SEGMENT.search(s):
        m_mention = _RE_AGENT_PROGRESS_MENTION.search(s)
        prefix = s[: m_mention.start()].strip(" ,·:-") if m_mention else ""
        if not prefix or (len(prefix) < 20 and not re.search(r"[=()]", prefix)) or _RE_SCHEDULE_LEAD_FILLER.match(prefix):
            return True
    return False


def _is_pure_delegation_status_reply(reply_text: str) -> bool:
    """응답 전체가 실질 결론/질문 없이 '~에이전트에서 확인/검토/진행 중입니다' 수준의 안내만 담았는지 판별한다."""
    raw = str(reply_text or "").strip()
    if not raw:
        return False
    cleaned = clean_memory_markdown(raw).strip()
    if not cleaned or "?" in cleaned:
        return False
    segs = _split_meaningful_segments(cleaned)
    if not segs:
        segs = [cleaned]
    remaining = [
        seg
        for seg in segs
        if not _is_delegation_status_segment(seg) and not _RE_LOW_SIGNAL_SEGMENT.match(seg)
    ]
    if not remaining:
        return True
    return sum(len(seg) for seg in remaining) < 16 and not any(re.search(r"\d", seg) for seg in remaining)


def _extract_delegation_info(reply_text: str) -> tuple[str, str, bool]:
    """마스터 응답이 하위 에이전트 위임 안내인지 판별해 (room_id, 위임요약, 추가답변여부)를 반환한다."""
    s = str(reply_text or "").strip()
    if not s:
        return "", "", False
    m = _RE_DELEGATION_REPLY.search(s)
    if m:
        if m.group(1) is not None:
            agent_meta = m.group(1)
            raw_desc = m.group(2) or ""
        else:
            agent_meta = m.group(4) or ""
            raw_desc = m.group(3) or ""
    else:
        m = _RE_NATURAL_DELEGATION_REPLY.search(s)
        if not m:
            if _is_pure_delegation_status_reply(s):
                rid_m = _RE_ROOM_ID.search(s)
                return (rid_m.group(1) if rid_m else ""), clean_memory_markdown(s), False
            return "", "", True
        agent_meta = ""
        if m.group(1) is not None:
            raw_desc = m.group(1) or ""
        else:
            room_hint = (m.group(2) or "").strip()
            task_hint = (m.group(3) or "").strip()
            raw_desc = f"{room_hint} {task_hint}".strip()

    rid_m = _RE_ROOM_ID.search(agent_meta) or _RE_ROOM_ID.search(s)
    room_id = rid_m.group(1) if rid_m else ""
    delegated_desc = clean_memory_markdown(raw_desc).strip()
    if not delegated_desc and agent_meta:
        delegated_desc = clean_memory_markdown(agent_meta).strip()

    prefix_part = clean_memory_markdown(s[: m.start()]).strip()
    has_extra = len(prefix_part) >= 45 and not any(
        filler in prefix_part for filler in ("지적해주신", "확인했습니다", "요청하신")
    )
    return room_id, delegated_desc, has_extra


def _is_trivial_chat_turn(user_text: str, reply_text: str) -> bool:
    """단순 인사·맞장구·단답 확인처럼 메모리 가치가 없는 잡담 턴인지 판별한다."""
    u = str(user_text or "").strip()
    r = str(reply_text or "").strip()
    if not u or not r:
        return False
    r_plain = clean_memory_markdown(r).strip(" .!~").lower()
    if r_plain in _TRIVIAL_ACK_REPLIES:
        return True
    if len(u) <= 20 and _RE_TRIVIAL_CHAT_USER.match(u):
        if len(r) <= 60 and not _RE_TASK_ID.search(r) and not re.search(r"\d", r):
            return True
    return False


def format_dispatch_memory(
    *,
    action: str,
    room_title: str,
    room_id: str,
    task_id: str = "",
    message: str,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """디스패치(spawn/send) 내역을 상태([진행중])·ID·핵심 목표 중심의 짧은 요약문으로 생성한다."""
    _ = str(action or "spawn").strip().lower() or "spawn"
    tag = _format_id_tag("진행중", room_id, task_id)
    body = _strip_boilerplate(message, kind="dispatch")
    avail = max(24, max_chars - len(tag) - 1)
    condensed = _condense_segments(body, avail).rstrip(" ·,;:-—")
    if not condensed:
        condensed = _smart_clip(room_title or "작업 위임", avail)
    return _smart_clip(f"{tag} {condensed}", max_chars)


def _normalize_notify_status_label(status_label: str) -> str:
    label = str(status_label or "완료").strip() or "완료"
    low = label.lower()
    if label in ("성공", "완료") or low in ("done", "success", "completed"):
        return "완료"
    if label in ("실패", "오류", "중단") or low in ("failed", "aborted", "error"):
        return "실패"
    return f"보고:{label}"


def format_notify_memory(
    *,
    status_label: str = "성공",
    room_id: str = "",
    task_id: str = "",
    result_text: str = "",
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """하위 작업 보고 내역을 상태([완료]/[실패])·ID·핵심 결과/수치 중심으로 압축 생성한다."""
    label = str(status_label or "완료").strip() or "완료"
    body = str(result_text or "").strip()
    if body.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
        _, r_id, t_id, extracted_body = _strip_report_template(body)
        room_id = room_id or r_id
        task_id = task_id or t_id
        body = extracted_body
        if "중단/오류" in result_text:
            label = "실패"
    body = _strip_boilerplate(body, kind="notify")
    norm_label = _normalize_notify_status_label(label)
    tag = _format_id_tag(norm_label, room_id, task_id)
    avail = max(20, max_chars - len(tag) - 1)
    condensed = _condense_segments(body, avail)
    return _smart_clip(f"{tag} {condensed}" if condensed else tag, max_chars)


def _format_narrative_qa(q_part: str, a_part: str, *, max_chars: int) -> str:
    """질문/의도(q_part)와 답변/조치(a_part)를 기계적 Q/A 태그 없는 자연스러운 맥락 문장으로 결합한다."""
    q = " ".join(str(q_part or "").split()).strip(" ·,;:-—")
    a = " ".join(str(a_part or "").split()).strip(" ·,;:-—")
    if q and a:
        nq = _norm_plain(q)
        na = _norm_plain(a)
        if nq and na and (nq in na or na.startswith(nq)):
            return _smart_clip(a, max_chars)
        return _smart_clip(f"{q} — {a}", max_chars)
    if a:
        return _smart_clip(a, max_chars)
    if q:
        return _smart_clip(f"{q} 문의", max_chars)
    return ""


def format_child_followup_memory(
    *,
    room_id: str = "",
    room_title: str = "",
    user_text: str = "",
    result_text: str = "",
    followup_count: int = 0,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """하위 채팅방 직접 후속 대화(질문+결론)를 부모 에이전트 메모리용 단일 맥락 요약으로 압축한다."""
    tag_head = f"후속대화#{followup_count}" if followup_count > 1 else "후속대화"
    tag = _format_id_tag(tag_head, room_id)
    avail = max(24, max_chars - len(tag) - 1)

    q_clean = _strip_boilerplate(str(user_text or "").strip(), kind="turn")
    a_clean = _strip_boilerplate(str(result_text or "").strip(), kind="notify")
    q_budget = min(48, max(20, avail // 3))
    q_part = _condense_segments(q_clean, q_budget) if q_clean else ""
    a_budget = max(24, avail - (len(q_part) + 5 if q_part else 0))
    a_part = _condense_segments(a_clean, a_budget) if a_clean else ""

    body = _format_narrative_qa(q_part, a_part, max_chars=avail)
    if not body:
        body = _smart_clip(room_title or "하위 방 후속 대화", avail)
    return _smart_clip(f"{tag} {body}", max_chars)


def format_task_event_memory(
    *,
    event_type: str,
    verdict: str = "-",
    task_id: str = "",
    summary: str = "",
    missing_reason: str | None = None,
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """래퍼 콜백(`task_event`) 이벤트를 간결하게 정제한다."""
    ev = str(event_type or "EVENT").strip().upper()
    vd = str(verdict or "-").strip().upper() or "-"
    tag = _format_id_tag(f"{ev}:{vd}", task_id)
    raw = str(summary or "").strip()
    if missing_reason and missing_reason not in raw:
        raw = f"{raw} · 사유: {missing_reason}" if raw else f"사유: {missing_reason}"
    avail = max(20, max_chars - len(tag) - 1)
    condensed = _condense_segments(raw, avail)
    return _smart_clip(f"{tag} {condensed}" if condensed else tag, max_chars)


def summarize_memory_entry(
    text: str,
    *,
    kind: str = "note",
    title: str = "",
    room_id: str = "",
    task_id: str = "",
    max_chars: int = AUTO_SUMMARY_MAX_CHARS,
) -> str:
    """입력 텍스트를 계층/유형에 맞춰 핵심 사실·결론·수치·ID만 남기도록 요약 정제한다."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    clean_kind = str(kind or "note").strip() or "note"
    limit = max(1, int(max_chars))

    if clean_kind == "note":
        return _clip_text(raw, limit)

    if clean_kind == "dispatch":
        m = _RE_DISPATCH_HEADER.match(raw)
        if m:
            return format_dispatch_memory(
                action=m.group(1).strip(),
                room_title=m.group(2).strip(),
                room_id=room_id or m.group(3).strip(),
                task_id=task_id,
                message=m.group(4).strip(),
                max_chars=limit,
            )
        m2 = _RE_DISPATCH_TAG_PREFIX.match(raw)
        if m2:
            inner_tag = (m2.group(1) or m2.group(2) or "spawn").strip()
            act = inner_tag.split("|", 1)[0].strip() or "spawn"
            body = raw[m2.end() :].strip()
            if title and body.startswith(title):
                body = body[len(title) :].lstrip(" —:-")
            return format_dispatch_memory(
                action=act, room_title=title, room_id=room_id, task_id=task_id, message=body, max_chars=limit,
            )
        return format_dispatch_memory(
            action="spawn", room_title=title, room_id=room_id, task_id=task_id, message=raw, max_chars=limit,
        )

    if clean_kind == "notify":
        m = _RE_NOTIFY_HEADER.match(raw)
        if m:
            if m.group(1):
                lbl = m.group(1).strip()
                r_id = room_id or m.group(2).strip()
                t_id = task_id or (m.group(3) or "").strip()
                body = m.group(6).strip()
            else:
                raw_lbl = (m.group(4) or "완료").strip()
                lbl = raw_lbl.split(":", 1)[1].strip() if raw_lbl.startswith("보고:") else raw_lbl
                if lbl == "task_report":
                    lbl = "완료"
                r_id = room_id
                t_id = task_id or (m.group(5) or "").strip()
                body = m.group(6).strip()
            return format_notify_memory(
                status_label=lbl, room_id=r_id, task_id=t_id, result_text=body, max_chars=limit,
            )
        return format_notify_memory(
            status_label="완료", room_id=room_id, task_id=task_id, result_text=raw, max_chars=limit,
        )

    if clean_kind == "child_followup":
        if raw.startswith("[후속대화") or raw.startswith("["):
            return _smart_clip(clean_memory_markdown(raw), limit)
        return format_child_followup_memory(
            room_id=room_id, room_title=title, result_text=raw, max_chars=limit,
        )

    if clean_kind == "task_event":
        m = _RE_TASK_EVENT_HEADER.match(raw)
        if m:
            return format_task_event_memory(
                event_type=m.group(1).strip(),
                verdict=m.group(2).strip(),
                task_id=task_id or (m.group(3) or "").strip(),
                summary=m.group(4).strip(),
                max_chars=limit,
            )
        return _condense_segments(raw, limit)

    if clean_kind == "turn":
        if raw.startswith(("[완료응답", "[정기점검", "[보고:")):
            tag_m = _RE_LEADING_BRACKET_TAG.match(raw)
            if tag_m:
                tag_str = tag_m.group(1)
                body = _strip_boilerplate(tag_m.group(2), kind="turn")
                avail = max(16, limit - len(tag_str) - 1)
                condensed = _condense_segments(body, avail)
                return _smart_clip(f"{tag_str} {condensed}" if condensed else tag_str, limit)

        qa_m = _RE_QA_TURN.match(raw)
        if qa_m:
            q_raw = qa_m.group(1).strip()
            a_raw = qa_m.group(2).strip()

            if q_raw.startswith(("[하위 작업 완료 보고]", "[하위 작업 중단/오류 보고]")):
                _, r_id, t_id, _ = _strip_report_template(q_raw)
                r_id = room_id if (room_id and room_id != "__core__") else r_id
                t_id = task_id or t_id
                tag = _format_id_tag("완료응답", r_id, t_id)
                a_clean = _strip_boilerplate(a_raw, kind="turn")
                avail = max(20, limit - len(tag) - 1)
                condensed_a = _condense_segments(a_clean, avail)
                return _smart_clip(f"{tag} {condensed_a}" if condensed_a else tag, limit)

            if q_raw.startswith("[마스터 에이전트 정기 점검"):
                a_clean = _strip_boilerplate(a_raw, kind="turn")
                avail = max(20, limit - len("[정기점검] "))
                return _smart_clip(f"[정기점검] {_condense_segments(a_clean, avail)}", limit)

            q_budget = min(44, max(20, int(limit * 0.28)))
            q_clean = summarize_user_query(q_raw, max_chars=q_budget)
            a_clean = _strip_boilerplate(a_raw, kind="turn")
            a_budget = max(24, limit - (len(q_clean) + 4 if q_clean else 0))
            condensed_a = _condense_segments(a_clean, a_budget)
            if not condensed_a:
                condensed_a = _smart_clip(clean_memory_markdown(a_raw), a_budget)
            return _format_narrative_qa(q_clean, condensed_a, max_chars=limit)

        return _condense_segments(_strip_boilerplate(raw, kind="turn"), limit)

    return _condense_segments(raw, limit)


def _merge_texts(existing_text: str, incoming_text: str, *, max_chars: int) -> str:
    """동일 작업의 중복 보고/후속 응답을 1개 요약문으로 병합한다."""
    ext_m = _RE_LEADING_BRACKET_TAG.match(existing_text.strip())
    inc_m = _RE_LEADING_BRACKET_TAG.match(incoming_text.strip())

    tag = ext_m.group(1) if ext_m else (inc_m.group(1) if inc_m else "")
    ext_body = ext_m.group(2).strip() if ext_m else existing_text.strip()
    inc_body = inc_m.group(2).strip() if inc_m else incoming_text.strip()

    if not inc_body or inc_body in ext_body:
        return _smart_clip(existing_text, max_chars)
    if not ext_body or ext_body in inc_body:
        return _smart_clip(f"{tag} {inc_body}".strip() if tag else inc_body, max_chars)

    if ext_m and inc_m:
        tag = ext_m.group(1)
        if "[완료응답" in tag and "[보고:" in inc_m.group(1):
            tag = inc_m.group(1)

    ext_segs = _split_meaningful_segments(ext_body)
    inc_segs = _split_meaningful_segments(inc_body)
    combined: list[str] = []
    seen: set[str] = set()
    for seg in ext_segs + inc_segs:
        norm = _norm_plain(seg)
        if not norm or norm in seen or any(norm in s or s in norm for s in seen if len(s) >= 8 and len(norm) >= 8):
            continue
        seen.add(norm)
        combined.append(seg)

    body_budget = max(20, max_chars - (len(tag) + 1 if tag else 0))
    merged_body = _condense_segments(" · ".join(combined), body_budget)
    return _smart_clip(f"{tag} {merged_body}".strip() if tag else merged_body, max_chars)


def _task_ids_match(tid_a: str, tid_b: str, room_a: str = "", room_b: str = "") -> bool:
    """두 taskId 가 동일하거나(또는 동일 방의 6자 이상 prefix 관계인지) 판별한다."""
    a = str(tid_a or "").strip()
    b = str(tid_b or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 8 and len(b) >= 8 and (a.startswith(b) or b.startswith(a)):
        ra = str(room_a or "").strip()
        rb = str(room_b or "").strip()
        if not ra or not rb or ra == "__core__" or rb == "__core__" or ra == rb:
            return True
    return False


def _is_generic_report_title(title: str) -> bool:
    t = str(title or "").strip()
    return (not t) or t.startswith(("보고:", "Task:", "작업:", "하위보고"))


def is_internal_system_noise(
    text: str,
    *,
    title: str = "",
    kind: str = "note",
    agent_id: str = "master",
) -> tuple[bool, str]:
    """시스템 내부 개발·버그픽스·UI 변경·테스트·스케줄 패스 등 재참조 가치가 없는 잡음인지 판별한다."""
    raw_t = str(text or "").strip()
    if not strip_memory_meta_tags(raw_t):
        return True, "empty_meta_tag"

    combined = f"{title} {raw_t}".strip()
    if not combined:
        return True, "empty"

    if _RE_META_SCHEDULER_NOISE.search(combined):
        return True, "meta_scheduler_noise"

    if kind == "turn":
        ans_body = raw_t
        qa_m = _RE_QA_TURN.match(raw_t)
        if qa_m:
            ans_body = qa_m.group(2).strip()
        elif " — " in raw_t:
            ans_body = raw_t.split(" — ", 1)[1].strip()
        elif raw_t.startswith("[스케줄:"):
            ans_body = re.sub(r"^\[스케줄:[^\]]+\]\s*", "", raw_t).strip()
        if (
            ans_body.strip(" .!~").lower() in _TRIVIAL_ACK_REPLIES
            or _is_pure_delegation_status_reply(ans_body)
        ):
            return True, "delegation_status_filler"

    norm_agent = normalize_agent_id(agent_id)
    if norm_agent == "bot_dev" or combined.startswith(("[봇개발]", "[세컨브레인]")):
        return False, ""

    if _RE_VALUABLE_USER_RULE.search(combined):
        return False, ""

    if _RE_VALUABLE_VAULT_DOMAIN.search(combined):
        return False, ""

    if _RE_ACTIVE_TASK_HINT.search(combined):
        # 마스터의 단순 turn/채팅 중 '에이전트에서 ~작업 진행 중이다' 류 중계 잡음만 걸러내고,
        # 실질 원인 분석이 포함된 복합 응답이나 dispatch/notify 추적 항목은 보존한다.
        is_agent_chatter = bool(
            kind == "turn"
            and re.search(r"(?:에이전트|전문가|하위\s*(?:작업|세션|워커))\s*에서\s*[^\n]{0,80}(?:진행\s*중|수정\s*중|추가\s*중|확인\s*중)", combined)
            and "원인" not in combined
        )
        if not is_agent_chatter:
            return False, ""

    if _RE_DEV_CODE_SIGNAL.search(combined) and _RE_DEV_ACTION_OR_STATE.search(combined):
        return True, "internal_dev_history"

    return False, ""


def _infer_item_status(kind: str, text: str, explicit_status: str = "") -> str:
    """메모리 항목의 작업 상태('진행중' | '완료' | '실패' | '')를 판별한다."""
    st = str(explicit_status or "").strip()
    if st in ("진행중", "완료", "실패"):
        return st
    k = str(kind or "").strip()
    s = str(text or "").strip()
    if s.startswith(("[실패", "[보고:실패", "[실패 보고", "[FAILED:", "[PARTIAL_SUCCESS:")):
        return "실패"
    if s.startswith(("[진행중", "[위임:", "[디스패치:", "[INTERIM_REPORT")):
        return "진행중"
    if k == "dispatch":
        return "진행중"
    if s.startswith(("[완료", "[완료응답", "[보고:성공", "[보고:완료", "[성공 보고", "[COMPLETED:")):
        return "완료"
    if k == "notify":
        return "완료"
    return ""


def _compact_prompt_tag(text: str) -> tuple[str, str]:
    """프롬프트 주입용으로 긴 메타태그(`[진행중|...]`, `[완료|...]`, `[실패|...]`)를 짧은 상태 태그로 축약한다."""
    m = _RE_PROMPT_TAG.match(text)
    if not m:
        return "", text
    raw_tag = m.group(0)
    rest = text[m.end() :].strip()
    if raw_tag.startswith(("[진행중", "[위임:", "[INTERIM_REPORT")):
        return "[진행중]", rest
    if raw_tag.startswith(("[완료", "[완료응답", "[COMPLETED:")):
        return "[완료]", rest
    if raw_tag.startswith(("[실패", "[보고:실패", "[FAILED:", "[PARTIAL_SUCCESS:")):
        return "[실패]", rest
    if m.group(1):
        return f"[{m.group(1).strip()}]", rest
    if raw_tag.startswith("[정기점검"):
        return "[점검]", rest
    if m.group(2):
        return f"[{m.group(2).strip()}]", rest
    return "", rest


def _strip_prompt_noise(text: str) -> str:
    """프롬프트 주입 및 관심사 추출용으로 내부 ID·이모지·중복 공백을 제거한다."""
    s = _RE_PROMPT_NOISE_ID.sub("", str(text or ""))
    s = _RE_EMOJI_DECOR.sub(" ", s)
    return re.sub(r"\s{2,}", " ", s).strip(" ·,;:-")


_RE_QA_TURN = re.compile(r"^Q:\s*(.+?)\s*(?:→|->)\s*A:\s*(.+)$", re.DOTALL)
_RE_LEADING_BRACKET_TAG = re.compile(r"^(\[[^\]]+\])\s*(.*)$", re.DOTALL)
_RE_EXTRA_META_TAG = re.compile(
    r"^\[(?:완료|진행중|실패|완료응답|후속대화(?:#\d+)?|보고:[^\]]+|위임:[^\]]+"
    r"|COMPLETED:[^\]]+|FAILED:[^\]]+|PARTIAL_SUCCESS:[^\]]+|INTERIM_REPORT:[^\]]+)\]\s*"
)
_CATEGORY_ALIASES: dict[str, str] = {
    "사실": "fact",
    "선호": "preference",
    "규칙": "rule",
    "결정": "decision",
    "q&a": "qa",
    "질문": "qa",
    "관심사": "interest",
    "작업": "task",
}
_RE_CAT_RULE = re.compile(r"(?:절대|항상|금지|원칙|규칙|무조건|하지\s*마|해야\s*함|유지해야)")
_RE_CAT_PREF = re.compile(r"(?:선호|좋아|싫어|취향|스타일|원함|선호함)")
_RE_CAT_DECISION = re.compile(r"(?:확정|결정|채택|하기로\s*함|폐지|도입|전환|변경함)")
_RE_CAT_INTEREST = re.compile(r"(?:궁금|관심|알아보|찾아보)")
_RE_CAT_QA = re.compile(r"^(?:Q:|질문[:\s])")


def normalize_category(
    category: str = "",
    *,
    kind: str = "",
    text: str = "",
    status: str = "",
) -> str:
    """메모리 항목의 의미론적 카테고리(fact/preference/rule/decision/qa/interest/task)를 정규화한다."""
    raw = str(category or "").strip().lower()
    raw = _CATEGORY_ALIASES.get(raw, raw)
    if raw in MEMORY_CATEGORIES:
        return raw

    k = str(kind or "").strip().lower()
    s = str(status or "").strip()
    t = str(text or "").strip()

    if k == "dispatch" or s == "진행중":
        return "task"
    if _RE_CAT_RULE.search(t):
        return "rule"
    if _RE_CAT_PREF.search(t):
        return "preference"
    if _RE_CAT_DECISION.search(t):
        return "decision"
    if _RE_CAT_INTEREST.search(t):
        return "interest"
    if _RE_CAT_QA.match(t) or " → " in t:
        return "qa"
    if k in ("notify", "task_event") and s in ("완료", "실패"):
        return "fact"
    return "fact"


def extract_clean_topic(topic: str = "", *, title: str = "", text: str = "", max_chars: int = 24) -> str:
    """메타 태그·날짜·ID·접두어를 제거한 깔끔한 주제 키워드(2~24자)를 추출한다."""
    for raw_src in (topic, title):
        cand = str(raw_src or "").strip()
        if not cand:
            continue
        cand = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", cand)
        cand = re.sub(r"^(?:보고|스케줄|정기점검|위임|후속대화)\s*:\s*", "", cand)
        cand = re.sub(r"^(?:매일|매주|매월)\s*(?:오전|오후|아침|저녁)?\s*\d{1,2}:\d{2}\s*[—\-·]?\s*", "", cand)
        cand = _RE_PROMPT_NOISE_ID.sub("", cand)
        cand = _RE_EMOJI_DECOR.sub(" ", cand)
        cand = clean_memory_markdown(cand)
        cand = " ".join(cand.split()).strip(" ·,;:-—…")
        if " · " in cand:
            cand = cand.split(" · ")[-1].strip(" ·,;:-—…")
        if (
            cand
            and not _is_generic_report_title(cand)
            and not _RE_TRUNCATED_TOPIC_FRAGMENT.match(cand)
            and cand not in ("정기점검", "하위보고", "일반대화", "메모리")
        ):
            return _smart_clip(cand, max_chars)

    # topic/title 모두 빈약하면 text 첫 구절에서 주제 힌트 추출
    t_clean = strip_memory_meta_tags(str(text or ""))
    t_clean = _strip_prompt_noise(clean_memory_markdown(t_clean))
    if not t_clean:
        return ""
    first_clause = re.split(r"[—\-\n]|(?:\s+·\s+)", t_clean, maxsplit=1)[0].strip(" ·,;:-—")
    words = first_clause.split()
    if not words:
        return ""
    cand = " ".join(words[:3])
    return _smart_clip(cand, max_chars) if len(cand) >= 2 else ""


def strip_memory_meta_tags(text: str) -> str:
    """저장·표시·주입용 본문에서 `[완료|room-...|mt-...]`, `Q:/A:`, `[후속대화|...]` 등 기계적 메타 태그를 제거한다."""
    s = str(text or "").strip()
    if not s:
        return ""
    # 앞부분 대괄호 메타태그 제거 (단, 의미 있는 도메인 태그 [세컨브레인]/[스킨케어] 등은 마지막에 정규화)
    while True:
        m = _RE_PROMPT_TAG.match(s)
        if not m:
            break
        s = s[m.end() :].strip()
    s = _RE_EXTRA_META_TAG.sub("", s)
    qa_m = _RE_QA_TURN.match(s)
    if qa_m:
        q_part = qa_m.group(1).strip()
        a_part = qa_m.group(2).strip()
        s = _format_narrative_qa(q_part, a_part, max_chars=AUTO_SUMMARY_MAX_CHARS)
    s = _RE_PROMPT_NOISE_ID.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·,;:-")
    return s


def extract_recent_user_interests(items: list[dict[str, Any]], *, max_topics: int = 5) -> list[str]:
    """메모리 항목 목록에서 최근 사용자의 관심사·주제 키워드를 중복 없이 추출한다."""
    topics: list[str] = []
    seen: list[str] = []
    for it in reversed(items):
        if not isinstance(it, dict):
            continue
        raw_cand = (
            str(it.get("topic") or "").strip()
            or str(it.get("userIntent") or "").strip()
            or str(it.get("taskGoal") or "").strip()
            or str(it.get("title") or "").strip()
        )
        if not raw_cand:
            continue
        cand = extract_clean_topic(raw_cand, max_chars=26)
        if not cand or len(cand) < 2 or _is_generic_report_title(cand):
            continue
        if cand in ("정기점검", "하위보고", "일반대화"):
            continue
        norm = _norm_plain(cand)
        if not norm or any(norm == s or (len(norm) >= 4 and (norm in s or s in norm)) for s in seen):
            continue
        seen.append(norm)
        topics.append(cand)
        if len(topics) >= max_topics:
            break
    return topics


def _format_prompt_memory_line(
    item: dict[str, Any],
    *,
    max_text_chars: int,
    max_title_chars: int = 24,
) -> str:
    """전 계층(HOT/WARM/COLD/FREEZE) 공통으로 `[유형/주제] 핵심 기억` 단일 포맷 1줄을 생성한다."""
    raw_text = " ".join(str(item.get("text") or "").split())
    if not raw_text:
        return ""

    body = strip_memory_meta_tags(raw_text)
    body = _strip_prompt_noise(body)

    if " · " in body:
        kept_segs = [
            seg.strip()
            for seg in body.split(" · ")
            if seg.strip() and not _RE_LOW_SIGNAL_SEGMENT.match(seg.strip())
        ]
        if kept_segs:
            body = " · ".join(kept_segs)
    elif _RE_LOW_SIGNAL_SEGMENT.match(body):
        body = ""

    body = re.sub(
        r"(?:필요하시면|원하시면)\s*[^?]*?(?:해\s*드릴까요|드릴까요|진행할까요|알려드릴까요|반영할까요)\??$",
        "",
        body,
    ).strip(" ·,;:-")

    if not body:
        return ""

    cat = normalize_category(
        str(item.get("category") or ""),
        kind=str(item.get("kind") or ""),
        text=body,
        status=str(item.get("status") or ""),
    )
    cat_label = CATEGORY_LABELS.get(cat, "사실")
    topic = extract_clean_topic(
        str(item.get("topic") or ""),
        title=str(item.get("title") or ""),
        max_chars=max_title_chars,
    )
    status = str(item.get("status") or "").strip()
    if not status and cat == "task":
        status = _infer_item_status(str(item.get("kind") or ""), raw_text)

    clipped_body = _smart_clip(body, max_text_chars)
    norm_topic = _norm_plain(topic) if topic else ""
    norm_body = _norm_plain(clipped_body)
    show_topic = bool(topic and norm_topic and norm_topic not in norm_body[: max(len(norm_topic) + 8, 28)])
    prefix = f"[{cat_label}/{topic}]" if show_topic else f"[{cat_label}]"
    status_suffix = f" ({status})" if status in ("진행중", "실패") else ""
    return f"  - {prefix} {clipped_body}{status_suffix}".rstrip()
