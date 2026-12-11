from __future__ import annotations

import json
import re
from typing import Any

from bs4 import BeautifulSoup
from nonebot.log import logger

from ..config import Settings
from ..models import LinkDownloadError, MediaItem, MediaType, Platform, ResolvedMedia
from .common import DESKTOP_UA, create_http_client, normalize_http_url

XHS_NOTE_ID_RE = re.compile(r"/(?:explore|discovery/item|user/profile/[^/]+)/([0-9a-zA-Z]{24})")
INITIAL_STATE_RE = re.compile(
    r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>",
    re.DOTALL,
)
JS_UNDEFINED_RE = re.compile(r"(?<=[:\[,])\s*undefined\b")

XHS_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.xiaohongshu.com/",
}


def extract_xhs_note_id(url: str) -> str | None:
    match = XHS_NOTE_ID_RE.search(url)
    return match.group(1) if match else None


def _pick_xhs_image_url(image_info: dict[str, Any]) -> str | None:
    for key in ("urlDefault", "url"):
        candidate = normalize_http_url(str(image_info.get(key) or ""))
        if candidate:
            return candidate.replace("http://", "https://", 1)

    info_list = image_info.get("infoList") or []
    for preferred_scene in ("WB_DFT", "WB_PRV"):
        for entry in info_list:
            if isinstance(entry, dict) and entry.get("imageScene") == preferred_scene:
                candidate = normalize_http_url(str(entry.get("url") or ""))
                if candidate:
                    return candidate.replace("http://", "https://", 1)

    for entry in info_list:
        if isinstance(entry, dict):
            candidate = normalize_http_url(str(entry.get("url") or ""))
            if candidate:
                return candidate.replace("http://", "https://", 1)

    fallback = normalize_http_url(str(image_info.get("urlPre") or ""))
    return fallback.replace("http://", "https://", 1) if fallback else None


def _pick_xhs_video_url(note: dict[str, Any]) -> str | None:
    video = note.get("video") or {}
    media = video.get("media") or {}
    stream = media.get("stream") or {}

    for codec in ("h264", "h265", "av1"):
        candidates = stream.get(codec) or []
        if not isinstance(candidates, list):
            continue
        valid = [item for item in candidates if isinstance(item, dict) and item.get("masterUrl")]
        if valid:
            best = max(
                valid,
                key=lambda item: (
                    int(item.get("height") or 0),
                    int(item.get("videoBitrate") or 0),
                ),
            )
            url = normalize_http_url(str(best.get("masterUrl") or ""))
            if url:
                return url.replace("http://", "https://", 1)

    origin_key = str((video.get("consumer") or {}).get("originVideoKey") or "").strip()
    if origin_key:
        return f"https://sns-video-bd.xhscdn.com/{origin_key.lstrip('/')}"
    return None


def parse_xhs_html(url: str, html: str, note_id: str | None = None) -> ResolvedMedia | None:
    match = INITIAL_STATE_RE.search(html)
    if match:
        raw_json = JS_UNDEFINED_RE.sub("null", match.group(1))
        try:
            state = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            logger.debug("[link_downloader] Failed to decode XHS __INITIAL_STATE__: {}", exc)
        else:
            note_map = ((state.get("note") or {}).get("noteDetailMap")) or {}
            entry: dict[str, Any] | None = None
            if note_id and isinstance(note_map.get(note_id), dict):
                entry = note_map[note_id]
            elif isinstance(note_map, dict) and note_map:
                first_val = next(iter(note_map.values()))
                if isinstance(first_val, dict):
                    entry = first_val

            note = (entry or {}).get("note")
            if isinstance(note, dict) and note:
                title = str(note.get("title") or note.get("desc") or "").strip()[:100]
                author = str((note.get("user") or {}).get("nickname") or "").strip()
                items: list[MediaItem] = []

                video_url = _pick_xhs_video_url(note)
                if video_url:
                    items.append(
                        MediaItem(
                            media_type=MediaType.VIDEO,
                            url=video_url,
                            headers=dict(XHS_HEADERS),
                            ext=".mp4",
                        )
                    )
                else:
                    for image_info in note.get("imageList") or []:
                        if not isinstance(image_info, dict):
                            continue
                        img_url = _pick_xhs_image_url(image_info)
                        if img_url:
                            items.append(
                                MediaItem(
                                    media_type=MediaType.IMAGE,
                                    url=img_url,
                                    headers=dict(XHS_HEADERS),
                                )
                            )

                return ResolvedMedia(
                    platform=Platform.XIAOHONGSHU,
                    source_url=url,
                    title=title,
                    author=author,
                    items=items,
                )

    # Fallback: OpenGraph meta tags
    soup = BeautifulSoup(html, "html.parser")
    og_title = soup.find("meta", attrs={"name": "og:title"}) or soup.find(
        "meta", attrs={"property": "og:title"}
    )
    title = str(og_title.get("content") or "").strip() if og_title else ""

    items: list[MediaItem] = []
    for meta in soup.find_all("meta", attrs={"name": "og:video"}) + soup.find_all(
        "meta", attrs={"property": "og:video"}
    ):
        video_url = normalize_http_url(str(meta.get("content") or ""))
        if video_url:
            items.append(
                MediaItem(
                    media_type=MediaType.VIDEO,
                    url=video_url,
                    headers=dict(XHS_HEADERS),
                    ext=".mp4",
                )
            )

    if not items:
        seen_imgs: set[str] = set()
        for meta in soup.find_all("meta", attrs={"name": "og:image"}) + soup.find_all(
            "meta", attrs={"property": "og:image"}
        ):
            img_url = normalize_http_url(str(meta.get("content") or ""))
            if not img_url or img_url in seen_imgs:
                continue
            if "picasso-static" in img_url or "fe-platform" in img_url:
                continue
            seen_imgs.add(img_url)
            items.append(
                MediaItem(
                    media_type=MediaType.IMAGE,
                    url=img_url,
                    headers=dict(XHS_HEADERS),
                )
            )

    if items:
        return ResolvedMedia(
            platform=Platform.XIAOHONGSHU,
            source_url=url,
            title=title[:100],
            items=items,
        )
    return None


async def parse_xiaohongshu(url: str, settings: Settings) -> ResolvedMedia:
    headers = dict(XHS_HEADERS)
    if settings.link_downloader_xhs_cookie.strip():
        headers["Cookie"] = settings.link_downloader_xhs_cookie.strip()

    note_id = extract_xhs_note_id(url)
    async with create_http_client(settings, headers=headers) as client:
        try:
            response = await client.get(url)
            final_url = str(response.url)
            note_id = note_id or extract_xhs_note_id(final_url)
            html = response.text
        except Exception as exc:
            raise LinkDownloadError(f"小红书页面请求失败：{exc}") from exc

    resolved = parse_xhs_html(final_url, html, note_id=note_id)
    if resolved is not None:
        return resolved

    if "login" in final_url.lower() or "captcha" in html.lower() or "安全限制" in html:
        raise LinkDownloadError(
            "小红书触发登录/风控限制，请在 .env 中配置 LINK_DOWNLOADER_XHS_COOKIE 后重试。"
        )

    return ResolvedMedia(
        platform=Platform.XIAOHONGSHU,
        source_url=final_url,
        fallback_ytdlp_url=final_url,
    )
