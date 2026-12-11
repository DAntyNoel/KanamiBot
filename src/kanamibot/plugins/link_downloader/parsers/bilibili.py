from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from bilibili_api import dynamic as bili_dynamic
from bilibili_api import video as bili_video
from nonebot.log import logger

from ..config import Settings
from ..models import LinkDownloadError, MediaItem, MediaType, Platform, ResolvedMedia
from .common import DESKTOP_UA, normalize_http_url

BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
AVID_RE = re.compile(r"/video/av(\d+)", re.IGNORECASE)
DYNAMIC_ID_RE = re.compile(r"(?:/opus/|/dynamic/|t\.bilibili\.com/)(\d+)")

BILIBILI_HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Referer": "https://www.bilibili.com/",
}


async def _load_bilibili_credential() -> Any:
    try:
        from kanamibot.plugins.bilibili.credential import get_credential
    except Exception:
        return None
    try:
        return await get_credential()
    except Exception as exc:
        logger.debug("[link_downloader] Failed to load bilibili credential: {}", exc)
        return None


def extract_bilibili_target(url: str) -> tuple[str | None, str | None, int]:
    """Return (target_kind, target_id, page_index) where target_kind is 'bvid'|'aid'|'dynamic'."""
    parsed = urlparse(url)
    page_index = 0
    raw_p = parse_qs(parsed.query).get("p", ["1"])[0]
    if raw_p.isdigit() and int(raw_p) >= 1:
        page_index = int(raw_p) - 1

    bvid_match = BVID_RE.search(url)
    if bvid_match:
        return "bvid", bvid_match.group(1), page_index

    avid_match = AVID_RE.search(parsed.path)
    if avid_match:
        return "aid", avid_match.group(1), page_index

    dyn_match = DYNAMIC_ID_RE.search(url)
    if dyn_match:
        return "dynamic", dyn_match.group(1), 0

    return None, None, 0


def select_bilibili_streams(
    download_data: dict[str, Any],
    *,
    max_height: int,
) -> tuple[str | None, str | None]:
    """Select (video_url, audio_url) from bilibili get_download_url response."""
    dash = download_data.get("dash")
    if isinstance(dash, dict):
        videos = [v for v in dash.get("video", []) if isinstance(v, dict)]
        audios = [a for a in dash.get("audio", []) if isinstance(a, dict)]
        if videos:
            within_limit = [v for v in videos if int(v.get("height") or 0) <= max_height]
            pool = within_limit or videos

            def _video_rank(item: dict[str, Any]) -> tuple[int, int, int]:
                codecs = str(item.get("codecs") or "").lower()
                # Prefer H.264 (avc) for best QQ playback compatibility.
                if "avc" in codecs:
                    codec_pref = 2
                elif "hev" in codecs or "hvc" in codecs:
                    codec_pref = 1
                else:
                    codec_pref = 0
                return (
                    int(item.get("height") or 0),
                    codec_pref,
                    int(item.get("bandwidth") or 0),
                )

            best_video = max(pool, key=_video_rank)
            video_url = normalize_http_url(
                best_video.get("baseUrl")
                or best_video.get("base_url")
                or (best_video.get("backupUrl") or [""])[0]
            )
            audio_url: str | None = None
            if audios:
                best_audio = max(audios, key=lambda item: int(item.get("bandwidth") or 0))
                audio_url = normalize_http_url(
                    best_audio.get("baseUrl")
                    or best_audio.get("base_url")
                    or (best_audio.get("backupUrl") or [""])[0]
                )
            if video_url:
                return video_url, audio_url

    durl = download_data.get("durl")
    if isinstance(durl, list) and durl and isinstance(durl[0], dict):
        direct_url = normalize_http_url(durl[0].get("url") or "")
        if direct_url:
            return direct_url, None

    return None, None


