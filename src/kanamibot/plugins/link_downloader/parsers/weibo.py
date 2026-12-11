from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from nonebot.log import logger

from ..config import Settings
from ..models import LinkDownloadError, MediaItem, MediaType, Platform, ResolvedMedia
from .common import DESKTOP_UA, MOBILE_UA, create_http_client, normalize_http_url

WEIBO_DETAIL_RE = re.compile(r"/(?:detail|status)/([0-9A-Za-z]+)")
WEIBO_UID_BID_RE = re.compile(r"/\d+/([0-9A-Za-z]{6,})")
WEIBO_TV_RE = re.compile(r"/tv/show/([0-9]+:[0-9a-zA-Z]+)")

WEIBO_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://weibo.com/",
}


def extract_weibo_target(url: str) -> tuple[str | None, str | None]:
    """Return (kind, id) where kind is 'tv' or 'status'."""
    parsed = urlparse(url)
    tv_match = WEIBO_TV_RE.search(parsed.path)
    if tv_match:
        return "tv", tv_match.group(1)

    if "video.weibo.com" in (parsed.hostname or "").lower():
        fid = parse_qs(parsed.query).get("fid", [""])[0]
        if fid:
            return "tv", fid

    detail_match = WEIBO_DETAIL_RE.search(parsed.path)
    if detail_match:
        return "status", detail_match.group(1)

    uid_bid_match = WEIBO_UID_BID_RE.search(parsed.path)
    if uid_bid_match:
        return "status", uid_bid_match.group(1)

    return None, None


def _extract_video_from_page_info(page_info: dict[str, Any]) -> str | None:
    media_info = page_info.get("media_info") or {}
    if not isinstance(media_info, dict):
        return None

    playback_list = media_info.get("playback_list") or []
    best_url = ""
    best_score = -1
    for entry in playback_list:
        if not isinstance(entry, dict):
            continue
        play_info = entry.get("play_info") or {}
        url = normalize_http_url(str(play_info.get("url") or ""))
        if not url:
            continue
        mime = str(play_info.get("mime") or "").lower()
        if mime and "mp4" not in mime:
            continue
        score = int(play_info.get("height") or 0) * 10000 + int(play_info.get("bitrate") or 0)
        if score > best_score:
            best_score = score
            best_url = url
    if best_url:
        return best_url

    for key in (
        "mp4_1080p_mp4",
        "mp4_720p_mp4",
        "mp4_hd_url",
        "stream_url_hd",
        "stream_url",
        "mp4_ld_url",
    ):
        candidate = normalize_http_url(str(media_info.get(key) or ""))
        if candidate:
            return candidate

    urls = page_info.get("urls") or {}
    if isinstance(urls, dict):
        for key in ("mp4_1080p_mp4", "mp4_720p_mp4", "mp4_hd_mp4", "mp4_ld_mp4"):
            candidate = normalize_http_url(str(urls.get(key) or ""))
            if candidate:
                return candidate
    return None


def parse_weibo_status_payload(url: str, data: dict[str, Any]) -> ResolvedMedia:
    author = str((data.get("user") or {}).get("screen_name") or "").strip()
    raw_text = str(data.get("text_raw") or data.get("text") or "")
    title = re.sub(r"<[^>]+>", "", raw_text).strip()[:100]

    def _collect(node: dict[str, Any]) -> list[MediaItem]:
        collected: list[MediaItem] = []

        # Web AJAX API format: pic_infos + pic_ids
        pic_infos = node.get("pic_infos")
        if isinstance(pic_infos, dict) and pic_infos:
            pic_ids = node.get("pic_ids") or list(pic_infos.keys())
            for pid in pic_ids:
                info = pic_infos.get(pid)
                if not isinstance(info, dict):
                    continue
                img_url = ""
                for size_key in ("largest", "original", "mw2000", "large", "bmiddle"):
                    size_obj = info.get(size_key)
                    if isinstance(size_obj, dict) and size_obj.get("url"):
                        img_url = normalize_http_url(str(size_obj["url"]))
                        break
                if img_url:
                    collected.append(
                        MediaItem(
                            media_type=MediaType.IMAGE,
                            url=img_url,
                            headers=dict(WEIBO_HEADERS),
                        )
                    )

        # Mobile API format: pics list
        if not collected and isinstance(node.get("pics"), list):
            for pic in node["pics"]:
                if not isinstance(pic, dict):
                    continue
                large = pic.get("large") or {}
                img_url = normalize_http_url(str(large.get("url") or pic.get("url") or ""))
                if img_url:
                    collected.append(
                        MediaItem(
                            media_type=MediaType.IMAGE,
                            url=img_url,
                            headers=dict(WEIBO_HEADERS),
                        )
                    )

        # Video inside page_info
        page_info = node.get("page_info")
        if isinstance(page_info, dict):
            video_url = _extract_video_from_page_info(page_info)
            if video_url:
                collected.append(
                    MediaItem(
                        media_type=MediaType.VIDEO,
                        url=video_url,
                        headers=dict(WEIBO_HEADERS),
                        ext=".mp4",
                    )
                )

        return collected

    items = _collect(data)
    notes: list[str] = []
    if not items and isinstance(data.get("retweeted_status"), dict):
        items = _collect(data["retweeted_status"])
        if items:
            notes.append("主微博无媒体，已提取转发原博中的资源。")

    return ResolvedMedia(
        platform=Platform.WEIBO,
        source_url=url,
        title=title,
        author=author,
        items=items,
        notes=notes,
    )


