from __future__ import annotations

import asyncio
import re
from typing import Any

from nonebot.log import logger

from ..config import Settings
from ..models import LinkDownloadError, MediaItem, MediaType, Platform, ResolvedMedia
from .common import create_http_client, normalize_http_url

TWEET_ID_RE = re.compile(r"/status(?:es)?/(\d+)")
FXTWITTER_UA = "KanamiBot/1.0 (+https://github.com/DAntyNoel/KanamiBot)"


def extract_tweet_id(url: str) -> str | None:
    match = TWEET_ID_RE.search(url)
    return match.group(1) if match else None


def parse_fxtwitter_payload(url: str, payload: dict[str, Any]) -> ResolvedMedia | None:
    tweet = payload.get("tweet")
    if not isinstance(tweet, dict):
        return None

    author_info = tweet.get("author") or {}
    author = str(author_info.get("name") or author_info.get("screen_name") or "").strip()
    title = str(tweet.get("text") or "").strip()[:100]

    def _collect_media(node: dict[str, Any]) -> list[MediaItem]:
        media = node.get("media") or {}
        collected: list[MediaItem] = []

        for photo in media.get("photos") or []:
            photo_url = normalize_http_url(str(photo.get("url") or ""))
            if photo_url:
                collected.append(
                    MediaItem(
                        media_type=MediaType.IMAGE,
                        url=photo_url,
                        use_proxy=True,
                    )
                )

        for video in media.get("videos") or []:
            video_url = normalize_http_url(str(video.get("url") or ""))
            if video_url:
                collected.append(
                    MediaItem(
                        media_type=MediaType.VIDEO,
                        url=video_url,
                        ext=".mp4",
                        use_proxy=True,
                    )
                )

        if not collected:
            for item in media.get("all") or []:
                item_type = str(item.get("type") or "").lower()
                item_url = normalize_http_url(str(item.get("url") or ""))
                if not item_url:
                    continue
                if item_type == "photo":
                    collected.append(
                        MediaItem(media_type=MediaType.IMAGE, url=item_url, use_proxy=True)
                    )
                elif item_type in {"video", "gif"}:
                    collected.append(
                        MediaItem(
                            media_type=MediaType.VIDEO,
                            url=item_url,
                            ext=".mp4",
                            use_proxy=True,
                        )
                    )
        return collected

    items = _collect_media(tweet)
    notes: list[str] = []
    if not items and isinstance(tweet.get("quote"), dict):
        items = _collect_media(tweet["quote"])
        if items:
            notes.append("主推文无媒体，已提取引用推文中的资源。")

    return ResolvedMedia(
        platform=Platform.TWITTER,
        source_url=url,
        title=title,
        author=author,
        items=items,
        notes=notes,
    )


def parse_syndication_payload(url: str, payload: dict[str, Any]) -> ResolvedMedia | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("__typename") == "TweetTombstone" or not payload.get("id_str"):
        return None

    user = payload.get("user") or {}
    author = str(user.get("name") or user.get("screen_name") or "").strip()
    title = str(payload.get("text") or "").strip()[:100]

    def _collect_media(node: dict[str, Any]) -> list[MediaItem]:
        collected: list[MediaItem] = []
        for media in node.get("mediaDetails") or []:
            if not isinstance(media, dict):
                continue
            media_type = str(media.get("type") or "").lower()
            if media_type == "photo":
                photo_url = normalize_http_url(str(media.get("media_url_https") or ""))
                if photo_url:
                    collected.append(
                        MediaItem(media_type=MediaType.IMAGE, url=photo_url, use_proxy=True)
                    )
            elif media_type in {"video", "animated_gif"}:
                variants = (media.get("video_info") or {}).get("variants") or []
                mp4s = [
                    v
                    for v in variants
                    if isinstance(v, dict)
                    and "mp4" in str(v.get("content_type") or "").lower()
                    and v.get("url")
                ]
                if mp4s:
                    best = max(mp4s, key=lambda v: int(v.get("bitrate") or 0))
                    video_url = normalize_http_url(str(best["url"]))
                    collected.append(
                        MediaItem(
                            media_type=MediaType.VIDEO,
                            url=video_url,
                            ext=".mp4",
                            use_proxy=True,
                        )
                    )
        return collected

    items = _collect_media(payload)
    notes: list[str] = []
    if not items and isinstance(payload.get("quoted_tweet"), dict):
        items = _collect_media(payload["quoted_tweet"])
        if items:
            notes.append("主推文无媒体，已提取引用推文中的资源。")

    return ResolvedMedia(
        platform=Platform.TWITTER,
        source_url=url,
        title=title,
        author=author,
        items=items,
        notes=notes,
    )