def extract_dynamic_media(
    item: dict[str, Any],
) -> tuple[str, str, list[str], str | None]:
    """Return (author, title, image_urls, archive_bvid) from a dynamic item."""
    modules = item.get("modules") or {}
    author = str((modules.get("module_author") or {}).get("name") or "")
    dyn = modules.get("module_dynamic") or {}
    desc_text = str((dyn.get("desc") or {}).get("text") or "").strip()
    major = dyn.get("major") or {}
    major_type = str(major.get("type") or "")

    images: list[str] = []
    archive_bvid: str | None = None
    title = desc_text[:80]

    if major_type == "MAJOR_TYPE_DRAW":
        for pic in (major.get("draw") or {}).get("items") or []:
            src = normalize_http_url(str(pic.get("src") or ""))
            if src:
                images.append(src)
    elif major_type == "MAJOR_TYPE_OPUS":
        opus = major.get("opus") or {}
        if opus.get("title"):
            title = str(opus["title"]).strip()
        elif not title:
            title = str((opus.get("summary") or {}).get("text") or "").strip()[:80]
        for pic in opus.get("pics") or []:
            src = normalize_http_url(str(pic.get("url") or ""))
            if src:
                images.append(src)
    elif major_type == "MAJOR_TYPE_ARCHIVE":
        archive = major.get("archive") or {}
        archive_bvid = str(archive.get("bvid") or "") or None
        if archive.get("title"):
            title = str(archive["title"]).strip()

    if not images and not archive_bvid and isinstance(item.get("orig"), dict):
        orig_author, orig_title, orig_images, orig_bvid = extract_dynamic_media(item["orig"])
        return author or orig_author, title or orig_title, orig_images, orig_bvid

    return author, title, images, archive_bvid


async def _parse_bilibili_video(
    url: str,
    *,
    bvid: str | None = None,
    aid: int | None = None,
    page_index: int = 0,
    credential: Any = None,
    settings: Settings,
) -> ResolvedMedia:
    try:
        vid = bili_video.Video(bvid=bvid, aid=aid, credential=credential)
        info = await vid.get_info()
        title = str(info.get("title") or "").strip()
        author = str((info.get("owner") or {}).get("name") or "").strip()
        download_data = await vid.get_download_url(page_index=page_index)
        video_url, audio_url = select_bilibili_streams(
            download_data,
            max_height=settings.link_downloader_bilibili_max_height,
        )
        if video_url:
            return ResolvedMedia(
                platform=Platform.BILIBILI,
                source_url=url,
                title=title,
                author=author,
                items=[
                    MediaItem(
                        media_type=MediaType.VIDEO,
                        url=video_url,
                        audio_url=audio_url,
                        headers=dict(BILIBILI_HEADERS),
                        ext=".mp4",
                    )
                ],
                fallback_ytdlp_url=url,
            )
    except Exception as exc:
        logger.warning("[link_downloader] bilibili_api video parse failed for {}: {}", url, exc)

    return ResolvedMedia(
        platform=Platform.BILIBILI,
        source_url=url,
        fallback_ytdlp_url=url,
    )


async def parse_bilibili(url: str, settings: Settings) -> ResolvedMedia:
    kind, target_id, page_index = extract_bilibili_target(url)
    credential = await _load_bilibili_credential()

    if kind == "bvid" and target_id:
        return await _parse_bilibili_video(
            url,
            bvid=target_id,
            page_index=page_index,
            credential=credential,
            settings=settings,
        )

    if kind == "aid" and target_id:
        return await _parse_bilibili_video(
            url,
            aid=int(target_id),
            page_index=page_index,
            credential=credential,
            settings=settings,
        )

    if kind == "dynamic" and target_id:
        try:
            dyn_obj = bili_dynamic.Dynamic(int(target_id), credential=credential)
            data = await dyn_obj.get_info()
            item = data.get("item") if isinstance(data, dict) else None
            if not isinstance(item, dict):
                raise LinkDownloadError("未获取到 B站 动态内容。")
            author, title, images, archive_bvid = extract_dynamic_media(item)
            if archive_bvid:
                return await _parse_bilibili_video(
                    f"https://www.bilibili.com/video/{archive_bvid}",
                    bvid=archive_bvid,
                    credential=credential,
                    settings=settings,
                )
            media_items = [
                MediaItem(
                    media_type=MediaType.IMAGE,
                    url=img_url,
                    headers=dict(BILIBILI_HEADERS),
                )
                for img_url in images
            ]
            return ResolvedMedia(
                platform=Platform.BILIBILI,
                source_url=url,
                title=title,
                author=author,
                items=media_items,
            )
        except LinkDownloadError:
            raise
        except Exception as exc:
            logger.warning("[link_downloader] bilibili dynamic parse failed for {}: {}", url, exc)
            raise LinkDownloadError(f"B站动态解析失败：{exc}") from exc

    # Fallback for bangumi/cheese/other bilibili video links via yt-dlp.
    return ResolvedMedia(
        platform=Platform.BILIBILI,
        source_url=url,
        fallback_ytdlp_url=url,
    )