async def _parse_weibo_tv(url: str, oid: str, settings: Settings) -> ResolvedMedia:
    headers = {
        **WEIBO_HEADERS,
        "Referer": f"https://weibo.com/tv/show/{oid}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if settings.link_downloader_weibo_cookie.strip():
        headers["Cookie"] = settings.link_downloader_weibo_cookie.strip()

    payload = {"data": json.dumps({"Component_Play_Playinfo": {"oid": oid}})}
    async with create_http_client(settings, headers=headers) as client:
        try:
            response = await client.post(
                f"https://weibo.com/tv/api/component?page=/tv/show/{oid}",
                data=payload,
            )
            if response.status_code == 200:
                body = response.json()
                playinfo = (body.get("data") or {}).get("Component_Play_Playinfo") or {}
                urls = playinfo.get("urls") or {}
                if isinstance(urls, dict) and urls:
                    first_url = normalize_http_url(str(next(iter(urls.values()))))
                    if first_url:
                        return ResolvedMedia(
                            platform=Platform.WEIBO,
                            source_url=url,
                            title=str(playinfo.get("title") or "").strip()[:100],
                            author=str(playinfo.get("author") or "").strip(),
                            items=[
                                MediaItem(
                                    media_type=MediaType.VIDEO,
                                    url=first_url,
                                    headers=dict(WEIBO_HEADERS),
                                    ext=".mp4",
                                )
                            ],
                        )
        except Exception as exc:
            logger.debug("[link_downloader] weibo tv api failed for {}: {}", oid, exc)

    return ResolvedMedia(
        platform=Platform.WEIBO,
        source_url=url,
        fallback_ytdlp_url=url,
    )


async def parse_weibo(url: str, settings: Settings) -> ResolvedMedia:
    kind, target_id = extract_weibo_target(url)
    if kind == "tv" and target_id:
        return await _parse_weibo_tv(url, target_id, settings)

    if kind != "status" or not target_id:
        raise LinkDownloadError("未在微博链接中识别到微博 ID。")

    cookie = settings.link_downloader_weibo_cookie.strip()

    # 1. Try Web AJAX API
    web_headers = {
        **WEIBO_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }
    if cookie:
        web_headers["Cookie"] = cookie

    async with create_http_client(settings, headers=web_headers) as client:
        try:
            resp = await client.get(f"https://weibo.com/ajax/statuses/show?id={target_id}")
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("ok") == 1:
                    return parse_weibo_status_payload(url, payload)
        except Exception as exc:
            logger.debug("[link_downloader] weibo web ajax failed for {}: {}", target_id, exc)

    # 2. Fallback to Mobile API
    mobile_headers = {
        "User-Agent": MOBILE_UA,
        "Referer": f"https://m.weibo.cn/detail/{target_id}",
        "X-Requested-With": "XMLHttpRequest",
    }
    if cookie:
        mobile_headers["Cookie"] = cookie

    async with create_http_client(settings, headers=mobile_headers) as client:
        try:
            resp = await client.get(f"https://m.weibo.cn/statuses/show?id={target_id}")
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("ok") == 1 and isinstance(
                    payload.get("data"), dict
                ):
                    return parse_weibo_status_payload(url, payload["data"])
        except Exception as exc:
            logger.debug("[link_downloader] weibo mobile api failed for {}: {}", target_id, exc)

    raise LinkDownloadError(
        "微博内容获取失败（可能需要登录态），可在 .env 中配置 LINK_DOWNLOADER_WEIBO_COOKIE 后重试。"
    )
