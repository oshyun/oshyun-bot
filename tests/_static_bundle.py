"""정적 프론트엔드(HTML/CSS/JS) 번들 자동 파싱 유틸리티.

index.html의 <link rel="stylesheet" href="/css/..."> 및 <script src="/js/...">
선언 순서를 단일 진실 원천(SSOT)으로 읽어 테스트가 파일 분할에 강건하도록 보장한다.
"""

from __future__ import annotations

import os
import re

_RE_CSS_HREF = re.compile(r'<link[^>]+rel="stylesheet"[^>]+href="/(css/[^"?#]+)')
_RE_JS_SRC = re.compile(r'<script[^>]+src="/(js/[^"?#]+)')

_BUNDLE_CACHE: dict[str, str] = {}


def list_static_assets_from_index(static_dir: str) -> tuple[list[str], list[str]]:
    """index.html 에 선언된 CSS·JS 상대 경로 목록을 순서대로 반환한다."""
    index_file = os.path.join(static_dir, "index.html")
    if not os.path.isfile(index_file):
        return [], []
    with open(index_file, "r", encoding="utf-8") as f:
        html = f.read()
    css_files = _RE_CSS_HREF.findall(html)
    js_files = _RE_JS_SRC.findall(html)
    return css_files, js_files


def read_static_bundle(static_dir: str) -> str:
    """index.html 과 선언된 모든 CSS/JS 정적 파일을 단일 문자열 번들로 결합한다."""
    cached = _BUNDLE_CACHE.get(static_dir)
    if cached is not None:
        return cached
    index_file = os.path.join(static_dir, "index.html")
    if not os.path.isfile(index_file):
        return ""
    with open(index_file, "r", encoding="utf-8") as f:
        html = f.read()

    css_files, js_files = list_static_assets_from_index(static_dir)
    css_chunks: list[str] = []
    for rel in css_files:
        p = os.path.join(static_dir, rel)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                css_chunks.append(f.read())
    js_chunks: list[str] = []
    for rel in js_files:
        p = os.path.join(static_dir, rel)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                js_chunks.append(f.read())

    indented_js = "\n".join(
        "    " + line if line else ""
        for chunk in js_chunks
        for line in chunk.splitlines()
    )
    bundle = html + "\n<style>\n" + "\n".join(css_chunks) + "\n</style>\n<script>\n" + indented_js + "\n</script>\n"
    _BUNDLE_CACHE[static_dir] = bundle
    return bundle


def read_all_js_sources(static_dir: str) -> str:
    """index.html 에 선언된 모든 JS 파일 내용을 순서대로 합쳐 반환한다."""
    _, js_files = list_static_assets_from_index(static_dir)
    parts: list[str] = []
    for rel in js_files:
        p = os.path.join(static_dir, rel)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                parts.append(f.read())
    return "\n".join(parts)
