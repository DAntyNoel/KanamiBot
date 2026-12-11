from __future__ import annotations

import json
import re
from html import unescape
from typing import Any
from urllib.parse import urlparse

from .models import Platform

URL_REGEX = re.compile(
    r"https?://[^\s<>\"'\\\]\[()（）【】「」『』《》，。！？；、]+",
    re.IGNORECASE,
)
TRAILING_PUNCTUATION = ".,!?;:)'\"】》」』，。！？；：、"

BILIBILI_HOSTS = {
    "bilibili.com",
    "b23.tv",
    "bili2233.cn",
}
XIAOHONGSHU_HOSTS = {
    "xiaohongshu.com",
    "xhslink.com",
}
TWITTER_HOSTS = {
    "twitter.com",
    "x.com",
    "fxtwitter.com",
    "vxtwitter.com",
    "fixupx.com",
    "fixvx.com",
}
WEIBO_HOSTS = {
    "weibo.com",
    "weibo.cn",
}
REDIRECT_SHORT_HOSTS = {
    "t.cn",
    "t.co",
}


def _host_matches(host: str, domains: set[str]) -> bool:
    normalized = host.lower().strip(".")
    return any(normalized == domain or normalized.endswith(f".{domain}") for domain in domains)


def detect_platform(url: str) -> Platform | None:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    if _host_matches(host, BILIBILI_HOSTS):
        return Platform.BILIBILI
    if _host_matches(host, XIAOHONGSHU_HOSTS):
        return Platform.XIAOHONGSHU
    if _host_matches(host, TWITTER_HOSTS):
        return Platform.TWITTER
    if _host_matches(host, WEIBO_HOSTS):
        return Platform.WEIBO
    return None


def is_candidate_url(url: str) -> bool:
    if detect_platform(url) is not None:
        return True
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return _host_matches(host, REDIRECT_SHORT_HOSTS)


def clean_url(raw: str) -> str:
    cleaned = unescape(raw.strip())
    while cleaned and cleaned[-1] in TRAILING_PUNCTUATION:
        cleaned = cleaned[:-1]
    return cleaned


def extract_urls_from_text(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in URL_REGEX.finditer(text or ""):
        url = clean_url(match.group(0))
        if not url or url in seen:
            continue
        if is_candidate_url(url):
            seen.add(url)
            found.append(url)
    return found


def _walk_json_strings(node: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(node, str):
        strings.append(node)
    elif isinstance(node, dict):
        for key in ("qqdocurl", "jumpUrl", "url", "pcJumpUrl", "androidJumpUrl", "iosJumpUrl"):
            value = node.get(key)
            if isinstance(value, str):
                strings.append(value)
        for value in node.values():
            strings.extend(_walk_json_strings(value))
    elif isinstance(node, list):
        for item in node:
            strings.extend(_walk_json_strings(item))
    return strings


def extract_urls_from_message(message: Any) -> list[str]:
    """Extract candidate URLs from OneBot Message (text, json/xml cards, share segments)."""
    urls: list[str] = []
    seen: set[str] = set()

    def _add(raw_text: str) -> None:
        for url in extract_urls_from_text(raw_text):
            if url not in seen:
                seen.add(url)
                urls.append(url)

    for segment in message:
        seg_type = getattr(segment, "type", "")
        data = getattr(segment, "data", {}) or {}
        if seg_type == "text":
            _add(str(data.get("text", "")))
        elif seg_type == "share":
            _add(str(data.get("url", "")))
        elif seg_type == "json":
            raw_json = str(data.get("data", ""))
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                _add(raw_json)
            else:
                for text in _walk_json_strings(parsed):
                    _add(text)
        elif seg_type == "xml":
            _add(str(data.get("data", "")))

    return urls