def parse_vxtwitter_payload(url: str, payload: dict[str, Any]) -> ResolvedMedia | None:
    if not isinstance(payload, dict) or not payload.get("tweetID"):
        return None
    author = str(payload.get("user_name") or payload.get("user_screen_name") or "").strip()
    title = str(payload.get("text") or "").strip()[:100]
    items: list[MediaItem] = []

    for media in payload.get("media_extended") or []:
        media_url = normalize_http_url(str(media.get("url") or ""))
        media_type = str(media.get("type") or "").lower()
        if not media_url:
            continue
        if media_type == "image":
            items.append(MediaItem(media_type=MediaType.IMAGE, url=media_url, use_proxy=True))
        elif media_type in {"video", "gif"}:
            items.append(
                MediaItem(media_type=MediaType.VIDEO, url=media_url, ext=".mp4", use_proxy=True)
            )

    if not items:
        for media_url in payload.get("mediaURLs") or []:
            cleaned = normalize_http_url(str(media_url))
            if not cleaned:
                continue
            is_video = ".mp4" in cleaned.lower() or "video.twimg.com" in cleaned.lower()
            items.append(
                MediaItem(
                    media_type=MediaType.VIDEO if is_video else MediaType.IMAGE,
                    url=cleaned,
                    ext=".mp4" if is_video else None,
                    use_proxy=True,
                )
            )

    return ResolvedMedia(
        platform=Platform.TWITTER,
        source_url=url,
        title=title,
        author=author,
        items=items,
    )


async def parse_twitter(url: str, settings: Settings) -> ResolvedMedia:
    tweet_id = extract_tweet_id(url)
    if not tweet_id:
        raise LinkDownloadError("未在推特/X 链接中识别到推文 ID。")

    endpoints = (
        (
            "fxtwitter",
            f"https://api.fxtwitter.com/status/{tweet_id}",
            parse_fxtwitter_payload,
            {"User-Agent": FXTWITTER_UA, "Accept": "application/json"},
            3,
        ),
        (
            "syndication",
            f"https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=a",
            parse_syndication_payload,
            {"Accept": "application/json"},
            1,
        ),
        (
            "vxtwitter",
            f"https://api.vxtwitter.com/Twitter/status/{tweet_id}",
            parse_vxtwitter_payload,
            {"Accept": "application/json"},
            1,
        ),
    )

    async with create_http_client(settings, use_proxy=True) as client:
        for api_name, api_url, parser_fn, extra_headers, attempts in endpoints:
            for attempt in range(1, attempts + 1):
                try:
                    response = await client.get(api_url, headers=extra_headers)
                    if response.status_code != 200:
                        logger.warning(
                            "[link_downloader] {} returned HTTP {} for {} (attempt {}/{})",
                            api_name,
                            response.status_code,
                            tweet_id,
                            attempt,
                            attempts,
                        )
                        if attempt < attempts and response.status_code in {
                            404,
                            429,
                            500,
                            502,
                            503,
                            504,
                        }:
                            await asyncio.sleep(0.8)
                            continue
                        break
                    resolved = parser_fn(url, response.json())
                    if resolved is not None:
                        return resolved
                    logger.warning(
                        "[link_downloader] {} returned empty/tombstone payload for {}",
                        api_name,
                        tweet_id,
                    )
                    break
                except Exception as exc:
                    logger.warning(
                        "[link_downloader] {} failed for {} (attempt {}/{}): {}",
                        api_name,
                        tweet_id,
                        attempt,
                        attempts,
                        exc,
                    )
                    if attempt < attempts:
                        await asyncio.sleep(0.8)

    return ResolvedMedia(
        platform=Platform.TWITTER,
        source_url=url,
        fallback_ytdlp_url=url,
        fallback_use_proxy=True,
    )
